"""The answer on the matrix: a very short version of what Mowca just said (docs/DISPLAY.md).

After each answer, while it is being spoken, a second small request to the fast
LLM turns question + answer into the few characters the 64x30 screen can show
without scrolling: the key point of what is being talked about — the number when a
number was asked for ("20:52", "86 days", "1.88 m"), else the thing asked about or
talked about ("LiFePO4", "Good run"), never a figure mentioned on the side (asked which
battery Mowca has, the screen said "CHARGING 56%"). Done this way —
not as a tag inside the spoken answer — nothing extra can ever be spoken.

It stays until the next question starts (a new turn on the status board) or for
SHOW_S, whichever is first. Fonts: the largest that fits, no scrolling. The text is
never shortened to fit: a cut at 18 characters showed "Tax on" for "Tax on
millionaires" and "Man hit by bus —". What fits no font, or is longer
than GLANCE, or was cut off by the token limit, is asked for again, shorter, once;
then the shorter one if it fits, else the first if it fits, else nothing — never a
fragment.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

SHOW_S = 20.0
MOUTH_SHOWN = "my screen shows my mouth this moment"   # introspect's reading (mouth.py)
SHORTER = "Too long for the screen. Again, at most 12 characters: one or two short words."
CUT = "…"   # ends a reply the token limit cut off: never shown, asked again shorter
GLANCE = 24  # longer fits the smallest font but is no gist: asked again shorter, once
FONT_DIR = "~/code/vendor/rpi-rgb-led-matrix/fonts"
# (font, width, height, columns, rows) — largest first; the screen is 64 x 30
FONTS = (("10x20", 10, 20, 6, 1), ("7x13B", 7, 13, 9, 2), ("6x10", 6, 10, 10, 3),
         ("5x7", 5, 7, 12, 4))

PROMPT = (
    "You write the text for a tiny LED screen (64x30 pixels: at most 18 characters, "
    "no scrolling, no word longer than 12 letters) that shows the key point of what is "
    "being talked about right now. First decide what the person asked about or is "
    "talking about; the screen shows the key point of that, as the answer gives it. "
    "Rules:\n"
    "- They asked for a number (the time, how much, how many, how long, how far, how "
    "full, how hot, when, a date, a percentage): just that number with a short unit: "
    "20:52, 86 days, 1.88 m, 4 min 12 s, Sat 31 Oct. Only that number: asked the time, "
    "not the date. Two numbers only if both were asked for.\n"
    "- They asked what, which, who, what kind, why or how something works: the thing "
    "itself — its name or kind as the answer gives it, in one to three words, not its "
    "specifications, and never a figure the answer mentions on the side (asked what "
    "engine a van has: Diesel engine, not its mileage).\n"
    "- An answer listing several things: never the list — the main one, or a word for "
    "them all.\n"
    "- The weather: the figures that answer the question, never the word weather — "
    "the temperature now (10°C), or the day's range when asked about the day or "
    "tomorrow (10-14°C), plus the one thing asked about or that matters most: rain "
    "(rain, no rain, or its amount when the answer gives one), wind, fog, sun — only "
    "what the answer says.\n"
    "- No question — telling Mowca about their day or what they are doing: what THEY are "
    "talking about, in one or two of their own words, not what Mowca offers back (they "
    "mention a long drive: Long drive). A bare greeting or thanks: one or two of the "
    "answer's own words.\n"
    "- An answer telling several news stories: just the kind — News, Cork news, World "
    "news.\n"
    "- Copy numbers exactly as written in the Facts or the Answer — never convert or "
    "calculate anything (not 12-hour to 24-hour, not units). When the Facts have the "
    "figure, take it from there.\n"
    "- Never a word that is not about this conversation: these rules' examples are not "
    "topics.\n"
    "- Same language as the answer. No sentence, no quotes, no full stop, no emoji.\n"
    "Reply with the screen text only.")


# --- what the screen showed: told to the LLM in the next message's stamp -------------
# Mowca denied a "€ symbol" its own screen had just shown ("I didn't show anything"):
# the short answer is put up after the reply, and nothing told the LLM.

SCREEN_INSTRUCTION = (
    "You have a small LED screen, 64 by 30 dots, under your status lights. On its own it "
    "shows the key point of each of your answers in a few words or a number, and each "
    "headline's key words while you read the news; with nothing else to show it is "
    "your mouth (your speakers are your eyes): a grin, a flat line, an angry, sad or "
    "cunning mouth, to suit the conversation; left alone for a minute it shows the "
    "time and the weather outside (the temperature and an icon for the sky) until "
    "someone speaks; told to be brighter or dimmer, it shows a gauge of its brightness "
    "for a moment — its brightness changes only when a note says so; without one, say "
    "you didn't change it. Asked, it also draws a character, a "
    "word or a symbol in any script, an emoji in a colour, a country's flag, or a colour "
    "with its code. What it showed after your last reply is in the person's next stamp, "
    "after 'screen showed:'; a note says when something is drawn on request. That is all "
    "that has been on your screen: never say you showed, or did not show, anything else. "
    "Asked what is or was on it, say just what it showed — never how it looked.")


class ScreenLog:
    """Everything put on the screen since the person last spoke, for their next stamp."""

    KEEP = 3                     # the last few: a news list shows one per headline

    def __init__(self) -> None:
        self._shown: list[str] = []
        self.again: Callable[[], None] = lambda: None   # put the last thing up once more

    def shown(self, what: str) -> None:
        what = " ".join(re.sub(r"[\[\],\n]+", " ", what).split())   # the stamp stays parseable
        if what:
            self._shown = [*self._shown, what][-self.KEEP:]

    def since(self) -> str | None:
        """What was shown since the last call ("€ symbol / 🐶"), then forgotten."""
        out, self._shown = self._shown, []
        return " / ".join(out) or None


_ABOUT = re.compile(r"\b(?:your|the|on|my)\s+(?:screen|display|matrix)\b|\bekran\w*", re.I)


def drawn_since(started: float) -> bool:
    """Writing was put on the screen (glyphs.py's rule or tool) since `started`."""
    from mowca import glyphs

    return glyphs.LAST_SHOWN[0] == "text" and glyphs.SHOWN_AT[0] >= started


def writing_drawn(text: str) -> None:
    """A caption drawn as writing (kanji the fonts lack) is writing on the screen: "what
    does it consist of?" after the caption 鯨 had nothing to refer to."""
    import time

    from mowca import glyphs

    glyphs.SHOWN_AT[0], glyphs.LAST_SHOWN[0], glyphs.LAST_TEXT[0] = time.monotonic(), "text", text
    glyphs.LAST_ABOUT[0] = ""


def answer_shown() -> None:
    """An answer's caption has replaced whatever writing was up: glyphs.py's "on the
    screen now" would otherwise still name the kanji ("no, show me the
    kanji" after the caption "Coal" redrew the rock from the stale line)."""
    from mowca import glyphs

    if glyphs.LAST_SHOWN[0] == "text":
        glyphs.LAST_SHOWN[0] = "answer"


def about_screen(said: str) -> bool:
    """A question about the screen itself: "what's on your screen?"."""
    return bool(_ABOUT.search(said))


def logging_display(display, log: ScreenLog):
    """The display, with every answer, drawing and colour put on it written to `log`."""
    answer, text, colour = display.show_answer, display.show_text, display.show_colour

    def show_answer(what: str) -> None:
        log.shown(what)
        log.again = lambda: answer(what)
        answer(what)

    def show_text(what: str, pixels, rgb=None) -> None:
        log.shown(what)
        log.again = lambda: text(what, pixels, rgb)
        text(what, pixels, rgb)

    def show_colour(name: str, rgb) -> None:
        log.shown(f"the colour {name}")
        log.again = lambda: colour(name, rgb)
        colour(name, rgb)

    display.show_answer, display.show_text, display.show_colour = (
        show_answer, show_text, show_colour)
    return display


def summarize(base_url: str, model: str, question: str, answer: str,
              timeout: float = 5.0, facts: str = "", again: str = "",
              why: str = SHORTER) -> str | None:
    """facts: Mowca's notes on the question ("[Calculated exactly …: now in Tokyo:
    Friday 19:47 …]") — the spoken answer has "seven forty-seven in the evening",
    and turned into digits by the LLM that became "20:47"."""
    body = {"model": model, "max_tokens": 16, "temperature": 0,
            "messages": [{"role": "system", "content": PROMPT},
                         {"role": "user", "content": f"Question: {question}\n"
                                                     + (f"Facts: {facts}\n" if facts else "")
                                                     + f"Answer: {answer}"},
                         *([{"role": "assistant", "content": again},
                            {"role": "user", "content": why}] if again else [])]}
    request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions",
                                     json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            choice = json.load(response)["choices"][0]
            text = choice["message"].get("content") or ""
    except (OSError, ValueError, KeyError, IndexError):
        return None
    text = clean(text)
    # cut off by max_tokens: "Man dies in Cork bus hit RTÉ Pub funding 202"
    return text + CUT if text and choice.get("finish_reason") == "length" else text


_STOP = frozenset({"the", "and", "for", "with", "from", "that", "this", "not", "but", "are",
                   "was", "you", "your", "what"})
_YES_ONLY = re.compile(r"^\W*(yes|yeah|yep|sure|please|ok(?:ay)?|go on|carry on|tell me more|"
                       r"more|and\??|tak|dalej|proszę)\W*(please|then)?\W*$", re.I)
UNGROUNDED = ("'{text}' is not in the answer. Again: from the answer's own words, about what "
              "it says — at most 18 characters.")


def grounded(text: str, *sources: str) -> bool:
    """The screen text says something the question, answer or notes say: one of its words
    (by its first five letters, so "Floods" matches "flooding") or one of its numbers.
    "Floods" for a strike in Gaza — the prompt's own example — was not."""
    source = " ".join(sources).lower()
    plain = re.sub(r"[^\w ]+", "", text.lower()).strip()
    if plain and re.search(rf"\b{re.escape(plain)}\b", re.sub(r"[^\w ]+", "", source)):
        return True                        # "Do what?", "Ko", "Oh": the answer's own words
    stems = {w[:5] for w in re.findall(r"[^\W\d_]{3,}", source)}
    numbers = set(re.findall(r"\d+", source))
    words = [w.lower() for w in re.findall(r"[^\W\d_]{3,}", text) if w.lower() not in _STOP]
    return any(w[:5] in stems for w in words) or any(n in numbers
                                                       for n in re.findall(r"\d+", text))


def clean(text: str) -> str | None:
    """The reply as screen text — whole, never shortened (fits() decides)."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    text = re.sub(r"\s+", " ", text.strip().strip("\"'`*").rstrip(".")).strip()
    text = re.sub(r"\s*[—–:;,-]+$", "", text).strip()     # no dangling dash or colon
    return text or None


def fits(text: str | None) -> bool:
    return bool(text) and not text.endswith(CUT) and layout(text) is not None


_FONT_CHARS: list[set[int]] = []


def drawable(text: str) -> bool:
    """Every character is in the matrix's text fonts. Kanji are not: "川" was the right
    answer and left the screen blank — glyphs.render draws those instead."""
    if not _FONT_CHARS:
        try:
            from mowca.panel import Font

            folder = Path(FONT_DIR).expanduser()
            _FONT_CHARS.extend(set(Font(folder / f"{name}.bdf").glyphs)
                               for name, *_ in FONTS)
        except (OSError, ValueError, ImportError):
            _FONT_CHARS.append(set(range(0x250)) | {ord(c) for c in "°€–—\u2019\u201c\u201d…"})
    return all(ord(c) in chars for c in text if not c.isspace() for chars in _FONT_CHARS)


def layout(text: str) -> tuple[str, list[str]] | None:
    """(font, lines): the largest font in which the text fits, word-wrapped."""
    for font, _w, _h, cols, rows in FONTS:
        lines = _wrap(text, cols)
        if lines is not None and len(lines) <= rows:
            return font, lines
    return None


def _wrap(text: str, cols: int) -> list[str] | None:
    lines, line = [], ""
    for word in text.split():
        if len(word) > cols:
            return None
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= cols:
            line += " " + word
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return lines


try:
    from pipecat.frames.frames import (
        Frame,
        FunctionCallsStartedFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.clock import said_by_person, unstamp

    class ScreenWriter(FrameProcessor):
        """After the LLM: when an answer is complete (a response with text — not one
        that only called tools), summarizes it for the screen in the background."""

        def __init__(self, context, show: Callable[[str], object], base_url: str,
                     model: str, log: Callable[[str], None] | None = None,
                     draw: Callable[[str, list], object] | None = None,
                     again: Callable[[], object] | None = None,
                     mood: Callable[[str | None], object] | None = None) -> None:
            super().__init__()
            self._context, self._show, self._draw = context, show, draw
            self._mood = mood             # the mouth's mood (mowca/mouth.py), from each answer
            self._again = again           # ScreenLog.again: the last thing shown, once more
            self._base_url, self._model = base_url, model
            self._log = log or (lambda m: None)
            self._text = ""
            self._turn = time.monotonic()   # this turn began: the last answer ended
            self._tasks: set[asyncio.Task] = set()

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if direction == FrameDirection.DOWNSTREAM:
                if isinstance(frame, LLMFullResponseStartFrame):
                    self._text = ""
                elif isinstance(frame, LLMTextFrame):
                    self._text += frame.text
                elif isinstance(frame, FunctionCallsStartedFrame):
                    self._text = ""                 # a tool round: the answer comes next
                elif isinstance(frame, LLMFullResponseEndFrame) and self._text.strip():
                    from mowca.speech import without_sounds  # "[chuckle]": spoken, not shown
                    said = self._text.strip()     # with its sound tags: the mouth's clue
                    answer, self._text = without_sounds(self._text).strip(), ""
                    # asked about its mouth: it stays as told — a new mood would change it
                    # the moment Mowca had said what it was
                    if self._mood is not None and MOUTH_SHOWN not in self._question()[1]:
                        task = asyncio.create_task(self._read_mood(self._question()[0], said))
                        self._tasks.add(task)
                        task.add_done_callback(self._tasks.discard)
                    # (not the response's start: a tool round's frames come ahead of it)
                    turn, self._turn = self._turn, time.monotonic()
                    if "[Showing on the screen now" in self._question()[1]:
                        await self.push_frame(frame, direction)
                        return                 # a colour holds the screen: nothing to write
                    if MOUTH_SHOWN in self._question()[1]:  # asked about its mouth: the
                        self._log("screen: the mouth asked about — no caption")  # mouth
                        await self.push_frame(frame, direction)  # stays; "Grinning mouth"
                        return             # had covered the grin talked of
                    if drawn_since(turn):  # show_text drew this turn: it stays — the
                        self._log("screen: drawn this turn — no caption")  # caption had
                        await self.push_frame(frame, direction)  # covered オーバータイム
                        return                                   #
                    if self._again is not None and about_screen(self._question()[0]):
                        self._again()          # "what's on your screen?": the same again,
                        self._log("screen: asked about — shown again")   # not a summary
                        await self.push_frame(frame, direction)
                        return
                    task = asyncio.create_task(self._summarize(*self._question(), answer))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
            await self.push_frame(frame, direction)

        def _question(self) -> tuple[str, str]:
            """(the person's words, the notes Mowca added to them)."""
            for m in reversed(self._context.get_messages()):
                content = m.get("content")
                if m.get("role") == "user" and isinstance(content, str):
                    if said_by_person(content):
                        said, _, notes = unstamp(content).partition("\n[")
                        said = said.strip()
                        if _YES_ONLY.search(said):   # "Yes." to "want more?": the question
                            said = f"{self._before(said)} (then: {said})"
                        return said, ("[" + notes)[:1500] if notes else ""
                    return "(no question: Mowca's own announcement or greeting)", ""
            return "", ""

        def _before(self, said: str) -> str:
            """The person's last real question before a bare "yes"."""
            people = [unstamp(m["content"]).partition("\n[")[0].strip()
                      for m in self._context.get_messages()
                      if m.get("role") == "user" and isinstance(m.get("content"), str)
                      and said_by_person(m["content"])]
            return next((q for q in reversed(people) if not _YES_ONLY.search(q)), "")

        async def _read_mood(self, question: str, answer: str) -> None:
            from mowca import mouth

            started = time.monotonic()
            expression = await asyncio.to_thread(mouth.mood, self._base_url, self._model,
                                                 question, answer)
            self._mood(expression)
            self._log(f"mouth: {expression or 'no mood (one at random)'} "
                      f"({(time.monotonic() - started) * 1000:.0f} ms)")

        async def _summarize(self, question: str, facts: str, answer: str) -> None:
            started = time.monotonic()
            text = await asyncio.to_thread(summarize, self._base_url, self._model,
                                           question, answer, 5.0, facts)
            if text and not grounded(text.removesuffix(CUT), question, answer, facts):
                self._log(f"screen: {text!r} is not in the answer; asking again")
                again = await asyncio.to_thread(summarize, self._base_url, self._model,
                                                question, answer, 5.0, facts,
                                                text.removesuffix(CUT),
                                                UNGROUNDED.format(text=text.removesuffix(CUT)))
                if not again or not grounded(again.removesuffix(CUT), question, answer, facts):
                    self._log(f"screen: {again!r} not in the answer either; nothing shown")
                    return
                text = again
            if text and not (fits(text) and len(text) <= GLANCE):
                self._log(f"screen: {text!r} too long for a glance; asking for a shorter one")
                first = text
                text = await asyncio.to_thread(summarize, self._base_url, self._model,
                                               question, answer, 5.0, facts,
                                               text.removesuffix(CUT))
                fitting = [t for t in (text, first) if fits(t)]
                text = min(fitting, key=len) if fitting else text   # the shorter, whole
            took = f"({(time.monotonic() - started) * 1000:.0f} ms)"
            if fits(text) and not drawable(text):     # kanji, Arabic…: drawn, not typeset
                from mowca.glyphs import render

                pixels = render(text) if self._draw else None
                if pixels:
                    self._draw(text, pixels)
                    writing_drawn(text)
                    self._log(f"screen: {text!r} drawn — not in the matrix fonts {took}")
                else:
                    self._log(f"screen: {text!r} — no font has it; nothing shown {took}")
            elif fits(text):
                self._show(text)
                answer_shown()
                self._log(f"screen: {text!r} {took}")
            elif text:
                self._log(f"screen: {text!r} still fits no font; nothing shown {took}")
except ModuleNotFoundError:  # pragma: no cover
    ScreenWriter = None  # type: ignore[assignment,misc]
