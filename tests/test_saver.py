"""The screensaver: the time left, the weather right, only when nothing else is going on."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from mowca import panel, saver
from mowca.activity import StageBoard
from mowca.panel import HEIGHT, SCREEN, STRIP_ROWS, WIDTH, Frame


def have_fonts() -> bool:
    return panel.font(saver.TIME_FONT) is not None and panel.font(saver.TEMP_FONT) is not None


needs_fonts = pytest.mark.skipif(not have_fonts(), reason="the panel fonts are not here")


@pytest.mark.parametrize(("words", "hour", "expect"), [
    ("FAIR", 12, "partly"),
    ("FAIR", 23, "partly-night"),
    ("CLOUDY", 12, "cloud"),
    ("RAIN/DRIZZLE", 12, "rain"),
    ("MODERATE RAIN", 3, "rain"),
    ("LIGHT RAIN", 12, "rain"),
    ("RECENT FOG", 8, "fog"),
    ("MIST", 8, "fog"),
    ("THUNDERSTORM", 15, "thunder"),
    ("HAIL SHOWER", 15, "snow"),
    ("SNOW", 15, "snow"),
    ("SUNNY", 15, "sun"),
    ("SUNNY", 22, "moon"),
    ("CLEAR", 2, "moon"),
    ("scattered clouds", 12, "partly"),             # a forecast symbol, underscores gone
    ("sun with light cloud", 12, "partly"),
    ("greycloud", 12, "cloud"),
    ("medium rain showers", 12, "rain"),
    ("--", 12, None),
    ("", 12, None),
    (None, 12, None),
    ("SOMETHING ELSE", 12, None),
])
def test_kind(words, hour, expect):
    assert saver.kind(words, hour) == expect


def test_the_sun_decides_night_when_given():
    """A moon from sunset to sunrise (mowca/sun.py), not from 21:00 — at 19:00 in
    October it is dark out, at 22:00 in June it is not."""
    assert saver.kind("CLEAR", 19, dark=True) == "moon"
    assert saver.kind("CLEAR", 22, dark=False) == "sun"
    assert saver.kind("fair", 22, dark=None) == "partly-night"       # no sun given: the hours
    assert saver.kind("rain", 19, dark=True) == "rain"


def test_icons_are_square_and_coloured():
    for name, rows in saver.ICONS.items():
        assert len(rows) == saver.ICON, name
        assert all(len(r) == saver.ICON for r in rows), name
        assert {ch for r in rows for ch in r} - {"."} <= set(saver._C), name
        assert any(ch != "." for r in rows for ch in r), name


def lit(frame: Frame, x0: int, x1: int, y0: int = 0, y1: int = SCREEN[1]):
    return [(x, y, rgb) for x, y, rgb in frame.lit() if x0 <= x < x1 and y0 <= y < y1]


def ascii(frame: Frame) -> str:
    rows = []
    for y in range(HEIGHT):
        rows.append("".join("#" if frame.get(x, y) else "." for x in range(WIDTH)))
    return "\n".join(rows)


NOON = time.struct_time((2026, 10, 11, 14, 7, 0, 6, 284, 0))


def span(frame: Frame, colour=None):
    pts = [(x, y) for x, y, rgb in frame.lit() if colour is None or rgb == colour]
    xs, ys = [x for x, _ in pts], [y for _, y in pts]
    return (min(xs), max(xs), min(ys), max(ys)) if pts else None


@needs_fonts
def test_draw_time_left_weather_right_as_one_centred_block():
    frame = Frame()
    saver.draw(frame, NOON, (13.4, "LIGHT RAIN"))
    assert not lit(frame, 0, 64, STRIP_ROWS[0], HEIGHT)      # the strip's rows untouched
    clock = span(frame, saver.TIME_COLOUR)
    drops = span(frame, saver._C["B"])
    temp = span(frame, saver.TEMP_COLOUR)
    assert clock and drops and temp
    assert clock[1] < drops[0] and clock[1] < temp[0]        # the time left of the weather
    assert drops[3] < temp[2]                                # the icon over the temperature
    x0, x1, y0, y1 = span(frame)
    assert abs(x0 - (WIDTH - 1 - x1)) <= 3                   # centred (the ° glyph is narrow)
    assert abs(y0 - (SCREEN[1] - 1 - y1)) <= 2
    print("\n" + ascii(frame))


@needs_fonts
def test_draw_time_alone_when_nothing_is_known():
    frame = Frame()
    now = time.struct_time((2026, 10, 11, 9, 30, 0, 6, 284, 0))
    saver.draw(frame, now, (None, None))
    x0, x1, _, _ = span(frame)
    assert x0 > 10 and x1 < 54 and abs(x0 - (WIDTH - 1 - x1)) <= 2    # centred
    frame = Frame()
    saver.draw(frame, now, (None, "CLOUDY"))                   # sky known, no temperature
    assert span(frame, saver._C["W"]) and span(frame, saver.TIME_COLOUR)
    frame = Frame()
    saver.draw(frame, now, (7.0, "--"))                        # temperature, no sky
    assert span(frame, saver.TEMP_COLOUR)


def test_bounce_goes_back_and_forth_within_the_room():
    path = [saver._bounce(t, 6) for t in range(0, 25)]
    assert path[:13] == [0, 1, 2, 3, 4, 5, 6, 5, 4, 3, 2, 1, 0]
    assert all(0 <= p <= 6 for p in path)
    assert saver._bounce(5.0, 0) == 0


@needs_fonts
def test_the_block_drifts_and_stays_on_the_screen():
    starts = set()
    for t in range(0, 200, 3):
        frame = Frame()
        saver.draw(frame, NOON, (13.4, "LIGHT RAIN"), t=float(t))
        x0, x1, y0, y1 = span(frame)
        assert x0 >= 0 and x1 <= WIDTH - 1 and y0 >= 0 and y1 <= SCREEN[1] - 1
        assert not lit(frame, 0, 64, STRIP_ROWS[0], HEIGHT)
        starts.add((x0, y0))
    assert len(starts) > 20                                  # it moves, both ways
    assert len({x for x, _ in starts}) > 5 and len({y for _, y in starts}) > 3


def test_provider_reads_the_desk():
    desk = SimpleNamespace(
        obs=({"temp": {"value": " 12.6 "}, "weather_text": "FAIR"}, "2026-10-11T13:00"),
        days=[{"weather": "medium_rain_showers"}])
    assert saver.provider(desk)() == (12.6, "FAIR", None)
    desk.obs = ({"temp": {"value": "n/a"}, "weather_text": "--"}, "")
    assert saver.provider(desk)() == (None, "medium rain showers", None)  # the forecast stands in
    desk.obs, desk.days = None, []
    assert saver.provider(desk)() == (None, None, None)
    # with the sun: whether it is dark out, for the icon
    assert saver.provider(desk, SimpleNamespace(dark=lambda: True))() == (None, None, True)
    assert saver.provider(None, SimpleNamespace(dark=lambda: False))() == (None, None, False)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@needs_fonts
def test_painter_shows_the_saver_only_after_quiet():
    clock = Clock()
    board = StageBoard(clock=clock)
    wall = lambda: time.struct_time((2026, 10, 11, 14, 7, 0, 6, 284, 0))  # noqa: E731
    p = panel.Painter(board, clock=clock, wall=wall)
    p.set_saver(lambda: (13.0, "FAIR"), 60.0)
    assert not lit(p.paint(), 0, 64)                 # just started: quiet, but not for long
    clock.t += 61
    first = span(p.paint())
    assert first
    clock.t += 20
    assert span(p.paint()) != first                  # on, and drifting
    p.show_answer("Floods")                          # an answer takes the screen back
    frame = p.paint()
    assert lit(frame, 0, 64) and not any(rgb == saver.TIME_COLOUR for _, _, rgb in frame.lit())
    clock.t += 30                                    # the answer is gone after 20 s …
    assert not lit(p.paint(), 0, 64)                 # … and the quiet starts again
    clock.t += 61
    assert lit(p.paint(), 0, 32)
    board.vad_start()                                # someone speaks: the turn opens
    assert not lit(p.paint(), 0, 64)


def test_painter_without_a_saver_shows_nothing_idle():
    clock = Clock()
    p = panel.Painter(StageBoard(clock=clock), clock=clock)
    clock.t += 3600
    assert not lit(p.paint(), 0, 64)


@needs_fonts
def test_saver_survives_a_broken_provider():
    clock = Clock()
    wall = lambda: time.struct_time((2026, 10, 11, 14, 7, 0, 6, 284, 0))  # noqa: E731
    p = panel.Painter(StageBoard(clock=clock), clock=clock, wall=wall)

    def broken():
        raise RuntimeError("no desk")
    p.set_saver(broken, 1.0)
    clock.t += 2
    assert lit(p.paint(), 0, 64)                     # the time alone
