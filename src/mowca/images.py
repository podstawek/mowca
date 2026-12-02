"""Pictures for the matrix screen, from drawings in images/.

Each picture is a TOML file in images/: ASCII pixel art — one character, one LED — and
a key of what colour each character is, with the words that bring it up and, if wanted,
a caption beside it. A question that matches the words shows the picture while Mowca
answers (it goes when the next turn starts, or after `show_s`), and Mowca is told it is
on the screen. Adding a picture is adding a file: no code.

    title = "Mowca"                       # "the screen showed: a picture of Mowca"
    words = ["look like", "your face"]    # any one of these (a trailing * any ending)…
    needs = ["you", "your"]               # …and, if given, one of these too
    show_s = 25                           # at most this long
    caption = ["Mowca", "25x20x10", "cm"] # beside the picture, the largest font that fits
    note = "…"                            # what Mowca is told while it is shown
    art = '''
    .FFFF.
    .F..F.
    '''
    [colours]
    F = "#5a8ca0"                         # "." and " " are LEDs off

Art smaller than the screen is scaled up by a whole number (a 9x11 sketch: by two), and
centred — or put on the left when there is a caption. The screen is 64x30 (the bottom
two rows are the status strip's).
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from mowca.panel import SCREEN, Frame, font

REPO = Path(__file__).resolve().parents[2]
DEFAULT_DIR = REPO / "images"
MARKS = ("[On Mowca's screen now: a picture",)
SHOW_S = 25.0
CAPTION_FONTS = ("6x10", "5x7", "4x6")
CAPTION_COLOUR = (200, 200, 200)
OFF = frozenset(". ")

RGB = tuple[int, int, int]


def _rgb(value: str) -> RGB:
    value = value.strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
        raise ValueError(f"not a colour: {value!r} (want #rrggbb)")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _words_re(words) -> re.Pattern | None:
    alts = [re.escape(w[:-1]) + r"\w*" if w.endswith("*") else re.escape(w) for w in words]
    return re.compile(r"\b(?:" + "|".join(alts) + r")\b", re.I) if alts else None


@dataclass
class Picture:
    name: str
    title: str
    rows: list[str]
    colours: dict[str, RGB]
    words: re.Pattern | None = None
    needs: re.Pattern | None = None
    show_s: float = SHOW_S
    caption: list[str] = field(default_factory=list)
    note: str = ""

    def wanted(self, text: str) -> bool:
        return bool(self.words and self.words.search(text)
                    and (self.needs is None or self.needs.search(text)))

    def pixels(self) -> list[tuple[int, int, RGB]]:
        """(x, y, colour) of every LED on, on the 64x30 screen."""
        width, height = SCREEN
        art_w = max((len(r) for r in self.rows), default=0)
        art_h = len(self.rows)
        lines = self._caption_lines(width)
        room = width - (self._caption_width(lines) + 3 if lines else 0)
        scale = max(1, min(room // max(art_w, 1), height // max(art_h, 1)))
        left = (room - art_w * scale) // 2 if lines else (width - art_w * scale) // 2
        top = (height - art_h * scale) // 2
        frame = Frame()
        for y, row in enumerate(self.rows):
            for x, ch in enumerate(row):
                if ch in OFF:
                    continue
                for dy in range(scale):
                    for dx in range(scale):
                        frame.set(left + x * scale + dx, top + y * scale + dy,
                                  self.colours[ch])
        if lines:
            x0 = left + art_w * scale + 3
            block = sum(f.height for f, _ in lines)
            y = (height - block) // 2
            for f, text in lines:
                f.draw(frame, x0 + (width - x0 - f.width_of(text)) // 2, y + f.baseline,
                       CAPTION_COLOUR, text)
                y += f.height
        return [(x, y, rgb) for x, y, rgb in frame.lit() if y < height]

    def _caption_lines(self, width: int) -> list:
        """Each caption line in the largest font that fits beside the picture."""
        out = []
        for text in self.caption:
            for name in CAPTION_FONTS:
                f = font(name)
                if f is not None and f.width_of(text) <= width // 2:
                    out.append((f, text))
                    break
        return out

    @staticmethod
    def _caption_width(lines) -> int:
        return max((f.width_of(t) for f, t in lines), default=0)


def load(path: Path) -> Picture:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    rows = [r.rstrip() for r in data["art"].strip("\n").splitlines()]
    colours = {str(k): _rgb(v) for k, v in data.get("colours", {}).items()}
    missing = sorted({c for r in rows for c in r if c not in OFF and c not in colours})
    if missing:
        raise ValueError(f"{path.name}: no colour for {', '.join(map(repr, missing))}")
    width, height = SCREEN
    if max(len(r) for r in rows) > width or len(rows) > height:
        raise ValueError(f"{path.name}: art larger than the screen's {width}x{height}")
    return Picture(path.stem, data.get("title", path.stem), rows, colours,
                   _words_re(data.get("words", ())), _words_re(data.get("needs", ())),
                   float(data.get("show_s", SHOW_S)), list(data.get("caption", ())),
                   data.get("note", ""))


def load_all(directory: Path = DEFAULT_DIR, log: Callable[[str], None] = print
             ) -> list[Picture]:
    """Every picture in the folder; one that does not load is left out, and said why."""
    pictures = []
    for path in sorted(Path(directory).glob("*.toml")):
        try:
            pictures.append(load(path))
        except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError) as exc:
            log(f"images: {path.name} left out — {exc}")
    return pictures


class Still:
    """A picture held on the screen for its time (the painter's moving-text protocol:
    at() and total_s)."""

    def __init__(self, pixels, total_s: float) -> None:
        self._pixels, self.total_s = pixels, total_s

    def at(self, elapsed: float):
        return self._pixels


def wanted(pictures: list[Picture], text: str) -> Picture | None:
    return next((p for p in pictures if p.wanted(text)), None)


try:
    from mowca.inject import ContextInjector

    class PictureInjector(ContextInjector):
        """ "What do you look like?" — Alex's drawing of Mowca on the screen while it
        answers, and a note saying so."""

        marks = MARKS

        def __init__(self, pictures: list[Picture], show: Callable,
                     log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._pictures, self._show, self._log = pictures, show, log
            self._drawn: dict[str, list] = {}

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp
            said = unstamp(text).split("\n")[0]
            picture = wanted(self._pictures, said)
            if picture is None:
                return None
            pixels = self._drawn.get(picture.name)
            if pixels is None:
                pixels = self._drawn[picture.name] = picture.pixels()
            self._show(f"a picture of {picture.title}", Still(pixels, picture.show_s))
            if self._log:
                self._log(f"images: showing {picture.name} — {len(pixels)} LEDs")
            return (f"{MARKS[0]} of {picture.title}, drawn from Alex's own sketch"
                    + (f" — {picture.note}" if picture.note else "")
                    + ". You may mention it, briefly; do not describe the drawing pixel by "
                      "pixel.]")
except ImportError:  # pipecat not installed: pictures still load and draw
    pass
