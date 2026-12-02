"""Battery SoC engine contract tests — pure logic, no hardware, no I2C."""

from __future__ import annotations

import os
import sys
import time
import types
from pathlib import Path
from typing import ClassVar

import pytest

from mowca import battery


def make_cfg(tmp_path, **over):
    cfg = dict(battery.DEFAULTS)
    cfg["state_path"] = str(tmp_path / "battery-state.json")
    cfg["history_path"] = str(tmp_path / "battery-history.jsonl")
    cfg.update(over)
    return cfg


def feed(engine, start_ts, segments, capacity_hint=None):
    """segments: list of (secs, current_a, soc_truth) — voltage from pack_voltage."""
    ts, truth = start_ts, segments[0][2]
    for secs, current, _ in segments:
        for _ in range(int(secs / 60)):
            ts += 65.0
            truth = min(1.0, max(0.0, truth + current * 60 / 3600.0 / (capacity_hint or 8.0)))
            engine.update(battery.Sample(ts, round(battery.pack_voltage(truth, current), 2),
                                         current))
    return ts


class FakeGauge:
    def __init__(self, sample=None, raises=False):
        self.sample, self.raises = sample, raises

    def read(self):
        if self.raises:
            raise battery.GaugeUnavailable("no gauge")
        return self.sample

    def close(self):
        pass


# ---------------------------------------------------------------- engine ----


def test_coulomb_count_discharge(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.50))
    e.update(battery.Sample(1000.0, 13.0, -1.0))
    e.update(battery.Sample(1060.0, 13.0, -1.0))  # 60 s of 1 A out of 8 Ah
    assert e.state.soc == pytest.approx(0.50 - (1.0 * 60 / 3600) / 8.0)


def test_no_phantom_integration_across_gap(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.50))
    e.update(battery.Sample(1000.0, 12.5, 0.0))
    for k in range(400):  # 400 min of 20 A charging, monitor blind between
        if k % 20 == 0:
            e.update(battery.Sample(1000.0 + k * 60, 13.5, 20.0))
    assert not e.state.top_achieved
    assert e.state.soc <= 0.99
    assert e.state.unverified_gap
    assert e.state.gaps
    kinds = [ev["kind"] for ev in e.state.events]
    assert kinds.count("gap") >= 10
    assert "top" not in kinds


def test_gap_flags_stale_until_next_anchor(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.50))
    e.update(battery.Sample(1000.0, 12.8, 0.0))
    e.update(battery.Sample(1000.0 + 4 * 3600, 12.8, 0.0))
    assert e.status("x", 1000.0 + 4 * 3600).stale
    ts = feed(e, 1000.0 + 4 * 3600, [(2 * 900, 0.3, 0.95)]) + 10
    assert not e.status("x", ts).stale  # top anchor cleared the flag


def test_top_anchor_needs_sustained_taper(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.90))
    feed(e, 1_000_000.0, [(2 * cfg["taper_secs"], 0.3, 0.99)])
    assert e.state.top_achieved
    assert e.state.soc == 1.0
    kinds = [ev["kind"] for ev in e.state.events]
    assert "top" in kinds


def test_float_cannot_fake_top(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.98))
    ts = 1_000_000.0
    for _ in range(int(4 * cfg["taper_secs"] / 65)):  # days on a 13.8 V float
        ts += 65.0
        e.update(battery.Sample(ts, 13.8, 0.1))  # taper-quiet current, V < full_v
    assert not e.state.top_achieved
    assert e.state.soc <= 0.99
    assert "top" not in [ev["kind"] for ev in e.state.events]
    assert e.status("x", ts).percent <= 99.0


def test_voltage_below_full_never_anchors_despite_taper_secs(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.8))
    for k in range(int(4 * cfg["taper_secs"] / 65)):
        e.update(battery.Sample(1_000_000.0 + k * 65, 13.6, 0.05))  # taper CURRENT, low V
    assert "top" not in [ev["kind"] for ev in e.state.events]
    assert e.state.taper_run_secs == 0.0


def test_bottom_anchor_arms_shutdown(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.20))
    ts = feed(e, 1_000_000.0, [(1800, -1.4, 0.05)])
    assert e.state.shutdown_due
    assert "bottom" in [ev["kind"] for ev in e.state.events]
    ev = next(ev for ev in e.state.events if ev["kind"] == "bottom")
    assert ev["soc_after"] == pytest.approx(cfg["soc_floor"])  # parked at the floor
    assert e.state.soc <= cfg["soc_floor"]  # load kept pulling below it afterwards
    assert not e.state.unverified_gap
    s = e.status("x", ts)
    assert s.state == "empty" and s.shutdown_due


def test_no_bottom_anchor_without_load(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.20))
    for k in range(60):
        e.update(battery.Sample(1_000_000.0 + k * 65, 11.5, 0.0))  # OCV dip, no load
    assert not e.state.shutdown_due
    assert "bottom" not in [ev["kind"] for ev in e.state.events]


def test_charger_rescue_disarms_shutdown(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.05))
    feed(e, 1_000_000.0, [(300, -1.0, 0.01)])
    assert e.state.shutdown_due
    e.update(battery.Sample(1_000_000.0 + 965, 14.0, 1.5))  # plug in before the axe
    assert not e.state.shutdown_due


def test_capacity_relearns_from_a_full_cycle(tmp_path):
    """TOP -> BOTTOM: capacity = Ah delivered / (1 - soc_floor), up or down — the
    counter's own reading on the way does not matter (1 Oct 2026: an "8 Ah" pack gave
    8.4 Ah, the counter sat at 0 %, and no bottom anchor fired at all)."""
    cfg = make_cfg(tmp_path)

    def cycle(ah_out, soc=0.0, capacity=8.0, gap=False, top=500.0, bottom=0.0):
        e = battery.SocEngine(cfg, battery.EngineState(soc=soc, capacity_ah=capacity,
                                                       unverified_gap=gap))
        e.state.last_top_ts, e.state.last_bottom_ts = top, bottom
        e.state.ah_out_since_top = ah_out
        e.update(battery.Sample(1000.0, 11.8, -0.4))
        return e

    e = cycle(8.4)                                     # bigger than the label: learned UP
    assert e.state.capacity_ah == pytest.approx(8.4 / 0.98, abs=0.01)
    assert e.state.last_bottom_ts == 1000.0 and e.state.soc == pytest.approx(0.02)
    e.update(battery.Sample(1010.0, 11.7, -0.4))       # still at the bottom: once a cycle
    assert [ev["kind"] for ev in e.state.events].count("capacity") == 1
    assert cycle(6.0, soc=0.3).state.capacity_ah == pytest.approx(6.0 / 0.98, abs=0.01)
    big = cycle(12.0)                                  # past nameplate x 1.25: not believed
    assert big.state.capacity_ah == 8.0 and big.state.events[-2]["kind"] == "capacity-ignored"
    assert cycle(3.0).state.capacity_ah == 8.0         # not a full cycle
    assert cycle(8.4, gap=True).state.capacity_ah == 8.0   # blind window: count incomplete
    assert cycle(8.4, top=0.0, soc=0.5).state.capacity_ah == 8.0   # no top anchor yet


