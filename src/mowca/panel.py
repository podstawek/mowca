"""The LED matrix's picture, drawn once, shown anywhere (docs/DISPLAY.md).

Everything on the 64x32 screen — the status strip, the answer in a word or a number,
a colour disc — is painted here into a Frame, an in-memory image. The real panel
(display.Hub75Display) copies the frame to its LEDs; the terminal panel
(display.TerminalDisplay, for --text) draws the same frame with half-block
characters. So what you see over SSH is what the box shows.

Text uses the panel library's own BDF fonts (~/code/vendor/rpi-rgb-led-matrix/fonts),
read here and placed as the library places them: the baseline at y, a glyph's top at
y - (its height + its y offset), the pen moving on by its DWIDTH.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

WIDTH, HEIGHT = 64, 32
STRIP_ROWS = (30, 31)          # reserved: the status strip, always
SCREEN = (WIDTH, 30)           # what everything else may use: rows 0-29
ANSWER_COLOUR = (230, 230, 230)
OUTLINE = (70, 70, 70)         # black is every LED off: drawn as this outline
RING_COLOUR = (255, 120, 0)    # a timer run out, an alarm come; the last ten seconds
TICKER_COLOUR = (150, 150, 150)  # the music's title running across: the saver's grey
LAST_MINUTE_S = 60.0           # the countdown over the screensaver for the last minute
FONT_DIR = "~/code/vendor/rpi-rgb-led-matrix/fonts"

RGB = tuple[int, int, int]


class Frame:
    """64x32 pixels; None is an LED off."""

    def __init__(self, width: int = WIDTH, height: int = HEIGHT):
        self.width, self.height = width, height
        self.pixels: list[RGB | None] = [None] * (width * height)

    def set(self, x: int, y: int, rgb: RGB) -> None:
        if 0 <= x < self.width and 0 <= y < self.height:
            self.pixels[y * self.width + x] = rgb

    def get(self, x: int, y: int) -> RGB | None:
        return self.pixels[y * self.width + x]

    def lit(self):
        """(x, y, rgb) of every LED that is on."""
        for i, rgb in enumerate(self.pixels):
            if rgb is not None:
                yield i % self.width, i // self.width, rgb


# ------------------------------------------------------------------------ fonts ----

@dataclass
class Glyph:
    advance: int                     # DWIDTH: how far the pen moves
    width: int                       # BBX
    height: int
    x_offset: int
    y_offset: int
    rows: list[int] = field(default_factory=list)   # each row's bits, MSB first
    bits: int = 8                                    # bits per row (the hex row's length)


class Font:
    """A BDF font, as rpi-rgb-led-matrix reads it."""

    def __init__(self, path: Path):
        self.glyphs: dict[int, Glyph] = {}
        self.height = self.baseline = 0
        glyph: Glyph | None = None
        code = -1
        in_bitmap = False
        for line in path.read_text(encoding="latin-1").splitlines():
            key, _, rest = line.partition(" ")
            if key == "FONTBOUNDINGBOX":
                _, h, _, yoff = (int(v) for v in rest.split())
                self.height, self.baseline = h, h + yoff
            elif key == "ENCODING":
                code = int(rest.split()[0])
            elif key == "DWIDTH":
                glyph = Glyph(int(rest.split()[0]), 0, 0, 0, 0)
            elif key == "BBX" and glyph is not None:
                glyph.width, glyph.height, glyph.x_offset, glyph.y_offset = \
                    (int(v) for v in rest.split())
            elif key == "BITMAP":
                in_bitmap = True
            elif key == "ENDCHAR":
                if glyph is not None and code >= 0:
                    self.glyphs[code] = glyph
                glyph, in_bitmap = None, False
            elif in_bitmap and glyph is not None and line.strip():
                glyph.rows.append(int(line.strip(), 16))
                glyph.bits = len(line.strip()) * 4

    def width_of(self, text: str) -> int:
        return sum(g.advance for g in (self.glyphs.get(ord(ch)) for ch in text) if g)

    def draw(self, frame: Frame, x: int, y: int, rgb: RGB, text: str) -> int:
        """Text with its baseline at y, from x; returns where the pen ended."""
        for ch in text:
            g = self.glyphs.get(ord(ch))
            if g is None:
                continue
            top = y - (g.height + g.y_offset)
            for row, value in enumerate(g.rows):
                for col in range(g.width):
                    if value & (1 << (g.bits - 1 - col)):
                        frame.set(x + g.x_offset + col, top + row, rgb)
            x += g.advance
        return x


_FONTS: dict[str, Font | None] = {}


def font(name: str) -> Font | None:
    """A font by name ("5x7"); None when the fonts are not there (text is then left out)."""
    if name not in _FONTS:
        path = Path(os.path.expanduser(FONT_DIR)) / f"{name}.bdf"
        try:
            _FONTS[name] = Font(path)
        except OSError:
            _FONTS[name] = None
    return _FONTS[name]


LINE_FONTS = ("7x13", "6x10", "5x7", "4x6")     # for a few lines of plain text: largest first


def render_lines(lines: list[str], fonts: tuple[str, ...] = LINE_FONTS,
                 gap: int = 1) -> list[tuple[int, int]] | None:
    """A few short lines of text ("255", "0xFF", "0b11111111"), each centred, the block
    centred in the 64x30, in the largest of `fonts` where every line fits; the lit pixels
    — or None when they do not fit even in the smallest (or the fonts are not here)."""
    for name in fonts:
        f = font(name)
        if f is None:
            continue
        height = f.height * len(lines) + gap * (len(lines) - 1)
        if height <= SCREEN[1] and all(f.width_of(line) <= WIDTH for line in lines):
            frame = Frame()
            top = (SCREEN[1] - height) // 2
            for i, line in enumerate(lines):
                f.draw(frame, (WIDTH - f.width_of(line)) // 2,
                       top + i * (f.height + gap) + f.baseline, ANSWER_COLOUR, line)
            return [(x, y) for x, y, _ in frame.lit()]
    return None


# ------------------------------------------------------------------------ painting ----

class Painter:
    """What the screen shows now, and the picture of it."""

    def __init__(self, board, clock=time.monotonic, wall=time.localtime):
        self._board, self._clock, self._wall = board, clock, wall
        self.answer: tuple[str, float] | None = None
        self.colour: tuple[RGB, float] | None = None
        self.text: tuple[list[tuple[int, int]], float] | None = None
        self.text_rgb: RGB | None = None
        self.gauge: tuple[int, float] | None = None   # brightness being set: its gauge
        self.ticker: tuple[object, float] | None = None  # the music's title, running across
        self.saver = None                  # mowca/saver.py: () -> (temperature, sky words)
        self.saver_after_s = 60.0
        self.timers = None                 # mowca/timers.py: () -> View (ringing, countdown)
        self._busy_at = clock()            # the last moment anything was on or going on
        self._saver_since: float | None = None   # when the saver came on (its drift)
        self.face = None                   # mowca/mouth.py: Face — the mouth when idle

    def set_saver(self, provider, after_s: float) -> None:
        """The screensaver (mowca/saver.py): the time and the weather after after_s of
        quiet; provider None turns it off."""
        self.saver, self.saver_after_s = provider, after_s

    def set_mouth(self, face) -> None:
        """The mouth (mowca/mouth.py): a Face, drawn whenever nothing else is on and now
        and then over the screensaver; None: the screen stays dark instead."""
        self.face = face

    def show_mood(self, expression: str | None) -> None:
        """The conversation's mood for the mouth (None: nothing stands out)."""
        if self.face is not None:
            self.face.set_mood(expression, self._clock())

    def set_timers(self, provider) -> None:
        """Timers and alarms (mowca/timers.py): provider() -> timers.View — ringing shown
        over everything, the soonest timer's countdown whenever nothing else is on, small
        icons on the screensaver."""
        self.timers = provider

    def idle_seconds(self) -> float:
        """Since anything was on or going on — the screensaver's clock (mowca/music.py
        plays after the same delay)."""
        return self._clock() - self._busy_at

    def show_text(self, pixels: list[tuple[int, int]], rgb: RGB | None = None) -> None:
        """Writing asked for: its pixels, drawn already (mowca/glyphs.py), in rgb (an
        emoji's colour) or the usual white."""
        self.text, self.colour, self.text_rgb = (pixels, self._clock()), None, rgb

    def show_answer(self, text: str) -> None:
        self.answer = (text, self._clock())

    def show_colour(self, rgb: RGB) -> None:
        self.colour, self.text = (rgb, self._clock()), None

    def show_gauge(self, percent: int) -> None:
        """The brightness just set (mowca/brightness.py): its gauge for a moment."""
        self.gauge = (percent, self._clock())

    def show_ticker(self, pixels) -> None:
        """The music's title (mowca/music.py), a glyphs.Scrolling run across once: shown
        when nothing else is, in place of the screensaver, and not counted as anything
        going on — the saver is back the moment it has passed, not a minute later."""
        self.ticker = (pixels, self._clock())

    def paint(self, frame: Frame | None = None, tick: bool = True) -> Frame:
        frame = frame or Frame()
        if tick:
            self._board.tick()
        view = self._timers_view()
        drawn = view is not None and view.ringing is not None and self._ringing(frame, view)
        if not drawn:
            drawn = self._gauge(frame) or self._colour(frame) or self._text(frame)  # asked for
        if not drawn:
            drawn = self._answer(frame)
        countdown = view.countdown if view is not None else None
        if drawn or self._board.turn is not None:
            self._busy_at, self._saver_since = self._clock(), None
        if not drawn:
            if self._ticker(frame):                 # the music's title, over the saver
                pass
            elif self.saver is not None and self._clock() - self._busy_at >= self.saver_after_s \
                    and not (countdown is not None and countdown[1] <= LAST_MINUTE_S):
                if self._saver_since is not None and self.face is not None \
                        and self.face.peeking(self._clock(), self._saver_since):
                    self._mouth(frame)              # looking out for a moment
                else:
                    self._saver(frame, view)
            elif countdown is not None:             # a turn open or not: the time left
                self._countdown(frame, countdown)
            elif self.face is not None:             # nothing to show: the face's mouth
                self._mouth(frame)
        for x, rgb in enumerate(self._board.strip()):
            if rgb:
                for y in STRIP_ROWS:
                    frame.set(x, y, rgb)
        return frame

    def _gone(self, at: float, show_s: float, slack: float = 0.0) -> bool:
        turn = self._board.turn
        return self._clock() - at > show_s or (turn is not None and turn.started > at + slack)

    def _colour(self, frame: Frame) -> bool:
        """A disc of the colour (radius 10, rows 1-21) and its code below; black, all
        LEDs off, as an outline."""
        from mowca.colours import SHOW_S
        if self.colour is None:
            return False
        rgb, at = self.colour
        if self._gone(at, SHOW_S, slack=1):
            self.colour = None
            return False
        cx, cy, radius = WIDTH // 2, 11, 10
        black = tuple(rgb) == (0, 0, 0)
        for y in range(cy - radius, cy + radius + 1):
            for x in range(cx - radius, cx + radius + 1):
                d = (x - cx) ** 2 + (y - cy) ** 2
                if d <= radius * radius + radius and (not black or d >= (radius - 1) ** 2):
                    frame.set(x, y, OUTLINE if black else rgb)
        f = font("5x7")
        if f is not None:
            code = "#" + "".join(f"{v:02X}" for v in rgb)
            f.draw(frame, (WIDTH - f.width_of(code)) // 2, 29, ANSWER_COLOUR, code)
        return True

    def _gauge(self, frame: Frame) -> bool:
        """The brightness gauge: a bar across the screen with a mark at every level of
        the ladder, filled up to the level set, the level's own mark bright, the number
        below — so the scale can be seen while it changes."""
        from mowca.brightness import GAUGE_S, LEVELS, MAX
        if self.gauge is None:
            return False
        percent, at = self.gauge
        if self._gone(at, GAUGE_S, slack=1):
            self.gauge = None
            return False
        left, right, top, bottom = 4, WIDTH - 5, 6, 15
        span = right - left
        for x in range(left, right + 1):                     # the rail
            frame.set(x, top - 2, OUTLINE)
            frame.set(x, bottom + 2, OUTLINE)
        x_now = left + round(span * percent / MAX)
        for x in range(left, x_now + 1):                     # filled to the level set
            for y in range(top, bottom + 1):
                frame.set(x, y, (120, 120, 120))
        for level in LEVELS:                                 # the ladder's marks
            x = left + round(span * level / MAX)
            rgb = (255, 255, 255) if level == percent else (OUTLINE if x > x_now else (40, 40, 40))
            for y in range(top - 3, bottom + 4):             # a step past the rails
                frame.set(x, y, rgb)
        if percent not in LEVELS:                            # an exact number: its own mark
            for y in range(top - 3, bottom + 4):
                frame.set(x_now, y, (255, 255, 255))
        f = font("5x7")
        if f is not None:
            label = f"{percent}%"
            f.draw(frame, (WIDTH - f.width_of(label)) // 2, 27, ANSWER_COLOUR, label)
        return True

    def _text(self, frame: Frame) -> bool:
        from mowca.glyphs import SHOW_S, TEXT_COLOUR
        if self.text is None:
            return False
        pixels, at = self.text
        moving = hasattr(pixels, "at")           # glyphs.Alternating or Scrolling: its
        show_s = pixels.total_s if moving else SHOW_S     # own time, its own frames
        if self._gone(at, show_s, slack=1):
            self.text = None
            return False
        if moving:                               # a kanji, then its reading; a sentence by
            pixels = pixels.at(self._clock() - at)
        rgb = self.text_rgb or TEXT_COLOUR
        for px in pixels:                 # (x, y), or (x, y, colour): a flag (flags.py)
            frame.set(px[0], px[1], px[2] if len(px) > 2 else rgb)
        return True

    def _answer(self, frame: Frame) -> bool:
        """Centred in the 64x30 screen, the largest font that fits."""
        from mowca.screen import SHOW_S, layout
        if self.answer is None:
            return False
        text, at = self.answer
        if self._gone(at, SHOW_S):
            self.answer = None
            return False
        fit = layout(text)
        if fit is None:
            return True
        name, lines = fit
        f = font(name)
        if f is None:
            return True
        top = (SCREEN[1] - f.height * len(lines)) // 2
        for i, line in enumerate(lines):
            f.draw(frame, (WIDTH - f.width_of(line)) // 2, top + i * f.height + f.baseline,
                   ANSWER_COLOUR, line)
        return True

    def _ticker(self, frame: Frame) -> bool:
        if self.ticker is None:
            return False
        pixels, at = self.ticker
        elapsed = self._clock() - at
        if elapsed > getattr(pixels, "total_s", 0.0):
            self.ticker = None
            return False
        for x, y in pixels.at(elapsed):
            frame.set(x, y, TICKER_COLOUR)
        return True

    def _mouth(self, frame: Frame) -> None:
        from mowca import mouth
        expression = self.face.expression(self._clock())
        mouth.SHOWN[:] = [expression, time.monotonic()]   # for "what's your mouth doing?"
        for (x, y), rgb in mouth.pixels(expression).items():
            frame.set(x, y, rgb)

    def _saver(self, frame: Frame, view=None) -> None:
        """Idle: the time and the weather (mowca/saver.py) — with a small hourglass and/or
        bell while timers or alarms are set."""
        from mowca import saver
        try:
            reading = self.saver()
        except Exception:                  # the weather desk must never break the picture
            reading = (None, None)
        now = self._clock()
        if self._saver_since is None:
            self._saver_since = now
        icons = ()
        if view is not None:
            icons = (*(("timer",) if view.timers else ()), *(("alarm",) if view.alarms else ()))
        saver.draw(frame, self._wall(), reading, t=now - self._saver_since, icons=icons)

    def _timers_view(self):
        if self.timers is None:
            return None
        try:
            return self.timers()
        except Exception:                  # the keeper must never break the picture
            return None

    def _ringing(self, frame: Frame, view) -> bool:
        """A timer run out or an alarm come: its icon flashing, the time or the label."""
        from mowca import saver
        kind, text, since = view.ringing
        on = int((self._clock() - since) * 2) % 2 == 0
        icon = saver.ICONS["hourglass" if kind == "timer" else "bell"]
        colour = RING_COLOUR if on else OUTLINE
        f = font("6x13B") if len(text) <= 6 else font("5x7")
        text_w = f.width_of(text) if f is not None else 0
        block_w = saver.ICON + (saver.GAP + text_w if text_w else 0)
        x0 = (WIDTH - block_w) // 2
        top = (SCREEN[1] - saver.ICON) // 2
        for dy, row in enumerate(icon):
            for dx, ch in enumerate(row):
                if ch != ".":
                    frame.set(x0 + dx, top + dy, colour)
        if f is not None and text:
            f.draw(frame, x0 + saver.ICON + saver.GAP, top + (saver.ICON - f.height) // 2
                   + f.baseline, ANSWER_COLOUR, text)
        return True

    def _countdown(self, frame: Frame, countdown) -> None:
        """The soonest timer: its time left, large; its label small beneath."""
        from mowca.timers import countdown_text
        label, left = countdown
        text = countdown_text(left)
        lf = font("4x6") if label else None
        label_h = (lf.height + 1) if lf is not None else 0
        for name in ("10x20", "9x15B", "7x13B", "6x10", "5x7"):
            f = font(name)
            if f is not None and f.width_of(text) <= WIDTH \
                    and f.height + label_h <= SCREEN[1]:
                break
        else:
            return
        colour = RING_COLOUR if left <= 10 else ANSWER_COLOUR
        top = (SCREEN[1] - f.height - label_h) // 2
        f.draw(frame, (WIDTH - f.width_of(text)) // 2, top + f.baseline, colour, text)
        if lf is not None:
            shown = label[:16]
            lf.draw(frame, (WIDTH - lf.width_of(shown)) // 2, top + f.height + 1 + lf.baseline,
                    (150, 150, 150), shown)
