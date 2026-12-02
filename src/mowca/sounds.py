"""How often the voice laughs, sighs and breathes. Chatterbox Turbo makes the sound a tag
asks for ([laugh], [breath] …; deploy/chatterbox/). The LLM writes the ones the moment
justifies (speech.sounds_instruction); the Governor, on the way to the voice, keeps them
in bounds and now and then adds a filler of its own — a cleared throat (a breath, if
the voice made one) before a reply's second sentence — which reaches the rule replies
too, that never see the LLM.

A reply runs from one user turn or LLM reply to the next. In each:
- after a reply with a sound, RATES[rate].gap replies without one: left alone the LLM
  put one in every reply (30 of 30 typical questions); two at normal let
  2 of 10 replies of a jokey morning keep one, and nobody heard them — one now;
- at most RATES[rate].most sounds; the rest are dropped;
- a sound used in the reply before is dropped: the same laugh every time grates (the
  last two replies kept 11 of 30 at normal, the LLM using four sounds);
- once the reply, or the question it answers, is about death, crime or illness
  (SERIOUS), only a quiet sound (SOMBRE) and no filler — the question too, because the
  reply's first sentence goes before its second is seen ("[shush] Sorry — did you mean
  the M50?" for a man killed in a crash there);
- a reply that opens with [shush] has it dropped: the LLM opened 7 of 30 replies with it
  for "oh" or "sorry", told what it is or not;
- a tag the voice doesn't make is one it does when it names it ("[heavy sigh]" a sigh,
  "[laughs softly]" a laugh), else dropped: it would be read out;
- a filler at the very start ([breath], [clear throat]: LATE) waits for the second
  sentence, or is dropped — a breath is ~1.2 s of sound before the first word. A
  reaction (laugh, gasp, sigh) stays where it is: it is the answer's first sound.

Each reply is logged ("sounds: …", the empty ones at DEBUG), and

  python -m mowca.sounds report [--log voice.log] [--since "2026-10-21 08:00"]

counts them: how many replies had a sound, which, the LLM's or added, and what was
dropped and why.
"""

from __future__ import annotations

import argparse
import random
import re
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mowca.speech import unlabelled, without_sounds


@dataclass(frozen=True)
class Rate:
    most: int        # sounds in a reply
    filler: float    # the chance of a filler in a reply of two sentences or more with none
    gap: int         # replies without a sound after one with


# normal: a sound in at most every other reply
RATES = {"rare": Rate(1, 0.0, 3), "normal": Rate(2, 1 / 8, 1), "lively": Rate(3, 1 / 4, 0)}
FILLERS = ("clear throat", "breath")      # those the voice makes (Chatterbox: no breath)
LATE = frozenset(("breath", "clear throat"))        # never before the first words
SOMBRE = frozenset(("sigh", "sniff", "breath", "crying", "gasp", "clear throat"))
SERIOUS = re.compile(
    r"\b(?:passed away|passed on|dies|died|dead|deaths?|dying|killed|killings?|murder\w*|"
    r"stabb?\w*|shot dead|shootings?|injur\w*|crash\w*|cancer|funerals?|assault\w*|"
    r"victims?|rape\w*|abuse\w*|"
    r"wars?|bomb\w*|attack\w*|hospital\w*|illness|disease\w*|grie\w+|tragic\w*|tragedy|"
    r"suicide|missing|court|jailed|prison|sentenced)\b", re.I)
_LOOSE = re.compile(r"^[\s,;:—–-]+|(?<=\w)\s+(?=[,;:.!?])")   # a dropped tag's comma
_TAG = re.compile(r"\s*\[([a-z]+(?: [a-z]+){0,3})\]", re.I)   # a word or a few