def test_force_anchor_manual(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.5))
    e.force_anchor(1000.0, 100.0, "manual top")
    assert e.state.soc == 1.0 and e.state.top_achieved
    assert e.state.events[-1]["kind"] == "manual"


def test_ocv_conflict_is_flag_only(tmp_path):
    cfg = make_cfg(tmp_path)
    st = battery.EngineState(soc=0.5)
    st.last_ts, st.last_bottom_ts = 100.0, 50.0
    st.last_sample = battery.Sample(100.0, 13.6, 0.0)  # rested at "full" voltage
    e = battery.SocEngine(cfg, st)
    before = e.state.soc
    s = e.status("x", 100.0 + 3 * 3600)  # rested past rest_hours, calibrated
    assert s.ocv_conflict
    assert e.state.soc == before  # flag never moves the estimate


def test_uncalibrated_never_claims_full(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.98))
    feed(e, 1_000_000.0, [(3600, 1.5, 1.0)])
    s = e.status("x", 1_100_000.0)
    assert s.percent <= 99.0 and not s.calibrated
    assert not e.state.top_achieved


# -------------------------------------------------------------- monitor ----


def test_status_prefers_fresh_daemon_state(tmp_path):
    cfg = make_cfg(tmp_path)
    st = battery.EngineState(soc=0.77)
    st.last_sample = battery.Sample(time.time(), 13.2, 0.0)
    battery.save_state(cfg, st)
    s = battery.BatteryMonitor(cfg, gauge=FakeGauge(raises=True)).status()
    assert s.source == "daemon" and s.percent == pytest.approx(77.0)


def test_status_one_shot_live_read(tmp_path):
    cfg = make_cfg(tmp_path, backend="sim")
    gauge = FakeGauge(battery.Sample(time.time(), 13.4, -1.0))
    s = battery.BatteryMonitor(cfg, gauge=gauge).status()
    assert s.source == "live" and s.available


def test_status_stale_file_fallback(tmp_path):
    cfg = make_cfg(tmp_path)
    st = battery.EngineState(soc=0.42)
    st.last_sample = battery.Sample(time.time() - 86400, 12.6, 0.0)
    battery.save_state(cfg, st)
    os.utime(cfg["state_path"], (time.time() - 86400,) * 2)  # daemon long dead
    s = battery.BatteryMonitor(cfg, gauge=FakeGauge(raises=True)).status()
    assert s.source == "stale-file" and s.stale and s.percent == pytest.approx(42.0)


def test_status_unavailable_never_raises(tmp_path):
    cfg = make_cfg(tmp_path)
    s = battery.BatteryMonitor(cfg, gauge=FakeGauge(raises=True)).status()
    assert not s.available
    assert "mowca-battery daemon" in s.speech()


def test_persistence_atomic_roundtrip(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.33))
    feed(e, 1_000_000.0, [(600, -0.9, 0.30)])
    battery.save_state(cfg, e.state)
    loaded = battery.load_state(cfg)
    assert loaded.soc == pytest.approx(e.state.soc)
    assert loaded.gaps == e.state.gaps
    assert isinstance(loaded.last_sample, battery.Sample)
    assert not (tmp_path / "battery-state.tmp").exists()


def test_load_state_drops_corrupt_file(tmp_path, capsys):
    cfg = make_cfg(tmp_path)
    with open(cfg["state_path"], "w") as fh:
        fh.write("{not json")
    st = battery.load_state(cfg)
    assert st.soc == 0.5
    assert "discarding" in capsys.readouterr().err


def test_engine_state_json_roundtrip():
    st = battery.EngineState(soc=0.61, capacity_ah=7.0, gaps=[{"ts": 1.0, "secs": 60.0}])
    st.last_sample = battery.Sample(5.0, 12.9, -0.3)
    back = battery.EngineState.from_json(st.to_json(), 8.0)
    assert back.soc == 0.61 and back.capacity_ah == 7.0
    assert back.gaps == st.gaps and back.last_sample == st.last_sample


# ----------------------------------------------------------------- misc ----


def test_open_gauge_auto_falls_back_to_sim(tmp_path):
    cfg = make_cfg(tmp_path, backend="auto", i2c_bus=999)
    g = battery.open_gauge(cfg)
    assert g.name == "sim"
    g.close()


def test_open_gauge_unknown_backend(tmp_path):
    cfg = make_cfg(tmp_path, backend="nonsense")
    with pytest.raises(battery.GaugeUnavailable):
        battery.open_gauge(cfg)


def test_battery_bitmap_shape_and_scales():
    g = battery.battery_bitmap(0.0)
    assert len(g) == 9 and all(len(r) == 16 for r in g)
    assert any(g[1]) and g[1] == g[7] and g[1][0] and g[1][13]  # outline rows/sides
    assert g[3][14] == g[4][15] == 1  # the nub
    assert sum(battery.battery_bitmap(1.0)[4]) > sum(battery.battery_bitmap(0.2)[4])
    sparse = battery.battery_bitmap(0.15)
    assert sum(map(sum, sparse)) != sum(map(sum, battery.battery_bitmap(0.15, charging=True)))


def test_speech_strings(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.01))
    e.state.shutdown_due = True
    e.state.last_sample = battery.Sample(time.time(), 11.7, -0.8)
    assert "Shutting down" in e.status("x").speech()
    off = battery.BatteryStatus(available=False)
    assert "can't see a battery" in off.speech()


