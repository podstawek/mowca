"""Counting out loud — exact, never left to the LLM.

"Count to a thousand" made the LLM say "One, two, three, four, five…" and stop, then
copy itself on every retry: its persona asks for one to three sentences,
and a thousand numbers (~6,000 tokens, ~25 minutes spoken) would not fit its window
anyway. So counting is a rule, like the calculator: the numbers are made here and
spoken in chunks, one after the other, with nothing in between.

- "count to 100", "count from 50 to 80", "count down from 10", "count to 100 in fives",
  "policz do stu", "odliczaj od dziesięciu";
- longer than about a minute: Mowca says how long it would take and asks first;
- "stop" / "that's enough" stops it; talking over it (barge-in) pauses it, and "carry
  on" resumes from where it got to; "where were you?" says the last number;
- the number in progress is on the LED matrix.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import Callable
from dataclasses import dataclass

from mowca.calc import words_to_digits

CHUNK = 20               # numbers per spoken piece
CONFIRM_S = 60.0         # longer than this: say how long, ask first
MAX_NUMBERS = 20_000     # beyond this: too long to offer at all
STOP_WAIT_S = 30.0       # a piece not reported spoken by then: carry on anyway

_STEP_WORDS = {"twos": 2, "threes": 3, "fours": 4, "fives": 5, "tens": 10, "twenties": 20,
               "fifties": 50, "hundreds": 100, "dwójkach": 2, "piątkach": 5,
               "dziesiątkach": 10}
_COUNT = re.compile(
    r"\b(?:count(?:ing)?|policz|licz|odlicz(?:aj)?|liczyć)\b(?P<rest>.*)", re.I)
_DOWN = re.compile(r"\b(down|backwards?|odlicz\w*|wstecz)\b", re.I)
_FROM = re.compile(r"\b(?:from|od)\s+(?:a\s+)?(-?\d+)", re.I)
_TO = re.compile(r"\b(?:to|until|till|do)\s+(?:a\s+)?(-?\d+)", re.I)
_BY = re.compile(r"\b(?:in|by|co|w)\s+(\d+)s?\b|\b(?:in|by|w)\s+(" + "|".join(_STEP_WORDS)
                 + r")\b", re.I)
_STOP = re.compile(r"^\W*(stop|enough|that'?s enough|ok(?:ay)? stop|stop counting|"
                   r"you can stop|przestań|stop liczenia|wystarczy|dość)\b", re.I)
_RESUME = re.compile(r"\b(carry on|keep going|continue|go on|resume|keep counting|"
                     r"dalej|kontynuuj|licz dalej)\b", re.I)
_WHERE = re.compile(r"\b(where (?:were|are) you|what number|how far did you get|which number|"
                    r"gdzie (?:byłeś|jesteś)|na czym skończyłeś)\b", re.I)
_YES = re.compile(r"^\W*(yes|yeah|yep|sure|please|go ahead|do it|ok|okay|go|start|tak|"
                  r"dobrze|jasne|proszę|dawaj)\b", re.I)


@dataclass
class Count:
    start: int
    end: int
    step: int

    def numbers(self) -> range:
        direction = 1 if self.end >= self.start else -1
        return range(self.start, self.end + direction, direction * self.step)

    def seconds(self) -> float:
        """Roughly how long it takes to say: longer numbers take longer."""
        return sum(0.55 if abs(n) < 20 else 0.8 if abs(n) < 100 else 1.3 if abs(n) < 1000
                   else 1.8 for n in self.numbers())

    def describe(self) -> str:
        how = f" in {self.step}s" if self.step != 1 else ""
        return f"from {self.start} to {self.end}{how}"


# Polish numbers after "do" / "od" are in the genitive: "policz do stu", "od dziesięciu"
_PL_GENITIVE = {
    "jednego": 1, "dwóch": 2, "trzech": 3, "czterech": 4, "pięciu": 5, "sześciu": 6,
    "siedmiu": 7, "ośmiu": 8, "dziewięciu": 9, "dziesięciu": 10, "jedenastu": 11,
    "dwunastu": 12, "trzynastu": 13, "czternastu": 14, "piętnastu": 15, "szesnastu": 16,
    "siedemnastu": 17, "osiemnastu": 18, "dziewiętnastu": 19, "dwudziestu": 20,
    "trzydziestu": 30, "czterdziestu": 40, "pięćdziesięciu": 50, "sześćdziesięciu": 60,
    "siedemdziesięciu": 70, "osiemdziesięciu": 80, "dziewięćdziesięciu": 90, "stu": 100,
    "dwustu": 200, "trzystu": 300, "pięciuset": 500, "tysiąca": 1000, "tysiąc": 1000}


def _digits(text: str) -> str:
    """Numbers as digits: "a thousand." -> "a 1000", "1,000" -> "1000", "do stu" -> "do
    100" ("I said count to a thousand." was missed for its full stop)."""
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = re.sub(r"[.?!,;:]+", " ", text)
    words = [str(_PL_GENITIVE[w.lower()]) if w.lower() in _PL_GENITIVE else w
             for w in text.split()]
    out: list[str] = []
    for w in words:                     # "dwudziestu pięciu" -> 20 5 -> 25
        if out and out[-1].isdigit() and w.isdigit() and int(out[-1]) % 10 == 0 \
                and int(w) < 10 <= int(out[-1]) < 100:
            out[-1] = str(int(out[-1]) + int(w))
        else:
            out.append(w)
    return words_to_digits(" ".join(out))


