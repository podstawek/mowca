"""Context notes for the LLM — the one shape every injector shares.

Between the TimeStamper and the LLM, each injector looks at the newest user
message and may append one bracketed note to it: the job digest (lan_jobs.py), the
machines' readings (house.py), the Spark's acknowledgement or status (deep.py),
Mowca's own battery (power.py). The rules live here, once:

- only what a *person* said — never Mowca's own prompts (news, warnings,
  greetings, deep answers), which also travel as user messages;
- once per message — an injector skips a message that already carries its mark;
- append-only, never rewriting history, so the llama.cpp prefix cache holds;
- each sees what the person said (with its time stamp) — not the notes earlier
  injectors appended: an explore note saying "do not offer to think it through"
  once started a second, deep-answer job;
- a sentence the speech recogniser split in two ("Any recent news from week
  two?" / "Wikipedia", both unanswered) is read as one: the halves before the
  last, with no reply between, are joined in front of it;
- no stock phrases: a rule that opts in (`varied = True` — the ones that confirm
  something done: writing or a colour on the screen, a Japanese or Irish word shown,
  the brightness) carries, from the second time in a conversation, what Mowca already
  said after its notes and asks for other words this time. Seven replies in a row were
  "X is on the screen". A scan of the conversation's strings: no LLM
  call, no delay.
"""

from __future__ import annotations

import re as _re

from mowca.address import OVERHEARD
from mowca.clock import plain, said_by_person, unstamp

JOIN = 3  # at most this many unanswered pieces are read as one sentence

# the LLM copying the notes' shape: "[Calculated exactly 5 + 5] = 10" as its whole reply
# — the StampScrubber drops such an opening too; this keeps it from happening
NOTES_INSTRUCTION = (
    "Notes in square brackets inside the messages are for you alone: use what they say, "
    "but never write square brackets or repeat a note — say the facts in your own words.")


def person_said(messages: list[dict]) -> str:
    """The newest person message without notes, with the unanswered pieces just
    before it joined in front (the time stamp stays the newest one's) — not those heard
    while Mowca kept quiet: "Is the music playing?" overheard was answered with the
    "Mowca, come back" after it."""
    last = messages[-1]["content"]
    stamp = last[:len(last) - len(unstamp(last))]
    pieces = []
    for m in reversed(messages):
        content = m.get("content")
        if m.get("role") != "user" or not isinstance(content, str) \
                or not said_by_person(content) or len(pieces) >= JOIN \
                or (pieces and OVERHEARD in content):
            break
        pieces.append(plain(unstamp(content.split("\n[", 1)[0])).strip())
    return stamp + " ".join(reversed(pieces))


# ------------------------------------------------------------------ variety ----
# Every screen note ended "say in one short sentence what is on the screen", and Mowca
# said "An angry face is on the screen.", "Rain is on the screen.", "The kanji for sun is
# on the screen." seven times in a row. From the second time in a
# conversation, a rule that opts in shows the LLM what it said before and asks for
# another way of saying it — short, in the moment.
VARIETY_LOOKBACK = 3           # the latest replies quoted back
VARIETY_REPLY_CHARS = 90
VARIETY_EXAMPLES = ('"Here it is."', '"OK, showing it now."', '"There you go."',
                    '"Up on the screen."')
_PACER_TAGS = _re.compile(r"\[\[.*?\]\]\s*")       # the pacer's key words, not spoken


def said_before(messages: list[dict], marks: tuple[str, ...]) -> list[str]:
    """Mowca's replies to this rule's earlier notes in this conversation, oldest first:
    for each user message carrying one of `marks`, the assistant message that followed
    it (none when the person spoke again before Mowca answered)."""
    out = []
    for i, m in enumerate(messages[:-1]):
        content = m.get("content")
        if m.get("role") != "user" or not isinstance(content, str) \
                or not any(mark in content for mark in marks):
            continue
        for n in messages[i + 1:]:
            if n.get("role") == "user":
                break
            reply = n.get("content") if n.get("role") == "assistant" else None
            if isinstance(reply, str) and reply.strip():
                out.append(_re.sub(r"\s+", " ", _PACER_TAGS.sub("", plain(reply))).strip())
                break
    return out


def variety_note(replies: list[str], examples: tuple[str, ...] = VARIETY_EXAMPLES) -> str | None:
    """The hint appended to a rule's note from the second time: what was said, and that
    this time it is to be said another way."""
    if not replies:
        return None
    quoted = " / ".join(f'"{r[:VARIETY_REPLY_CHARS]}"' for r in replies[-VARIETY_LOOKBACK:])
    times = "once" if len(replies) == 1 else f"{len(replies)} times"
    return (f"[You have done this {times} already in this conversation and said: {quoted}. "
            "Say it another way this time — a different opening and shape, short and in the "
            f"moment, like {', '.join(examples)} — never the same sentence again; the facts "
            "stay as the note gives them.]")


SLOW_RULE_S = 0.05     # a rule taking longer is logged at INFO: it delays every reply


def _timed(name: str, seconds: float, answered: bool) -> None:
    """Every rule runs before the LLM on every message: its time is the reply's delay
    (python -m mowca.latency report sums them per turn)."""
    from loguru import logger

    ms = seconds * 1000
    if seconds >= SLOW_RULE_S:
        logger.info(f"rules: {name} took {ms:.0f} ms" + (" (answered)" if answered else ""))
    else:
        logger.debug(f"rules: {name} {ms:.1f} ms" + (" (answered)" if answered else ""))