def test_status_eta_math(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.5))
    e.state.last_sample = battery.Sample(time.time(), 13.4, 1.96)  # 2 A * eff 0.98
    s = e.status("x")
    assert s.state == "charging"
    assert s.min_until_full_s == pytest.approx(0.5 * 8.0 / (1.96 * 0.98) * 3600, rel=0.01)
    e.state.last_sample = battery.Sample(time.time(), 12.9, -1.0)
    s = e.status("x")
    # from 50% down to the 15% warning line at 1 A
    assert s.min_until_low_s == pytest.approx(0.35 * 8.0 * 3600, rel=0.01)
    assert s.low is False
    e.state.soc = 0.10
    assert e.status("x").low is True


def test_config_loader_ignores_unknown_keys(tmp_path, capsys):
    p = tmp_path / "config.toml"
    p.write_text("[battery]\ncapacity_ah = 6.0\nbogus_key = 1\n")
    cfg = battery.load_battery_config(str(p))
    assert cfg["capacity_ah"] == 6.0
    assert "bogus_key" in capsys.readouterr().err


def test_load_battery_config_missing_file(tmp_path):
    cfg = battery.load_battery_config(str(tmp_path / "nope.toml"))
    assert cfg["capacity_ah"] == battery.DEFAULTS["capacity_ah"]


# ------------------------------------------------------------- simulator ----


def test_simulate_full_doctrine(capsys, tmp_path):
    rc = battery._simulate(make_cfg(tmp_path))
    assert rc == 0
    out = capsys.readouterr().out
    assert "TOP" in out and "BOTTOM" in out
    assert "gap recorded" in out
    assert 'capacity=8.00 Ah' in out  # never grows past nameplate


def test_pack_voltage_bands():
    assert battery.pack_voltage(0.875, 1.0) >= 14.2
    assert battery.pack_voltage(0.5, 0.0) == pytest.approx(12.675, abs=0.01)
    assert battery.pack_voltage(0.0, -1.0) < battery.DEFAULTS["cutoff_v"]


def test_secs_short():
    assert battery.secs_short(None) == ""
    assert battery.secs_short(7500) == "2h05m"
    assert battery.secs_short(90) == "1m"
    assert battery.secs_short(9) == "9s"


# ---------------------------------------------------------------- ltc2944 --


class FakeRegBus:
    """Minimal smbus2 stand-in: byte registers, defaults read like a real
    LTC2944 (POR: ACR=0x7FFF, prescaler M=4096)."""

    instances: ClassVar[list] = []

    def __init__(self, bus=-1):
        self.regs = {0x00: 0xC0, 0x01: 0xCC,  # status POR-ish, control POR
                     0x02: 0x7F, 0x03: 0xFF,  # ACR mid-scale
                     0x08: 0x2F, 0x09: 0xB6,  # V raw 12214 -> ~13.2 V
                     0x0E: 0xB1, 0x0F: 0xFE}  # I raw 45566 -> ~+5.0 A
        self.writes: list[tuple[int, int]] = []
        self.instances.append(self)

    def read_byte_data(self, addr, reg):
        return self.regs[reg]

    def write_byte_data(self, addr, reg, val):
        self.writes.append((reg, val))
        self.regs[reg] = val

    def close(self):
        pass


class _Ctx:  # contextlib-free install/restore of the fake module
    def __enter__(self):
        FakeRegBus.instances = []
        mod = types.ModuleType("smbus2")
        mod.SMBus = FakeRegBus
        self._prev = sys.modules.get("smbus2")
        sys.modules["smbus2"] = mod
        return FakeRegBus

    def __exit__(self, *exc):
        if self._prev is None:
            del sys.modules["smbus2"]
        else:
            sys.modules["smbus2"] = self._prev


def test_ltc2944_control_write_and_decode():
    with _Ctx():
        g = battery.LTC2944Gauge(1, 0x64, 0.005, 1024, 1.0)
        bus = FakeRegBus.instances[0]
        assert (0x01, 0xC0 | (5 << 3) | 0x04) in bus.writes  # ADC cont | M=1024 | alert
        s = g.read()
        assert s.v_bus == pytest.approx(70.8 * 12214 / 65535, abs=0.01)  # ~13.2 V
        assert s.current_a == pytest.approx(5.0, abs=0.01)  # positive == charging
        assert g.acr_raw == 0x7FFF
        bus.regs[0x0E], bus.regs[0x0F] = 0x4E, 0x00  # raw 19968 -> ~-5.0 A
        assert g.read().current_a == pytest.approx(-5.0, abs=0.01)
        g.close()


def test_ltc2944_sense_scale_multiplies_current():
    with _Ctx():
        g = battery.LTC2944Gauge(1, 0x64, 0.005, 1024, 2.0)
        assert g.read().current_a == pytest.approx(10.0, abs=0.02)
        g.close()


def test_ltc2944_acr_retry_when_hi_byte_ticks():
    with _Ctx():
        g = battery.LTC2944Gauge(1, 0x64, 0.005, 1024, 1.0)

        class _Ticking:
            def __init__(self):
                self.seq = {0x02: [0x10, 0x11, 0x11, 0x11, 0x11], 0x03: [0x00] * 9}
                self.idx = {}

            def read_byte_data(self, addr, reg):
                i = self.idx.get(reg, 0)
                self.idx[reg] = i + 1
                return self.seq[reg][i]

            def close(self):
                pass

        g._i2c = _Ticking()  # first hi read races under a rollover, then settles
        assert g._acr() == 0x1100
        g.close()


def test_ltc2944_charge_delta_ah_wrap():
    with _Ctx():
        g = battery.LTC2944Gauge(1, 0x64, 0.005, 1024, 1.0)
        qlsb = 0.340e-3 * (0.050 / 0.005) * (1024 / 4096)  # 0.85 mAh
        assert g.charge_delta_ah(0x7FFF, 0x7FFF + 1000) == pytest.approx(1000 * qlsb)
        assert g.charge_delta_ah(0x0010, 0xFFF0) == pytest.approx(-32 * qlsb)  # wrap
        assert g.charge_delta_ah(0xFFF0, 0x0010) == pytest.approx(32 * qlsb)
        g.close()


def test_ltc2944_bad_prescaler_rejected():
    with _Ctx(), pytest.raises(battery.GaugeUnavailable):
        battery.LTC2944Gauge(1, 0x64, 0.005, 1000, 1.0)


def test_state_json_tolerates_pre_acr_files():
    st = battery.EngineState.from_json('{"soc": 0.4}', 8.0)
    assert st.acr_raw is None and st.acr_ts == 0.0


# ------------------------------------------------------------- gap fill ----


