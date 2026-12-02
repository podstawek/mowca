"""What Mowca said, kept in the conversation even when it was cut off.

Talked over (or cut by a noise), a reply is kept by Pipecat only as far as it had
logged it as spoken: often nothing at all. Then the question looks unanswered, the
next words are joined to it ("What other components are you using?" + "Right.") and
it is answered again — Mowca said the same thing twice. So:

- ReplyRecorder (after the LLM) keeps each reply's text, the question it answered,
  and how long Mowca spoke before it was interrupted;
- ReplyMender (before the rules) puts what was heard into the conversation when the
  reply is missing there, or shorter than what was said: the whole sentences that fit
  the time spoken (Kokoro: ~12-14 characters a second), the one under way cut with
  "—".

Whisper also turns a short noise into "You" — its best-known hallucination; such a
transcript is dropped (NoiseFilter), so a cough is not a question. Over the music, or
the tail of Mowca's own voice, it made "Thank you." of under half a second of nothing
24 times in a day: each one a turn with words, so the music faded out and
the LLM answered the air. Its stock phrases ("Thank you.", "Bye.", "Thanks for
watching") are noise too when the speech was shorter than anyone says them.
"""

from __future__ import annotations

import difflib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from mowca.address import named

CHARS_PER_S = 13.0        # Kokoro, bm_george: 11.6-14.2 measured
SLACK_S = 0.5             # a sentence this close to its end counts as heard
_SENTENCES = re.compile(r"(?<=[.!?])\s+")
# Whisper's inventions from noise or silence: a whole transcript of just these
NOISE = {"you", "you.", "you?", "you!"}
# …and these, when the speech was shorter than SHORT_S — people take longer to say them
# (the 24: 0.38–0.60 s, with voice scores near zero)
SHORT_NOISE = {"thank you", "thanks", "thank you very much", "thank you for watching",
               "thanks for watching", "bye", "bye bye", "goodbye", "okay", "ok", "so", "oh",
               "hmm", "mm", "mm-hmm", "uh", "um", "yeah", "the", "i'm sorry", "sorry",
               "dziękuję", "dzięki", "dziękuję za uwagę", "do widzenia",
               "subtitles by the amara.org community", "napisy stworzone przez społeczność "
               "amara.org"}
SHORT_S = 0.65
# Mowca's own voice, heard back: it cuts Mowca off, and Whisper makes a few of its words of
# it — "A Mac." from "a Mac with an M3 Max", "Crash happened." from "the crash happened
# later", "Easy day." from "Busy day" — which were then answered ("Yes, a Mac.").
ECHO_WORDS = 6            # longer than this: someone talking, even in Mowca's words
ECHO_LIKENESS = 0.72      # "easy day" and "busy day": 0.75
# never taken for an echo: what a person says to cut in, whatever the reply had in it
CUTTING_IN = {"stop", "wait", "no", "nope", "yes", "yeah", "enough", "quiet", "hey", "sorry",
              "shut", "pause", "okay", "ok", "thanks", "please", "what", "why", "how", "who",
              "where", "when", "i", "you", "me", "more", "again", "right", "never"}


@dataclass
class Reply:
    asked: str                       # the user message it answered, as in the context
    text: str = ""
    started: float | None = None     # Mowca began speaking it
    spoken_s: float = 0.0
    interrupted: bool = False
    speaking: bool = False           # between Mowca starting and stopping


def _plain_words(text: str) -> list[str]:
    return re.findall(r"[\w'\u2019-]+", re.sub(r"\[+[^\]]*\]+", " ", text).lower())


def is_echo(said: str, reply: Reply | None) -> bool:
    """Was this Mowca's own reply coming back? Only of a reply it just cut off, a few words
    of it, nothing a person cutting in would say, and not its name."""
    if reply is None or not reply.interrupted or named(said):
        return False
    words = _plain_words(said)
    if not 0 < len(words) <= ECHO_WORDS or CUTTING_IN & set(words):
        return False
    spoken = _plain_words(reply.text)
    if len(words) == 1:                  # one word: exactly, and more than a little one
        return len(words[0]) >= 4 and words[0] in spoken
    n = len(words)
    heard_back = " ".join(words)
    return any(difflib.SequenceMatcher(None, heard_back, " ".join(spoken[i:i + n])).ratio()
               >= ECHO_LIKENESS for i in range(max(1, len(spoken) - n + 1)))