# A note that takes the whole message: what is said in answer to a trivia question is an
# answer, not a request — "Cork" for "Which county is Passage West in?" also brought the
# day's Cork news, and Mowca read the bulletin instead of saying "right".
# A rule whose note starts with one of these runs before the request rules; the rest
# leave the message alone.
CLAIMS: tuple[str, ...] = ("[Trivia",)

try:
    from pipecat.frames.frames import Frame, LLMContextFrame
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class ContextInjector(FrameProcessor):
        """Subclasses set `marks` (what their notes start with) and implement
        `note()`, which returns the note to append, or None. A message that already
        carries one of CLAIMS is another rule's whole: no note is added to it."""

        marks: tuple[str, ...] = ()
        varied = False                      # True: from the second time, "say it another way"
        variety_examples = VARIETY_EXAMPLES

        async def note(self, text: str, messages: list[dict]) -> str | None:
            raise NotImplementedError

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMContextFrame):
                messages = frame.context.get_messages()
                last = messages[-1] if messages else None
                content = last.get("content") if last else None
                if (last is not None and last.get("role") == "user" and isinstance(content, str)
                        and said_by_person(content)
                        and not any(mark in content for mark in (*self.marks, *CLAIMS))):
                    import time

                    from mowca.activity import BOARD  # the strip's rules half-bar
                    from mowca.provenance import LEDGER, describe_note  # what was used
                    LEDGER.turn(plain(unstamp(content).split("\n")[0]))
                    BOARD.begin("rules", mark=False)
                    extra = None
                    started = time.perf_counter()
                    try:
                        extra = await self.note(person_said(messages), messages)
                    finally:
                        BOARD.end("rules", used=bool(extra))
                        _timed(type(self).__name__, time.perf_counter() - started, bool(extra))
                    if extra:
                        if self.varied:
                            hint = variety_note(said_before(messages, self.marks),
                                                self.variety_examples)
                            if hint:
                                extra = f"{extra}\n{hint}"
                        last["content"] = f"{content}\n{extra}"
                        LEDGER.used(describe_note(extra))
            await self.push_frame(frame, direction)
except ModuleNotFoundError:  # pragma: no cover
    ContextInjector = None  # type: ignore[assignment,misc]


# ------------------------------------------------------------------ corrections ----
# Mowca cannot tell when its own answer is wrong — the first one sounds as sure as
# any other ("1 minute and 3 seconds" for four minutes). What it can do
# is react when the person says so: begin with "Hold on, let me check that again",
# work it out again from what the conversation shows, and say plainly when it can't
# confirm a figure instead of offering a fresh guess.
_CORRECTION = _re.compile(
    r"\b(?:you'?re wrong|you are wrong|that'?s (?:wrong|not right|not correct|not true)|"
    r"that is (?:wrong|not right|not correct)|(?:that'?s |it'?s )?incorrect|wrong answer|"
    r"you made a mistake|you got (?:it|that) wrong|that doesn'?t (?:add up|make sense)|"
    r"are you sure|check (?:that|it|this) again|double[- ]check|recheck|think again|"
    r"no,? (?:it|that) (?:was|is|isn'?t|wasn'?t)|you (?:recorded|said|told me|wrote) .{0,60}"
    r"\b(?:and|but)\b|mylisz się|nie(?:prawda| zgadza się)|to (?:jest )?źle|sprawdź (?:to )?"
    r"jeszcze raz)", _re.I)
CORRECTION_NOTE = (
    "[The person says your last answer may be wrong. Begin with \"Hold on, let me check that "
    "again.\" Then work it out again only from the notes, time stamps and facts in this "
    "conversation — not from your earlier answer. If your answer was right, say it checks "
    "out; if it was wrong, say so plainly and give the right figure; if it cannot be "
    "confirmed from what is here, say that instead of offering a new guess.]")


def is_correction(text: str) -> bool:
    return bool(_CORRECTION.search(text))


try:
    class CorrectionInjector(ContextInjector):
        """ "That's wrong" / "are you sure?" / "you recorded it at 7:13, and…" right
        after an answer: check again, out loud, from the conversation only."""

        marks = ("[The person says your last answer may be wrong",)

        async def note(self, text: str, messages: list[dict]) -> str | None:
            answered = any(m.get("role") == "assistant" for m in messages[:-1])
            if not (answered and is_correction(unstamp(text))):
                return None
            exact = recalculated(messages)
            if exact:
                return (CORRECTION_NOTE[:-1] + f" Worked out again exactly, just now: {exact} "
                        "— this is right; use it, not your earlier answer or a time stamp.]")
            return CORRECTION_NOTE

    def recalculated(messages: list[dict]) -> str:
        """The person's question before the correction, calculated again — "that's wrong"
        after the time: Qwen re-read the stamp 20:08 as "twenty past eight" and said it
        checked out."""
        from mowca import calc

        earlier = [m["content"] for m in messages[:-1] if m.get("role") == "user"
                   and isinstance(m.get("content"), str) and said_by_person(m["content"])]
        if not earlier:
            return ""
        question = unstamp(earlier[-1]).split("\n")[0]
        try:
            found = calc.calculate_from_text(question)
        except Exception:  # a calculation that fails is not offered
            return ""
        return found[1] if found and found[0] != "none" else ""
except TypeError:  # pragma: no cover — no pipecat (ContextInjector is None)
    CorrectionInjector = None  # type: ignore[assignment,misc]
