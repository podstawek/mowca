"""Mowca's own battery in the voice loop: answers, unprompted warnings, display."""

from __future__ import annotations

import asyncio

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import battery, power

STAMP = "[Tuesday 29 September 2026, 18:40 IST] "


def cfg(**over):
    c = dict(battery.DEFAULTS, low_percent=15.0, critical_percent=5.0, display="on_demand")
    c.update(over)
    return c


def status(percent, amps, state=None, calibrated=True, v_bus=13.0, **kw):
    state = state or ("charging" if amps > 0.05 else "discharging" if amps < -0.05 else "resting")
    return battery.BatteryStatus(available=True, percent=percent, state=state, v_bus=v_bus,
                                 current_a=amps, capacity_ah=8.0, calibrated=calibrated,
                                 low=percent <= 15, **kw)


class Feed:
    """A scripted daemon: set .now to the next status."""

    def __init__(self, s=None):
        self.now = s

    def __call__(self, cfg, t):
        return self.now


def watch_with(feed, **over):
    now = [1000.0]
    w = power.BatteryWatch(cfg(**over), reader=feed, clock=lambda: now[0], log=lambda m: None)
    return w, now


def tell(w):
    w.poll()
    items = w.unannounced(0)
    w.mark_announced([k for k, _ in items])
    return [line for _, line in items]


def test_words():
    for text in ("How's your battery?", "Ile masz baterii?", "Are you charging?",
                 "How long can you run?", "czy jesteś naładowana", "How long can you keep "
                 "running?", "How long will you last?", "Will you run out soon?",
                 "Are you plugged in?", "Czy jesteś podłączona?"):
        assert power.mentions_battery(STAMP + text), text
    for text in ("What time is it?", "Tell me a joke"):
        assert not power.mentions_battery(STAMP + text), text


def test_low_then_critical_once_each_per_discharge():
    feed = Feed(status(40, -0.4))
    w, _ = watch_with(feed)
    assert tell(w) == []
    feed.now = status(14, -0.4)
    (line,) = tell(w)
    assert line.startswith("my battery (Mowca's own) is low, 14 percent, "
                           "about 2 hours 24 minutes left")
    feed.now = status(13, -0.4)
    assert tell(w) == []                                  # told already
    feed.now = status(4, -0.4, v_bus=12.1)                # the voltage agrees: near the knee
    (line,) = tell(w)
    assert "almost empty, 4 percent" in line and "switch off soon" in line
    feed.now = status(3, -0.4, v_bus=12.0)
    assert tell(w) == []
    feed.now = status(3, +2.0)                            # charger in: re-armed...
    assert tell(w) == []                                  # ...but charging is not news
    feed.now = status(14, -0.4)                           # unplugged early: low again
    assert len(tell(w)) == 1


def test_already_full_at_startup_is_not_news():
    w, _ = watch_with(Feed(status(100, -0.3, state="full")))
    assert tell(w) == []
    low, _ = watch_with(Feed(status(12, -0.4)))           # low at startup still is
    assert len(tell(low)) == 1


def test_full_is_confirmed_once_per_charge():
    feed = Feed(status(80, +2.0))
    w, _ = watch_with(feed)
    assert tell(w) == []
    feed.now = status(100, +0.3, state="full")
    assert tell(w) == ["my battery (Mowca's own) is fully charged; the charger can be unplugged"]
    feed.now = status(99.5, -0.4, state="full")           # unplugged, still ~full
    assert tell(w) == []
    feed.now = status(90, -0.4)
    tell(w)
    feed.now = status(100, +0.3, state="full")            # next full charge: news again
    assert len(tell(w)) == 1


def test_digest_is_honest_about_calibration_and_the_daemon():
    feed = Feed(status(23, -0.4, calibrated=False))
    w, _ = watch_with(feed)
    w.poll()
    line = w.digest()
    assert line.startswith("about 23 percent (a guess from the voltage")
    assert "NOT charging: running on battery, using 5 W" in line
    assert "until it must switch off" in line
    feed.now = None
    w.poll()
    assert "daemon is not running" in w.digest()
    assert tell(w) == []


def test_display_gauge_modes():
    feed = Feed(status(60, -0.4))
    w, now = watch_with(feed)
    w.poll()
    assert w.gauge() is None                              # on_demand, nothing to show
    w.asked()
    assert w.gauge() == (60, False, False)
    now[0] += 31
    assert w.gauge() is None
    feed.now = status(60, +2.0)
    w.poll()
    assert w.gauge() == (60, True, False)                 # charging: shown
    feed.now = status(12, -0.4)
    w.poll()
    assert w.gauge() == (12, False, True)                 # low: shown in every mode
    always, _ = watch_with(Feed(status(60, -0.4)), display="always")
    always.poll()
    assert always.gauge() == (60, False, False)
    low_only, _ = watch_with(Feed(status(60, +2.0)), display="low_only")
    low_only.poll()
    assert low_only.gauge() is None