def heard(text: str, spoken_s: float, cps: float = CHARS_PER_S) -> str:
    """The part of a reply said in spoken_s: whole sentences, then the one under way
    cut off with "—"; all of it when the time covers it."""
    budget = (spoken_s + SLACK_S) * cps
    if budget >= len(text):
        return text.strip()
    out, used = [], 0.0
    for sentence in _SENTENCES.split(text.strip()):
        if used + len(sentence) <= budget:
            out.append(sentence)
            used += len(sentence) + 1
            continue
        words, part = sentence.split(), []
        for w in words:
            if used + len(" ".join([*part, w])) > budget:
                break
            part.append(w)
        if part:
            out.append(" ".join(part) + " —")
        break
    return " ".join(out)


def unheard(text: str, spoken_s: float, cps: float = CHARS_PER_S) -> str:
    """What is left to say of a reply cut off after spoken_s: from the sentence under
    way (said again whole) to the end; "" when it was all said."""
    budget = (spoken_s + SLACK_S) * cps
    sentences = _SENTENCES.split(text.strip())
    used = 0.0
    for i, sentence in enumerate(sentences):
        if used + len(sentence) > budget:
            return " ".join(sentences[i:])
        used += len(sentence) + 1
    return ""


def restored(messages: list[dict], reply: Reply) -> list[dict]:
    """The messages with the whole of `reply` as the answer to its question: Mowca
    carried on and said the rest (address.py)."""
    i = next((k for k in range(len(messages) - 1, -1, -1)
              if messages[k].get("role") == "user" and messages[k].get("content") == reply.asked),
             None)
    if i is None:
        return messages
    out = list(messages)
    j = i + 1
    while j < len(out) and (out[j].get("role") == "tool" or out[j].get("tool_calls")):
        j += 1
    if j < len(out) and out[j].get("role") == "assistant":
        out[j] = {**out[j], "content": reply.text.strip()}
    else:
        out.insert(j, {"role": "assistant", "content": reply.text.strip()})
    return out


def _norm(text: str) -> str:
    return re.sub(r"\W+", " ", text.lower()).strip()


def mend(messages: list[dict], reply: Reply) -> list[dict] | None:
    """The messages with the interrupted reply's heard part in place, or None when
    nothing needs mending."""
    if not reply.interrupted or not reply.text.strip() or reply.started is None \
            or "[[" in reply.text:            # news read line by line: pacer.py keeps its own
        return None
    said = heard(reply.text, reply.spoken_s)
    if not said:
        return None
    i = next((k for k in range(len(messages) - 1, -1, -1)
              if messages[k].get("role") == "user" and messages[k].get("content") == reply.asked),
             None)
    if i is None:
        return None
    j = i + 1
    while j < len(messages) and (messages[j].get("role") == "tool"
                                 or messages[j].get("tool_calls")):
        j += 1
    out = list(messages)
    if j == len(messages) or messages[j].get("role") == "user":
        out.insert(j, {"role": "assistant", "content": said})       # nothing kept
        return out
    kept = messages[j].get("content")
    if messages[j].get("role") == "assistant" and isinstance(kept, str) \
            and _norm(reply.text).startswith(_norm(kept)) and len(_norm(said)) > len(_norm(kept)):
        out[j] = {**messages[j], "content": said}                   # kept too little
        return out
    return None


def is_noise(transcript: str, speech_s: float | None = None, hint: str = "") -> bool:
    """Whisper's word for a noise: "You" whatever the length; its stock phrases when
    the speech (`speech_s`, the VAD's; None: unknown) was too short to have said them;
    its prompt (`hint`, address.HINT) given back — or the end of it, past the name: a
    hint naming the town ("Talking to Mowca in Kinsale, Cork.") can come back as
    "Kinsale, Cork." for a noise."""
    text = transcript.strip().lower()
    if text in NOISE or (hint and _norm(text) == _norm(hint)):
        return True
    if hint and (said := _norm(text)) and len(said.split()) >= 2 \
            and _norm(hint).endswith(" " + said) and not named(said):
        return True
    if hint and _from_hint(_norm(text).split(), _norm(hint).split()):
        return True
    plain = re.sub(r"[^\w' -]+", "", text).strip()
    return plain in SHORT_NOISE and speech_s is not None and speech_s < SHORT_S