def test_fill_blind_gap_positive_and_negative(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.5, unverified_gap=True))
    e.fill_blind_gap(0.8, 2000.0)  # chip counted 0.8 Ah of charging into the gap
    assert e.state.soc == pytest.approx(0.5 + 0.8 * cfg["charge_eff"] / 8.0)
    assert e.state.events[-1]["kind"] == "acr-gap"
    assert not e.state.unverified_gap
    e2 = battery.SocEngine(cfg, battery.EngineState(soc=0.5, unverified_gap=True))
    e2.fill_blind_gap(-1.0, 2000.0)  # drained unmonitored
    assert e2.state.soc == pytest.approx(0.5 - 1.0 / 8.0)
    assert e2.state.ah_out_since_top == pytest.approx(1.0)


class AcrFakeGauge(FakeGauge):
    acr_raw: int | None = None
    flags = 0
    _qlsb = 0.340e-3 * (0.050 / 0.005) * (1024 / 4096)

    def charge_delta_ah(self, prev, now):
        d = (now - prev) & 0xFFFF
        if d >= 0x8000:
            d -= 0x10000
        return d * self._qlsb


def gap_run(cfg, flags=0, gap_s=4 * 3600, ah=4.0):
    """Two daemon ticks with a blind window between; returns (daemon, soc_before)."""
    g = AcrFakeGauge()
    d = battery.BatteryDaemon(cfg, gauge=g)
    g.sample = battery.Sample(1000.0, 13.0, 0.0)
    g.acr_raw = 0x8000
    d.engine.update(g.sample)
    d._acr_tick(g.sample)
    before = d.engine.state.soc
    counts = round(ah / g._qlsb)
    g.sample = battery.Sample(1000.0 + gap_s, 13.0, 0.0)
    g.acr_raw = 0x8000 + counts
    g.flags = flags
    d.engine.update(g.sample)
    d._acr_tick(g.sample)
    return d, before


def test_daemon_fills_blind_gap_from_acr(tmp_path):
    cfg = make_cfg(tmp_path)
    d, before = gap_run(cfg)
    st = d.engine.state
    assert st.soc == pytest.approx(before + 4.0 * cfg["charge_eff"] / 8.0)
    assert not st.unverified_gap
    assert st.events[-1]["kind"] == "acr-gap"