def test_injector_appends_the_battery_line_once():
    w, _ = watch_with(Feed(status(55, -0.4)))
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "how's your battery?"}])
    asyncio.run(run_test(power.BatteryInjector(w),
                         frames_to_send=[LLMContextFrame(context=context)]))
    content = context.get_messages()[0]["content"]
    assert "[Your own battery" in content and "55 percent" in content
    asyncio.run(run_test(power.BatteryInjector(w),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert context.get_messages()[0]["content"] == content


def test_reads_only_a_fresh_daemon_state(tmp_path):
    c = cfg(state_path=str(tmp_path / "state.json"))
    assert power.read_daemon_state(c, 1000.0) is None     # no daemon ever
    st = battery.EngineState(soc=0.42, last_ts=1000.0,
                             last_sample=battery.Sample(1000.0, 13.0, -0.4))
    battery.save_state(c, st)
    import time
    s = power.read_daemon_state(c, time.time())
    assert s.available and s.percent == 42.0
    assert power.read_daemon_state(c, time.time() + 120) is None   # daemon stopped


def test_how_are_you_gets_the_real_state():
    """ "How are you doing" had no note and Qwen said "Battery's at 87%" (it was 15 %)."""
    from mowca.power import asks_how_mowca_is, mentions_battery

    for q in ("How are you doing", "how are you?", "How's it going?", "Are you OK?",
              "Jak się masz?", "How is stuff?", "How's stuff going?", "How are things?",
              "Everything okay over there?", "All good?", "What's up, Mowca?", "Co słychać?",
              "Jak tam?"):
        assert asks_how_mowca_is(q), q
    for q in ("How are the machines?", "Tell me a joke", "How is it in Tokyo?",
              "How is the weather?", "How are the Irish doing in the match?",
              "How are things in Cork?", "How is everything at the farm?"):
        assert not asks_how_mowca_is(q) and not mentions_battery(q), q


def test_an_invented_figure_is_named_as_a_slip_to_take_back():
    """ "How is stuff?" → "Battery at 87%, charging" (no reading was given); "Is the
    battery really at this %?" got the reading — 100 percent, fully charged — and Qwen
    still said "87%, not fully charged"."""
    from mowca.power import earlier_figure

    messages = [{"role": "user", "content": STAMP + "How is stuff?"},
                {"role": "assistant", "content": "Battery at 87%, charging. All smooth."},
                {"role": "user", "content": STAMP + "Is the battery really at this %?"}]
    assert earlier_figure(messages, 100.0) == 87
    assert earlier_figure(messages, 87.4) is None          # it agrees with the reading
    assert earlier_figure(messages, None) is None
    assert earlier_figure(messages[:1], 100.0) is None     # nothing said before
    said_none = [messages[0], {"role": "assistant", "content": "Fine, thanks."}, messages[2]]
    assert earlier_figure(said_none, 100.0) is None
    only_older = [*messages[:2], {"role": "user", "content": STAMP + "ok"},
                  {"role": "assistant", "content": "Yes."}, messages[2]]
    assert earlier_figure(only_older, 100.0) is None       # only the last reply counts

    w, _ = watch_with(Feed(status(100, 0.0, state="full", v_bus=13.7)))
    context = LLMContext(messages=messages)
    asyncio.run(run_test(power.BatteryInjector(w),
                         frames_to_send=[LLMContextFrame(context=context)]))
    content = context.get_messages()[-1]["content"]
    assert "100 percent, fully charged" in content
    assert "You said '87%' before — that was not a reading" in content
    assert "the only true figure, whatever was said earlier" in content


def test_a_counter_that_ran_out_early_claims_no_time_and_keeps_the_warning():
    """the counter said "2 percent, about three minutes left" — the 8 Ah
    pack gave more than 8 Ah and ran for hours at 12.6 V."""
    feed = Feed(status(0, -0.4, v_bus=12.65))
    w, _ = watch_with(feed)
    w.poll()
    line = w.digest()
    assert line.startswith("nearly empty — the charge counter shows 0 percent, but the "
                           "voltage (12.7 V under load) is still above the 11.9 V cutoff")
    assert "until it must switch off" not in line and "minutes" not in line
    assert [k for k, _ in w.unannounced(0)] == ["battery/low"]  # low, not "almost empty"
    w.mark_announced(["battery/low"])
    feed.now = status(0, -0.4, v_bus=11.85, shutdown_due=True)  # the real empty point
    (line,) = tell(w)
    assert "almost empty" in line and "switch off soon" in line


def test_time_left_from_the_draw_over_minutes_not_this_moment():
    """8 W then 7 W: "13 hours 15 minutes", then "14 hours 21 minutes" 14 s later.
    """
    def hours_at(amps):
        return power._minutes(max(0.0, 0.97 - power.BatteryWatch(cfg()).cfg["soc_floor"])
                              * 8.0 / amps * 3600)

    feed = Feed(status(97, -0.62))
    w, now = watch_with(feed)
    w.poll()
    now[0] += 14
    feed.now = status(97, -0.53)
    w.poll()
    assert w._left() == hours_at(0.575)            # the two averaged, not the moment's
    now[0] += power.AVERAGE_S + 1
    w.poll()                                       # the old draw gone: this one's
    assert w._left() == hours_at(0.53)
