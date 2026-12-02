"""Sunrise and sunset worked out here (mowca/sun.py): 20:15, the greeting
said "it's still light out" with the sun down since 18:38."""

from __future__ import annotations

import asyncio
from datetime import date, datetime

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import sun

STAMP = "[Friday 16 October 2026, 20:15 IST (UTC+01:00), voice: Alex] "


def local(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm).astimezone()


def minutes(when: datetime) -> int:
    return when.hour * 60 + when.minute


@pytest.mark.parametrize("day,rise,set_", [
    (date(2026, 6, 21), "05:17", "21:58"),            # Cork, timeanddate (± a few minutes)
    (date(2026, 12, 21), "08:38", "16:26"),
    (date(2026, 3, 20), "06:35", "18:45"),
    (date(2026, 10, 16), "08:00", "18:40"),
])
def test_cork_sunrise_and_sunset(day, rise, set_):
    """Within four minutes of the published times, in local time (IST or GMT)."""
    got = sun.Sun().day(day)
    for when, want in ((got.rise, rise), (got.set, set_)):
        h, m = (int(x) for x in want.split(":"))
        assert abs(minutes(when.astimezone()) - (h * 60 + m)) <= 4, (day, want, when)


def test_polar_night_and_day():
    s = sun.Sun(78.2, 15.6, place="Longyearbyen")
    assert s.day(date(2026, 12, 21)) == sun.Day(date(2026, 12, 21), None, None)
    assert s.light(local(2026, 12, 21, 12, 0)).dark
    assert not s.light(local(2026, 6, 21, 0, 30)).dark
    assert "does not rise today" in s.facts(local(2026, 12, 21, 12, 0))


def test_light_or_dark_and_the_words():
    s = sun.Sun(clock=lambda: local(2026, 10, 16, 20, 15).timestamp())
    assert s.dark()
    assert s.brief() == "dark out — the sun set at 18:38"
    facts = s.facts()
    assert facts.startswith("the sun rose at 08:00 and set at 18:38 today; now 20:15, dark out "
                            "for 1 h 37 min; it rises at 08:01 tomorrow, in 11 h 4")
    assert s.greeting_note() == "[It is dark out — the sun set at 18:38: do not say otherwise.]"
    assert s.note().startswith("[Sun, Cork: the sun rose at 08:00")
    assert "never from the sky" in s.note()
    noon = local(2026, 10, 16, 12, 0)
    assert s.brief(noon) == "light out — the sun sets at 18:38"
    assert "light out for 4 h; it sets in 6 h 38 min" in s.facts(noon)
    early = local(2026, 10, 17, 5, 0)
    light = s.light(early)
    assert light.dark and light.since.strftime("%d %H:%M") == "16 18:38" \
        and light.until.strftime("%d %H:%M") == "17 08:01"
    assert "it rises at 08:01, in 3 h 1 min" in s.facts(early) \
        or "it rises at 08:01, in 3 h 2 min" in s.facts(early)


@pytest.mark.parametrize("said,expect", [
    ("when does the sun set?", True), ("is it dark out?", True), ("is it still light?", True),
    ("how long till sunrise", True), ("what time is sunset today", True),
    ("it got dark early", True), ("kiedy zachodzi słońce?", True), ("czy jest już ciemno?", True),
    ("make the screen brighter", False), ("is it Sunday?", False),
    ("what's the weather like?", False), ("turn the light on", False),
    ("play some music", False), ("set a timer for sunset", False),
])
def test_asks(said, expect):
    assert sun.asks(said) == expect


def test_the_rule_gives_the_figures():
    s = sun.Sun(clock=lambda: local(2026, 10, 16, 20, 15).timestamp())
    lines = []

    def run(text):
        context = LLMContext(messages=[{"role": "user", "content": STAMP + text}])
        asyncio.run(run_test(sun.SunInjector(s, log=lines.append),
                             frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"]

    note = run("is it still light out?")
    assert "[Sun, Cork: the sun rose at 08:00 and set at 18:38 today; now 20:15, dark out" in note
    assert lines and lines[0].startswith("sun: [Sun, Cork")
    assert "[Sun" not in run("tell me a joke")