def test_daemon_gap_fill_corrects_the_chips_own_offset(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg["current_offset_a"] = 0.055          # the samples' offset is not the chip's
    cfg["acr_offset_a"] = 0.030              # the register counts 30 mA too negative
    d, before = gap_run(cfg, gap_s=10 * 3600, ah=-1.0)
    # 1 Ah counted out over 10 h: 0.30 Ah of it was the offset
    assert d.engine.state.soc == pytest.approx(before - (1.0 - 0.30) / 8.0, abs=1e-3)


def test_daemon_refuses_fill_on_overflow_latch(tmp_path):
    cfg = make_cfg(tmp_path)
    d, before = gap_run(cfg, flags=0x20)  # ACR overflow latched during the gap
    assert d.engine.state.soc == pytest.approx(before)
    assert d.engine.state.unverified_gap
    assert "acr-gap" not in [ev["kind"] for ev in d.engine.state.events]


def test_daemon_refuses_fill_when_gap_too_old(tmp_path):
    cfg = make_cfg(tmp_path)
    d, before = gap_run(cfg, gap_s=6 * 86400)  # past acr_gap_max_s
    assert d.engine.state.soc == pytest.approx(before)
    assert d.engine.state.unverified_gap


def clock_run(cfg, wall_step, mono_step=10.0, counts=-2):
    """Two daemon ticks through ingest(): the wall clock moves wall_step, the monotonic
    clock mono_step, the chip counts `counts`; returns (daemon, soc_before, gauge)."""
    g = AcrFakeGauge()
    d = battery.BatteryDaemon(cfg, gauge=g)
    g.sample = battery.Sample(1000.0, 13.0, -0.5)
    g.acr_raw = 0x8000
    d.ingest(g.sample, 50.0)
    before = d.engine.state.soc
    g.sample = battery.Sample(1000.0 + wall_step, 13.0, -0.5)
    g.acr_raw = 0x8000 + counts
    d.ingest(g.sample, 50.0 + mono_step)
    return d, before, g


def test_ntp_step_after_a_cold_boot_is_not_a_blind_window(tmp_path):
    """5 Nov 2026: NTP moved the clock 14 h on in one 10-s tick; read by the wall clock
    that was a blind window, and acr_offset_a x 14 h (+0.42 Ah, +5 %) was filled in."""
    cfg = make_cfg(tmp_path, acr_offset_a=0.030)
    d, before, g = clock_run(cfg, wall_step=51036.0)
    st = d.engine.state
    kinds = [ev["kind"] for ev in st.events]
    assert "clock-step" in kinds
    assert "gap" not in kinds and "acr-gap" not in kinds
    counted = g.charge_delta_ah(0x8000, 0x8000 - 2) + 0.030 * 10.0 / 3600
    assert st.soc == pytest.approx(before + counted / st.capacity_ah, abs=1e-6)
    assert st.acr_ts == g.sample.ts  # on the new clock from here on


def test_clock_stepping_back_still_counts_the_tick(tmp_path):
    cfg = make_cfg(tmp_path, acr_offset_a=0.030)
    d, before, _ = clock_run(cfg, wall_step=-85.0, counts=-20)
    st = d.engine.state
    assert "clock-step" in [ev["kind"] for ev in st.events]
    assert st.soc < before  # the 10 s of discharge were counted, not dropped


def test_a_steady_clock_is_left_alone(tmp_path):
    cfg = make_cfg(tmp_path)
    d, _, _ = clock_run(cfg, wall_step=10.4)
    assert "clock-step" not in [ev["kind"] for ev in d.engine.state.events]


def test_a_real_gap_after_a_restart_is_still_filled(tmp_path):
    """A new daemon has no monotonic reading to compare: Mowca really was off."""
    cfg = make_cfg(tmp_path)
    g = AcrFakeGauge()
    first = battery.BatteryDaemon(cfg, gauge=g)
    g.sample, g.acr_raw = battery.Sample(1000.0, 13.0, 0.0), 0x8000
    first.ingest(g.sample, 50.0)
    before = first.engine.state.soc
    second = battery.BatteryDaemon(cfg, gauge=g)  # state from the file, as after a boot
    g.sample, g.acr_raw = battery.Sample(1000.0 + 4 * 3600, 13.0, 0.0), 0x8000 - 1000
    second.ingest(g.sample, 5.0)
    st = second.engine.state
    assert [ev["kind"] for ev in st.events][-1] == "acr-gap"
    assert st.soc < before


def test_daemon_gap_fill_disabled_by_config(tmp_path):
    cfg = make_cfg(tmp_path, acr_gap_fill=False)
    d, before = gap_run(cfg)
    assert d.engine.state.soc == pytest.approx(before)
    assert d.engine.state.acr_raw is not None  # still snapshots, just never fills


def test_history_has_the_chips_count_beside_the_samples(tmp_path):
    """Step 1 of docs/BATTERY_ACCURACY.md: every history line carries the ACR and the Ah it
    counted since the sample before — with the same offset as the samples."""
    import json

    cfg = make_cfg(tmp_path)
    cfg["acr_offset_a"] = 0.030
    g = AcrFakeGauge()
    d = battery.BatteryDaemon(cfg, gauge=g)
    for i, raw in enumerate((0x8000, 0x8000 - 5)):          # 5 counts out in 10 s
        g.sample = battery.Sample(1000.0 + 10 * i, 13.0, -0.4)
        g.acr_raw = raw
        d.engine.update(g.sample, delta_ah=d.chip_delta(g.sample))
        d._acr_tick(g.sample)
        d._trail(g.sample)
    first, second = [json.loads(line) for line in
                     Path(cfg["history_path"]).read_text().splitlines()]
    assert "acr" not in first                                # nothing to compare with yet
    assert second["acr"] == 0x8000 - 5
    assert second["acr_dah"] == pytest.approx(-5 * g._qlsb + 0.030 * 10 / 3600, abs=1e-6)


def daemon_ticks(cfg, ticks):
    """The daemon's loop body over (ts, v, a, acr_raw, flags) rows; returns the daemon."""
    g = AcrFakeGauge()
    d = battery.BatteryDaemon(cfg, gauge=g)
    d.engine.state.soc = 0.5
    for ts, v, a, raw, flags in ticks:
        g.sample = battery.Sample(ts, v, a)
        g.acr_raw, g.flags = raw, flags
        d.engine.update(g.sample, delta_ah=d.chip_delta(g.sample))
        d._acr_tick(g.sample)
    return d


def test_daemon_counts_from_the_chips_register(tmp_path):
    """Step 4 of docs/BATTERY_ACCURACY.md (11 Oct 2026): the register's Ah is what the SoC
    integrates; the current sample only tells the display. Here the samples say -0.4 A for
    10 s (1.1 mAh) while the register moved one count (0.85 mAh) each tick."""
    q = AcrFakeGauge._qlsb
    cfg = make_cfg(tmp_path, acr_offset_a=0.0)
    d = daemon_ticks(cfg, [(1000.0, 13.0, -0.4, 0x8000, 0),
                           (1010.0, 13.0, -0.4, 0x8000 - 1, 0),
                           (1020.0, 13.0, -0.4, 0x8000 - 2, 0)])
    assert d.engine.state.soc == pytest.approx(0.5 - 2 * q / 8.0, abs=1e-7)
    assert d.engine.state.ah_out_since_top == pytest.approx(2 * q)
    cfg = make_cfg(tmp_path, integrator="samples")
    d = daemon_ticks(cfg, [(1000.0, 13.0, -0.4, 0x8000, 0),
                           (1010.0, 13.0, -0.4, 0x8000 - 1, 0),
                           (1020.0, 13.0, -0.4, 0x8000 - 2, 0)])
    assert d.engine.state.soc == pytest.approx(0.5 - 2 * 0.4 * 10 / 3600 / 8.0, abs=1e-7)


def test_chip_count_carries_its_own_offset_each_tick(tmp_path):
    cfg = make_cfg(tmp_path, acr_offset_a=0.030, current_offset_a=0.055)
    d = daemon_ticks(cfg, [(1000.0, 13.0, -0.4, 0x8000, 0), (1010.0, 13.0, -0.4, 0x8000, 0)])
    # the register did not move: the chip's offset alone says +0.030 A for 10 s
    assert d.engine.state.soc == pytest.approx(0.5 + 0.030 * 10 / 3600 * cfg["charge_eff"] / 8.0)


def test_daemon_falls_back_to_the_samples_when_the_count_is_untrusted(tmp_path):
    cfg = make_cfg(tmp_path, acr_offset_a=0.0)
    first = (1000.0, 13.0, -0.3, 41155, 0)
    # a chip reset in one tick: the register's jump is not a count, current x time is used
    d = daemon_ticks(cfg, [first, (1010.0, 13.0, -0.3, 32766, 0)])
    assert d.engine.state.soc == pytest.approx(0.5 - 0.3 * 10 / 3600 / 8.0)
    # a latched UVLO: likewise
    d = daemon_ticks(cfg, [first, (1010.0, 13.0, -0.3, 41154, 0x01)])
    assert d.engine.state.soc == pytest.approx(0.5 - 0.3 * 10 / 3600 / 8.0)
    # the first sample after a restart has nothing to compare with: likewise
    d = daemon_ticks(cfg, [(1000.0, 13.0, -0.3, None, 0), (1010.0, 13.0, -0.3, 41154, 0)])
    assert d.engine.state.soc == pytest.approx(0.5 - 0.3 * 10 / 3600 / 8.0)


def test_a_gap_is_filled_once_not_also_integrated(tmp_path):
    """Across a blind window the per-tick path hands the engine nothing (the gap fill
    integrates the register's Ah, once)."""
    q = AcrFakeGauge._qlsb
    cfg = make_cfg(tmp_path, acr_offset_a=0.0)
    d = daemon_ticks(cfg, [(1000.0, 13.0, 0.0, 0x8000, 0),
                           (1000.0 + 4 * 3600, 13.0, 0.0, 0x8000 + 1000, 0)])
    assert d.engine.state.soc == pytest.approx(0.5 + 1000 * q * cfg["charge_eff"] / 8.0)
    assert [ev["kind"] for ev in d.engine.state.events] == ["gap", "acr-gap"]


# ------------------------------------------------------------ voltage floor --


def test_v_floor_table():
    assert battery.v_floor_soc(13.0) is None                 # above the knee: silent
    assert battery.v_floor_soc(12.9) is None
    assert battery.v_floor_soc(11.5) == 0.02                  # at the cutoff: the floor
    assert battery.v_floor_soc(12.5) == pytest.approx(0.065)  # between 12.4 and 12.6
    assert battery.v_floor_soc(12.66) < 0.16                  # 11 Oct: ~16 % were left here
    assert battery.v_floor_soc(12.17) < 0.04                  # ...and ~4 % here


def test_v_floor_raises_a_count_that_says_empty(tmp_path):
    """4 Oct 2026: 0 % and a shutdown while the pack still had charge. Under load below the
    knee the voltage sets the least the count may say."""
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.01, last_top_ts=1.0))
    e.update(battery.Sample(1000.0, 12.5, -0.4))
    e.update(battery.Sample(1010.0, 12.5, -0.4))
    assert e.state.soc == pytest.approx(0.065, abs=1e-3)
    assert e.state.events[-1]["kind"] == "v-floor"
    assert e.state.events[-1]["soc_before"] == pytest.approx(0.01, abs=1e-3)


