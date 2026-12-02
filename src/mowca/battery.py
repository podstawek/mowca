"""Battery state-of-charge engine for Mowca.

The pack is an 8 Ah 12 V LiFePO4 with a *protection-only* BMS: no charge IC,
no fuel gauge, no telemetry. An LTC2944 gas gauge on I2C (fixed 0x64, 0.005
Ohm shunt high-side between battery-plus and the system rail) measures
charge/discharge current and this module does the bookkeeping:

    coulomb counting anchored at the two points the chemistry guarantees —
    the top (charger taper) and the bottom (cutoff voltage) — and never
    trusting raw voltage in between, where the LiFePO4 curve is too flat.
    See Top anchor / Bottom anchor in GLOSSARY.md and BOM.md -> "Charge gauge".

The chip's own charge register is the counter (integrator = "chip", since 11 Oct
2026): every 10 s the daemon reads how many Ah it moved and the engine integrates
that, not current x time. The 10-s current samples drive the display, the charger's
taper detection and the voltage checks — against a multimeter they read ~35 mA too
much on heavy discharge (the sample is taken when the Pi wakes to take it), where
the register's count is a plain offset at every current (docs/BATTERY_ACCURACY.md).
Works while Mowca is switched off too: the register keeps counting, so a blind gap
between samples is never integrated from current (no phantom charge) but is
refilled from the chip when the daemon comes back (acr_gap_fill).

`status` and the importable `BatteryMonitor` answer from whatever exists
without contention: the daemon's freshly persisted state if one is running,
otherwise a one-shot gauge read. `python -m mowca.battery simulate` replays
the whole doctrine on the pure-SocEngine with no hardware at all.

The numbers here are engineering guesses to be finalized at the bench
(BOM.md "To verify"); every threshold is a [battery] config key.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import itertools
import json
import math
import os
import sys
import time
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import ClassVar

APP = "mowca-battery/0.1.0"
MOWCA_DIR = os.environ.get("MOWCA_DIR", os.path.expanduser("~/.mowca"))

DEFAULTS = {
    "backend": "auto",  # auto -> ltc2944; sim only where there is no I2C bus
    "i2c_bus": 1,
    "i2c_address": 0x64,  # LTC2944 fixed slave address (1100100), no strap
    "shunt_ohms": 0.005,  # Ohmite 13FPR005E: 3 W 1% 4-terminal Kelvin, in the battery+ lead
    "max_current_a": 8.0,  # BMS cap; selftest flags readings past it. Gauge spans 64mV/RSENSE
    "prescaler_m": 1024,  # B[5:3]: 0.85 mAh/LSB at 5 mOhm, +/-27 Ah before rollover
    "sense_scale": 1.0,  # scale on current and count: right within the meter's 1.2 % (11 Oct 2026)
    # added to every current sample (A): the samples read ~55 mA too negative against a
    # multimeter at eight currents from -0.7 to +4.9 A (docs/BATTERY_ACCURACY.md, 11 Oct
    # 2026; 48 mA had been inferred from hourly top-ups on 3 Oct)
    "current_offset_a": 0.0,
    # added per hour to the chip's own count (the ACR register): its offset is smaller,
    # about 35 mA by the meter, 25 mA by the full cycle that closes with it (11 Oct 2026)
    "acr_offset_a": 0.0,
    # what the SoC integrates each tick: "chip" = the ACR register's Ah since the last
    # sample (immune to when the sample is taken); "samples" = current x time
    "integrator": "chip",
    "acr_gap_fill": True,  # fill blind windows from the LTC2944 hardware integrator
    "acr_gap_max_s": 172800.0,  # trust a blind-window Ah delta up to 48 h old
    "sample_interval_s": 10.0,  # daemon sampling period
    "sample_gap_warn_s": 120.0,  # longer => monitor was OFF: integrate NOTHING
    "capacity_ah": 8.0,  # nameplate; a full TOP -> BOTTOM cycle relearns it, within:
    "min_capacity_ah": 4.0,
    "capacity_max_ratio": 1.25,  # ...up to nameplate x this (packs often beat the label)
    "full_v": 14.2,  # bus voltage floor for a top-anchor window
    "taper_a": 0.4,  # C/20: at/below this the charger is finishing
    "taper_secs": 900.0,  # sustained taper that PROVES a full charge
    "top_cap_sec": 3600.0,  # max credit a taper timer may accumulate
    "term_a": 0.8,  # C/10: a charger that stops after tapering below this = full
    "term_window_s": 180.0,  # ...if it stops within this long of the taper
    "anchor_cooldown_s": 3600.0,
    "charge_eff": 0.98,  # charge-side coulombic efficiency
    "cutoff_v": 11.9,  # amps headroom + knee guard: 0% and shutdown point
    "soc_floor": 0.02,  # bottom anchor parks here, not at 0.0
    # below ~12.9 V under a modest load the voltage says how much is left (V_FLOOR): a
    # count that says less is raised to it — the 0 % of 4 Oct 2026 with charge still in
    "v_floor": True,
    "v_floor_load_a": 0.2,  # ...only under at least this much discharge (resting reads high)
    "low_percent": 15.0,  # pre-shutdown warning band (voice/display)
    "critical_percent": 5.0,  # second, last spoken warning before the cutoff
    "ocv_seed": True,  # a brand-new state starts from the resting-voltage guess, not 50%
    "rest_hours": 2.0,  # quiet time before OCV sanity may flag
    "state_path": os.path.join(MOWCA_DIR, "battery-state.json"),
    "history_path": os.path.join(MOWCA_DIR, "battery-history.jsonl"),
    "display": "on_demand",  # always | on_demand | low_only — for the matrix gauge, not read yet
    "poweroff_cmd": "",  # "sudo -n /usr/bin/systemctl poweroff" + a sudoers rule; "" = warn only
    # simulator only (no hardware):
    "sim_start_soc": 0.35,
    "sim_interval_s": 60.0,
}


def load_battery_config(path: str | None = None) -> dict:
    """[battery] config over defaults; never raises (status must work bare).

    Mirrors pipeline.py's loader ($MOWCA_CONFIG else ./config.toml) and copies
    only the table, so importing this module never drags in pipecat.
    """
    cfg = dict(DEFAULTS)
    if path is None:
        path = os.environ.get("MOWCA_CONFIG", "config.toml")
    try:
        import tomllib

        with open(path, "rb") as fh:
            table = tomllib.load(fh).get("battery", {})
        for key, value in table.items():
            if key in cfg:
                cfg[key] = value
            else:
                print(f"[battery] ignoring unknown config key {key!r}", file=sys.stderr)
    except FileNotFoundError:
        pass
    except Exception as exc:
        print(f"[battery] config {path} ignored: {exc}", file=sys.stderr)
    for key in ("state_path", "history_path"):  # "~/..." from TOML is not expanded for us
        cfg[key] = os.path.expanduser(str(cfg[key]))
    return cfg


# --------------------------------------------------------------- samples ----


@dataclass(frozen=True)
class Sample:
    """One gauge reading. Sign convention: current_a > 0 == CHARGING."""

    ts: float
    v_bus: float
    current_a: float


class GaugeUnavailable(RuntimeError):
    pass


# ---------------------------------------------------------------- gauges ----

# A ChargeGauge is anything with .read() -> Sample and .close(); gauges that
# also carry a hardware coulomb counter expose .acr_raw, .flags and
# .charge_delta_ah() for the daemon's blind-gap fill. Tests inject trivial
# fakes; the CLI opens LTC2944Gauge (hardware) or SimGauge (no hw).


class LTC2944Gauge:
    """ADI/LTC2944 gas gauge over SMBus: raw registers -> Sample.

    Register map (datasheet Rev F, byte registers, MSB-first pairs):

        0x00 STATUS (read clears)   0x01 CONTROL
        0x02/03 ACR accumulated charge (runs WITHOUT the ADC, POR = 0x7FFF)
        0x08/09 voltage result      0x0E/0F current result (excess-32767)

    Conversions (datasheet "Measurement data", 5 mOhm shunt -> +/-12.8 A span,
    no clipping at the 8 A BMS cap):

        V = 70.8 * raw / 65535       (sensed at SENSE+ = system rail, not the pack;
                                      they differ by the shunt drop, <= 40 mV)
        I = (0.064/RSENSE) * (raw - 32767) / 32767     raw 0x7FFF == 0 A
        qLSB = 0.340 mAh * (50 mOhm/RSENSE) * (M/4096)

    SENSE+ sits on the SYSTEM side of the shunt and SENSE- on the battery
    terminal, so charging current (into the battery) reads positive — this
    module's `Sample.current_a > 0 == charging` convention holds unchanged.

    CONTROL is written to: ADC continuous (B[7:6]=11), prescaler B[5:3] from
    cfg (default M=1024 -> +/-27 Ah headroom before the 16-bit ACR rolls
    over; more than this pack can ever move in one blind window), and the
    power-on ALCC SMBus-alert mode (B[2:1]=10) is left alone — with a dumb
    CV/CC charger nothing drives Charge Complete, so ALCC is optional
    future wiring only and never a software dependency.

    STATUS is read first every cycle (reads clear latches). `flags` exposes
    the last status byte: A[0] UVLO or A[5] ACR overflow mean any Ah counted
    since the last good read is untrustworthy — the daemon's gap-fill then
    refuses to use it. ACR is read hi/lo/hi and retried if the high byte
    changed mid-read (the counter ticks ~400/s at full charge current).

    Bench check pending (BOM "To verify"): a known discharge vs Ah read back
    sets [battery] sense_scale once; run `python -m mowca.battery selftest`.
    """

    name = "ltc2944"
    _STATUS, _CONTROL, _ACR_HI, _ACR_LO, _V_HI, _V_LO, _I_HI, _I_LO = (
        0x00, 0x01, 0x02, 0x03, 0x08, 0x09, 0x0E, 0x0F)
    _M_BITS: ClassVar[dict[int, int]] = {1: 0, 4: 1, 16: 2, 64: 3, 256: 4, 1024: 5, 4096: 6}

    def __init__(self, bus: int, address: int, shunt_ohms: float,
                 prescaler_m: int = 1024, sense_scale: float = 1.0,
                 current_offset_a: float = 0.0):
        try:
            import smbus2
        except ModuleNotFoundError as exc:
            raise GaugeUnavailable(
                "smbus2 not installed: pip install smbus2 (it is pure Python; note "
                "apt's python3-smbus provides `smbus`, a different module), or use "
                "[battery] backend = \"sim\""
            ) from exc
        if prescaler_m not in self._M_BITS:
            raise GaugeUnavailable(
                f"[battery] prescaler_m {prescaler_m} not a power of 4 in 1..4096")
        try:
            self._i2c = smbus2.SMBus(bus)
        except OSError as exc:
            raise GaugeUnavailable(
                f"I2C bus {bus} unavailable: {exc} — is i2c_arm=on (raspi-config)?"
            ) from exc
        self._address = address
        self._shunt_ohms = shunt_ohms
        self._sense_scale = sense_scale
        self._offset_a = current_offset_a
        self._i_full_a = 0.064 / shunt_ohms
        self._qlsb_ah = 0.340e-3 * (0.050 / shunt_ohms) * (prescaler_m / 4096)
        self.flags = 0
        self.acr_raw: int | None = None
        for attempt in range(3):  # front-probe so wiring faults surface at boot; a
            try:                  # shared bus (the ToF) can NAK one transaction
                self._rd(self._CONTROL)
                break
            except GaugeUnavailable as exc:
                if attempt == 2:
                    raise GaugeUnavailable(
                        f"no LTC2944 acking at 0x{address:02X} on bus {bus}: {exc} — check "
                        f"SENSE+ power (3.6-60 V), GND, the I2C pullups and "
                        f"`i2cdetect -y {bus}`") from exc
                time.sleep(0.1)
        # ADC continuous | prescaler | ALCC alert mode left at its POR value
        self._wr(self._CONTROL, 0xC0 | (self._M_BITS[prescaler_m] << 3) | 0x04)
        # the result registers read 0 until the first conversion (measured: 0 V /
        # -12.8 A right after this write): wait for it rather than report nonsense
        deadline = time.monotonic() + 0.5
        while self._rd(self._V_HI) == 0 and self._rd(self._V_LO) == 0:
            if time.monotonic() > deadline:
                raise GaugeUnavailable("LTC2944 ADC produced no voltage conversion in 0.5 s")
            time.sleep(0.05)
        self.read()  # one-shot so a bad init fails fast, not silently at 2 AM

    def _rd(self, reg: int) -> int:
        try:
            return self._i2c.read_byte_data(self._address, reg)
        except OSError as exc:
            raise GaugeUnavailable(f"LTC2944 reg {reg:#02x} read failed: {exc}") from exc

    def _wr(self, reg: int, value: int) -> None:
        try:
            self._i2c.write_byte_data(self._address, reg, value & 0xFF)
        except OSError as exc:
            raise GaugeUnavailable(f"LTC2944 reg {reg:#02x} write failed: {exc}") from exc

    def _acr(self) -> int:
        for _ in range(3):  # glitch-free read: retry while the high byte ticks
            hi = self._rd(self._ACR_HI)
            lo = self._rd(self._ACR_LO)
            if self._rd(self._ACR_HI) == hi:
                return (hi << 8) | lo
        raise GaugeUnavailable("LTC2944 ACR unreadable (high byte never settles)")

    def read(self) -> Sample:
        self.flags = self._rd(self._STATUS)  # read clears the latch
        v_raw = (self._rd(self._V_HI) << 8) | self._rd(self._V_LO)
        i_raw = (self._rd(self._I_HI) << 8) | self._rd(self._I_LO)
        if v_raw == 0:  # no conversion (ADC asleep after a chip reset): not a reading
            raise GaugeUnavailable("LTC2944 voltage register is 0 — ADC not converting")
        self.acr_raw = self._acr()
        v_bus = 70.8 * v_raw / 65535.0
        current = (self._i_full_a * (i_raw - 32767) / 32767.0 * self._sense_scale
                   + self._offset_a)
        return Sample(time.time(), v_bus, current)

    def charge_delta_ah(self, acr_prev: int, acr_now: int) -> float:
        """Ah counted between two ACR snapshots. Signed 16-bit wrap: valid as
        long as fewer than +/-27 Ah (see prescaler_m) moved in between."""
        delta = (acr_now - acr_prev) & 0xFFFF
        if delta >= 0x8000:
            delta -= 0x10000
        return delta * self._qlsb_ah * self._sense_scale

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self._i2c.close()


# 4S LiFePO4 resting voltage -> state of charge (typical cell curve x 4). Only a
# first guess for a brand-new state: the flat middle makes it +/-15 %, and the
# first anchor replaces it. (volts, soc), ascending.
OCV_TABLE = ((12.0, 0.0), (12.5, 0.09), (12.8, 0.14), (12.9, 0.17), (13.0, 0.20),
             (13.1, 0.30), (13.13, 0.40), (13.17, 0.50), (13.2, 0.60), (13.25, 0.70),
             (13.28, 0.80), (13.33, 0.90), (13.4, 0.97), (13.6, 1.0))
OCV_MAX_CURRENT_A = 1.5  # beyond this the load sag makes the guess worthless
# Near empty the voltage under load does tell: the floor the count may not go below,
# (volts under a 0.2-2 A load, soc), ascending. Read off the two full discharges of
# 8-11 Oct 2026 (~0.4 A) and kept on the low side of them: 12.66 V was ~16 % left,
# 12.33 V ~4 %, 12.17 V ~4 %; a heavier load sags more, so the bound still holds.
V_FLOOR = ((12.0, 0.02), (12.2, 0.03), (12.4, 0.05), (12.6, 0.08), (12.8, 0.12), (12.9, 0.14))
V_FLOOR_MAX_LOAD_A = 2.0
# ...and the most it can have: past the knee the voltage under load bounds the count from
# above too. 30 Oct 2026: the count said 67 % at 11.9 V and the pack was empty — a chip
# reset had been read as 6.2 Ah of charge (see _acr_snapshot). Read off that discharge
# (~0.5 A: 12.6 V had ~8 % left, 12.42 V ~3 %) and the 8-11 Oct ones (12.66 V ~16 %), kept
# well above them. (volts under a 0.2-2 A load, soc), ascending; only once the voltage has
# stayed under the top of it for V_CEILING_S, so a moment's sag lowers nothing.
V_CEILING = ((11.9, 0.03), (12.0, 0.05), (12.2, 0.10), (12.4, 0.18), (12.6, 0.35))
V_CEILING_S = 300.0


def v_ceiling_soc(v_bus: float) -> float | None:
    """The most charge a pack under load can hold at this voltage; None above the knee."""
    if v_bus >= V_CEILING[-1][0]:
        return None
    if v_bus <= V_CEILING[0][0]:
        return V_CEILING[0][1]
    for (v0, s0), (v1, s1) in itertools.pairwise(V_CEILING):
        if v0 <= v_bus <= v1:
            return s0 + (s1 - s0) * (v_bus - v0) / (v1 - v0)
    return None


def v_floor_soc(v_bus: float) -> float | None:
    """The least charge a pack under load can have at this voltage; None above the knee."""
    if v_bus >= V_FLOOR[-1][0]:
        return None
    if v_bus <= V_FLOOR[0][0]:
        return V_FLOOR[0][1]
    for (v0, s0), (v1, s1) in itertools.pairwise(V_FLOOR):
        if v0 <= v_bus <= v1:
            return s0 + (s1 - s0) * (v_bus - v0) / (v1 - v0)
    return None


# The flat middle, where voltage says nearly nothing: measured Sep 2026, this
# pack read 13.03 V at -0.34 A while holding ~61 % (3.22 Ah then filled it; the
# curve above said 23 %). Inside this band the seed is "about half", flagged.
OCV_PLATEAU = (12.95, 13.35)


def ocv_soc(v_bus: float, current_a: float, ohms: float = 0.03) -> float | None:
    """SoC guessed from voltage at light load (sag added back through ~30 mOhm
    of pack + wiring), or None when the current is too high to guess."""
    if abs(current_a) > OCV_MAX_CURRENT_A:
        return None
    v = v_bus - current_a * ohms  # discharging (I < 0) sagged: add it back
    if OCV_PLATEAU[0] <= v <= OCV_PLATEAU[1]:
        return 0.5
    if v <= OCV_TABLE[0][0]:
        return 0.0
    for (v0, s0), (v1, s1) in itertools.pairwise(OCV_TABLE):
        if v <= v1:
            return s0 + (s1 - s0) * (v - v0) / (v1 - v0)
    return 1.0


def pack_voltage(soc: float, current_a: float) -> float:
    """Plausible 4S LiFePO4 voltage for the simulators. Crude on purpose:
    flat middle, charging shoulder, discharge sag, end-of-charge plateau."""
    soc = min(1.0, max(0.0, soc))
    if current_a > 0.05:  # charge: shoulder rising into the CV plateau >= 14.2
        return min(14.4, 13.15 + 1.4 * soc)
    if current_a < -0.05:  # discharge sag; collapses below cutoff near empty
        return 13.1 - 1.5 * max(0.0, 0.9 - soc)
    return 12.35 + 0.65 * soc


class SimGauge:
    """Scripted fake pack (no hardware): a repeating life of charges, rests
    and discharges through real SoC integration. Used by backend="auto" on
    a dev box (no LTC2944 present) and by `status`/`watch`/`daemon` demos.
    Also emulates the ACR charge register so the gap-fill path is testable."""

    name = "sim"

    def __init__(self, cfg: dict):
        taper = float(cfg["taper_secs"])
        m = cfg.get("prescaler_m", 1024)
        self._qlsb_ah = 0.340e-3 * (0.050 / float(cfg["shunt_ohms"])) * (m / 4096)
        self._acr = 0x7FFF  # POR mid-scale, like the real chip
        self._acr_ah = 0.0
        self.flags = 0
        # (label, duration_s, current, forced_volts|None)
        self.segs = [
            ("discharge: idle use", 6 * 3600.0, -0.8, None),
            ("rest: switched off", 900.0, 0.0, None),
            ("bulk charge", 2 * 3600.0, 2.2, None),
            ("taper (top-anchor window)", 2 * taper + 300.0, 0.28, 14.4),
            ("rest: unplugged", 600.0, 0.0, None),
        ]
        self._dt = float(cfg["sim_interval_s"])
        self._left = 0.0
        self._idx = 0
        self.soc = float(cfg["sim_start_soc"])  # the "truth" the engine must earn

    def read(self) -> Sample:
        if self._left <= 0:
            self._idx %= len(self.segs)
            self._left = self.segs[self._idx][1]
        current = self.segs[self._idx][2]
        forced = self.segs[self._idx][3]
        self.soc = min(1.0, max(0.0, self.soc + current * self._dt / 3600.0 / 8.0))
        self._left -= self._dt
        self._acr = (int(0x7FFF + (self._acr_ah + current * self._dt / 3600.0)
                           / self._qlsb_ah)) & 0xFFFF  # integrator keeps ticking
        self._acr_ah += current * self._dt / 3600.0
        v = forced if forced is not None else pack_voltage(self.soc, current)
        self.acr_raw = self._acr
        return Sample(time.time(), round(v, 3), float(current))

    def charge_delta_ah(self, acr_prev: int, acr_now: int) -> float:
        delta = (acr_now - acr_prev) & 0xFFFF
        if delta >= 0x8000:
            delta -= 0x10000
        return delta * self._qlsb_ah

    def close(self) -> None:
        pass


IDLE_GAP_S = 600.0            # longer: the chip may have counted nothing, nothing drawn


def with_offset(counted_ah: float, offset_a: float, age_s: float) -> float:
    """The chip's count over `age_s`, its offset taken out — while current flowed. The
    offset (acr_offset_a, ~35 mA) is the chip's under load; with nothing drawn it counts
    nothing at all: 2 counts (1.7 mAh) in 34 h off, 2-4 Nov 2026, the voltage unchanged —
    yet the fill added 0.030 A x 34 h, +1.03 Ah, SoC 66.6 -> 79.1 %. So the offset only
    where the chip counted at least as much as the offset would add — over a gap: a
    10-s tick under load often counts nothing (one count is 0.85 mAh), and keeps it."""
    offset = offset_a * age_s / 3600
    if age_s <= IDLE_GAP_S or abs(counted_ah) >= abs(offset):
        return counted_ah + offset
    return counted_ah


def open_gauge(cfg: dict) -> object:
    backend = cfg["backend"]
    if backend == "sim":
        return SimGauge(cfg)
    if backend not in ("ltc2944", "auto"):
        raise GaugeUnavailable(f"unknown [battery] backend {backend!r} (auto|ltc2944|sim)")
    def gauge() -> LTC2944Gauge:
        return LTC2944Gauge(
            cfg["i2c_bus"], cfg["i2c_address"], cfg["shunt_ohms"],
            cfg["prescaler_m"], cfg["sense_scale"], float(cfg["current_offset_a"]),
        )

    try:
        try:
            return gauge()
        except GaugeUnavailable:
            # SDA stuck low (13 Nov 2026: four hours without a reading, the daemon
            # restarting every few seconds): the bus clocked free, then once more
            from mowca import i2cbus

            if not i2cbus.recover(cfg["i2c_bus"], log=lambda m: print(f"[battery] {m}",
                                                                    file=sys.stderr)):
                raise
            return gauge()
    except GaugeUnavailable:
        # auto may fall back to the simulator only on a machine with no such I2C
        # bus (a dev box). On the Pi a failing gauge is an error, never fake data.
        if backend == "ltc2944" or os.path.exists(f"/dev/i2c-{cfg['i2c_bus']}"):
            raise
        print("[battery] no I2C bus here — simulator backend instead (dev mode)",
              file=sys.stderr)
        return SimGauge(cfg)


# --------------------------------------------------------------- engine ----


@dataclass
class EngineState:
    """The whole SoC estimate — this is what persists between boots."""

    soc: float = 0.5  # fraction 0..1; fresh start = honest coin flip
    capacity_ah: float = 8.0  # nameplate until proven smaller by anchors
    last_ts: float = 0.0
    last_top_ts: float = 0.0
    last_bottom_ts: float = 0.0
    top_achieved: bool = False  # >=1.0 only ever claimed from an anchor
    taper_run_secs: float = 0.0
    knee_run_secs: float = 0.0      # under load below the V_CEILING knee this long
    cv_seen_ts: float = 0.0  # last sample in the charger's CV tail (V >= full_v, I <= term_a)
    cv_seen: str = ""  # that sample, for the anchor's reason
    ah_out_since_top: float = 0.0
    unverified_gap: bool = True  # unknown time passed => estimate not trusted
    shutdown_due: bool = False
    poweroff_sent: bool = False
    last_sample: Sample | None = None
    last_anchor_reason: str = "fresh start (never calibrated)"
    acr_raw: int | None = None  # last LTC2944 charge-counter value (hardware)
    acr_ts: float = 0.0  # wall time of that snapshot
    gaps: list = field(default_factory=list)  # [{ts, secs}] blind windows
    events: list = field(default_factory=list)  # anchors + gaps, newest last

    def to_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str, capacity_ah: float) -> EngineState:
        data = json.loads(text)
        st = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        if isinstance(st.last_sample, dict):
            st.last_sample = Sample(**st.last_sample)
        if st.capacity_ah <= 0:
            st.capacity_ah = capacity_ah
        return st


@dataclass(frozen=True)
class BatteryStatus:
    """The answer to "status battery?" for every surface: CLI, voice, matrix."""

    available: bool
    percent: float | None = None
    state: str = "unknown"  # charging|discharging|full|empty|resting
    v_bus: float | None = None
    current_a: float | None = None
    capacity_ah: float | None = None
    min_until_full_s: float | None = None
    min_until_low_s: float | None = None
    shutdown_due: bool = False
    calibrated: bool = True
    stale: bool = False  # ran while unmonitored; unverified until next anchor
    ocv_conflict: bool = False  # resting voltage disagrees with the estimate
    source: str = ""  # daemon | live | stale-file | unavailable
    low: bool = False

    def speech(self) -> str:
        if not self.available or self.percent is None:
            return (
                "I can't see a battery. Start the gauge with 'mowca-battery daemon' "
                "and check the LTC2944 on the I2C bus."
            )
        p = round(self.percent)
        volts = f", {self.v_bus:.1f} volts" if self.v_bus is not None else ""
        stale = (" — only a guess from the voltage until my first full charge"
                 if not self.calibrated else
                 " — unverified, the battery ran while I was off" if self.stale else "")
        if self.shutdown_due:
            return f"Battery empty{volts}. Shutting down."
        if self.state == "full":
            return f"Battery fully charged, {p} percent{volts}."
        if self.state == "charging":
            eta = f", about {dur(self.min_until_full_s)} to full" if self.min_until_full_s else ""
            return f"Charging, {p} percent{volts}{eta}{stale}."
        eta = f", about {dur(self.min_until_low_s)} to low" if self.min_until_low_s else ""
        about = "About " if not self.calibrated else ""
        return f"{about}{p} percent{volts}{eta}{stale}."

    def to_json(self) -> str:
        data = asdict(self)
        data["speech"] = self.speech()
        return json.dumps(data, indent=2)


def battery_bitmap(frac: float | None, charging: bool = False) -> list[list[int]]:
    """16x9 icon: outline + nub + fill, bolt glyph over the fill if charging."""
    w, h = 16, 9
    grid = [[0] * w for _ in range(h)]
    for c in range(14):
        grid[1][c] = grid[7][c] = 1
    for r in range(1, 8):
        grid[r][0] = grid[r][13] = 1
    for r in (3, 4, 5):
        grid[r][14] = grid[r][15] = 1
    if frac is not None:
        fill = round(11 * min(1.0, max(0.0, frac)))
        for r in range(2, 7):
            for c in range(2, 2 + fill):
                grid[r][c] = 1
    if charging:
        for r, c in ((2, 7), (3, 7), (4, 6), (4, 7), (5, 8), (6, 8)):
            grid[r][c] = 1
    return grid


def secs_short(secs: float | None) -> str:
    if secs is None or secs == math.inf or secs <= 0:
        return ""
    secs = int(secs)
    if secs >= 3600:
        return f"{secs // 3600}h{(secs % 3600) // 60:02d}m"
    if secs >= 60:
        return f"{secs // 60}m"
    return f"{secs}s"


dur = secs_short  # spoken short-form durations ("2h08m")


class SocEngine:
    """Coulomb counting, anchored. Pure logic on timestamped samples.

    Contract (one test each in tests/test_battery.py):
      - integrate the chip's count for the tick when the daemon hands one
        (delta_ah), else current * dt, against capacity; never integrate across
        a blind window longer than sample_gap_warn_s — battery may have gone
        to the charger (or drained) while Mowca was off — instead record a
        gap and mark the estimate unverified (the daemon's LTC2944 ACR
        fill is the sole exception: then the CHIP watched the whole window);
      - under a modest load below ~12.9 V the voltage sets a floor the count
        may not go below (V_FLOOR); it only ever raises;
      - SoC is pinned to 100% ONLY by a sustained charger taper (top anchor:
        V >= full_v and 0 < I <= taper_a held for taper_secs) — raw voltage
        never raises it, and float at 13.8 V can't fake it;
      - anchored to the floor by voltage under load at the cutoff knee
        (bottom anchor), which also arms shutdown_due;
      - capacity is nameplate until an anchor pair delivers more coulombs
        than it can hold across that same depth — then it shrinks (never
        grows, never below min_capacity_ah);
      - OCV during rest is a sanity FLAG only — LiFePO4's flat middle makes
        single-voltage SoC a lie (the whole reason this engine exists).
    """

    def __init__(self, cfg: dict, state: EngineState | None = None):
        self.cfg = cfg
        self.state = state or EngineState(capacity_ah=cfg["capacity_ah"])
        if self.state.capacity_ah < cfg["min_capacity_ah"]:
            self.state.capacity_ah = cfg["capacity_ah"]

    # -- ingest -----------------------------------------------------------

    def update(self, sample: Sample, delta_ah: float | None = None) -> EngineState:
        """One sample in. `delta_ah`: the Ah the gauge's own register counted since the
        sample before (offset already applied), when the daemon has it and trusts it;
        then that is integrated instead of current x time."""
        st = self.state
        cfg = self.cfg
        gap = st.last_ts > 0 and sample.ts - st.last_ts > cfg["sample_gap_warn_s"]
        dt = 0.0 if gap else min(max(sample.ts - st.last_ts, 0.0), cfg["sample_gap_warn_s"])
        if gap:
            st.gaps.append({"ts": sample.ts, "secs": round(sample.ts - st.last_ts, 1)})
            del st.gaps[:-20]
            gap_secs = round(sample.ts - st.last_ts, 1)
            st.events.append({"ts": sample.ts, "kind": "gap", "secs": gap_secs})
            del st.events[:-50]
            st.unverified_gap = True
        st.last_ts = sample.ts

        prev = st.last_sample
        if dt > 0 and st.last_sample is not None:
            if delta_ah is not None:
                self._integrate(delta_ah)
            else:
                self._integrate(sample.current_a * dt / 3600.0)
        st.last_sample = sample

        cap = 1.0 if st.top_achieved else 0.99
        st.soc = min(cap, max(0.0, st.soc))
        if st.soc < 0.97:
            st.top_achieved = False

        # voltage floor: near empty, under load, the voltage says what is left; a count
        # below it is raised (4 Oct 2026: 0 % and a shutdown with charge still in)
        if (cfg["v_floor"] and -V_FLOOR_MAX_LOAD_A <= sample.current_a <= -cfg["v_floor_load_a"]
                and (floor := v_floor_soc(sample.v_bus)) is not None
                and st.soc < floor - 0.02):
            st.events.append({"ts": sample.ts, "kind": "v-floor", "v": round(sample.v_bus, 3),
                              "a": round(sample.current_a, 3), "soc_before": round(st.soc, 4),
                              "soc_after": round(floor, 4)})
            del st.events[:-50]
            st.soc = floor

        # voltage ceiling: a count far above what the voltage under load allows is lowered
        under_load = -V_FLOOR_MAX_LOAD_A <= sample.current_a <= -cfg["v_floor_load_a"]
        ceiling = v_ceiling_soc(sample.v_bus) if cfg["v_floor"] and under_load else None
        held = prev is not None and 0 < dt <= cfg["sample_gap_warn_s"]   # a tick, not a gap
        st.knee_run_secs = st.knee_run_secs + (dt if held else 0.0) if ceiling is not None \
            else 0.0
        if ceiling is not None and st.knee_run_secs >= V_CEILING_S and st.soc > ceiling + 0.02:
            st.events.append({"ts": sample.ts, "kind": "v-ceiling", "v": round(sample.v_bus, 3),
                              "a": round(sample.current_a, 3), "soc_before": round(st.soc, 4),
                              "soc_after": round(ceiling, 4)})
            del st.events[:-50]
            st.soc = ceiling

        # top anchor: sustained taper. Voltage above full_v is required as
        # corroboration — the taper CURRENT is the charge-full signal.
        if 0 < sample.current_a <= cfg["taper_a"] and sample.v_bus >= cfg["full_v"]:
            st.taper_run_secs = min(st.taper_run_secs + dt, cfg["top_cap_sec"])
            if (
                st.taper_run_secs >= cfg["taper_secs"]
                and sample.ts - st.last_top_ts >= cfg["anchor_cooldown_s"]
            ):
                self._anchor(sample, 1.0, "top",
                             f"taper {sample.current_a:.2f}A @ {sample.v_bus:.1f}V for "
                             f"{secs_short(st.taper_run_secs)}")
        else:
            st.taper_run_secs = max(0.0, st.taper_run_secs - 2.0 * dt)  # forget 2x fast

        # top anchor, terminating chargers: CC/CV chargers that switch OFF at the
        # end of the CV tail (measured Sep 2026: 14.3 V, 0.54 A, then off) never
        # hold a sustained taper. Full = the tail was seen, then the charger
        # stopped within term_window_s.
        if 0 < sample.current_a <= cfg["term_a"] and sample.v_bus >= cfg["full_v"]:
            st.cv_seen_ts = sample.ts
            st.cv_seen = f"{sample.current_a:.2f}A @ {sample.v_bus:.2f}V"
        was_charging = prev is not None and prev.current_a > 0.05
        if (was_charging and sample.current_a <= 0.05 and st.cv_seen_ts
                and sample.ts - st.cv_seen_ts <= cfg["term_window_s"]
                and sample.ts - st.last_top_ts >= cfg["anchor_cooldown_s"]):
            self._anchor(sample, 1.0, "top",
                         f"charger finished: tapered to {st.cv_seen}, then stopped")
            st.cv_seen_ts = 0.0

        # bottom anchor: voltage collapsed under an actual load (open-circuit
        # 11.9 after discharge pause means nothing — no-load check via sign).
        if sample.current_a < -0.05 and sample.v_bus <= cfg["cutoff_v"]:
            st.shutdown_due = True
            # once per discharge — even when the counter already reached 0 (an 8 Ah
            # pack that gives more than 8 Ah: it did, 1 Oct 2026, and no anchor fired)
            if st.soc > cfg["soc_floor"] or st.last_top_ts > st.last_bottom_ts:
                self._relearn_capacity()
                self._anchor(sample, cfg["soc_floor"], "bottom",
                             f"{sample.v_bus:.1f}V under {sample.current_a:.1f}A load")
        elif st.shutdown_due and sample.current_a > 0.1:
            # the charger came to the rescue. Also after a shutdown that was only
            # *held* (no poweroff_cmd): poweroff_sent is set then too, and requiring
            # it unset left the state "empty" while charging at 4.7 A (1 Oct 2026)
            st.shutdown_due = False
            st.poweroff_sent = False

        return st

    def _integrate(self, delta_ah: float) -> None:
        """Ah into (+) or out of (-) the pack: charge at charge_eff, discharge counts
        toward ah_out_since_top (the capacity relearn)."""
        st = self.state
        if delta_ah > 0:
            st.soc += delta_ah * self.cfg["charge_eff"] / st.capacity_ah
        else:
            st.ah_out_since_top += -delta_ah
            st.soc += delta_ah / st.capacity_ah

    def _anchor(self, sample: Sample, value: float, kind: str, reason: str) -> None:
        st = self.state
        st.events.append({"ts": sample.ts, "kind": kind, "reason": reason,
                          "soc_before": round(st.soc, 4), "soc_after": value})
        del st.events[:-50]
        correction = value - st.soc  # doctrine: anchors correct AND get logged
        st.soc = value
        st.top_achieved = value >= 1.0 or (kind == "top")
        st.taper_run_secs = 0.0
        st.unverified_gap = False
        st.last_anchor_reason = reason
        self.last_correction = correction  # exposed for tests/telemetry
        if kind == "top" or value >= 1.0:  # incl. `calibrate top` (kind "manual")
            st.last_top_ts = sample.ts
            st.ah_out_since_top = 0.0
        else:
            st.last_bottom_ts = sample.ts

    def _relearn_capacity(self) -> None:
        """TOP (100 %) -> BOTTOM (soc_floor): the pack delivered ah_out_since_top over
        that whole depth, so its capacity is ah_out_since_top / (1 - soc_floor) —
        whatever the counter believed on the way. Up or down, within min_capacity_ah
        and nameplate x capacity_max_ratio. Only a clean, real cycle counts: a top
        anchor before this bottom, no blind gap (the count would miss the
        unmonitored slice), and at least half the nameplate drawn.
        (It used to divide by the counter's remaining estimate and only ever
        lowered the capacity: it never learned anything from a real cycle.)"""
        st, cfg = self.state, self.cfg
        if st.last_top_ts <= 0 or st.last_top_ts < st.last_bottom_ts or st.unverified_gap:
            return
        if st.ah_out_since_top < 0.5 * cfg["capacity_ah"]:
            return
        measured = st.ah_out_since_top / (1.0 - cfg["soc_floor"])
        ceiling = cfg["capacity_ah"] * cfg["capacity_max_ratio"]
        if not cfg["min_capacity_ah"] <= measured <= ceiling:
            st.events.append({"ts": st.last_ts, "kind": "capacity-ignored",
                              "measured_ah": round(measured, 2), "ceiling": round(ceiling, 2)})
            del st.events[:-50]
            return
        st.events.append({"ts": st.last_ts, "kind": "capacity",
                          "measured_ah": round(measured, 2), "was": round(st.capacity_ah, 2)})
        del st.events[:-50]
        st.capacity_ah = measured

    def seed_from_voltage(self, sample: Sample) -> bool:
        """A brand-new state (no file yet): start from the resting-voltage guess
        instead of a coin flip. Stays uncalibrated and flagged; the first real
        anchor (a full charge) replaces it."""
        guess = ocv_soc(sample.v_bus, sample.current_a)
        if guess is None:
            return False
        st = self.state
        st.soc = min(0.99, max(self.cfg["soc_floor"], guess))
        st.last_anchor_reason = f"voltage guess {sample.v_bus:.2f} V (not calibrated)"
        st.events.append({"ts": sample.ts, "kind": "ocv-seed", "v": round(sample.v_bus, 3),
                          "a": round(sample.current_a, 3), "soc_after": round(st.soc, 4)})
        return True

    def recount(self, delta_ah: float, ts: float, reason: str) -> None:
        """Ah the counter got wrong, put right — not an anchor: the capacity's cycle
        (ah_out_since_top) is kept, with the discharge it missed added."""
        st = self.state
        before = st.soc
        self._integrate(delta_ah)
        st.soc = min(1.0 if st.top_achieved else 0.99, max(0.0, st.soc))
        st.events.append({"ts": ts, "kind": "recount", "ah": round(delta_ah, 4),
                          "reason": reason, "soc_before": round(before, 4),
                          "soc_after": round(st.soc, 4)})
        del st.events[:-50]

    def force_anchor(self, now: float, percent: float, reason: str) -> None:
        """`mowca-battery calibrate top|bottom` — trusted human observation."""
        self._anchor(Sample(now, 0.0, 0.0), min(1.0, max(0.0, percent / 100.0)),
                     "manual", reason)

    def fill_blind_gap(self, delta_ah: float, ts: float) -> None:
        """A recorded blind gap the gauge itself measured end to end (its
        integrator ran while ours did not): integrate the chip's Ah rather
        than merely flagging, and the estimate is verified again — the one
        exception to never-integrating-a-gap, because the hardware watched."""
        st = self.state
        self._integrate(delta_ah)
        cap = 1.0 if st.top_achieved else 0.99
        st.soc = min(cap, max(0.0, st.soc))
        st.events.append({"ts": ts, "kind": "acr-gap", "ah": round(delta_ah, 3)})
        del st.events[:-50]
        st.unverified_gap = False

    # -- report ------------------------------------------------------------

    def status(self, source: str, now: float | None = None) -> BatteryStatus:
        st = self.state
        now = time.time() if now is None else now
        s = st.last_sample
        if s is None:
            return BatteryStatus(available=False, source=source, capacity_ah=st.capacity_ah)
        charging = s.current_a > 0.05
        discharging = s.current_a < -0.05
        calibrated = st.last_top_ts > 0 or st.last_bottom_ts > 0
        full = st.top_achieved and st.soc >= 0.99
        state = (
            "empty" if st.shutdown_due or st.soc <= self.cfg["soc_floor"] else
            "full" if full else
            "charging" if charging else
            "discharging" if discharging else
            "resting"
        )
        until_full = until_low = None
        if charging and not full:
            amps_in = s.current_a * self.cfg["charge_eff"]
            until_full = (1.0 - st.soc) * st.capacity_ah / amps_in * 3600
        elif discharging and not full and st.soc > self.cfg["low_percent"] / 100:
            usable = st.soc - self.cfg["low_percent"] / 100
            until_low = usable * st.capacity_ah / -s.current_a * 3600
        ocv_flags = []
        if not charging and not discharging and st.last_ts and \
                now - st.last_ts > self.cfg["rest_hours"] * 3600 and calibrated:
            if s.v_bus > 13.45 and st.soc < 0.9:
                ocv_flags.append(f"resting {s.v_bus:.1f}V but estimate {st.soc:.0%}")
            if s.v_bus < 12.05 and st.soc > 0.15:
                ocv_flags.append(f"resting {s.v_bus:.1f}V but estimate {st.soc:.0%}")
        return BatteryStatus(
            available=True,
            percent=round(st.soc * 100, 1),
            state=state,
            v_bus=round(s.v_bus, 2),
            current_a=round(s.current_a, 3),
            capacity_ah=round(st.capacity_ah, 2),
            min_until_full_s=round(until_full) if until_full else None,
            min_until_low_s=round(until_low) if until_low else None,
            shutdown_due=st.shutdown_due,
            calibrated=calibrated,
            stale=st.unverified_gap,
            ocv_conflict=bool(ocv_flags),
            source=source,
            low=st.soc * 100 <= self.cfg["low_percent"],
        )


# ------------------------------------------------------------ persistence --


def save_state(cfg: dict, state: EngineState) -> None:
    path = Path(cfg["state_path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(state.to_json())
    os.replace(tmp, path)  # atomic: a battery-death cut mid-write can't corrupt


def load_state(cfg: dict) -> EngineState:
    path = Path(cfg["state_path"])
    if path.exists():
        try:
            return EngineState.from_json(path.read_text(), cfg["capacity_ah"])
        except Exception as exc:
            print(f"[battery] discarding unreadable state {path}: {exc}", file=sys.stderr)
    return EngineState(capacity_ah=cfg["capacity_ah"])


def state_age(path: Path, now: float | None = None) -> float:
    try:
        return max(0.0, (now or time.time()) - path.stat().st_mtime)
    except OSError:
        return math.inf


FRESH_STATE_S = float(os.environ.get("MOWCA_BATTERY_FRESH_S", "45"))


class BatteryMonitor:
    """The read side for the bot, the CLI and the display.

    Answers from the daemon's fresh persisted state when one is running, else
    a one-shot direct gauge read (single SMBus transaction — safe alongside a
    stopped daemon). Never raises: worst case, an unavailable status whose
    speech explains how to fix it.
    """

    def __init__(self, cfg: dict | None = None, gauge: object | None = None):
        self.cfg = cfg or load_battery_config()
        self._injected = gauge

    def status(self, now: float | None = None) -> BatteryStatus:
        now = time.time() if now is None else now
        path = Path(self.cfg["state_path"])
        if state_age(path, now) < FRESH_STATE_S:
            try:
                return SocEngine(self.cfg, EngineState.from_json(
                    path.read_text(), self.cfg["capacity_ah"])).status("daemon", now)
            except Exception:
                pass
        gauge = None
        try:
            gauge = self._injected or open_gauge(self.cfg)
            engine = SocEngine(self.cfg, load_state(self.cfg))
            sample = gauge.read()
            if not path.exists() and self.cfg["ocv_seed"]:
                engine.seed_from_voltage(sample)  # no daemon ever ran: voltage beats 50 %
            engine.update(sample)
            return engine.status("live", now)
        except GaugeUnavailable as exc:
            if path.exists():
                try:  # last-known truth, however old, beats claiming ignorance
                    status = SocEngine(self.cfg, load_state(self.cfg)).status("stale-file", now)
                    return replace(status, stale=True)
                except Exception:
                    pass
            self.last_error = str(exc)
            return BatteryStatus(available=False, source="unavailable")
        finally:
            if self._injected is None and gauge is not None:
                with contextlib.suppress(Exception):
                    gauge.close()


# ----------------------------------------------------------------- daemon --


LOW_ANNOUNCE_COOLDOWN_S = 180.0
SHUTDOWN_GRACE_S = 20.0


ACR_MAX_A = 15.0   # more than this through the 5 mOhm shunt is a reset, not a count
# the register back at its power-on value (0x7FFF), give or take this many counts (~55 mAh),
# having been away from it: the chip was reset, not counting. 28 Oct 2026, the box assembled:
# 25654 -> 32765 over a 5-hour gap was filled as +6.2 Ah, 19 % -> 95 %, and two days later
# the pack ran empty at "67 %"
ACR_POR = 0x7FFF
ACR_POR_SLACK = 64
# the chip's count against the samples' current x time: off the charger at about -0.4 A
# the count rose from ~10:30 on 24 Oct 2026 (+0.03 to +0.43 Ah per 10 min against the
# samples' -0.06 to -0.09; the voltage fell with the samples) and showed 99 % at ~51 %,
# as on the charger 16-17 Oct; the CONTROL register read back as written (0xEC). Cause
# unknown, so it is watched: apart by more than ACR_DISAGREE_AH over ACR_CHECK_S (they
# agree within ~0.015), the window is counted again from the samples, and the samples
# count until the two agree again for a whole window.
ACR_CHECK_S = 600.0
ACR_DISAGREE_AH = 0.04

# The Pi's clock has no battery: after a cold boot it starts near the last time it saved
# and is set right by NTP a minute or so later, a jump of however long it was off. The
# daemon runs straight through that jump, and read by the wall clock the 10-s tick
# across it was a blind window of 14 h, filled with acr_offset_a x 14 h — 0.42 Ah, +5 %
# that never happened (5 Nov 2026). Within one daemon the time between two samples is
# taken from the monotonic clock: wall and monotonic apart by more than this is a step
# of the clock, not time that passed. (The Pi does not suspend, which would also do it.)
CLOCK_STEP_S = 30.0


class BatteryDaemon:
    """Background sampler: read gauge -> engine -> atomic state + JSONL trail
    -> low/empty lines in the journal (the voice loop speaks and shows them).
    Owns the gauge while running; everything else reads through BatteryMonitor
    or the state file. At empty it runs [battery] poweroff_cmd after SHUTDOWN_GRACE_S
    (cancelled if the charger comes); without one it warns and holds — and the pack was
    drained to ~9 V that way (3 Oct 2026)."""

    def __init__(self, cfg: dict, gauge: object | None = None):
        self.cfg = cfg
        self.gauge = gauge or open_gauge(cfg)
        self._fresh = not Path(cfg["state_path"]).exists()  # nothing known yet
        self.engine = SocEngine(cfg, load_state(cfg))
        self._last_low = 0.0
        self._acr_dah: float | None = None  # Ah the chip counted since the last sample
        self._acr_age = 0.0  # seconds that count spans
        self._acr_prev: int | None = None  # the register before this sample
        self._acr_seen_ts = -1.0  # the sample the snapshot was taken for
        self._check: deque = deque()  # (ts, chip Ah, samples' Ah) per tick, ACR_CHECK_S
        self.distrust = False  # the chip's count disagrees with the samples: not used
        self._tasks: set = set()
        self._mono: tuple[float, float] | None = None  # (monotonic, wall) of the last sample

    async def run(self) -> None:
        interval = float(self.cfg["sample_interval_s"])
        counter = "the chip's register" if self.cfg["integrator"] == "chip" else "current samples"
        print(f"[battery] daemon up ({self.cfg['backend']}): every {interval:.0f}s -> "
              f"{self.cfg['state_path']}; counting from {counter}", file=sys.stderr)
        try:
            while True:
                try:
                    sample = self.gauge.read()
                except GaugeUnavailable as exc:
                    print(f"[battery] gauge read failed ({exc}); next tick", file=sys.stderr)
                    await asyncio.sleep(interval)  # a dead bus = a gap; engine copes
                    continue
                if self._fresh and self.cfg["ocv_seed"]:
                    self._fresh = False
                    if self.engine.seed_from_voltage(sample):
                        print(f"[battery] new state: {self.engine.state.soc:.0%} guessed from "
                              f"{sample.v_bus:.2f} V at {sample.current_a:+.2f} A — calibrates at "
                              f"the first full charge", file=sys.stderr)
                self.ingest(sample, time.monotonic())
                await self._guard(sample.ts)
                await asyncio.sleep(interval)
        finally:
            self.gauge.close()

    def ingest(self, sample: Sample, mono: float) -> None:
        """One gauge reading through the engine, the gap fill, the state file and the
        trail. `mono`: time.monotonic() when it was read."""
        self._unstep_clock(sample, mono)
        self.engine.update(sample, delta_ah=self.chip_delta(sample))
        self._acr_tick(sample)  # blind gaps, from the same register
        save_state(self.cfg, self.engine.state)
        self._trail(sample)

    def _unstep_clock(self, sample: Sample, mono: float) -> None:
        """A step of the wall clock since this daemon's last sample (see CLOCK_STEP_S)
        moves the times the engine and the gap fill measure from by the same amount,
        so the tick across it spans the time that really passed."""
        prev, self._mono = self._mono, (mono, sample.ts)
        if prev is None:
            return  # the first sample: a real gap since the last daemon stays a gap
        step = (sample.ts - prev[1]) - (mono - prev[0])
        if abs(step) < CLOCK_STEP_S:
            return
        st = self.engine.state
        for name in ("last_ts", "acr_ts", "cv_seen_ts"):
            if getattr(st, name) > 0:
                setattr(st, name, getattr(st, name) + step)
        self._check.clear()  # the agreement window's times are on the old clock
        st.events.append({"ts": sample.ts, "kind": "clock-step", "secs": round(step, 1)})
        del st.events[:-50]
        print(f"[battery] the clock stepped {step:+.0f} s (NTP after a cold boot?) — "
              f"not a blind window", file=sys.stderr)

    _ACR_TRUST_BREAKS = 0x21  # STATUS A[0] UVLO | A[5] ACR overflow

    def _acr_snapshot(self, sample: Sample) -> None:
        """Once per sample: the register now against the register before, as the Ah the
        chip counted in between (with the chip's own offset, acr_offset_a, per hour) —
        or None when there is nothing to compare with or the count cannot be trusted:
        a chip reset (its supply dipped while the fuse was swapped for a meter, 9 Oct
        2026: 41155 -> 32766 in one 10-s tick, read as -7.13 Ah) or a latched
        UVLO/overflow."""
        if self._acr_seen_ts == sample.ts:
            return
        self._acr_seen_ts = sample.ts
        st = self.engine.state
        raw = getattr(self.gauge, "acr_raw", None)
        self._acr_prev, prev_ts = st.acr_raw, st.acr_ts
        st.acr_raw, st.acr_ts = raw, sample.ts
        self._acr_age = age = sample.ts - prev_ts
        self._acr_dah = (with_offset(self.gauge.charge_delta_ah(self._acr_prev, raw),
                                     self.cfg["acr_offset_a"], age)
                         if raw is not None and self._acr_prev is not None else None)
        if self._acr_dah is not None and (
                getattr(self.gauge, "flags", 0) & self._ACR_TRUST_BREAKS
                or abs(self._acr_dah) > ACR_MAX_A * max(age, 1.0) / 3600
                or abs(raw - ACR_POR) <= ACR_POR_SLACK < abs(self._acr_prev - ACR_POR)):
            self._acr_dah = None

    def chip_delta(self, sample: Sample) -> float | None:
        """What the engine integrates this tick when the chip is the counter: its Ah
        since the sample before — for a normal tick only (a gap is _acr_tick's), and
        only when trusted; None means the engine falls back to current x time."""
        self._acr_snapshot(sample)
        if self.cfg["integrator"] != "chip" or self._acr_dah is None:
            return None
        if not 0 < self._acr_age <= self.cfg["sample_gap_warn_s"]:
            return None
        self._cross_check(sample)
        return None if self.distrust else self._acr_dah

    def _cross_check(self, sample: Sample) -> None:
        """The chip's count against the samples over the last ACR_CHECK_S (see
        ACR_DISAGREE_AH): apart, the window is counted again from the samples and the
        chip is set aside; together again for a whole window, it is trusted again."""
        st = self.engine.state
        prev = st.last_sample
        if prev is None or self._acr_dah is None:
            return
        sampled = (prev.current_a + sample.current_a) / 2 * self._acr_age / 3600
        self._check.append((sample.ts, self._acr_dah, sampled, st.soc))
        while self._check and self._check[0][0] < sample.ts - ACR_CHECK_S:
            self._check.popleft()
        if sample.ts - self._check[0][0] < 0.9 * ACR_CHECK_S:
            return                                     # not a whole window yet
        chip = sum(c for _, c, _, _ in self._check)
        samples = sum(s for _, _, s, _ in self._check)
        apart = chip - samples
        if not self.distrust and abs(apart) > ACR_DISAGREE_AH:
            self.distrust = True
            # what the window put in the count (capped near full), against the samples
            # before this tick — which the engine now counts from the samples itself
            counted = (st.soc - self._check[0][3]) * st.capacity_ah
            self.engine.recount(samples - sampled - counted, sample.ts,
                                f"the chip counted {chip:+.3f} Ah in {ACR_CHECK_S / 60:.0f} "
                                f"min, the samples {samples:+.3f} Ah: counting from the "
                                f"samples")
            print(f"[battery] LTC2944 count disagrees: {chip:+.3f} Ah against the samples' "
                  f"{samples:+.3f} Ah in {ACR_CHECK_S / 60:.0f} min — counting from the "
                  f"samples, the window counted again", file=sys.stderr)
            self._check.clear()
        elif self.distrust and abs(apart) < ACR_DISAGREE_AH / 2:
            self.distrust = False
            self.engine.state.events.append({"ts": sample.ts, "kind": "acr-trusted"})
            print(f"[battery] LTC2944 count agrees again ({chip:+.3f} against "
                  f"{samples:+.3f} Ah) — counting from the chip", file=sys.stderr)

    def _acr_tick(self, sample: Sample) -> None:
        """Refill a blind gap the LTC2944 integrator watched end to end. Only
        when: enabled, the gauge carries a coulomb counter, a previous
        snapshot exists (persisted across restarts), the window really is a
        gap (not a normal tick) and young enough, and no status latch says
        the counting stopped mid-window."""
        self._acr_snapshot(sample)
        raw, prev, age = self.engine.state.acr_raw, self._acr_prev, self._acr_age
        if raw is None or prev is None or not self.cfg["acr_gap_fill"]:
            return
        if not self.cfg["sample_gap_warn_s"] < age <= self.cfg["acr_gap_max_s"]:
            return
        if getattr(self.gauge, "flags", 0) & self._ACR_TRUST_BREAKS:
            print("[battery] gap not filled: LTC2944 latched UVLO/overflow during it",
                  file=sys.stderr)
            return
        if self._acr_dah is None:
            print(f"[battery] gap not filled: LTC2944 register {prev} -> {raw}, a reset "
                  "(back at its power-on value) or more than it could have counted",
                  file=sys.stderr)
            return
        delta = with_offset(self.gauge.charge_delta_ah(prev, raw), self.cfg["acr_offset_a"], age)
        self.engine.fill_blind_gap(delta, sample.ts)
        print(f"[battery] filled {secs_short(age)} blind gap from LTC2944: {delta:+.2f} Ah",
              file=sys.stderr)

    def _trail(self, sample: Sample) -> None:
        st = self.engine.state
        try:
            history = Path(self.cfg["history_path"])
            history.parent.mkdir(parents=True, exist_ok=True)
            horizon = sample.ts - self.cfg["sample_interval_s"] * 2
            fresh = [e for e in st.events[-3:] if e["ts"] > horizon]
            with open(history, "a") as fh:
                acr = ({"acr": st.acr_raw, "acr_dah": round(self._acr_dah, 6)}
                       if self._acr_dah is not None else {})
                fh.write(json.dumps({"ts": round(sample.ts, 1), "v": round(sample.v_bus, 3),
                                     "a": round(sample.current_a, 4), "soc": round(st.soc, 4),
                                     "cap": round(st.capacity_ah, 2), **acr,
                                     "ev": fresh or None}) + "\n")
        except OSError as exc:
            print(f"[battery] history write failed: {exc}", file=sys.stderr)  # nonfatal, but loud

    async def _guard(self, now: float) -> None:
        st = self.engine.state
        status = self.engine.status("daemon", now)
        if status.low and not st.shutdown_due and now - self._last_low > LOW_ANNOUNCE_COOLDOWN_S:
            self._last_low = now
            await self._announce("low", f"Battery at {status.percent:.0f} percent"
                                 + (f", about {dur(status.min_until_low_s)} left"
                                    if status.min_until_low_s else ""))
        if st.shutdown_due and not st.poweroff_sent:
            st.poweroff_sent = True
            save_state(self.cfg, st)
            cmd = str(self.cfg["poweroff_cmd"])
            action = (f"Shutting down in {SHUTDOWN_GRACE_S:.0f} seconds."
                      if cmd else "NO poweroff_cmd configured — holding.")
            await self._announce("critical", f"Battery empty. {action}")
            if cmd:
                self._poweroff_task = asyncio.create_task(self._poweroff(cmd))
                self._tasks.add(self._poweroff_task)
        if not st.shutdown_due and getattr(self, "_poweroff_task", None) is not None:
            if not self._poweroff_task.done():   # charged in the grace period: stay up
                self._poweroff_task.cancel()
                await self._announce("info", "Charger connected — shutdown cancelled.")
            self._poweroff_task = None

    async def _poweroff(self, cmd: str) -> None:
        await asyncio.sleep(SHUTDOWN_GRACE_S)
        os.system(cmd)  # value from own config

    async def _announce(self, level: str, text: str) -> None:
        """To the journal only. Speaking and the display's battery gauge belong
        to the voice loop (mowca/power.py), which reads this daemon's state —
        one owner per device, so the matrix never has two drivers."""
        print(f"[battery:{level}] {text}", file=sys.stderr)


# --------------------------------------------------------------------- CLI -


def _status_print(status: BatteryStatus, as_json: bool) -> None:
    print(status.to_json() if as_json else status.speech())


def _simulate(cfg: dict) -> int:
    """Replay the doctrine through the real SocEngine with no hardware:
    full charge with top anchor, blind offline-charge window, empty run to
    bottom anchor. This is the module running as a program — no Pi, no LTC."""
    print("Mowca battery simulator — the real SocEngine against engineered "
          "charge/discharge scripts (no hardware):\n")
    taper = float(cfg["taper_secs"])
    dt = 60.0
    step = dt + 5.0  # > sample_interval so a monitor is visibly polling

    def run(title: str, script, start_soc: float) -> None:
        cfg2 = dict(cfg, sample_interval_s=dt)
        engine = SocEngine(cfg2, EngineState(soc=start_soc, capacity_ah=cfg["capacity_ah"]))
        truth = float(start_soc)
        ts = 1_700_000_000.0
        last_print, seen = ts - 1e9, 0
        for _label, secs, current in script:
            for _ in range(int(secs / dt)):
                ts += step
                truth = min(1.0, max(0.0, truth + current * dt / 3600.0 / cfg["capacity_ah"]))
                engine.update(Sample(ts, round(pack_voltage(truth, current), 2), current))
                s = engine.status("sim", ts)
                new_evs = engine.state.events[seen:]
                seen = len(engine.state.events)
                stamp = f"  t+{secs_short(ts - 1_700_000_000.0):>5}"
                for e in new_evs:  # an anchor is the story; print it as it happens
                    print(f"{stamp}   {e['kind'].upper()} event: {e}")
                if new_evs or ts - last_print >= 1800:
                    last_print = ts
                    print(f"{stamp} | est {s.percent:5.1f}% | truth {truth:5.1%} | {s.speech()}")
        final = engine.status("sim", ts)
        kinds = [e["kind"] for e in engine.state.events if e["kind"] != "manual"]
        print(f"=> final [{title}]: {final.speech()}")
        print(f"=> events: {kinds}; shutdown_due={engine.state.shutdown_due}; "
              f"capacity={engine.state.capacity_ah:.2f} Ah\n")

    print("== 1. discharge -> bulk -> taper: engine must TOP ANCHORE ==")
    run("full cycle", [
        ("discharge", 2 * 3600, -0.5),
        ("rest", 900, 0.0),
        ("bulk charge", 3.2 * 3600, 2.0),
        ("taper", 2 * taper + 600, 0.3),
        ("post-top discharge", 1800, -0.6),
    ], start_soc=0.25)

    print("== 2. charge while Mowca was OFF: gap only, then taper anchors it ==")
    # Stage a last sample 3 h ago (the monitor was down while the charger ran):
    cfg2 = dict(cfg, sample_interval_s=dt)
    engine = SocEngine(cfg2, EngineState(soc=0.30, capacity_ah=cfg["capacity_ah"],
                                         last_ts=1_700_000_000.0,
                                         last_sample=Sample(1_700_000_000.0, 12.8, 0.0)))
    ts = 1_700_000_000.0 + 3 * 3600  # monitor was down 3 h while charger ran
    before = engine.status("sim", ts - 1).percent
    for _label, secs, current in (
        ("post-gap taper", 2 * taper + 600, 0.28),
        ("post-gap discharge", 900, -0.7),
    ):
        for _ in range(int(secs / dt)):
            ts += step
            engine.update(Sample(ts, round(pack_voltage(0.97, current), 2), current))
    final = engine.status("sim", ts)
    print(f"  estimate before gap: {before}% (blind 3 h on the charger — no phantom integration)")
    print(f"  gap recorded: {engine.state.gaps}")
    print(f"=> after taper anchor: {final.speech()}")
    kinds = [e["kind"] for e in engine.state.events]
    print(f"=> events: {kinds}; stale={final.stale}\n")

    print("== 3. empty run: BOTTOM ANCHOR at the knee, shutdown armed ==")
    run("empty", [
        ("discharge", 5 * 3600, -1.4),
        ("knee", 1200, -1.0),
    ], start_soc=0.28)
    return 0


def _calibrate(cfg: dict, which: str, stay_on: bool) -> int:
    state = load_state(cfg)
    engine = SocEngine(cfg, state)
    now = time.time()
    if which == "top":
        engine.force_anchor(
            now, 100.0, "manual anchor: charger physically at taper (calibrate top)")
    else:
        engine.force_anchor(now, 0.0, "manual anchor: pack at cutoff (calibrate bottom)")
        state.shutdown_due = not stay_on
    save_state(cfg, state)
    print(f"[battery] {state.last_anchor_reason}")
    return 0


def _recount(cfg: dict, since: str, now: float | None = None) -> int:
    """The count since a trusted moment, again from the samples in the history trail:
    the SoC the trail shows then, plus current x time after it (24 Oct 2026: the chip's
    count had run up to 99 % from ~67 %). Run with the daemon stopped — it keeps the
    state in memory and would write over it."""
    now = time.time() if now is None else now
    hh, _, mm = since.partition(":")
    day = time.localtime(now)
    t0 = time.mktime((day.tm_year, day.tm_mon, day.tm_mday, int(hh), int(mm or 0), 0, 0, 0, -1))
    rows = []
    with contextlib.suppress(OSError), open(cfg["history_path"]) as fh:
        for line in fh:
            with contextlib.suppress(ValueError):
                r = json.loads(line)
                if "a" in r and r.get("ts", 0) >= t0 - 60:
                    rows.append(r)
    if len(rows) < 2:
        print(f"[battery] nothing in {cfg['history_path']} from {since}", file=sys.stderr)
        return 1
    ah = sum((a["a"] + b["a"]) / 2 * (b["ts"] - a["ts"]) / 3600 for a, b in itertools.pairwise(rows)
             if b["ts"] - a["ts"] <= cfg["sample_gap_warn_s"])
    state = load_state(cfg)
    engine = SocEngine(cfg, state)
    target = min(0.99, max(0.0, rows[0]["soc"] + ah / state.capacity_ah))
    engine.recount((target - state.soc) * state.capacity_ah, now,
                   f"counted again from the samples since {since}: {rows[0]['soc']:.0%} then, "
                   f"{ah:+.2f} Ah since")
    save_state(cfg, state)
    print(f"[battery] {rows[0]['soc']:.1%} at {since}, {ah:+.3f} Ah since by the samples: "
          f"{state.soc:.1%} now (was {state.events[-1]['soc_before']:.1%})")
    return 0


def _selftest(cfg: dict) -> int:
    print(f"[battery] selftest (backend={cfg['backend']} at bus {cfg['i2c_bus']} "
          f"addr 0x{cfg['i2c_address']:02X})")
    try:
        gauge = open_gauge(cfg)
    except GaugeUnavailable as exc:
        print(f"  FAIL gauge: {exc}")
        return 1
    samples = []
    for _ in range(5):
        try:
            samples.append(gauge.read())
        except GaugeUnavailable as exc:
            print(f"  FAIL read: {exc}")
            return 1
        time.sleep(0.2)
    vs = [s.v_bus for s in samples]
    a_s = [s.current_a for s in samples]
    print(f"  V {min(vs):.2f}..{max(vs):.2f}   "
          f"I {min(a_s):+.3f}..{max(a_s):+.3f} A over {len(samples)} reads")
    ok = min(vs) >= 9.0 and max(vs) <= 15.5
    verdict = "ok" if ok else "NO — is this an LTC2943? check wiring"
    print(f"  voltage plausible for 4S LiFePO4: {verdict}")
    limit = float(cfg["max_current_a"])
    in_range = max(abs(a) for a in a_s) <= limit
    print(f"  current within [battery] max_current_a ({limit:.1f} A): "
          f"{'ok' if in_range else 'NO — check shunt value (an onboard R050 reads 10x low)'}")
    stable = (max(vs) - min(vs)) < 0.8 and (max(a_s) - min(a_s)) < 1.5
    print(f"  readings stable: {'ok' if stable else 'NO — check pulls and Kelvin routing'}")
    acr = getattr(gauge, "acr_raw", None)
    if acr is not None:
        print(f"  ACR 0x{acr:04X} status 0x{getattr(gauge, 'flags', 0):02X} "
              f"(latches 0x21 = overflow/UVLO — clear before trusting the gap fill; "
              f"bench-discharge to calibrate [battery] sense_scale)")
    status = BatteryMonitor(cfg, gauge).status()
    print(f"  status: {status.speech()}")
    gauge.close()
    return 0 if ok and stable and in_range else 1


def _amain(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mowca-battery",
                                     description="Mowca battery SoC: module AND program")
    parser.add_argument("--version", action="version", version=APP)
    parser.add_argument("-c", "--config",
                        help="config.toml path (else $MOWCA_CONFIG, ./config.toml)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status", help="SoC as a sentence (or --json)")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("watch", help="live status line, refreshed")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("daemon", help="background sampler, anchors, low/empty announcements")
    p.add_argument("--interval", type=float, help="override sample_interval_s")
    p.add_argument("--poweroff", help="enable shutdown at 0%% with this exact command")
    sub.add_parser("selftest", help="gauge read-back sanity (bench)")
    p = sub.add_parser("calibrate", help="force an anchor from a trusted observation")
    p.add_argument("which", choices=["top", "bottom"])
    p.add_argument("--stay-on", action="store_true", help="with bottom: re-arm instead of shutdown")
    p = sub.add_parser("recount", help="count again from the samples since a trusted time "
                                       "(the daemon stopped)")
    p.add_argument("--since", required=True, metavar="HH:MM", help="today, local time")
    sub.add_parser("reset", help="drop persisted SoC (fresh nameplate start)")
    sub.add_parser("simulate", help="full doctrine demo, no hardware")
    args = parser.parse_args(argv)
    cfg = load_battery_config(args.config)
    if getattr(args, "interval", None):
        cfg["sample_interval_s"] = args.interval
    if getattr(args, "poweroff", None):
        cfg["poweroff_cmd"] = args.poweroff

    if args.cmd == "status":
        _status_print(BatteryMonitor(cfg).status(), args.json)
        return 0
    if args.cmd == "watch":
        monitor = BatteryMonitor(cfg)
        while True:
            print(f"\x1b[2K\r{monitor.status().speech()}", end="", flush=True)
            time.sleep(5)
    if args.cmd == "daemon":
        try:
            asyncio.run(BatteryDaemon(cfg).run())
        except KeyboardInterrupt:
            print(file=sys.stderr)
        return 0
    if args.cmd == "simulate":
        return _simulate(cfg)
    if args.cmd == "selftest":
        return _selftest(cfg)
    if args.cmd == "calibrate":
        return _calibrate(cfg, args.which, args.stay_on)
    if args.cmd == "recount":
        return _recount(cfg, args.since)
    if args.cmd == "reset":
        try:
            os.remove(cfg["state_path"])
            print(f"[battery] removed {cfg['state_path']}")
        except FileNotFoundError:
            pass
        return 0
    return 2


def main(argv: list[str] | None = None) -> int:
    try:
        return _amain(argv)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