def _from_hint(said: list[str], hint: list[str]) -> bool:
    """The prompt given back with words left out or misspelt: "Talking to Mowca, Cork."
    (taken in the conversation's window as a turn — and the news read for
    "Cork"), "Mowca in Kinsale, Cork.", "Talking to Mowca in Kinsal." Three
    words or more, each one of the hint's in its order: a real call is not made of it."""
    from difflib import SequenceMatcher

    if len(said) < 3 or len(said) >= len(hint) + 1:
        return False
    i = 0
    for word in said:
        while i < len(hint) and not (word == hint[i] or (
                len(hint[i]) > 3 and SequenceMatcher(None, word, hint[i]).ratio() >= 0.75)):
            i += 1
        if i == len(hint):
            return False
        i += 1
    return True


try:
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        Frame,
        InterruptionFrame,
        LLMContextFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
        TranscriptionFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class Replies:
        """The last reply, shared by the recorder and the mender."""

        def __init__(self) -> None:
            self.last: Reply | None = None

    class ReplyRecorder(FrameProcessor):
        """After the LLM: each reply's text, and how long it was spoken."""

        def __init__(self, context, replies: Replies,
                     clock: Callable[[], float] = time.monotonic) -> None:
            super().__init__()
            self._context, self._replies, self._clock = context, replies, clock

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            r = self._replies.last
            if isinstance(frame, LLMFullResponseStartFrame) and \
                    direction == FrameDirection.DOWNSTREAM:
                asked = next((m.get("content") for m in reversed(self._context.get_messages())
                              if m.get("role") == "user"), None)
                self._replies.last = Reply(asked if isinstance(asked, str) else "")
            elif isinstance(frame, LLMTextFrame) and r is not None and not r.interrupted:
                r.text += frame.text
            elif isinstance(frame, BotStartedSpeakingFrame) and r is not None and r.text:
                r.speaking = True
                if r.started is None:
                    r.started = self._clock()
            elif isinstance(frame, BotStoppedSpeakingFrame) and r is not None \
                    and r.started is not None and not r.interrupted:
                r.speaking, r.spoken_s = False, self._clock() - r.started
            elif isinstance(frame, InterruptionFrame) and r is not None and r.speaking \
                    and not r.interrupted:      # cut off while speaking — not after it
                r.interrupted, r.spoken_s = True, self._clock() - r.started
            await self.push_frame(frame, direction)

    class ReplyMender(FrameProcessor):
        """Before the rules: an interrupted reply's heard part, into the conversation."""

        def __init__(self, replies: Replies, log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._replies, self._log = replies, log or (lambda m: None)

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            r = self._replies.last
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM \
                    and r is not None and r.interrupted:
                mended = mend(frame.context.get_messages(), r)
                if mended is not None:
                    frame.context.set_messages(mended)
                    self._log(f"replies: kept what was heard of a reply cut off after "
                              f"{r.spoken_s:.1f} s — {heard(r.text, r.spoken_s)[:80]!r}")
                self._replies.last = None
            await self.push_frame(frame, direction)

    class NoiseFilter(FrameProcessor):
        """After STT: "You" from a noise is not something said; nor "Thank you." from
        under SHORT_S of speech (the turn's length by the activity board's VAD marks)."""

        def __init__(self, log: Callable[[str], None] | None = None,
                     clock: Callable[[], float] = time.monotonic, hint: str = "") -> None:
            super().__init__()
            self._log = log or (lambda m: None)
            self._clock, self._hint = clock, hint

        def _speech_s(self) -> float | None:
            from mowca.activity import BOARD
            turn = BOARD.turn
            if turn is None:
                return None
            return (turn.vad_stopped_at or self._clock()) - turn.started

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, TranscriptionFrame):
                speech_s = self._speech_s()
                if is_noise(frame.text, speech_s, self._hint):
                    length = f" from {speech_s:.2f} s" if speech_s is not None else ""
                    self._log(f"replies: {frame.text!r} dropped — Whisper's word for a "
                              f"noise{length}")
                    from mowca.activity import BOARD
                    BOARD.answered()    # the turn is over: the music comes back
                    return
            await self.push_frame(frame, direction)
except ModuleNotFoundError:  # pragma: no cover
    ReplyRecorder = ReplyMender = NoiseFilter = Replies = None  # type: ignore[assignment,misc]