def test_v_floor_never_lowers_and_needs_a_load(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.30))
    e.update(battery.Sample(1000.0, 12.5, -0.4))
    e.update(battery.Sample(1010.0, 12.5, -0.4))              # voltage says >= 6.5 %: fine
    assert e.state.soc == pytest.approx(0.30, abs=1e-3)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.01))
    e.update(battery.Sample(1000.0, 12.5, -0.05))             # resting reads high: no floor
    e.update(battery.Sample(1010.0, 12.5, -0.05))
    assert e.state.soc < 0.02
    e.update(battery.Sample(1020.0, 12.5, 0.8))               # charging: no floor
    assert "v-floor" not in [ev["kind"] for ev in e.state.events]
    cfg = make_cfg(tmp_path, v_floor=False)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.01))
    e.update(battery.Sample(1000.0, 12.5, -0.4))
    e.update(battery.Sample(1010.0, 12.5, -0.4))
    assert e.state.soc < 0.02


def test_v_floor_leaves_the_bottom_anchor_to_the_cutoff(tmp_path):
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.10, last_top_ts=1.0))
    e.update(battery.Sample(1000.0, 11.9, -0.4))
    e.update(battery.Sample(1010.0, 11.9, -0.4))
    assert e.state.shutdown_due
    assert e.state.soc == pytest.approx(cfg["soc_floor"], abs=1e-3)  # anchored, then 10 s more


def test_a_chip_reset_is_not_logged_as_a_count(tmp_path):
    """The fuse swapped for a meter: the chip reset (41155 -> 32766 in one tick) and the
    history said the chip counted -7.13 Ah (9 Oct 2026)."""
    import json

    cfg = make_cfg(tmp_path)
    g = AcrFakeGauge()
    d = battery.BatteryDaemon(cfg, gauge=g)
    for i, (raw, flags) in enumerate(((41155, 0), (32766, 0), (32765, 0x01))):
        g.sample = battery.Sample(1000.0 + 10 * i, 13.0, -0.3)
        g.acr_raw, g.flags = raw, flags
        d.engine.update(g.sample)
        d._acr_tick(g.sample)
        d._trail(g.sample)
    lines = [json.loads(line) for line in Path(cfg["history_path"]).read_text().splitlines()]
    assert "acr_dah" not in lines[1] and "acr_dah" not in lines[2]   # jump; UVLO latched


def test_simgauge_emulates_acr_counting(tmp_path):
    g = battery.SimGauge(make_cfg(tmp_path))
    g.read()
    first = g.acr_raw
    currents = [g.read() for _ in range(5)]
    expect = sum(s.current_a * g._dt for s in currents) / 3600.0
    assert g.charge_delta_ah(first, g.acr_raw) == pytest.approx(expect, abs=g._qlsb_ah)


# ------------------------------------------------------- config resolution --


def test_config_expands_tilde_paths(tmp_path, monkeypatch):
    """A '~' read from TOML is not expanded by tomllib; without this the daemon
    (CWD /) and an interactive status (CWD repo) write to different files."""
    p = tmp_path / "config.toml"
    p.write_text('[battery]\nstate_path = "~/.mowca/s.json"\nhistory_path = "~/.mowca/h.jsonl"\n')
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    cfg = battery.load_battery_config(str(p))
    assert not cfg["state_path"].startswith("~")
    assert cfg["state_path"] == str(tmp_path / "home" / ".mowca" / "s.json")
    assert cfg["history_path"] == str(tmp_path / "home" / ".mowca" / "h.jsonl")


def test_defaults_paths_are_absolute():
    assert not battery.DEFAULTS["state_path"].startswith("~")


def test_selftest_flags_current_past_max(tmp_path, capsys, monkeypatch):
    """A wrong-value shunt pins current past the BMS cap; selftest must say so
    rather than pass, so max_current_a is a live check and not a dead key."""
    cfg = make_cfg(tmp_path, max_current_a=0.5)
    gauge = FakeGauge(battery.Sample(time.time(), 13.2, -3.0))
    monkeypatch.setattr(battery, "open_gauge", lambda _cfg: gauge)
    rc = battery._selftest(cfg)
    out = capsys.readouterr().out
    assert "max_current_a" in out and "NO" in out
    assert rc == 1


def test_selftest_passes_on_sane_readings(tmp_path, capsys, monkeypatch):
    cfg = make_cfg(tmp_path, max_current_a=8.0)
    gauge = FakeGauge(battery.Sample(time.time(), 13.2, -1.0))
    monkeypatch.setattr(battery, "open_gauge", lambda _cfg: gauge)
    assert battery._selftest(cfg) == 0
    assert "NO" not in capsys.readouterr().out


def test_ocv_guess_for_a_brand_new_state():
    # the flat middle says nearly nothing: measured 13.03 V at -0.34 A on a pack
    # that then took 3.22 Ah to fill (~61 %); the old curve said 23 %
    assert battery.ocv_soc(13.03, -0.34) == 0.5
    assert battery.ocv_soc(12.7, -0.3) == pytest.approx(0.12, abs=0.02)   # low end: informative
    assert battery.ocv_soc(13.4, 0.0) == pytest.approx(0.97, abs=0.02)    # high end: informative
    assert battery.ocv_soc(13.6, 0.0) == 1.0 and battery.ocv_soc(11.5, 0.0) == 0.0
    assert battery.ocv_soc(13.05, -3.0) is None           # too much load to guess
    cfg = dict(battery.DEFAULTS)
    e = battery.SocEngine(cfg)
    assert e.seed_from_voltage(battery.Sample(1.0, 13.05, -0.4))
    assert e.state.soc == 0.5
    assert e.state.events[-1]["kind"] == "ocv-seed"
    e.update(battery.Sample(1.0, 13.05, -0.4))
    s = e.status("daemon", 1.0)
    assert not s.calibrated and s.speech().startswith("About 50 percent")
    assert "guess from the voltage" in s.speech()


