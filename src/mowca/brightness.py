"""The screen's brightness by voice: "make the screen brighter", "dimmer", "dim the
screen", "full brightness", "screen brightness 30 percent" (docs/DISPLAY.md).

A rule, not the LLM: the request is read here, the matrix is set at once (the driver
takes a new brightness while running), and the person's message gets a note so the
reply confirms it in a few words. "Brighter" and "darker" step along a ladder of levels
(LEVELS: 5 … 100, eight steps) so each word is a visible change; a number sets it
exactly, within MIN..MAX — never fully dark. While the level changes the screen shows a
gauge: every level of the ladder as a mark, the ones up to the current level filled, the
current one bright, and the number — so the scale is perceptible.

Right after a change, bare words carry on — "brighter", "even dimmer", "lower", "lowest",
"max", "15%", "night mode", "back to normal" — for glyphs.RECENT_S (5 min), the way a
colour's "even darker" does; the screen's last use decides which rule such a word is
for (glyphs.LAST_SHOWN: "brightness" here), so neither claims the other's follow-up.
("even dimmer", "lower", "max", "100%", "night mode" said bare went to the
LLM, which announced changes nothing had made.)

The level is remembered (~/.mowca/brightness.json), so a restart keeps it; the config's
[display] brightness is the default only until the first change ("normal brightness"
goes back to it).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

LEVELS = (5, 10, 25, 40, 55, 70, 85, 100)      # the floor is on the ladder too
MIN, MAX = 5, 100
GAUGE_S = 6.0                       # the gauge stays this long (or until the next turn)
PATH = Path("~/.mowca/brightness.json").expanduser()

_SCREEN = r"(?:screen|display|matrix|panel|led(?:s)?|lights?|ekran\w*|wyświetlacz\w*)"
_SCREENISH = re.compile(_SCREEN, re.I)
_BRIGHTNESS = re.compile(r"\bbright(?:ness)?\b|\bjasno[śs][ćc]\b", re.I)
_UP = re.compile(r"\b(?:brighter|lighter|more light|more bright|turn (?:it |the \w+ )?up|"
                 r"up a (?:bit|notch)|jaśniej|rozjaśnij)\b", re.I)
_DOWN = re.compile(r"\b(?:darker|dimmer|dim it|less bright|less light|softer|"
                   r"turn (?:it |the \w+ )?down|down a (?:bit|notch)|ciemniej|przyciemnij)\b",
                   re.I)
_DIM = re.compile(r"\b(?:dim(?: the \w+)?|night mode|very dark|dark mode|as dark as|"
                  r"lowest|darkest|dimmest|min(?:imum)?|przygaś|najciemniej)\b", re.I)
_ASK = re.compile(r"\b(?:what|how|which|jak\w*|jaka|ile)\b.*\b(?:bright|jasno)", re.I)
_FULL = re.compile(r"\b(?:full|max(?:imum)?|brightest|as bright as|highest|pełn\w+ jasno\w+|"
                   r"najjaśniej)\b", re.I)
_NORMAL = re.compile(r"\b(?:normal|default|usual|back to normal|zwykł\w+|domyśln\w+)\b", re.I)
_PERCENT = re.compile(r"\b(\d{1,3})\s*(?:%|percent|per cent|procent\w*)", re.I)
_NOT = re.compile(r"\b(?:colou?r|red|green|blue|yellow|orange|pink|purple|white|shade|"
                  r"weather|outside|sun|sunny|day|morning|future|side|idea|kolor\w*)\b", re.I)
_NIGHT = re.compile(r"\bnight mode\b|\btryb nocny\b", re.I)
# said right after a brightness change, in a short sentence with no subject: "the dimmest",
# "dimmest possible", "make it dimmer", "can't you do 5%?", "make it 100%"
_BARE_WORDS = re.compile(
    r"\b(?P<word>brighter|lighter|dimmer|darker|lower|higher|lowest|darkest|dimmest|"
    r"minimum|min|brightest|highest|max(?:imum)?|full|normal|default|jaśniej|ciemniej|"
    r"najjaśniej|najciemniej)\b|(?P<pct>\d{1,3})\s*(?:%|percent|per cent|procent\w*)", re.I)
_BARE_SHORT = re.compile(r"^\W*(?:(?:even |a bit |a little |slightly |much |still |more |less )?"
                         r"(?P<word>up|down|more|less)(?: a (?:bit|notch))?)(?: please)?\W*$",
                         re.I)
_BARE_WORD = {"brighter": "up", "lighter": "up", "higher": "up", "up": "up", "more": "up",
              "jaśniej": "up", "dimmer": "down", "darker": "down", "lower": "down",
              "down": "down", "less": "down", "ciemniej": "down", "lowest": "dim",
              "darkest": "dim", "dimmest": "dim", "minimum": "dim", "min": "dim",
              "najciemniej": "dim", "brightest": "full", "highest": "full", "max": "full",
              "maximum": "full", "full": "full", "najjaśniej": "full", "normal": "normal",
              "default": "normal"}
BARE_MAX_WORDS = 7


def asked(text: str, follow_up: bool = False) -> str | int | None:
    """What the person wants of the screen's brightness: "up", "down", "dim", "full",
    "normal", a number (percent) — or None when the sentence is about something else.
    With follow_up (a brightness change was the screen's last use, moments ago) the
    bare words count too: "brighter", "even dimmer", "lowest", "15%"."""
    first = text.split("\n")[0]
    if _NIGHT.search(first) and len(first.split()) <= 6 and not _NOT.search(first):
        return "dim"                  # "night mode" is the screen's
    about_screen = bool(_SCREENISH.search(first))
    about_brightness = bool(_BRIGHTNESS.search(first))
    if follow_up and not (about_screen or about_brightness) and not _NOT.search(first) \
            and len(first.split()) <= BARE_MAX_WORDS:
        if m := _BARE_SHORT.match(first):
            return _BARE_WORD[m.group("word").lower()]
        if m := _BARE_WORDS.search(first):
            if m.group("pct"):
                return max(MIN, min(MAX, int(m.group("pct"))))
            return _BARE_WORD[m.group("word").lower()]
    if not (about_screen or about_brightness):
        return None
    if _ASK.search(first) and not _PERCENT.search(first) and not _UP.search(first) \
            and not _DOWN.search(first):
        return "ask"                  # "what's the brightness?"
    if _NOT.search(first) and not about_brightness:
        return None                   # "show me a brighter red", "a bright day outside"
    m = _PERCENT.search(first)
    if m and (about_brightness or about_screen):
        return max(MIN, min(MAX, int(m.group(1))))
    if _FULL.search(first) and (about_brightness or about_screen):
        return "full"
    if _NORMAL.search(first) and about_brightness:
        return "normal"
    if _DIM.search(first) and (about_screen or about_brightness):
        return "dim"                  # "dim the screen", "minimum brightness"
    if _UP.search(first) and (about_screen or about_brightness):
        return "up"
    if _DOWN.search(first) and (about_screen or about_brightness):
        return "down"
    if about_brightness and re.search(r"\b(?:up|higher|more|w górę|więcej)\b", first, re.I):
        return "up"                   # "brightness up"
    if about_brightness and re.search(r"\b(?:down|lower|less|w dół|mniej)\b", first, re.I):
        return "down"
    return None


def step(level: int, direction: str) -> int:
    """The next ladder level above or below `level` (which may be off the ladder)."""
    if direction == "up":
        return next((v for v in LEVELS if v > level), MAX)
    return next((v for v in reversed(LEVELS) if v < level), MIN)


class Dimmer:
    """The screen's brightness: the level, the display it is set on, the file that
    remembers it, and the note for the LLM."""

    def __init__(self, display, default: int, path: Path | None = None,
                 log: Callable[[str], None] = print, cfg: dict | None = None):
        self._display, self._log = display, log
        self.default = max(MIN, min(MAX, int(default)))
        self._path = PATH if path is None else path
        self._cfg = cfg                     # [display] — so "about itself" says the live level
        self.level = self.default
        try:
            remembered = int(json.loads(self._path.read_text())["brightness"])
            self.level = max(MIN, min(MAX, remembered))
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def start(self) -> None:
        """At start: the remembered level onto the panel (no gauge)."""
        if self.level != self.default:
            self._display.set_brightness(self.level, show=False)
            self._log(f"brightness: {self.level} % (remembered; the config says {self.default})")
        if self._cfg is not None:
            self._cfg["brightness"] = self.level

    @staticmethod
    def follow_up() -> bool:
        """Was a brightness change the screen's last use, moments ago?"""
        from mowca import glyphs
        return glyphs.LAST_SHOWN[0] == "brightness" and glyphs.shown_recently()

    @staticmethod
    def _mark() -> None:
        import time

        from mowca import glyphs
        glyphs.SHOWN_AT[0], glyphs.LAST_SHOWN[0] = time.monotonic(), "brightness"

    def set(self, level: int) -> int:
        level = max(MIN, min(MAX, int(level)))
        self.level = level
        self._display.set_brightness(level)
        self._mark()
        if self._cfg is not None:
            self._cfg["brightness"] = level
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps({"brightness": level}))
        except OSError as exc:
            self._log(f"brightness: not remembered ({exc})")
        return level

    def request(self, text: str) -> str | None:
        """A sentence in; the screen set and a note for the LLM out, or None."""
        want = asked(text, follow_up=self.follow_up())
        if want is None:
            return None
        was = self.level
        if want == "ask":
            self._display.set_brightness(was)                  # the gauge, so they see
            self._mark()
            return (f"[Screen brightness: {was} percent now (the range is {MIN} to {MAX}). "
                    f"Say so in a few words; don't describe the screen.]")
        if want == "full":
            target = MAX
        elif want == "dim":
            target = MIN
        elif want == "normal":
            target = self.default
        elif want in ("up", "down"):
            target = step(was, want)
        else:
            target = int(want)
        if target == was:
            edge = (" — as bright as it goes" if was >= MAX else
                    " — as dim as it goes" if was <= MIN else "")
            self._log(f"brightness: already {was} %{edge}")
            self._display.set_brightness(was)                  # the gauge, so they see
            self._mark()
            return (f"[Screen brightness: already at {was} percent{edge}. Say so in a few "
                    f"words; don't describe the screen.]")
        self.set(target)
        self._log(f"brightness: {was} -> {target} % ({want})")
        return (f"[Screen brightness now {target} percent (was {was}); a gauge of it is on "
                f"the screen for a moment. Confirm in a few words of your own, not the same "
                f"way every time; don't describe the screen or the gauge.]")


try:
    from mowca.inject import ContextInjector

    class BrightnessInjector(ContextInjector):
        """ "Make the screen brighter": set at once, and a note to confirm it."""

        marks = ("[Screen brightness",)
        varied = True
        variety_examples = ('"Done — fifty percent."', '"Dimmer it is."', '"There, brighter."')

        def __init__(self, dimmer: Dimmer):
            super().__init__()
            self._dimmer = dimmer

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp
            newest = unstamp(messages[-1]["content"]).split("\n")[0]
            return self._dimmer.request(newest)
except ImportError:  # pipecat not installed: the rules still work on their own
    pass
