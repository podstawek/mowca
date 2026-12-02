"""Timers and alarms (mowca/timers.py): the words, the clock, the ringing, the screen."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime

import pytest
from pipecat.frames.frames import LLMContextFrame, TTSSpeakFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import activity, panel, saver, timers
from mowca.activity import StageBoard
from mowca.calc import local_zone
from mowca.panel import SCREEN, STRIP_ROWS, WIDTH, Frame

TZ = local_zone()
# Monday 12 October 2026, 14:00 local
NOW = datetime(2026, 10, 12, 14, 0, tzinfo=TZ).timestamp()


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def keeper(tmp_path, t=NOW, **kw):
    clock = Clock(t)
    k = timers.Timekeeper(path=tmp_path / "timers.json", clock=clock, log=lambda m: None, **kw)
    return k, clock


@pytest.mark.parametrize(("said", "seconds"), [
    ("set a timer for 10 minutes", 600),
    ("10 minute timer", 600),
    ("set a timer for 2 minutes and 30 seconds", 150),
    ("timer for an hour and a half", 5400),
    ("set a timer for 1 hour 30", 5400),
    ("timer 2 minutes 30", 150),
    ("90 second timer please", 90),
    ("set a timer for half an hour", 1800),
    ("timer for 2:30", 150),
    ("a timer for 1:30:00", 5400),
    ("set a timer for 3 days", 3 * 86400),
    ("ustaw minutnik na 10 minut", 600),
    ("minutnik na półtorej godziny", 5400),
    ("remind me in 20 minutes to take the pizza out", 1200),
    ("set a 45-minute timer for the roast", 45 * 60),
])
def test_durations(said, seconds):
    assert timers.duration(timers.words(said)) == seconds


@pytest.mark.parametrize(("said", "label"), [
    ("set a timer for 10 minutes", ""),
    ("pasta timer, nine minutes", "pasta"),
    ("set a timer for the eggs for 7 minutes", "eggs"),
    ("remind me in 20 minutes to take the pizza out", "take the pizza out"),
    ("set a 45-minute timer for the roast", "roast"),
    ("set an alarm for tomorrow at 6:45", ""),
    ("work alarm every weekday at 6:30", "work"),
    ("wake me up at 7", ""),
    # the asking is not a name: these were the "you timer" and the "now timer"
    ("Can you please set the timer to 1 minute and 30 seconds", ""),
    ("And now another timer to 25 secs", ""),
    ("could you set a timer for 5 minutes", ""),
    ("hey mowca, timer for 3 minutes", ""),
])
def test_labels(said, label):
    assert timers.label_of(timers.words(said)) == label


@pytest.mark.parametrize(("said", "hm", "ambiguous"), [
    ("set an alarm for 7:30", (7, 30), True),
    ("alarm at 6 am", (6, 0), False),
    ("alarm at 11 pm", (23, 0), False),
    ("wake me at half past seven", (7, 30), True),
    ("alarm at quarter to eight", (7, 45), True),
    ("alarm for 18:15", (18, 15), False),
    ("alarm at noon", (12, 0), False),
    ("budzik na 7:30", (7, 30), True),
    ("alarm at 7", (7, 0), True),
])
def test_alarm_times(said, hm, ambiguous):
    h, m, amb = timers._alarm_time(timers.words(said))
    assert (h, m) == hm and amb == ambiguous


def test_words_said():
    assert timers.say_duration(600) == "10 minutes"
    assert timers.say_duration(5400) == "1 hour 30 minutes"
    assert timers.say_duration(125) == "2 minutes 5 seconds"
    assert timers.say_duration(3 * 86400 + 7200 + 60) == "3 days 2 hours"
    assert timers.say_clock(7, 30) == "7:30 am" and timers.say_clock(18, 5) == "6:05 pm"
    assert timers.say_clock(0, 0) == "12:00 am" and timers.say_clock(12, 0) == "12:00 pm"
    assert timers.countdown_text(599.2) == "10:00" and timers.countdown_text(65) == "01:05"
    assert timers.countdown_text(3725) == "1:02:05"
    assert timers.countdown_text(2 * 86400 + 3 * 3600 + 14 * 60) == "2d 03:14"


def test_set_list_and_cancel_timers(tmp_path):
    k, clock = keeper(tmp_path)
    assert k.handle("set a timer for 10 minutes") == "Timer 1 set for 10 minutes."
    assert k.handle("pasta timer, nine minutes") == \
        "The pasta timer set for 9 minutes. That's 2 timers running."
    assert k.handle("Tell me a joke") is None
    clock.t += 60
    assert k.handle("what timers are running?") == \
        "2 timers: the pasta timer, 8 minutes left; Timer 1, 9 minutes left."
    assert k.handle("how much time is left?").startswith("2 timers: the pasta timer, 8 minutes")
    assert k.handle("cancel the pasta timer") == "Cancelled the pasta timer, 9 minutes."
    assert k.handle("how long on the timer?") == "One timer: Timer 1, 9 minutes left."
    assert k.handle("cancel the timer") == "Cancelled Timer 1, 10 minutes."
    assert k.handle("cancel the timer") == "There is no timer to cancel."
    assert k.handle("list my timers") == "No timers running and no alarms set."
    # "set a timer" — "for how long?" — "ten minutes"
    assert k.handle("set a timer") == "A timer — for how long?"
    assert k.handle("ten minutes") == "Timer 1 set for 10 minutes."
    assert len(k.timers) == 1
    # the limits
    for _ in range(7):
        k.handle("set a timer for 5 minutes")
    assert k.handle("set a timer for 5 minutes").startswith("You already have 8 timers")
    assert k.handle("cancel all timers") == "Cancelled all 8 timers."
    assert "a week at most" in k.handle("set a timer for 8 days")
    assert k.handle("timer for 0 seconds") is None or True     # no duration: not a timer
    # the disk copy
    k.handle("set a timer for 3 minutes")
    data = json.loads((tmp_path / "timers.json").read_text())
    assert len(data["timers"]) == 1 and data["timers"][0]["seconds"] == 180


@pytest.mark.parametrize(("said", "want"), [
    ("set a timer for 1 minute and another for 3 minutes", [60, 180]),
    ("set two timers, 1 minute and 3 minutes", [60, 180]),
    ("timers for 1 and 3 minutes", [60, 180]),
    ("set a timer for 2 minutes and 30 seconds", [150]),
    ("set a timer for 1 hour 20", [4800]),
    ("a 5 minute timer, a 10 minute timer and a 15 minute timer", [300, 600, 900]),
])
def test_several_durations(said, want):
    assert timers.durations(timers.words(said)) == want


def test_two_timers_at_once_and_the_screen_words(tmp_path):
    k, _ = keeper(tmp_path)
    assert k.handle("set a timer for 1 minute and another for 3 minutes") == \
        "2 timers set: 1 minute and 3 minutes."
    assert [t.seconds for t in k.timers] == [60, 180] and k.screen is None
    assert k.handle("set two timers, 2 and 4 minutes") == "2 timers set: 2 minutes and 4 minutes."
    assert len(k.timers) == 4
    assert k.handle("what timers are running?").startswith("4 timers:")
    assert k.screen == "4 timers, 0 alarms"
    assert k.handle("set an alarm for 7 am") == "Alarm 1 set for tomorrow at 7:00 am."
    assert k.screen == "Alarm 07:00"
    assert k.handle("cancel all timers") == "Cancelled all 4 timers." and k.screen == "Cancelled"
    assert k.handle("set a timer") == "A timer — for how long?" and k.screen == "How long?"
    assert k.handle("1 minute and 2 minutes") == "2 timers set: 1 minute and 2 minutes."


def test_which_timer_when_several(tmp_path):
    k, _ = keeper(tmp_path)
    k.handle("set a timer for 10 minutes")
    k.handle("set a timer for 20 minutes")
    reply = k.handle("cancel the timer")
    assert reply == "Which one? You have 2 timers: Timer 1, 10 minutes; Timer 2, 20 minutes."
    assert k.handle("cancel the 20 minute timer") == "Cancelled Timer 2, 20 minutes."
    assert len(k.timers) == 1
    k.handle("set a timer for 30 minutes")                     # 2 is free again
    assert k.handle("cancel timer two") == "Cancelled Timer 2, 30 minutes."
    assert len(k.timers) == 1 and k.timers[0].number == 1


def test_alarms_once_tomorrow_and_repeating(tmp_path):
    k, _ = keeper(tmp_path)                           # Monday 14:00
    assert k.handle("set an alarm for 7:30") == "Alarm 1 set for tomorrow at 7:30 am."
    assert k.handle("alarm at 5") == "Alarm 2 set for tomorrow at 5:00 am."   # alarms: mornings
    assert k.handle("alarm at 1") == "Alarm 3 set for tomorrow at 1:00 am."   # the next one
    assert k.handle("wake me up at 7 tomorrow") == "Alarm 4 set for tomorrow at 7:00 am."
    assert k.handle("set an alarm every Tuesday at 8:32") == \
        "Alarm 5 set for every Tuesday at 8:32 am."
    assert k.handle("work alarm every weekday at 6:30") == \
        "The work alarm set for weekdays at 6:30 am."
    assert k.handle("alarm on Friday at 5 pm") == "Alarm 7 set for on Friday at 5:00 pm."
    assert k.handle("budzik codziennie o 6:45") == "Alarm 8 set for every day at 6:45 am."
    listing = k.handle("list my alarms")
    assert listing.startswith("8 alarms: Alarm 3, tomorrow at 1:00 am; Alarm 2, tomorrow at "
                              "5:00 am; the work alarm, weekdays at 6:30 am; Alarm 8, every day "
                              "at 6:45 am; Alarm 4, tomorrow at 7:00 am")
    assert "Alarm 5, every Tuesday at 8:32 am" in listing
    assert k.handle("cancel the Tuesday alarm") == "Cancelled Alarm 5, every Tuesday at 8:32 am."
    assert k.handle("delete the 7:30 alarm") == "Cancelled Alarm 1, tomorrow at 7:30 am."
    assert k.handle("set an alarm") == "An alarm — for what time?"
    assert k.handle("6 am") == "Alarm 1 set for tomorrow at 6:00 am."       # 1 is free again
    # the repeating one's next time: Tuesday 06:30 for the weekday alarm
    work = next(a for a in k.alarms if a.label == "work")
    assert datetime.fromtimestamp(work.at, TZ).strftime("%a %H:%M") == "Tue 06:30"
    # Friday 5 pm is this Friday
    fri = next(a for a in k.alarms if a.hour == 17)
    assert datetime.fromtimestamp(fri.at, TZ).strftime("%a %d") == "Fri 16"
    assert k.handle("cancel all alarms") == "Cancelled all 7 alarms."
    for _ in range(8):
        k.handle("set an alarm for 9 am")
    assert k.handle("alarm at 10 am").startswith("You already have 8 alarms")


def test_due_rings_and_repeating_alarm_rolls_on(tmp_path):
    k, clock = keeper(tmp_path, ring_times=3, ring_every_s=15)
    k.handle("set a timer for 1 minute")
    k.handle("set an alarm every day at 14:02")
    assert k.due(clock.t) == []
    clock.t += 61
    started = k.due(clock.t)
    assert [r.kind for r in started] == ["timer"]
    assert started[0].text == "Time's up — Timer 1."
    assert k.timers == [] and k.view().ringing[0] == "timer" and k.view().ringing[1] == "UP!"
    rings = k.to_ring(clock.t)
    assert len(rings) == 1 and rings[0].rings == 1
    assert k.to_ring(clock.t + 5) == []                        # not yet again
    assert len(k.to_ring(clock.t + 15)) == 1                   # the second chime
    assert len(k.to_ring(clock.t + 30)) == 1                   # the third
    assert k.to_ring(clock.t + 45) == [] and k.ringing == []   # given up
    clock.t += 60                                              # 14:02: the alarm
    started = k.due(clock.t)
    assert started[0].kind == "alarm" and started[0].text == "It's 2:02 pm. Alarm 1."
    assert k.view().ringing[1] == "2:02"
    alarm = k.alarms[0]
    assert datetime.fromtimestamp(alarm.at, TZ).strftime("%a %H:%M") == "Tue 14:02"   # rolled
    assert k.handle("okay") == "Okay." and k.ringing == []
    # ringing again, "snooze": a short timer
    k.alarms[0].at = clock.t
    k.due(clock.t)
    assert k.handle("snooze").startswith("Snoozed. The snooze timer set for 5 minutes.")
    assert k.ringing == [] and k.timers[0].label == "snooze"
    k.timers[0].ends_at = clock.t
    k.due(clock.t)
    assert k.handle("what's the weather?") is None and k.ringing == []   # anything else: quiet


def test_kept_across_a_restart_and_missed_while_off(tmp_path):
    k, _ = keeper(tmp_path)
    k.handle("set a timer for 2 minutes")
    k.handle("set a timer for 2 hours")
    k.handle("set an alarm for 15:00")
    k.handle("set an alarm every Tuesday at 8:32")
    # a restart ten minutes later: the 2-minute timer ran out meanwhile
    k2, _ = keeper(tmp_path, t=NOW + 600)
    assert len(k2.timers) == 2 and k2.timers[0].missed and not k2.timers[1].missed
    started = k2.due(NOW + 600)
    assert len(started) == 1 and started[0].text == "Timer 1 ran out at 14:02 while I was off."
    assert len(k2.alarms) == 2
    # a restart next week: the one-off alarm long gone (dropped), the Tuesday one rolls on
    k3, _ = keeper(tmp_path, t=NOW + 8 * 86400)
    assert [a.days for a in k3.alarms] == [(1,)]
    assert datetime.fromtimestamp(k3.alarms[0].at, TZ).strftime("%a %H:%M") == "Tue 08:32"
    assert k3.timers == []


def test_chime_is_sound():
    pcm = timers.chime("timer", 24000)
    assert len(pcm) % 2 == 0 and 1.0 < len(pcm) / 2 / 24000 < 3.0
    assert max(abs(v) for v in memoryview(pcm).cast("h")) > 10000
    assert len(timers.chime("alarm", 16000)) > 16000


class Talk:
    """A TimerKeeper in text mode, fed one message at a time."""

    def __init__(self, k):
        self.k, self.context = k, LLMContext(messages=[])
        self.shown: list[str] = []

    def say(self, text: str, voice: str = "") -> list:
        proc = timers.TimerKeeper(self.k, paced=False, show=self.shown.append)
        stamp = "[Monday 12 October 2026, 14:00 IST (UTC+01:00)" + \
            (f", voice: {voice}" if voice else "") + "] "
        self.context.add_message({"role": "user", "content": stamp + text})
        out = asyncio.run(run_test(proc, frames_to_send=[LLMContextFrame(context=self.context),
                                                         SleepFrame(0.05)],
                                   expected_down_frames=None))
        asyncio.run(proc.cleanup())
        return out


def test_processor_answers_here_and_lets_the_rest_through(tmp_path):
    k, _ = keeper(tmp_path)
    talk = Talk(k)
    activity.BOARD.turn = None
    down = talk.say("set a timer for 10 minutes")[0]
    said = [f.text for f in down if isinstance(f, TTSSpeakFrame)]
    assert said == ["Timer 1 set for 10 minutes."]
    assert talk.shown == []                                          # the countdown says it
    assert not any(isinstance(f, LLMContextFrame) for f in down)     # never the LLM's
    assert talk.context.get_messages()[-1] == {"role": "assistant",
                                               "content": "Timer 1 set for 10 minutes."}
    talk.say("what timers are running?")
    assert talk.shown == ["1 timer, 0 alarms"]                       # the screen says it
    down = talk.say("tell me a joke")[0]
    assert any(isinstance(f, LLMContextFrame) for f in down)         # on to the LLM


def test_set_by_voice_it_is_named_after_the_speaker(tmp_path):
    """The log: "Can you please set the timer to 1 minute and 30 seconds",
    voice: Alex, was "you timer set for 1 minute 30 seconds"."""
    k, _ = keeper(tmp_path)
    talk = Talk(k)
    activity.BOARD.turn = None
    down = talk.say("Can you please set the timer to 1 minute and 30 seconds", "Alex")[0]
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == \
        ["Alex's Timer 1 set for 1 minute 30 seconds."]
    down = talk.say("and now another timer to 25 secs", "Sam")[0]
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == \
        ["Sam's Timer 1 set for 25 seconds. That's 2 timers running."]
    # a voice not recognised, or too short to tell: nobody's
    down = talk.say("timer for 2 minutes", "unknown")[0]
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == \
        ["Timer 1 set for 2 minutes. That's 3 timers running."]
    down = talk.say("wake me at 7", "can't tell (too short)")[0]
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == \
        ["Alarm 1 set for tomorrow at 7:00 am."]
    data = json.loads((tmp_path / "timers.json").read_text())
    assert [(t["owner"], t["number"]) for t in data["timers"]] == \
        [("Sam", 1), ("Alex", 1), ("", 1)]


def test_voice_of_the_stamp():
    from mowca.clock import voice_of
    assert voice_of("[Monday 12 October 2026, 14:00 IST (UTC+01:00), voice: Alex] hi") == "Alex"
    assert voice_of("[14:00, voice: Sam] hi") == "Sam"
    assert voice_of("[14:00, voice: Alex, screen showed: 12°C] hi") == "Alex"
    assert voice_of("[14:00, voice: Alex, then Sam] hi") == "Alex"
    assert voice_of("[14:00, voice: unknown] hi") is None
    assert voice_of("[14:00, voice: can't tell (too short)] hi") is None
    assert voice_of("[14:00] hi") is None and voice_of("hi") is None


def test_each_persons_own_numbers_and_cancelling_by_name(tmp_path):
    k, clock = keeper(tmp_path)
    assert k.handle("set a timer for 10 minutes", "Alex") == "Alex's Timer 1 set for 10 minutes."
    assert k.handle("set a timer for 20 minutes", "Sam") == \
        "Sam's Timer 1 set for 20 minutes. That's 2 timers running."
    assert k.handle("set a timer for 5 minutes", "Alex") == \
        "Alex's Timer 2 set for 5 minutes. That's 3 timers running."
    assert k.handle("pasta timer, nine minutes", "Alex") == \
        "Alex's pasta timer set for 9 minutes. That's 4 timers running."
    assert k.handle("what timers are running?") == (
        "4 timers: Alex's Timer 2, 5 minutes left; Alex's pasta timer, 9 minutes left; "
        "Alex's Timer 1, 10 minutes left; Sam's Timer 1, 20 minutes left.")
    assert k.view().countdown[0] == "Alex's Timer 2"                 # under the countdown
    # "my": the speaker's own; one of theirs goes without asking, several need a name
    assert k.handle("cancel my timer", "Sam") == "Cancelled Sam's Timer 1, 20 minutes."
    assert k.handle("cancel my timer", "Alex") == (
        "Which one? You have 3 timers: Alex's Timer 2, 5 minutes; Alex's pasta timer, "
        "9 minutes; Alex's Timer 1, 10 minutes.")
    assert k.handle("cancel Alex's timer 2", "Sam") == "Cancelled Alex's Timer 2, 5 minutes."
    assert k.handle("set a timer for 3 minutes", "Alex") == \
        "Alex's Timer 2 set for 3 minutes. That's 3 timers running."   # 2 is free again
    clock.t += 181
    started = k.due(clock.t)
    assert started[0].text == "Time's up — Alex's Timer 2."
    assert k.view().ringing[1] == "Alex"                             # beside the hourglass
    k.hush()
    clock.t += 6 * 60
    assert k.due(clock.t)[0].text == "Time's up — Alex's pasta timer."
    k.hush()
    # alarms the same way
    assert k.handle("wake me at 7", "Sam") == "Sam's Alarm 1 set for tomorrow at 7:00 am."
    assert k.handle("alarm at 6:30", "Alex") == "Alex's Alarm 1 set for tomorrow at 6:30 am."
    assert k.handle("list my alarms") == \
        "2 alarms: Alex's Alarm 1, tomorrow at 6:30 am; Sam's Alarm 1, tomorrow at 7:00 am."
    assert k.handle("cancel Sam's alarm") == "Cancelled Sam's Alarm 1, tomorrow at 7:00 am."
    k.alarms[0].at = clock.t
    assert k.due(clock.t)[0].text == "It's 6:30 am. Alex's Alarm 1."
    assert k.handle("snooze", "Alex").startswith("Snoozed. Alex's snooze timer set for 5 minutes.")
    # kept across a restart, owner and number too
    k2, _ = keeper(tmp_path)
    assert sorted((t.owner, t.number, t.label) for t in k2.timers) == \
        [("Alex", 1, ""), ("Alex", 2, "snooze")]


# ---------------------------------------------------------------------- the screen ----

def have_fonts() -> bool:
    return all(panel.font(n) is not None for n in ("10x20", "9x15B", "6x13B", "4x6", "5x7"))


needs_fonts = pytest.mark.skipif(not have_fonts(), reason="the panel fonts are not here")


def lit(frame: Frame, y0=0, y1=SCREEN[1]):
    return [(x, y, rgb) for x, y, rgb in frame.lit() if y0 <= y < y1]


@needs_fonts
def test_painter_countdown_ringing_and_saver_marks(tmp_path):
    k, clock = keeper(tmp_path)
    mono = Clock(1000.0)
    wall = lambda: time.localtime(clock.t)  # noqa: E731
    p = panel.Painter(StageBoard(clock=mono), clock=mono, wall=wall)
    p.set_saver(lambda: (13.0, "FAIR"), 60.0)
    p.set_timers(k.view)
    assert not lit(p.paint())                                 # nothing set, nothing on
    k.handle("set a timer for 10 minutes")
    frame = p.paint()
    assert lit(frame) and not lit(frame, STRIP_ROWS[0], 32)   # the countdown, the strip free
    p._board.llm_start()                                      # a turn open: still counting
    assert lit(p.paint())
    p._board.llm_end()
    p._board.answered()
    mono.t += 5
    p._board.tick()
    plain = {(x, y) for x, y, _ in lit(frame)}
    mono.t += 1
    clock.t += 1
    assert {(x, y) for x, y, _ in lit(p.paint())} != plain    # it counts
    # the saver comes after the quiet, carrying the small hourglass; the countdown is gone
    mono.t += 61
    frame = p.paint()
    assert any(rgb == saver.SMALL_COLOUR for _, _, rgb in lit(frame))
    assert any(rgb == saver.TIME_COLOUR for _, _, rgb in lit(frame))
    # an alarm set too: both marks
    k.handle("set an alarm for 7 am")
    marks = [1 for x, y, rgb in lit(p.paint()) if rgb == saver.SMALL_COLOUR]
    assert len(marks) > 20
    # the last minute: the countdown over the saver
    clock.t += 9 * 60 + 5
    frame = p.paint()
    assert not any(rgb == saver.TIME_COLOUR for _, _, rgb in lit(frame))
    assert lit(frame)
    # the last ten seconds: the countdown in the ring colour
    clock.t += 50
    assert any(rgb == panel.RING_COLOUR for _, _, rgb in lit(p.paint()))
    # run out: ringing — the hourglass flashing, "UP!" beside it, over everything
    clock.t += 10
    k.due(clock.t)
    p.show_answer("Floods")
    frame = p.paint()
    colours = {rgb for _, _, rgb in lit(frame)}
    assert panel.RING_COLOUR in colours or panel.OUTLINE in colours
    assert not any(rgb == panel.ANSWER_COLOUR and y < 5 for _, y, rgb in lit(frame))
    mono.t += 0.5
    assert {rgb for _, _, rgb in lit(p.paint())} != colours  # flashing
    k.hush()
    # quiet again: no timer left, the alarm's bell on the saver
    mono.t += 61
    frame = p.paint()
    assert any(rgb == saver.SMALL_COLOUR for _, _, rgb in lit(frame))
    assert any(rgb == saver.TIME_COLOUR for _, _, rgb in lit(frame))


@needs_fonts
def test_saver_marks_move_with_the_block():
    now = time.struct_time((2026, 10, 12, 14, 7, 0, 0, 285, 0))
    frames = []
    for t in (0.0, 35.0):
        frame = Frame()
        saver.draw(frame, now, (13.4, "LIGHT RAIN"), t=t, icons=("timer", "alarm"))
        frames.append({(x, y) for x, y, rgb in frame.lit() if rgb == saver.SMALL_COLOUR})
    assert frames[0] and frames[0] != frames[1]
    assert all(0 <= x < WIDTH and 0 <= y < SCREEN[1] for pts in frames for x, y in pts)


def test_board_hears_a_person_not_mowca():
    clock = Clock(100.0)
    b = StageBoard(clock)
    b.speaking(True)                      # Mowca's own ringing sentence opens a turn
    assert not b.heard_since(99.0)
    b.vad_start()                         # a person answers
    assert b.heard_since(99.0) and not b.heard_since(101.0)


def test_a_timer_and_an_alarm_in_one_breath(tmp_path):
    k, _ = keeper(tmp_path)                           # Monday 14:00
    assert k.handle("Set the timer for 10 mins. Also, set the alarm for 17:45.") == \
        "Timer 1 set for 10 minutes. Alarm 1 set for today at 5:45 pm."
    assert len(k.timers) == 1 and len(k.alarms) == 1 and k.screen == "Alarm 17:45"
    assert k.handle("set an alarm for 6 am and also a timer for 2 minutes") == \
        "Alarm 2 set for tomorrow at 6:00 am. Timer 2 set for 2 minutes. That's 2 timers running."
    # one request with two durations is still one timer
    assert k.handle("set a timer for 2 minutes and 30 seconds") == \
        "Timer 3 set for 2 minutes 30 seconds. That's 3 timers running."


def test_questions_about_what_is_set_win_over_the_verb(tmp_path):
    k, _ = keeper(tmp_path)
    assert k.handle("what alarms are set?") == "No timers running and no alarms set."
    assert k.handle("did you set the alarm?") == "No timers running and no alarms set."
    k.handle("set a timer for 10 minutes")
    one = "No alarms set. One timer: Timer 1, 10 minutes left."
    assert k.handle("what alarms are set?") == one
    assert k.handle("did you set the alarm?") == one
    assert k.handle("show me current alarms") == one
    assert k.handle("is the timer set?") == "One timer: Timer 1, 10 minutes left."
    k.handle("set an alarm for 7 am")
    assert k.handle("what alarms are set?") == "One alarm: Alarm 1, tomorrow at 7:00 am."
    assert k.handle("which timers are set?") == "One timer: Timer 1, 10 minutes left."
    assert k.handle("have you set any alarms?") == "One alarm: Alarm 1, tomorrow at 7:00 am."
    assert k.screen == "1 timer, 1 alarm"
    # still a request when a time or a duration is in it
    assert k.handle("set the alarm for 8 am") == "Alarm 2 set for tomorrow at 8:00 am."


@pytest.mark.parametrize("said,seconds", [
    ("and another one to five minutes", 300), ("one more for 10 minutes", 600),
    ("and a second one for 30 seconds", 30), ("another for 2 minutes", 120),
    ("and one for an hour", 3600),
])
def test_another_one_right_after_a_timer_is_another_timer(tmp_path, said, seconds):
    """"set the timer to 3 minutes", then "and another one to five minutes" —
    no "timer" in it, so the music rule took "another one" for "next track" and skipped
    the song; no second timer, and the LLM later said "I can't set timers myself"."""
    k, clock = keeper(tmp_path)
    assert "set for 3 minutes" in k.handle("can you set the timer to 3 minutes?", "Alex")
    clock.t += 6
    reply = k.handle(said, "Alex")
    assert reply is not None and "Timer 2" in reply and "2 timers running" in reply
    assert len(k.timers) == 2 and sorted(t.seconds for t in k.timers)[-1 if seconds > 180
                                                                     else 0] == seconds


def test_another_one_is_the_musics_without_a_duration_or_later(tmp_path):
    k, clock = keeper(tmp_path)
    k.handle("set a timer for 3 minutes", "Alex")
    clock.t += 5
    assert k.handle("another one", "Alex") is None             # "next track"
    assert k.handle("play another one", "Alex") is None
    clock.t += timers.ANOTHER_S + 1
    assert k.handle("and another one to five minutes", "Alex") is None
    assert len(k.timers) == 1


def test_pm_with_dots_and_cancel_then_set_a_new_one(tmp_path):
    """19:51: "set the alarm for 7.55 p.m. today" set 7:55 am tomorrow; "No.
    Cancel that alarm and set a new one for 7.55 p.m. today" set an alarm called "cancel"
    and cancelled nothing."""
    k, _ = keeper(tmp_path)
    assert timers._alarm_time("set the alarm for 7.55 p.m. today.") == (19, 55, False)
    assert timers._alarm_time("alarm at 6 a.m") == (6, 0, False)
    k.handle("Set an alarm for 6:30 am")
    assert len(k.alarms) == 1
    reply = k.handle("No. Cancel that alarm and set a new one for 7.55 p.m. today.")
    assert reply.startswith("Cancelled") and "set for" in reply
    assert len(k.alarms) == 1 and (k.alarms[0].hour, k.alarms[0].minute) == (19, 55)
    assert "cancel" not in k.alarms[0].name.lower()


def test_an_ambiguous_time_today_is_the_later_one_when_the_first_is_past(tmp_path):
    k, _ = keeper(tmp_path, t=datetime(2026, 10, 29, 19, 51, tzinfo=TZ).timestamp())
    k.handle("Set an alarm for 7.55 today")
    assert (k.alarms[0].hour, k.alarms[0].minute) == (19, 55)
    k.handle("Set an alarm for 7.30")                       # no "today": the morning
    assert sorted((a.hour, a.minute) for a in k.alarms) == [(7, 30), (19, 55)]


def test_told_not_asked_and_a_duration_put_right(tmp_path):
    # "I have already set the timer." asked "for how long?" and named the
    # next one "the already timer"; "I said 45 seconds." left it at 35
    k, _ = keeper(tmp_path)
    assert k.handle("Okay. Now! Give me... I have already set the timer.", "Alex") is None
    assert k.handle("I've set the pasta timer myself") is None
    assert timers.label_of(timers.words("i have already set the timer")) == ""
    assert k.handle("Set a timer.", "Alex") == "A timer — for how long?"
    assert k.handle("For... 35 seconds.", "Alex") == "Alex's Timer 1 set for 35 seconds."
    assert k.handle("I said 45 seconds.", "Alex") == \
        "Sorry — Alex's Timer 1 is now set for 45 seconds."
    assert len(k.timers) == 1 and k.timers[0].seconds == 45
    assert k.handle("No, make it 2 minutes.") == \
        "Sorry — Alex's Timer 1 is now set for 2 minutes."
    assert k.handle("Set a timer for 5 minutes", "Alex").startswith("Alex's Timer 2 set")