def test_top_anchor_when_a_terminating_charger_switches_off():
    """Measured Sep 2026: CC ~3.3 A, CV tail to 0.54 A at 14.3 V, then the
    charger switches OFF (no sustained taper) — that is full."""
    cfg = dict(battery.DEFAULTS)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.5, capacity_ah=8.0))
    t = 1_790_000_000.0                                  # real clock: past the anchor cooldown
    for v, a in ((13.7, 3.3), (13.8, 3.0), (14.07, 1.7), (14.32, 0.54), (14.36, 0.2)):
        t += 10
        e.update(battery.Sample(t, v, a))
    assert e.state.events == [] or e.state.events[-1]["kind"] != "top"
    t += 10
    e.update(battery.Sample(t, 14.02, -0.42))            # charger off, loads on the pack
    assert e.state.events[-1]["kind"] == "top" and e.state.soc == 1.0
    assert "charger finished" in e.state.last_anchor_reason
    assert e.status("daemon", t).state == "full"


def test_no_top_anchor_when_unplugged_during_bulk_or_after_a_stale_tail():
    cfg = dict(battery.DEFAULTS)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.5, capacity_ah=8.0))
    t0 = 1_790_000_000.0
    e.update(battery.Sample(t0 + 10, 13.7, 3.3))
    e.update(battery.Sample(t0 + 20, 13.0, -0.4))        # unplugged mid-charge
    assert not [x for x in e.state.events if x["kind"] == "top"]
    e.update(battery.Sample(t0 + 30, 14.3, 0.5))         # a tail sample…
    for k in range(1, 30):                               # …then a long recharge
        e.update(battery.Sample(t0 + 30 + 10 * k, 14.0, 2.0))
    e.update(battery.Sample(t0 + 400, 13.9, -0.4))       # stops 370 s after the tail
    assert not [x for x in e.state.events if x["kind"] == "top"]


def test_daemon_seeds_only_a_brand_new_state(tmp_path):
    cfg = make_cfg(tmp_path)

    class G:
        def read(self):
            return battery.Sample(1_000.0, 13.05, -0.4)

        def close(self):
            pass

    d = battery.BatteryDaemon(cfg, gauge=G())
    assert d._fresh
    battery.save_state(cfg, d.engine.state)
    assert not battery.BatteryDaemon(cfg, gauge=G())._fresh


def test_ltc2944_waits_for_the_first_conversion_and_rejects_empty_reads():
    with _Ctx():
        polls = []

        class Converting(FakeRegBus):
            def read_byte_data(self, addr, reg):
                if reg in (0x08, 0x09) and len(polls) < 3:   # ADC not ready yet
                    polls.append(reg)
                    return 0
                return super().read_byte_data(addr, reg)

        sys.modules["smbus2"].SMBus = Converting
        g = battery.LTC2944Gauge(1, 0x64, 0.005, 1024, 1.0)
        assert polls and g.read().v_bus > 13                  # waited, then real
        g._i2c.regs[0x08] = g._i2c.regs[0x09] = 0
        with pytest.raises(battery.GaugeUnavailable):
            g.read()
        g.close()


def test_open_gauge_auto_never_fakes_data_where_the_bus_exists(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path, backend="auto", i2c_bus=1)

    def no_chip(*a, **k):
        raise battery.GaugeUnavailable("no LTC2944 acking")

    monkeypatch.setattr(battery, "LTC2944Gauge", no_chip)
    monkeypatch.setattr(battery.os.path, "exists", lambda p: p == "/dev/i2c-1")
    with pytest.raises(battery.GaugeUnavailable):
        battery.open_gauge(cfg)


def test_manual_top_calibration_counts_as_a_top_anchor(tmp_path):
    cfg = make_cfg(tmp_path)
    battery.save_state(cfg, battery.EngineState(soc=0.6, capacity_ah=8.0, ah_out_since_top=3.0))
    battery._calibrate(cfg, "top", stay_on=False)
    st = battery.load_state(cfg)
    assert st.soc == 1.0 and st.last_top_ts > 0 and st.last_bottom_ts == 0.0
    assert st.ah_out_since_top == 0.0


def test_charging_clears_a_held_shutdown(tmp_path):
    """No poweroff_cmd: the shutdown is only held, but poweroff_sent was set, and the
    charger never cleared it — "empty" while charging at 4.7 A (1 Oct 2026)."""
    e = battery.SocEngine(make_cfg(tmp_path), battery.EngineState(soc=0.02, capacity_ah=9.5))
    e.state.shutdown_due, e.state.poweroff_sent = True, True
    e.update(battery.Sample(1000.0, 12.7, 4.7))
    assert not e.state.shutdown_due and not e.state.poweroff_sent


def test_a_chip_count_that_runs_away_is_set_aside(tmp_path):
    """24 Oct 2026: off the charger at -0.4 A, the LTC2944's count rose from ~10:30 and the
    SoC showed 99 % at ~51 %. The count is checked against the samples: apart, the window
    is counted again from them and they count on, until the chip agrees again."""
    cfg = make_cfg(tmp_path)
    g = AcrFakeGauge()
    d = battery.BatteryDaemon(cfg, gauge=g)
    d.engine.state.soc, count, raw, ts = 0.70, float(0x8000), 0x8000, 1000.0

    def tick(chip_a, true_a=-0.4):
        nonlocal count, raw, ts
        ts += 10.0
        count += chip_a * 10 / 3600 / g._qlsb          # the chip keeps the fraction
        raw = int(count)
        g.sample, g.acr_raw = battery.Sample(ts, 13.0, true_a), raw
        d.engine.update(g.sample, delta_ah=d.chip_delta(g.sample))

    g.sample, g.acr_raw = battery.Sample(ts, 13.0, -0.4), raw
    d.engine.update(g.sample, delta_ah=d.chip_delta(g.sample))
    for _ in range(120):                       # 20 min, the chip right
        tick(-0.4)
    assert not d.distrust
    start = d.engine.state.soc
    assert start == pytest.approx(0.70 - 0.4 / 3 / 8.0, abs=2e-3)
    for _ in range(120):                       # 20 min, the chip counting up
        tick(+1.2)
    assert d.distrust
    assert "recount" in [e["kind"] for e in d.engine.state.events]
    assert d.engine.state.soc == pytest.approx(start - 0.4 / 3 / 8.0, abs=4e-3)  # the truth
    for _ in range(120):                       # the chip right again: trusted after a window
        tick(-0.4)
    assert not d.distrust and d.engine.state.events[-1]["kind"] == "acr-trusted"
    assert d.engine.state.soc == pytest.approx(start - 0.8 / 3 / 8.0, abs=4e-3)


