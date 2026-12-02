"""The box's mouth: the matrix under the two speakers is the face's mouth (docs/DISPLAY.md).

In its case the box is a face — the speakers its eyes, the 64x32 matrix low down
between them — so when there is nothing to show (no answer, no drawing, no countdown;
listening, or idle before the screensaver), the screen shows a mouth (Alex).
Five of them: grin, flat, angry, sad, cunning.

Which one:
- after an answer, the mood of that exchange: a small request to the fast LLM, in the
  background beside the screen's caption (screen.ScreenWriter), with the reply's own
  sound tags ([sigh], [laugh]) in it — "none" when nothing stands out. It holds MOOD_S;
- otherwise one at random, picked again each time the mouth comes back and every
  CHANGE_S while it stays;
- during the screensaver it looks out now and then (every PEEK_EVERY_S, for PEEK_S),
  then the time and the weather are back.

The mouth is the screen's resting face, not something shown: it never holds off the
screensaver, and it is not in the "screen showed:" stamp.
"""

from __future__ import annotations

import functools
import json
import random
import re
import time
import urllib.request
from collections.abc import Callable

EXPRESSIONS = ("grin", "flat", "angry", "sad", "cunning")
MOOD_S = 90.0                 # a mood read from the conversation holds this long
CHANGE_S = (20.0, 40.0)       # with no mood: another at random after this long (a range)
PEEK_EVERY_S = (150.0, 300.0)  # during the screensaver: out this often (a range) ...
PEEK_S = 6.0                  # ... for this long

SHOWN: list = [None, -1e9]     # the mouth last drawn and when (time.monotonic): introspect
WORDS = {"grin": "a grin, teeth showing", "flat": "a straight, expressionless line",
         "angry": "an angry mouth, teeth gritted", "sad": "a sad mouth, its corners down",
         "cunning": "a cunning, lopsided smirk"}

LIP = (230, 60, 80)
LIP_ANGRY = (255, 40, 20)
TEETH = (230, 230, 230)
INSIDE = (70, 0, 12)
GAP = (90, 90, 90)            # between gritted teeth

LEFT, RIGHT = 9, 54           # the mouth's span on the 64-wide screen
RGB = tuple[int, int, int]

PROMPT = (
    "Mowca is a voice assistant, snarky in every reply — that alone is no mood. Its LED "
    "screen shows a mouth. From the person's words and Mowca's answer (its sound tags, "
    "like [sigh] or [laugh], included), pick the mouth for the feeling of the moment — "
    "the person's first, if they show one:\n"
    "- grin: good news, congratulations, delight, laughter ([laugh], [chuckle]), a warm "
    "hello\n"
    "- sad: bad or tragic news, a loss, disappointment (the person let down: \"that's "
    "wrong again\", \"it didn't work\"), an apology, sympathy, [sigh]\n"
    "- angry: insults, rudeness, outrage, annoyance, a complaint said in anger\n"
    "- cunning: a plan, a secret, a trick, a prank, mischief, scheming\n"
    "- flat: boredom, \"meh\", deadpan unimpressed (\"thrilling\" said flatly)\n"
    "- none: a plain question and its answer — facts, the time, numbers, how-to\n"
    "Reply with one word: grin, sad, angry, cunning, flat or none.")


def _span():
    """(x, t) across the mouth: t from -1 at the left corner to 1 at the right."""
    for x in range(LEFT, RIGHT + 1):
        yield x, (2 * (x - LEFT) / (RIGHT - LEFT)) - 1


def _line(pixels: dict, y_of: Callable[[float], float], rgb: RGB, thick: int = 2) -> None:
    """A lip line: y_of(t) for its top, `thick` rows, each column reaching halfway to
    its neighbours' — both ways, so the two corners come out alike."""
    ys = [(x, round(y_of(t))) for x, t in _span()]
    for i, (x, y) in enumerate(ys):
        near = [y] + [(y + ys[j][1] + (1 if ys[j][1] > y else 0)) // 2
                      for j in (i - 1, i + 1) if 0 <= j < len(ys)]
        for row in range(min(near), max(near) + thick):
            pixels[(x, row)] = rgb


