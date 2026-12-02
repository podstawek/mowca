"""The screen's brightness by voice: the rule, the ladder, the memory, the gauge."""

from __future__ import annotations

import json

import pytest

from mowca import brightness, panel
from mowca.activity import StageBoard
from mowca.brightness import LEVELS, MAX, MIN, Dimmer, asked, step
from mowca.panel import HEIGHT, STRIP_ROWS, WIDTH


@pytest.mark.parametrize(("said", "want"), [
    ("make the screen brighter", "up"),
    ("Screen lighter, please", "up"),
    ("can you turn the brightness up a bit?", "up"),
    ("brightness up", "up"),
    ("make the screen darker", "down"),
    ("the screen is too bright, make it dimmer", "down"),
    ("turn the display down a notch", "down"),
    ("less bright please, the screen", "down"),
    ("dim the screen", "dim"),
    ("screen night mode", "dim"),
    ("full brightness", "full"),
    ("make the screen as bright as it goes", "full"),
    ("set the screen brightness to 30 percent", 30),
    ("brightness 150%", MAX),
    ("screen at 0 percent", MIN),
    ("normal brightness please", "normal"),
    ("ekran jaśniej", "up"),
    ("przyciemnij ekran", "down"),
    ("jasność ekranu na 20 procent", 20),
    # not about the screen's brightness
    ("show me a brighter red", None),
    ("it's a bright sunny day outside", None),
    ("make it darker", None),                   # a colour follow-up, not the screen
    ("what's on your screen?", None),
    ("the future looks bright", None),
    ("turn the lights on in the kitchen", None),
    ("what's the weather like?", None),
])
def test_asked(said, want):
    assert asked(said) == want


@pytest.mark.parametrize(("said", "want"), [
    ("brighter", "up"),
    ("even dimmer", "down"),
    ("a bit lower", "down"),
    ("lower", "down"),
    ("higher please", "up"),
    ("lowest", "dim"),
    ("max", "full"),
    ("15%", 15),
    ("100 percent", MAX),
    ("night mode", "dim"),
    ("back to normal", "normal"),
    ("ciemniej", "down"),
    # 16:14: these went to the LLM, which announced changes nothing made
    ("the dimmest", "dim"),
    ("dimmest possible", "dim"),
    ("make it dimmer", "down"),
    ("make it 100%", MAX),
    ("can't you do 5%?", 5),
    ("the brightest you can", "full"),
    ("what's the weather?", None),
    ("brighter red", None),                      # not bare: a colour
    ("more coffee", None),
    ("I'd like a dimmer view of the future of this country", None),   # too long
])
def test_asked_bare_right_after_a_change(said, want):
    assert asked(said, follow_up=True) == want
    if want is not None and said != "night mode":
        assert asked(said) is None               # cold, the same word is nobody's


def test_asked_about_the_level_and_the_minimum():
    assert asked("what's the brightness?") == "ask"
    assert asked("how bright is the screen?") == "ask"
    assert asked("min brightness") == "dim"
    assert asked("minimum brightness please") == "dim"
    assert asked("the lowest brightness") == "dim"
    assert asked("what's the brightness, 30 percent?") == 30


def test_night_mode_is_the_screens_even_cold():
    assert asked("night mode") == "dim"
    assert asked("night mode please") == "dim"


def test_step_follows_the_ladder_from_anywhere():
    assert step(40, "up") == 55 and step(40, "down") == 25
    assert step(47, "up") == 55 and step(47, "down") == 40       # off the ladder
    assert step(100, "up") == MAX and step(10, "down") == MIN      # the ends
    assert step(5, "down") == MIN and step(MIN, "up") == 10
    assert LEVELS[0] == MIN and LEVELS[-1] == MAX                  # "lowest" and "dimmer" agree


class FakeDisplay:
    def __init__(self):
        self.calls = []

    def set_brightness(self, percent, show=True):
        self.calls.append((percent, show))


def test_dimmer_steps_sets_and_remembers(tmp_path):
    path = tmp_path / "brightness.json"
    d, cfg = FakeDisplay(), {"brightness": 40}
    dim = Dimmer(d, 40, path=path, log=lambda *_: None, cfg=cfg)
    dim.start()
    assert d.calls == [] and dim.level == 40                     # the default: nothing to set
    note = dim.request("make the screen brighter")
    assert "now 55 percent (was 40)" in note
    assert d.calls[-1] == (55, True) and cfg["brightness"] == 55
    assert json.loads(path.read_text()) == {"brightness": 55}
    assert "now 25 percent" in dim.request("set the screen brightness to 25 percent")
    assert "now 5 percent" in dim.request("dim the screen")
    note = dim.request("even dimmer")
    assert "already at 5 percent" in note and "as dim as it goes" in note
    assert "5 percent now (the range is 5 to 100)" in dim.request("what's the brightness?")
    assert "now 100 percent" in dim.request("full brightness")
    note = dim.request("brighter screen")
    assert "already at 100 percent" in note and "as bright as it goes" in note
    assert d.calls[-1] == (100, True)                            # the gauge shown anyway
    assert "now 40 percent" in dim.request("normal brightness")
    assert dim.request("what's the weather?") is None
    # a restart: the remembered level goes on the panel, without the gauge
    d2 = FakeDisplay()
    dim2 = Dimmer(d2, 40, path=path, log=lambda *_: None)
    assert dim2.level == 40 and d2.calls == []
    path.write_text(json.dumps({"brightness": 70}))
    d3 = FakeDisplay()
    dim3 = Dimmer(d3, 40, path=path, log=lambda *_: None)
    dim3.start()
    assert dim3.level == 70 and d3.calls == [(70, False)]


