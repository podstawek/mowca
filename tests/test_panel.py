"""The matrix picture (mowca/panel.py) and its terminal copy (display.TerminalDisplay):
the same pixels on the panel and over SSH."""

from __future__ import annotations

import io
import re

import pytest

from mowca import display, panel


class Board:
    """A status board with no turn: a dark strip but for one bar."""

    turn = None

    def tick(self):
        pass

    def strip(self):
        return [(255, 0, 0) if x < 7 else None for x in range(64)]


def ascii_rows(frame, rows):
    return ["".join("#" if frame.get(x, y) else "." for x in range(frame.width)) for y in rows]


@pytest.mark.skipif(panel.font("5x7") is None, reason="the panel's fonts are not here")
def test_text_is_placed_as_the_panel_library_places_it():
    frame = panel.Frame()
    panel.font("5x7").draw(frame, 0, 6, (255, 255, 255), "A")
    assert [r[:5] for r in ascii_rows(frame, range(6))] == [
        ".##..", "#..#.", "#..#.", "####.", "#..#.", "#..#."]   # top row at baseline - 6
    assert panel.font("5x7").width_of("#FF7F50") == 35


def test_a_colour_holds_the_screen_with_the_strip_below():
    p = panel.Painter(Board(), clock=lambda: 100.0)
    p.show_answer("Coral")
    p.show_colour((255, 127, 80))
    frame = p.paint()
    assert frame.get(32, 11) == (255, 127, 80)                 # the disc's centre
    assert frame.get(0, 30) == (255, 0, 0) and frame.get(0, 31) == (255, 0, 0)  # strip
    assert frame.get(32, 0) is None                            # above the disc
    black = panel.Painter(Board(), clock=lambda: 100.0)
    black.show_colour((0, 0, 0))
    f = black.paint()
    assert f.get(32, 11) is None and f.get(32, 1) == panel.OUTLINE   # an outline


def screen_of(output: str, rows: int, cols: int) -> list[list[str]]:
    """A tiny terminal: cursor moves and printed characters (colours dropped)."""
    grid = [[" "] * cols for _ in range(rows)]
    r = c = 0
    for token in re.finditer(r"\x1b\[(\d+);(\d+)H|\x1b\[[0-9;]*[A-Za-z]|\x1b[78]|(.)",
                             output, re.S):
        if token.group(1):
            r, c = int(token.group(1)) - 1, int(token.group(2)) - 1
        elif token.group(3) and token.group(3) != "\n":
            if 0 <= r < rows and 0 <= c < cols:
                grid[r][c] = token.group(3)
            c += 1
    return grid


class Tty(io.StringIO):
    def isatty(self):
        return True


def test_the_terminal_panel_draws_the_same_pixels(monkeypatch):
    import os

    monkeypatch.setattr(display.shutil, "get_terminal_size",
                        lambda: os.terminal_size((100, 40)))
    out = Tty()
    d = display.TerminalDisplay(Board(), out=out)
    assert d._fits()
    d.active = True
    d._setup(to_bottom=True)
    d.painter.show_colour((255, 127, 80))
    d.painter._clock = lambda: 0.0
    d.draw()
    text = out.getvalue()
    assert "\x1b[19;40r" in text                               # the chat scrolls below
    grid = screen_of(text, 40, 100)
    assert "".join(grid[0][:3]) == "┌──" and grid[17][1:13] == list(" Mowca 64x32")
    assert grid[1 + 11 // 2][1 + 32] in "▀▄"                   # the disc, as a half block
    assert "38;2;255;127;80" in text                           # in its colour
    out.truncate(0)
    out.seek(0)
    d.draw()
    assert out.getvalue() == ""                                # nothing changed: nothing sent


def test_off_when_not_a_terminal_or_too_small(monkeypatch):
    import os

    assert not display.TerminalDisplay(Board(), out=io.StringIO())._fits()
    monkeypatch.setattr(display.shutil, "get_terminal_size",
                        lambda: os.terminal_size((60, 40)))
    assert not display.TerminalDisplay(Board(), out=Tty())._fits()


def test_several_displays_and_one_ticks_the_board():
    d = display.build_display("hub75,terminal", {"rgb_order": "RBG"}, Board())
    assert isinstance(d, display.MultiDisplay)
    hub, term = d.displays
    assert hub.tick and not term.tick
    d.show_colour("coral", (255, 127, 80))
    assert hub.painter.colour[0] == term.painter.colour[0] == (255, 127, 80)


class Ticker:
    """A glyphs.Scrolling stand-in: one lit pixel moving right to left for total_s."""

    total_s = 4.0

    def at(self, elapsed):
        return [(63 - int(elapsed * 10), 15)]


def test_the_ticker_runs_over_the_saver_without_waking_the_screen():
    """The music's title (mowca/music.py) is shown in place of the screensaver and does
    not count as anything going on: the saver is back as soon as it has passed, not
    after another minute of quiet."""
    clock = [1000.0]
    painter = panel.Painter(Board(), clock=lambda: clock[0])
    painter.set_saver(lambda: (None, None), 60.0)
    clock[0] += 61.0
    before = painter.idle_seconds()
    painter.paint(tick=False)                              # the saver is on
    painter.show_ticker(Ticker())
    clock[0] += 1.0
    frame = painter.paint(tick=False)
    assert frame.get(53, 15) == panel.TICKER_COLOUR
    assert painter.idle_seconds() == before + 1.0          # not "busy"
    clock[0] += 3.5
    frame = painter.paint(tick=False)
    assert painter.ticker is None                          # passed: the saver again
    assert painter.idle_seconds() == before + 4.5
    # the displays pass it on
    term = display.TerminalDisplay(Board(), out=io.StringIO())
    term.show_ticker("Artist — Title", Ticker())
    assert term.painter.ticker is not None
    multi = display.MultiDisplay([display.NullDisplay(), term])
    term.painter.ticker = None
    multi.show_ticker("Artist — Title", Ticker())
    assert term.painter.ticker is not None


def test_the_drawing_loop_keeps_its_rate_when_drawing_takes_time():
    """Frames are due on a fixed beat: 4 ms of drawing at 50 Hz must not slow it to
    ~42 Hz (sleeping a full period after each draw ran the panel at ~19.75 Hz, and
    scrolling text jumped once every ~4 s)."""
    import asyncio
    import time

    from mowca.activity import StageBoard
    from mowca.display import PanelDisplay

    class Slow(PanelDisplay):
        fps = 50

        def __init__(self):
            super().__init__(StageBoard())
            self.draws = 0

        def draw(self):
            self.draws += 1
            time.sleep(0.004)

        async def start(self):
            self._start_loop()

        async def stop(self):
            await self._stop_loop()

    async def run():
        d = Slow()
        await d.start()
        await asyncio.sleep(1.0)
        await d.stop()
        return d.draws

    assert 47 <= asyncio.run(run()) <= 52