def _open(pixels: dict, top: Callable[[float], float], bottom: Callable[[float], float],
          lip: RGB, teeth: int = 0, gritted: bool = False) -> None:
    """An open mouth between two lip lines: dark inside, `teeth` rows of teeth under the
    top lip (all of it when gritted, with gaps between the teeth)."""
    for x, t in _span():
        y0, y1 = round(top(t)), round(bottom(t))
        for y in range(y0 + 1, y1):
            if gritted:
                seam = y == (y0 + y1) // 2
                pixels[(x, y)] = GAP if seam or (x - LEFT) % 5 == 0 else TEETH
            else:
                pixels[(x, y)] = TEETH if y <= y0 + teeth else INSIDE
    _line(pixels, top, lip, thick=1)
    _line(pixels, bottom, lip, thick=1)
    for x, y in ((LEFT, round(top(-1))), (RIGHT, round(top(1)))):   # the corners closed
        for row in range(y, round(bottom(-1 if x == LEFT else 1)) + 1):
            pixels[(x, row)] = lip


@functools.cache
def pixels(expression: str) -> dict[tuple[int, int], RGB]:
    """The mouth's lit pixels on the 64x30 screen: {(x, y): colour} — drawn once each,
    so never to be changed."""
    p: dict[tuple[int, int], RGB] = {}
    match expression:
        case "grin":                     # wide, corners up, a row of teeth
            _open(p, lambda t: 8 + 4 * (1 - t * t),
                  lambda t: 8 + 15 * (1 - t * t) ** 0.7, LIP, teeth=3)
        case "sad":                      # closed, corners down
            _line(p, lambda t: 12 + 7 * t * t, LIP)
        case "angry":                    # gritted teeth, corners down
            _open(p, lambda t: 10 + 4 * t * t, lambda t: 19 + 4 * t * t, LIP_ANGRY,
                  gritted=True)
        case "cunning":                  # a smirk: flat on the left, up on the right
            _line(p, lambda t: 17 - (7 * ((t + 0.2) / 1.2) ** 2 if t > -0.2 else 0)
                  + (0.6 * (1 + t) if t < -0.6 else 0), LIP)
        case _:                          # flat: a straight line
            _line(p, lambda t: 15, LIP)
    return p


def now_shown(clock: Callable[[], float] = time.monotonic) -> str:
    """What the screen's mouth is this moment, in words — for "what's your mouth doing?"."""
    expression, at = SHOWN
    if expression is None or clock() - at > 1.0:
        return "my screen is not showing my mouth this moment"
    from mowca.screen import MOUTH_SHOWN

    return f"{MOUTH_SHOWN}: {WORDS[expression]}"


def mood(base_url: str, model: str, question: str, answer: str,
         timeout: float = 5.0) -> str | None:
    """The exchange's mouth (one of EXPRESSIONS), or None: no mood, or no answer."""
    body = {"model": model, "max_tokens": 4, "temperature": 0,
            "messages": [{"role": "system", "content": PROMPT},
                         {"role": "user", "content": f"Person: {question}\nMowca: {answer}"}]}
    request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions",
                                     json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = json.load(response)["choices"][0]["message"].get("content") or ""
    except (OSError, ValueError, KeyError, IndexError):
        return None
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).lower()
    return next((e for e in EXPRESSIONS if re.search(rf"\b{e}\b", text)), None)


class Face:
    """Which mouth, now: the conversation's mood while it holds, else one at random;
    and when the screensaver lets it look out."""

    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._mood: tuple[str, float] | None = None
        self._random: str = self._rng.choice(EXPRESSIONS)
        self._until = 0.0                 # the random one changes then
        self._shown_at: float | None = None   # the mouth was last drawn then
        self._peek: tuple[float, float] | None = None   # (from, to) over the saver

    def set_mood(self, expression: str | None, now: float) -> None:
        """The conversation's mood (None: nothing stands out, so one at random)."""
        self._mood = (expression, now) if expression in EXPRESSIONS else None

    def expression(self, now: float) -> str:
        """The mouth to draw now; calling it means it is drawn."""
        back = self._shown_at is None or now - self._shown_at > 1.0   # it was away
        self._shown_at = now
        if self._mood is not None and now - self._mood[1] <= MOOD_S:
            return self._mood[0]
        self._mood = None
        if back or now >= self._until:
            self._random = self._rng.choice(EXPRESSIONS)
            self._until = now + self._rng.uniform(*CHANGE_S)
        return self._random

    def peeking(self, now: float, saver_since: float) -> bool:
        """During the screensaver (on since saver_since): the mouth's turn now?"""
        if self._peek is None or self._peek[0] < saver_since:   # a new saver: plan one
            start = max(saver_since, now) + self._rng.uniform(*PEEK_EVERY_S)
            self._peek = (start, start + PEEK_S)
        start, end = self._peek
        if now >= end:                    # done: the next one
            start = now + self._rng.uniform(*PEEK_EVERY_S)
            self._peek = (start, start + PEEK_S)
            return False
        return now >= start