def parse(text: str, before: Count | None = None) -> Count | None:
    """A request to count, or None. Number words become digits first ("a thousand").
    "Count backwards" with no number: from where the last count ended (`before`), down
    to its start, or from 10 — the LLM had spoken "(Counting backwards from 5 to 1.)"
    instead."""
    said = _digits(text)
    m = _COUNT.search(said)
    if not m:
        return None
    rest = m.group("rest")
    down = bool(_DOWN.search(said))
    start = _FROM.search(rest)
    end = _TO.search(rest)
    by = _BY.search(rest)
    step = 1
    if by:
        step = int(by.group(1)) if by.group(1) else _STEP_WORDS[by.group(2).lower()]
    if down:
        if not start and not end:
            bare = re.search(r"(-?\d+)", rest)
            if not bare:
                if len(said.split()) > 6:      # "I'm counting down the days to Christmas"
                    return None
                if before is not None and before.end > before.start:
                    return Count(before.end, before.start, before.step)
                return Count(10, 1, max(1, step))
            return Count(int(bare.group(1)), 1, max(1, step))
        first = int(start.group(1)) if start else int(end.group(1))
        last = int(end.group(1)) if start and end else 1
        return Count(first, last, max(1, step))
    if not end:
        return None
    first = int(start.group(1)) if start else (step if step > 1 else 1)
    return Count(first, int(end.group(1)), max(1, step))


def minutes(seconds: float) -> str:
    if seconds < 90:
        return f"about {round(seconds / 10) * 10:.0f} seconds"
    if seconds < 5400:
        return f"about {round(seconds / 60)} minutes"
    return f"about {seconds / 3600:.1f} hours".replace(".0 ", " ")


def chunks(count: Count, after: int | None = None) -> list[list[int]]:
    """The numbers in spoken pieces, from the one after `after` (a resume)."""
    numbers = list(count.numbers())
    if after is not None and after in numbers:
        numbers = numbers[numbers.index(after) + 1:]
    return [numbers[i:i + CHUNK] for i in range(0, len(numbers), CHUNK)]


