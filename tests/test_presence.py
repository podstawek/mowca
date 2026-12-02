"""Presence: tracker logic, fail-open monitor, audio gate — plus the real sensor
when it is on the bus (the hardware test skips everywhere else)."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from pathlib import Path

import pytest
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InputAudioRawFrame,
    TextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.tests.utils import run_test

from mowca import presence

TICK = 0.06  # one reading per 60 ms, like the real sensor


def feed(tracker, readings, start=0.0):
    """readings: [(seconds, metres | None)] -> [(ts, event)] for every non-None event."""
    ts, events = start, []
    for secs, metres in readings:
        for _ in range(round(secs / TICK)):
            ts += TICK
            if event := tracker.update(ts, metres):
                events.append((round(ts, 2), event))
    return events


# ------------------------------------------------------------------ tracker ----


def test_arrives_after_enter_s_and_leaves_after_leave_s():
    t = presence.PresenceTracker(presence.TrackerParams(enter_s=0.4, leave_s=5.0))
    events = feed(t, [(2.0, None), (3.0, 1.2), (4.0, None), (2.0, None)])
    assert [e for _, e in events] == ["arrived", "left"]
    arrived, left = (ts for ts, _ in events)
    assert 2.4 <= arrived <= 2.6  # 2 s of nothing, then 0.4 s in range
    assert 9.9 <= left <= 10.2  # out of range at 5.0 s, gone 5 s later


def test_brief_pass_by_is_not_an_arrival():
    t = presence.PresenceTracker(presence.TrackerParams(enter_s=0.4))
    assert feed(t, [(1.0, None), (0.2, 1.5), (1.0, None)]) == []


def test_default_range_is_three_metres():
    assert presence.TrackerParams().distance_m == 3.0
    t = presence.PresenceTracker()
    assert feed(t, [(2.0, None), (1.0, 3.4)]) == []  # open room, then beyond range: nobody
    events = feed(presence.PresenceTracker(), [(2.0, None), (1.0, 2.9)])  # just inside
    assert [e for _, e in events] == ["arrived"]


def test_wall_inside_range_is_background_not_a_person():
    t = presence.PresenceTracker()
    assert feed(t, [(60.0, 2.5)]) == []  # a wall at 2.5 m, for a minute
    assert t.background == pytest.approx(2.5)
    events = feed(t, [(2.0, 1.4)], start=60.0)  # someone steps in front of it
    assert [e for _, e in events] == ["arrived"]


def test_person_standing_still_does_not_become_background():
    t = presence.PresenceTracker(presence.TrackerParams(leave_s=5.0))
    feed(t, [(10.0, 3.8), (600.0, 1.0)])  # open room, then someone stays 10 minutes
    assert t.present and t.background == pytest.approx(3.8)


def test_background_creeps_inward_while_nobody_is_there():
    t = presence.PresenceTracker(presence.TrackerParams(adapt_s=120.0, distance_m=4.0))
    feed(t, [(10.0, 3.8), (600.0, 3.6)])  # something settles 20 cm nearer (within margin)
    assert not t.present and t.background == pytest.approx(3.6, abs=0.01)


def test_someone_there_at_startup_counts_once_they_step_away_and_back():
    t = presence.PresenceTracker(presence.TrackerParams(leave_s=5.0))
    assert feed(t, [(5.0, 1.0)]) == []  # at startup they are indistinguishable from a wall
    assert feed(t, [(6.0, None)], start=5.0) == []  # they walk off: the room opens up
    assert t.background is None
    events = feed(t, [(2.0, 1.2)], start=11.0)  # and come back
    assert [e for _, e in events] == ["arrived"]


def test_dropouts_keep_the_background_but_a_long_empty_stretch_clears_it():
    t = presence.PresenceTracker()
    assert feed(t, [(30.0, 2.5), (2.0, None), (1.0, 2.5)]) == []
    assert t.background == pytest.approx(2.5)  # a 2 s dropout on the wall changes nothing
    assert feed(t, [(10.0, None)], start=33.0) == []  # nothing in range for 10 s
    assert t.background is None  # the room is open (the "wall" was something that left)


# ------------------------------------------------------------------ session ----


def test_session_waits_for_the_conversation_to_go_quiet():
    session = presence.Session(quiet_s=60.0)
    assert session.step("arrived", quiet_for=0.0) == "start"
    assert session.step("left", quiet_for=5.0) is None  # out of view, but talking
    assert session.leaving
    assert session.step(None, quiet_for=30.0) is None
    assert session.step(None, quiet_for=60.0) == "end"  # gone AND quiet 60 s
    assert not session.active


def test_session_ends_at_leave_s_when_already_quiet():
    session = presence.Session(quiet_s=60.0)
    session.step("arrived", quiet_for=0.0)
    assert session.step("left", quiet_for=120.0) == "end"  # walked off silently long ago


def test_returning_mid_session_continues_without_a_new_start():
    session = presence.Session(quiet_s=60.0)
    session.step("arrived", quiet_for=0.0)
    session.step("left", quiet_for=10.0)
    assert session.step("arrived", quiet_for=20.0) is None  # no second greeting
    assert session.active and not session.leaving
    assert session.step(None, quiet_for=999.0) is None  # present again: never ends


def test_conversation_activity_counts_both_sides_and_speaking_now_is_zero():
    now = [100.0]
    activity = presence.ConversationActivity(clock=lambda: now[0])
    assert activity.quiet_for() == float("inf")  # nobody has spoken yet
    activity.observe(UserStartedSpeakingFrame())
    now[0] = 130.0
    assert activity.quiet_for() == 0.0  # still speaking
    activity.observe(UserStoppedSpeakingFrame())
    activity.observe(BotStartedSpeakingFrame())
    now[0] = 140.0
    assert activity.quiet_for() == 0.0  # Mowca speaking counts too
    activity.observe(BotStoppedSpeakingFrame())
    now[0] = 155.0
    assert activity.quiet_for() == pytest.approx(15.0)


# ------------------------------------------------------------------ monitor ----


class FailingSensor(presence.PresenceSensor):
    def start(self):
        pass

    def read(self):
        raise presence.SensorError("bus error")

    def close(self):
        pass


def test_monitor_fails_open_so_mowca_keeps_listening():
    calls, logs = [], []

    async def arrived():
        calls.append("arrived")

    async def left():
        calls.append("left")

    monitor = presence.PresenceMonitor(FailingSensor(), presence.PresenceTracker(), arrived, left,
                                       log=logs.append)
    monitor.retry_s = 0
    asyncio.run(monitor.run())
    assert monitor.failed and calls == ["arrived"]
    assert any("FAILED OPEN" in line for line in logs)


def test_monitor_reports_arrival_from_the_sensor():
    readings = iter([None] * 3 + [1.0] * 20)

    class Scripted(FailingSensor):
        def read(self):
            try:
                return next(readings)
            except StopIteration:
                raise presence.SensorError("script over") from None

    calls = []

    async def arrived():
        calls.append("arrived")

    async def left():
        calls.append("left")

    tracker = presence.PresenceTracker(presence.TrackerParams(enter_s=0.0))
    monitor = presence.PresenceMonitor(Scripted(), tracker, arrived, left, log=lambda _: None)
    monitor.retry_s = 0
    asyncio.run(monitor.run())
    assert calls[0] == "arrived"


def test_monitor_fails_open_when_a_reading_stalls():
    class Stalled(FailingSensor):  # the driver's C loop waiting forever
        def read(self):
            threading.Event().wait()

    calls, logs = [], []

    async def arrived():
        calls.append("arrived")

    async def left():
        calls.append("left")

    monitor = presence.PresenceMonitor(Stalled(), presence.PresenceTracker(), arrived, left,
                                       log=logs.append)
    monitor.stall_s = 0.2
    started = time.monotonic()
    asyncio.run(monitor.run())  # returns although the reading thread never does
    assert calls == ["arrived"] and time.monotonic() - started < 2
    assert any("stalled" in line for line in logs)


def test_monitor_keeps_the_session_while_the_conversation_goes_on():
    readings = iter([None] * 2 + [1.0] * 12 + [None] * 40)  # arrive, then out of view

    class Scripted(FailingSensor):
        def read(self):
            time.sleep(0.005)
            try:
                return next(readings)
            except StopIteration:
                raise presence.SensorError("script over") from None

    calls, notes, quiet = [], [], [0.0]  # the conversation is still going

    async def arrived():
        calls.append("start")

    async def left():
        calls.append("end")

    tracker = presence.PresenceTracker(presence.TrackerParams(enter_s=0.0, leave_s=0.0,
                                                              startup_s=0.0))
    monitor = presence.PresenceMonitor(Scripted(), tracker, arrived, left,
                                       session=presence.Session(quiet_s=60.0),
                                       quiet_for=lambda: quiet[0], log=lambda _: None,
                                       note=notes.append)
    monitor.retry_s = 0
    asyncio.run(monitor.run())  # ends when the scripted readings run out (fail-open)
    assert calls == ["start"]  # out of view, but not quiet: no end
    assert any("out of view" in note for note in notes)


def test_sim_sensor_walks_up_and_away():
    clock = iter([0.0, 5.0, 16.0, 30.0]).__next__
    sim = presence.SimSensor(period_s=0, clock=clock)
    sim.start()
    assert [sim.read(), sim.read(), sim.read()] == [3.5, None, 1.1]


# --------------------------------------------------------------- gate, greeting ----


def _audio():
    return InputAudioRawFrame(audio=b"\0\0" * 160, sample_rate=16000, num_channels=1)


def test_gate_drops_mic_audio_only_while_closed():
    down, _ = asyncio.run(run_test(presence.PresenceGate(open_=False),
                                   frames_to_send=[_audio(), TextFrame("hi")]))
    assert [type(f) for f in down] == [TextFrame]
    down, _ = asyncio.run(run_test(presence.PresenceGate(open_=True),
                                   frames_to_send=[_audio(), TextFrame("hi")]))
    assert [type(f) for f in down] == [InputAudioRawFrame, TextFrame]


def test_the_name_is_heard_with_nobody_in_view():
    """"are you still thinking?" from behind its back went unheard. With the
    address gate on, nothing is dropped — that gate wants the name while nobody is here."""
    down, _ = asyncio.run(run_test(presence.PresenceGate(open_=False, names=True),
                                   frames_to_send=[_audio(), TextFrame("hi")]))
    assert [type(f) for f in down] == [InputAudioRawFrame, TextFrame]


def test_greeting_prompt_is_an_instruction_not_a_canned_line():
    text = presence.greeting_prompt(time.strptime("2026-09-27 07:30", "%Y-%m-%d %H:%M"))
    assert "Sunday 07:30" in text and "Vary it" in text and "time of day" in text


def test_the_opener_starts_a_conversation_a_different_way_each_time():
    """Ten evening greetings out of ten were the rain; then 19 openers of
    24 began "Someone's near" — so the code picks how it begins and what it asks."""
    import random

    rng, seen, last = random.Random(1), set(), None
    for _ in range(60):
        text = presence.opener_prompt(time.strptime("2026-10-22 19:40", "%Y-%m-%d %H:%M"), rng)
        way = (next(w for w in presence.NOTICING if w in text),
               next(a for a in presence.OPENERS if a in text))
        assert last is None or (way[0] != last[0] and way[1] != last[1])
        seen.add(way)
        last = way
        assert "Thursday, evening" in text and "19:40" not in text
        assert "don't report the weather or any news" in text
        assert f"{presence.OPENER_WORDS} words at most" in text
    assert {w for w, _ in seen} == set(presence.NOTICING)
    assert {a for _, a in seen} == set(presence.OPENERS)
    shown = sum(presence.opener_weather(rng) for _ in range(1000))
    assert 150 < shown < 350                                      # about one in four


def test_null_backend_means_no_sensor():
    assert presence.open_sensor({"backend": "null"}) is None
    with pytest.raises(presence.SensorError, match="unknown"):
        presence.open_sensor({"backend": "sonar"})


# ---------------------------------------------------------------- hardware ----


def _sensor_on_bus() -> bool:
    if not Path("/dev/i2c-1").exists():
        return False
    try:
        return presence.VL53L1XSensor(xshut_gpio=None).identify() == presence.VL53L1X_ID
    except presence.SensorError:
        return False


@pytest.mark.skipif(not _sensor_on_bus(), reason="no VL53L1X on I2C bus 1")
def test_hardware_vl53l1x_self_test(capsys):
    """The real sensor: identity, XSHUT off/on, ranging, GPIO1 pulses."""
    assert presence._check({}) == 0, capsys.readouterr().out


def test_activity_drops_a_start_whose_stop_never_came():
    from pipecat.frames.frames import UserStartedSpeakingFrame
    now = [100.0]
    logs = []
    activity = presence.ConversationActivity(clock=lambda: now[0], log=logs.append)
    activity.observe(UserStartedSpeakingFrame())
    now[0] += 30
    assert activity.quiet_for() == 0.0 and activity.speaking() == "user"
    now[0] += 31
    assert activity.quiet_for() == 0.0 and activity.speaking() == ""   # reset now...
    now[0] += 5
    assert activity.quiet_for() == 5.0                                 # ...quiet from here
    assert "no stop" in logs[0]


def test_a_stalled_sensor_is_opened_again_and_presence_comes_back():
    """12 stalls in three weeks, presence off until a restart each time."""
    class Stalled(FailingSensor):
        def read(self):
            threading.Event().wait()

    readings = iter([None] * 50)

    class Fresh(FailingSensor):
        def read(self):
            time.sleep(0.005)
            try:
                return next(readings)
            except StopIteration:
                threading.Event().wait()                # then stall again, for good

    opened = []

    def reopen():
        opened.append(1)
        if len(opened) == 1:
            raise presence.SensorError("no sensor answering")   # the first try fails
        return Fresh()

    calls, logs, notes = [], [], []

    async def arrived():
        calls.append("arrived")

    async def left():
        calls.append("left")

    monitor = presence.PresenceMonitor(Stalled(), presence.PresenceTracker(), arrived, left,
                                       log=logs.append, note=notes.append, reopen=reopen)
    monitor.stall_s, monitor.recover_s = 0.2, 0.05

    async def go():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(monitor.run(), 1.5)
    asyncio.run(go())
    assert calls[0] == "arrived" and len(opened) >= 2
    assert any("still not answering" in line for line in logs)
    assert any("sensor back" in line for line in notes)


def test_a_reopen_that_hangs_is_given_up():
    async def go():
        return await presence.PresenceMonitor._in_thread(
            lambda: threading.Event().wait(), 0.1)
    with pytest.raises(presence.SensorError, match="hung"):
        asyncio.run(go())