def test_follow_ups_go_to_brightness_then_back_to_colours(tmp_path, monkeypatch):
    """"even dimmer" after "make the screen dimmer" went to the LLM, which
    announced a change nothing had made; and "even darker" after a colour must stay a
    colour's."""
    from mowca import glyphs
    t = [1000.0]
    monkeypatch.setattr("time.monotonic", lambda: t[0])
    glyphs.SHOWN_AT[0], glyphs.LAST_SHOWN[0] = -1e9, ""
    dim = Dimmer(FakeDisplay(), 40, path=tmp_path / "b.json", log=lambda *_: None)
    assert dim.request("even dimmer") is None                    # cold: not the screen
    assert "now 25" in dim.request("make the screen dimmer")
    assert "now 10" in dim.request("even dimmer")                # the follow-up
    assert "now 5" in dim.request("the dimmest")
    assert "now 10" in dim.request("brighter")
    assert "now 25" in dim.request("make it brighter")
    assert "now 15" in dim.request("15%")
    assert "now 100" in dim.request("max")
    assert "already at 100" in dim.request("100%")
    t[0] += glyphs.RECENT_S + 1
    assert dim.request("lower") is None                          # too long ago
    glyphs.SHOWN_AT[0], glyphs.LAST_SHOWN[0] = t[0], "colour"    # a colour just shown
    assert dim.request("even darker") is None                    # the colour's follow-up
    assert not Dimmer.follow_up()


def test_dimmer_survives_a_bad_memory_file(tmp_path):
    path = tmp_path / "brightness.json"
    path.write_text("not json")
    dim = Dimmer(FakeDisplay(), 40, path=path, log=lambda *_: None)
    assert dim.level == 40
    path.write_text(json.dumps({"brightness": 999}))
    assert Dimmer(FakeDisplay(), 40, path=path, log=lambda *_: None).level == MAX


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_painter_gauge_shows_every_level_and_the_current_one_bright():
    clock = Clock()
    p = panel.Painter(StageBoard(clock=clock), clock=clock)
    p.show_gauge(55)
    frame = p.paint()
    lit = list(frame.lit())
    assert lit and not [1 for x, y, _ in lit if y >= STRIP_ROWS[0]]
    bright = {x for x, y, rgb in lit if rgb == (255, 255, 255)}
    assert len(bright) == 1                                      # one mark bright: 55 %
    marks = {x for x, y, rgb in lit if y == 3}                   # the marks reach past the rails
    assert len(marks) == len(LEVELS)
    x55 = bright.pop()
    assert min(marks) < x55 < max(marks)
    assert any(x > x55 and rgb == (70, 70, 70) for x, y, rgb in lit if 6 <= y <= 15)  # unfilled
    assert any(x < x55 and rgb == (120, 120, 120) for x, y, rgb in lit if 6 <= y <= 15)  # filled
    clock.t += brightness.GAUGE_S + 1
    assert not list(p.paint().lit())                             # gone


def test_painter_gauge_marks_an_exact_number_off_the_ladder():
    clock = Clock()
    p = panel.Painter(StageBoard(clock=clock), clock=clock)
    p.show_gauge(47)
    bright = {x for x, y, rgb in p.paint().lit() if rgb == (255, 255, 255)}
    assert len(bright) == 1


def test_gauge_takes_the_screen_before_an_answer():
    clock = Clock()
    p = panel.Painter(StageBoard(clock=clock), clock=clock)
    p.show_answer("Floods")
    p.show_gauge(70)
    frame = p.paint()
    assert any(rgb == (255, 255, 255) for _, _, rgb in frame.lit())
    assert not any(rgb == panel.ANSWER_COLOUR and y < 20 for _, y, rgb in frame.lit())


def test_hub75_sets_the_driver_and_resends_the_picture():
    from mowca.display import Hub75Display

    class Matrix:
        brightness = 40
    d = Hub75Display(StageBoard(), brightness=40)
    d._matrix, d._last = Matrix(), [None] * (WIDTH * HEIGHT)
    d.set_brightness(55, show=False)
    assert d._matrix.brightness == 55 and d._last is None and d._opts[0] == 55
    d.set_brightness(0)
    assert d._matrix.brightness == 1                             # never off through here
    assert d.painter.gauge is not None


def test_a_brightness_change_parks_the_colour_follow_up(tmp_path, monkeypatch):
    """After the screen was dimmed, "even darker" is not a step on the colour before."""
    from mowca import colours
    t = [1000.0]
    monkeypatch.setattr("time.monotonic", lambda: t[0])
    pal = colours.Palette(lambda *a: None, log=lambda *a: None, clock=lambda: t[0])
    pal.put(colours.asked("show me green"))
    assert pal.request("even darker") is not None                # the colour's, normally
    Dimmer(FakeDisplay(), 40, path=tmp_path / "b.json", log=lambda *_: None).request(
        "dim the screen")
    assert pal.request("even darker") is None                    # now the screen's