try:
    from pipecat.frames.frames import (
        BotStoppedSpeakingFrame,
        Frame,
        InterruptionFrame,
        LLMContextFrame,
        TTSSpeakFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.clock import said_by_person, unstamp
    from mowca.inject import person_said

    class Counter(FrameProcessor):
        """Before the LLM: a request to count is answered here and never reaches it.
        paced: wait for each piece to be spoken (voice); text mode prints them at once."""

        def __init__(self, show: Callable[[str], object] | None = None, paced: bool = True,
                     log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._show, self._paced = show or (lambda s: None), paced
            self._log = log or (lambda m: None)
            self.count: Count | None = None       # the count in hand (running or paused)
            self.said: int | None = None          # the last number fully spoken
            self.pending: Count | None = None     # asked "shall I?", waiting for yes
            self.last: Count | None = None        # the last count started ("now backwards")
            self._task: asyncio.Task | None = None
            self._spoken = asyncio.Event()

        @property
        def running(self) -> bool:
            return self._task is not None and not self._task.done()

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, BotStoppedSpeakingFrame):
                self._spoken.set()
            elif isinstance(frame, InterruptionFrame) and self.running:
                self._pause("talked over")
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                messages = frame.context.get_messages()
                last = messages[-1] if messages else None
                content = last.get("content") if last else None
                if last is not None and last.get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    reply = self._answer(unstamp(person_said(messages)).split("\n")[0])
                    if reply is not None:
                        await self._reply(frame.context, *reply)
                        return                     # answered here: not for the LLM
            await self.push_frame(frame, direction)

        # -- deciding --------------------------------------------------------------
        def _answer(self, said: str) -> tuple[str, str] | None:
            """(what to say, what to do: "start" | "resume" | "") or None (not ours)."""
            if self.pending is not None:
                count, self.pending = self.pending, None
                if _YES.search(said) and len(said.split()) <= 6:
                    self.count, self.said, self.last = count, None, count
                    return "Okay.", "start"
            if self.count is not None:
                if _STOP.search(said):
                    self._pause("asked to stop")
                    where = f" at {self.said}" if self.said is not None else ""
                    self.count = None
                    return f"Okay, I've stopped{where}.", ""
                if _WHERE.search(said):
                    if self.said is None:
                        return "I hadn't said a number yet.", ""
                    return (f"I'd got to {self.said}, counting {self.count.describe()}. "
                            f"Say carry on and I'll go on from there.", "")
                if _RESUME.search(said) and not self.running and len(said.split()) <= 6:
                    return "Carrying on.", "resume"
            count = parse(said, self.last)
            if count is None:
                if self.count is not None and not self.running:
                    self.count = None              # something else: the paused count is done
                return None
            n = len(count.numbers())
            if n > MAX_NUMBERS:
                return (f"Counting {count.describe()} is {n} numbers — "
                        f"{minutes(count.seconds())} of talking. That's too long for me; "
                        f"try a smaller range or bigger steps.", "")
            self._pause("a new count")
            if count.seconds() > CONFIRM_S:
                self.pending = count
                return (f"That's {n} numbers, {minutes(count.seconds())} of counting. "
                        f"Shall I start? Say stop whenever you like.", "")
            self.count, self.said, self.last = count, None, count
            return "", "start"

        async def _reply(self, context, text: str, action: str) -> None:
            from mowca.activity import BOARD  # a rules-only turn: the strip finishes it

            BOARD.begin("rules", mark=False)
            BOARD.end("rules", used=True)
            BOARD.answered()
            if action in ("start", "resume") and self.count is not None:
                c = self.count
                note = (f"(Counting {c.describe()}"
                        + (f", carrying on after {self.said}" if action == "resume"
                           and self.said is not None else "") + ".)")
                context.add_message({"role": "assistant", "content":
                                     (text + " " + note).strip()})
                self._log(f"counting: {action} {c.describe()}"
                          + (f" after {self.said}" if action == "resume" else ""))
                if text:
                    await self.push_frame(TTSSpeakFrame(text, append_to_context=False))
                self._task = asyncio.create_task(self._speak(
                    chunks(c, self.said if action == "resume" else None)))
            else:
                context.add_message({"role": "assistant", "content": text})
                self._log(f"counting: {text}")
                await self.push_frame(TTSSpeakFrame(text, append_to_context=False))

        # -- speaking ----------------------------------------------------------------
        async def _speak(self, pieces: list[list[int]]) -> None:
            if not self._paced and pieces:       # text mode: one printed reply
                pieces = [[n for piece in pieces for n in piece]]
            for i, piece in enumerate(pieces):
                self._spoken.clear()
                self._show(str(piece[-1]))
                end = "." if i == len(pieces) - 1 else ","
                await self.push_frame(TTSSpeakFrame(", ".join(map(str, piece)) + end,
                                                     append_to_context=False))
                if self._paced:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._spoken.wait(), STOP_WAIT_S)
                else:
                    await asyncio.sleep(0)
                self.said = piece[-1]
            done = self.count
            self._log(f"counting: done, {done.describe()}" if done else "counting: done")
            if done is not None and self.said == list(done.numbers())[-1]:
                self.count = None

        def _pause(self, why: str) -> None:
            if self.running:
                self._task.cancel()
                self._log(f"counting: paused at {self.said} ({why})")
            self._task = None

        async def cleanup(self) -> None:
            self._pause("closing")
            await super().cleanup()
except ModuleNotFoundError:  # pragma: no cover
    Counter = None  # type: ignore[assignment,misc]