def test_recount_from_the_trail(tmp_path):
    import json

    cfg = make_cfg(tmp_path)
    now = time.mktime((2026, 10, 24, 13, 0, 0, 0, 0, -1))
    t0 = time.mktime((2026, 10, 24, 10, 0, 0, 0, 0, -1))
    with open(cfg["history_path"], "w") as fh:
        for i in range(0, 3 * 360 + 1):           # 3 h at -0.5 A, every 10 s
            fh.write(json.dumps({"ts": t0 + 10 * i, "v": 13.0, "a": -0.5,
                                 "soc": 0.70 if i == 0 else 0.99}) + "\n")
    st = battery.EngineState(soc=0.99, capacity_ah=8.0)
    battery.save_state(cfg, st)
    assert battery._recount(cfg, "10:00", now=now) == 0
    st = battery.load_state(cfg)
    assert st.soc == pytest.approx(0.70 - 1.5 / 8.0, abs=1e-3)
    assert st.events[-1]["kind"] == "recount" and st.ah_out_since_top == pytest.approx(
        (0.99 - 0.70 + 1.5 / 8.0) * 8.0, abs=0.01)


def test_a_chip_reset_in_a_gap_is_not_a_charge(tmp_path):
    """28 Oct 2026, the box assembled: the register went 25654 -> 32765 (its power-on
    value) over a 5-hour gap, was filled as +6.2 Ah — 19 % to 95 % — and on 30 Oct the
    pack ran empty at "67 %"."""
    cfg = make_cfg(tmp_path)
    g = AcrFakeGauge()
    d = battery.BatteryDaemon(cfg, gauge=g)
    g.sample, g.acr_raw = battery.Sample(1000.0, 12.93, -0.39), 25654
    d.engine.update(g.sample)
    d._acr_tick(g.sample)
    before = d.engine.state.soc
    g.sample, g.acr_raw = battery.Sample(1000.0 + 5.35 * 3600, 12.88, -0.5), 32765
    d.engine.update(g.sample)
    d._acr_tick(g.sample)
    assert d.engine.state.soc == pytest.approx(before, abs=0.01)
    assert d.engine.state.unverified_gap
    assert "acr-gap" not in [ev["kind"] for ev in d.engine.state.events]


def test_v_ceiling_lowers_a_count_the_voltage_belies(tmp_path):
    """30 Oct 2026: 67 % at 11.9 V under 0.5 A, and the shutdown came with no warning.
    Past the knee, held there, the voltage caps the count."""
    assert battery.v_ceiling_soc(12.7) is None and battery.v_ceiling_soc(12.6) is None
    assert battery.v_ceiling_soc(12.42) > 0.03            # ~3 % were left here
    assert battery.v_ceiling_soc(12.6 - 1e-6) > 0.08      # ~8 % here
    for v in (11.9, 12.0, 12.2, 12.4, 12.59):             # never under the floor
        assert battery.v_ceiling_soc(v) > battery.v_floor_soc(v)
    cfg = make_cfg(tmp_path)
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.67))
    for i in range(20):                                   # a minute or two: a sag, nothing
        e.update(battery.Sample(1000.0 + 10 * i, 12.2, -0.5))
    assert e.state.soc > 0.6
    e.update(battery.Sample(1500.0, 12.7, -0.5))          # back above the knee: starts over
    for i in range(35):
        e.update(battery.Sample(1510.0 + 10 * i, 12.2, -0.5))
    assert e.state.soc == pytest.approx(0.10, abs=0.01)
    assert e.state.events[-1]["kind"] == "v-ceiling"
    e = battery.SocEngine(cfg, battery.EngineState(soc=0.67))
    for i in range(40):                                   # resting: no ceiling
        e.update(battery.Sample(1000.0 + 10 * i, 12.2, -0.05))
    assert e.state.soc > 0.6


def test_a_stuck_bus_is_freed_and_the_gauge_opened_again(tmp_path, monkeypatch):
    """13 Nov 2026: SDA stuck low, four hours without a reading."""
    from mowca import i2cbus

    tries, freed = [], []

    class Gauge:
        name = "ltc2944"

        def __init__(self, *a):
            tries.append(1)
            if len(tries) == 1:
                raise battery.GaugeUnavailable("no LTC2944 acking at 0x64")

    monkeypatch.setattr(battery, "LTC2944Gauge", Gauge)
    monkeypatch.setattr(i2cbus, "recover", lambda bus, log: freed.append(bus) or True)
    assert battery.open_gauge(make_cfg(tmp_path, backend="ltc2944")).name == "ltc2944"
    assert len(tries) == 2 and freed == [1]
    tries.clear()
    monkeypatch.setattr(i2cbus, "recover", lambda bus, log: False)   # not stuck: the error
    with pytest.raises(battery.GaugeUnavailable):
        battery.open_gauge(make_cfg(tmp_path, backend="ltc2944"))
    assert len(tries) == 1


def test_an_idle_gap_gets_no_offset_but_a_counted_one_does():
    """2-4 Nov 2026: 34 h off, the chip counted 2 counts, the voltage unchanged — the fill
    added 0.030 A x 34 h = +1.03 Ah, SoC 66.6 -> 79.1 %. 13 Nov: 4 h with the Pi drawing,
    -0.98 Ah counted: its offset is the chip's, and kept."""
    idle = battery.with_offset(-0.0015, 0.030, 34.4 * 3600)
    assert idle == pytest.approx(-0.0015)
    counted = battery.with_offset(-0.98, 0.030, 4.07 * 3600)
    assert counted == pytest.approx(-0.98 + 0.030 * 4.07)
    assert battery.with_offset(0.0, 0.030, 10.0) == pytest.approx(0.030 * 10 / 3600)  # a tick