class Governor:
    """The sounds of a voice that makes `keep`, held to `rate`; new_reply() at each
    reply, filter() as the voice's text transformer (sentence by sentence)."""

    def __init__(self, keep: Sequence[str], rate: str = "normal", *,
                 chance: Callable[[], float] = random.random,
                 choose: Callable[[Sequence[str]], str] = random.choice,
                 log: Callable[[str], None] | None = None,
                 debug: Callable[[str], None] | None = None) -> None:
        self.keep, self.rate = tuple(keep), RATES[rate]
        self._chance, self._choose = chance, choose
        self._log, self._debug = log or (lambda m: None), debug or (lambda m: None)
        self._recent: deque[frozenset[str]] = deque(maxlen=1)   # the last reply's sounds
        self._quiet = self.rate.gap             # replies since the last with a sound
        self._start()

    def _start(self) -> None:
        self._n = 0                             # sentences so far
        self._used: list[str] = []              # sounds kept
        self._added: list[str] = []             # of them, the Governor's own
        self._dropped: list[tuple[str, str]] = []
        self._held: str | None = None           # a filler the reply began with
        self._serious = False
        self._first = ""
        self._soon = self._quiet < self.rate.gap    # too soon after the last sound
        self._filler = self._chance() < self.rate.filler and not self._soon

    def new_reply(self, asked: str = "") -> None:
        """A reply begins; `asked`: the person's message it answers."""
        if not self._n:
            self._serious = self._serious or bool(SERIOUS.search(asked))
            return
        if self._held:
            self._dropped.append((self._held, "one sentence"))
        said = f" — {self._first[:50]!r}"
        if self._used or self._dropped:
            sounds = ", ".join(f"[{s}] ({'added' if s in self._added else 'llm'})"
                               for s in self._used) or "none"
            dropped = ", ".join(f"[{s}] ({why})" for s, why in self._dropped)
            self._log(f"sounds: {sounds}" + (f"; dropped {dropped}" if dropped else "") + said)
        else:
            self._debug("sounds: none" + said)
        self._recent.append(frozenset(self._used))
        self._quiet = 0 if self._used else self._quiet + 1
        self._start()
        self._serious = bool(SERIOUS.search(asked))

    def _recently(self, name: str) -> bool:
        return name in self._used or any(name in r for r in self._recent)

    def apply(self, text: str) -> str:
        """One sentence of the reply, its sounds governed."""
        text = unlabelled(text)
        words = without_sounds(text)
        if SERIOUS.search(words):
            self._serious = True
        if not self._n and words.strip():
            self._first = words
        text = without_sounds(text, self.keep)

        def judge(m: re.Match) -> str:
            name = m.group(1).lower()
            name = next((k for k in self.keep if name != k and re.search(rf"\b{k}", name)),
                        name)                   # "[heavy sigh]": a sigh
            opens = not self._n and not text[:m.start()].strip()
            why = ("unknown" if name not in self.keep
                   else "misused" if name == "shush" and opens
                   else "too soon" if self._soon
                   else "serious" if name not in SOMBRE and self._serious
                   else "repeat" if self._recently(name)
                   else "too many" if len(self._used) >= self.rate.most else "")
            if why:
                self._dropped.append((name, why))
                return ""
            if opens and name in LATE:
                self._held = name               # before the second sentence instead
                return ""
            self._used.append(name)
            return m.group(0)[:m.group(0).index("[")] + f"[{name}]"   # as the voice knows it
        cut = _TAG.sub(judge, text).strip()
        if cut != text.strip():                 # "[laugh], darling" without its laugh
            cut = _LOOSE.sub("", cut)
        text = cut
        if not text:                            # nothing but sounds, all dropped
            return ""
        if self._n == 1:
            lead, own = self._held, False
            if lead is None and self._filler and not self._used and not self._serious:
                fresh = [f for f in FILLERS if f in self.keep and not self._recently(f)]
                lead, own = (self._choose(fresh), True) if fresh else (None, False)
            if lead and lead in self._used:
                self._dropped.append((lead, "repeat"))
            elif lead and len(self._used) >= self.rate.most:
                if not own:
                    self._dropped.append((lead, "too many"))
            elif lead:
                self._used.append(lead)
                self._added += [lead] if own else []
                text = f"[{lead}] {text}"
            self._held = None
        self._n += 1
        return text

    def filter(self):
        """apply(), as a text transformer for a TTS service (add_text_transformer)."""
        async def transform(text: str, aggregation_type) -> str:
            return self.apply(text)
        return transform


try:
    from pipecat.frames.frames import (
        Frame,
        LLMFullResponseStartFrame,
        TTSSpeakFrame,
        UserStartedSpeakingFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class ReplyMarks(FrameProcessor):
        """Right before the voice: a new reply for the Governor at each user turn and
        each LLM reply — and at a rule's TTSSpeakFrame after the LLM's reply, which is
        an answer of its own (the pacer's headlines come after a user turn, as one)."""

        def __init__(self, governor: Governor, asked: Callable[[], str] = lambda: "") -> None:
            super().__init__()
            self._governor, self._asked = governor, asked
            self._llm = False                   # the reply being spoken is the LLM's

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, UserStartedSpeakingFrame):
                self._governor.new_reply()
                self._llm = False
            elif isinstance(frame, LLMFullResponseStartFrame) and \
                    direction == FrameDirection.DOWNSTREAM:
                self._governor.new_reply(self._asked())
                self._llm = True
            elif isinstance(frame, TTSSpeakFrame) and self._llm:
                self._governor.new_reply(self._asked())
                self._llm = False
            await self.push_frame(frame, direction)
except ModuleNotFoundError:  # pragma: no cover
    ReplyMarks = None  # type: ignore[assignment,misc]


# ------------------------------------------------------------------ report ----

_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d{3} .*? sounds: (.*?)(?: — '.*)?$")
_ITEM = re.compile(r"\[([a-z ]+)\] \((\w[\w ]*)\)")


def report(path: Path, since: float = 0.0) -> str:
    replies, with_sound = 0, 0
    kept: Counter = Counter()
    dropped: Counter = Counter()
    with open(path, errors="replace") as fh:
        for line in fh:
            m = _LINE.match(line.rstrip("\n"))
            if not m or datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").timestamp() < since:
                continue
            replies += 1
            body, _, gone = m.group(2).partition("; dropped ")
            items = _ITEM.findall(body)
            with_sound += bool(items)
            kept.update(items)
            dropped.update(_ITEM.findall(gone))
    if not replies:
        return "no replies with a sounds line"
    lines = [f"{replies} replies, {with_sound} with a sound "
             f"({100 * with_sound / replies:.0f}%; normal: at most every other reply)"]
    for (name, who), n in kept.most_common():
        lines.append(f"  [{name}] {who}: {n}")
    for (name, why), n in dropped.most_common():
        lines.append(f"  dropped [{name}] ({why}): {n}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    from mowca.announce import MOWCA_DIR
    parser = argparse.ArgumentParser(prog="python -m mowca.sounds")
    sub = parser.add_subparsers(dest="what", required=True)
    p = sub.add_parser("report", help="the voice's sounds, from the voice loop's log")
    p.add_argument("--log", default=str(MOWCA_DIR / "logs" / "voice.log"))
    p.add_argument("--since", help='"2026-10-21 08:00"')
    args = parser.parse_args(argv)
    since = datetime.strptime(args.since, "%Y-%m-%d %H:%M").timestamp() if args.since else 0.0
    print(report(Path(args.log), since))


if __name__ == "__main__":
    main()
