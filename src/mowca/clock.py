"""Time awareness: Mowca always knows the current date and time.

Every user message is stamped, once, with the local time it was said — the day's
first with the date, `[Monday 28 September 2026, 21:43 IST (UTC+01:00)] what's on
tomorrow?`, the rest with the time only, `[21:47] and the day after?` (stamps had been
half of the conversation's tokens) — the
offset because "IST" alone is ambiguous (Qwen once took it for India's +05:30) —
just before it is
first sent to the LLM. The static system instruction (TIME_INSTRUCTION, part of
speech.reply_instruction) says what the stamps mean, so "yesterday", "tomorrow",
"in three hours" and "what did I ask this morning?" all resolve.

Why stamps and not a clock in the system prompt: the llama.cpp prefix cache
reuses everything up to the first changed token. A
time that changes in the system prompt would force the whole conversation to be
re-read every turn (+14 ms per 100 tokens); a stamp on each new message is
append-only — ~15 tokens, ~2 ms — and the history keeps when each thing was said.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, MutableSequence

TIME_INSTRUCTION = (
    "Each message from the person begins with when it was said, in square brackets: the "
    "first message of a day with the full local date, time and offset from UTC (the house "
    "is in Ireland), the later ones that day with the time only, like [20:08] — same date "
    "as the last full one. Use them for "
    "anything about time — the time now, today, yesterday, tomorrow, 'in three hours', how "
    "long ago something was said. Never read the brackets or the timestamp format aloud; "
    "say times naturally. The time is on the 24-hour clock: 20:08 is eight minutes past "
    "eight in the evening (eight oh-eight), never 'twenty past eight'; 20:20 is twenty past "
    "eight. Your own replies never begin with a time or anything in "
    "square brackets."
)

# Full: "[Saturday 3 October 2026, 18:17 IST (UTC+01:00), voice: Alex]" — the first of a
# day; short: "[18:17, voice: Alex]" after it. Stamps were half of the conversation's
# tokens (about 25 each), so a day's date is said once.
# after the time: ", voice: Alex" (voices.py), ", screen showed: 12°C" (screen.py)
_EXTRA = r"(?:, (?:voice|screen showed): [^,\]]*)*"
_FULL = re.compile(r"^\[(?P<date>[A-Z][a-z]+day \d{1,2} [A-Z][a-z]+ \d{4}), "
                   r"(?P<time>\d{2}:\d{2})(?P<zone>[^,\]]*)(?P<voice>" + _EXTRA + r")\]")
_SHORT = re.compile(r"^\[(?P<time>\d{2}:\d{2})(?P<voice>" + _EXTRA + r")\]")
_STAMPED = re.compile(r"^\[(?:[A-Z][a-z]+day \d{1,2} [A-Z][a-z]+ \d{4}, )?\d{2}:\d{2}"
                      r"(?:[^\]]*)\]")
_STAMP = re.compile(_STAMPED.pattern + r"\s*")
# a stamp the LLM copied to the start of its own reply (full or short, voice or not)
_REPLY_STAMP = re.compile(r"\[(?:[A-Z][a-z]+day \d{1,2} [A-Z][a-z]+ \d{4}, )?\d{1,2}:\d{2}"
                          r"[^\]]*\]\s*")
# a reply that begins by copying a note — "[Calculated exactly 5 + 5] = 10", or a whole
# reply of "[Calculated exactly 15 hours 3 minutes until battery must switch off]"
# — would be read aloud, brackets and all; "[[" is the pacer's key-words tag;
# kept: "[clear throat]", the voice's one sound of two words (speech.SOUNDS), and "[laughs]"
_REPLY_NOTE = re.compile(r"\[(?!\[|clear throat\])(?=[^\]\n]* )[^\]\n]{3,200}\]\s*")


def unstamp(text: str) -> str:
    """The message without its leading time stamp."""
    return _STAMP.sub("", text, count=1)


_CURLY = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


def plain(text: str) -> str:
    """Straight quotes. Qwen writes "I'll" with a U+2019 apostrophe as often as not; every rule
    matches "i'll": a promise to think it through with a curly apostrophe was never kept.
    What a person said and what the LLM replied both go through this
    before any rule reads them."""
    return text.translate(_CURLY)


_VOICE = re.compile(r", voice: (?P<name>[^\],]+)")


def voice_of(text: str) -> str | None:
    """The person named by voice in the message's stamp — "[…, voice: Alex] …" gives
    "Alex"; None without a stamp or a voice, and for "unknown" or "can't tell …". Of
    "Alex, then Sam" (two voices in one message) the first."""
    m = _STAMPED.match(text)
    v = _VOICE.search(m.group(0)) if m else None
    if not v:
        return None
    name = v.group("name").strip()
    return None if not name or name.startswith(("unknown", "can't tell")) else name


def said_by_person(text: str) -> bool:
    """True for what a person said; False for Mowca's own prompts that travel as
    user messages (news, warnings, greetings, deep answers) — those all start
    with a bracket once the time stamp is off."""
    return not unstamp(text).startswith("[")


def stamp(now: time.struct_time | None = None) -> str:
    """`[Monday 28 September 2026, 21:43 IST (UTC+01:00)]` — local time, zone
    name and its UTC offset (a name alone like IST is ambiguous)."""
    now = now or time.localtime()
    if now.tm_gmtoff is None:  # e.g. from strptime: let the zone rules decide DST
        now = time.localtime(time.mktime(now))
    off = now.tm_gmtoff
    sign, off = ("+" if off >= 0 else "-"), abs(off)
    zone = time.strftime("%Z", now)
    return (f"[{time.strftime('%A', now)} {now.tm_mday} {time.strftime('%B %Y, %H:%M', now)}"
            f"{' ' + zone if zone else ''} (UTC{sign}{off // 3600:02d}:{off % 3600 // 60:02d})]")


def unstamped_person(messages: MutableSequence[dict]) -> dict | None:
    """The newest message a person said that is not stamped yet."""
    return next((m for m in reversed(messages) if m.get("role") == "user"
                 and isinstance(m.get("content"), str) and not _STAMPED.match(m["content"])
                 and not m["content"].startswith("[")), None)


def _day(now: time.struct_time) -> str:
    return f"{time.strftime('%A', now)} {now.tm_mday} {time.strftime('%B %Y', now)}"


def last_date(messages) -> str | None:
    """The date of the last full stamp: "Saturday 3 October 2026"."""
    for m in reversed(list(messages)):
        content = m.get("content")
        if m.get("role") == "user" and isinstance(content, str) and (f := _FULL.match(content)):
            return f.group("date")
    return None


def began(messages) -> float | None:
    """When the conversation began: the time of its first full stamp (after a trim,
    of the first message left), as a timestamp — or None."""
    for m in messages:
        content = m.get("content")
        if m.get("role") == "user" and isinstance(content, str) and (f := _FULL.match(content)):
            try:
                return time.mktime(time.strptime(f"{f.group('date')} {f.group('time')}",
                                                 "%A %d %B %Y %H:%M"))
            except ValueError:
                return None
    return None


def dated(content: str, full: str) -> str:
    """A short stamp made full again, with the date and zone of another full stamp —
    for the first message left after a trim dropped the one that carried the date."""
    short, ref = _SHORT.match(content), _FULL.match(full)
    if not short or not ref:
        return content
    return (f"[{ref.group('date')}, {short.group('time')}{ref.group('zone')}"
            f"{short.group('voice') or ''}]" + content[short.end():])


def stamp_messages(messages: MutableSequence[dict], now: time.struct_time,
                   voice: str | None = None, screen: str | None = None) -> int:
    """Stamp, in place, every user message not stamped yet. Returns how many.

    Only new messages are ever unstamped (earlier ones were stamped on their
    way to the LLM), so this never rewrites history — the prefix cache holds.
    `voice` (mowca/voices.py) goes into the stamp of the newest thing a person said:
    `[… (UTC+01:00), voice: Alex]` — inside the bracket, so unstamp() still finds it all.
    `screen` (screen.ScreenLog): what the screen showed since then — `, screen showed: …`.
    """
    spoken = unstamped_person(messages) if voice or screen else None
    today = _day(now if now.tm_gmtoff is not None else time.localtime(time.mktime(now)))
    known = last_date(messages)
    count = 0
    for message in messages:
        content = message.get("content")
        if message.get("role") == "user" and isinstance(content, str) \
                and not _STAMPED.match(content):
            if known == today:
                mark = f"[{now.tm_hour:02d}:{now.tm_min:02d}]"
            else:
                mark, known = stamp(now), today
            if message is spoken and voice:
                mark = f"{mark[:-1]}, voice: {voice}]"
            if message is spoken and screen:
                mark = f"{mark[:-1]}, screen showed: {screen}]"
            message["content"] = f"{mark} {content}"
            count += 1
    return count


try:  # the voice loop's processor
    from pipecat.frames.frames import Frame, LLMContextFrame
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class TimeStamper(FrameProcessor):
        """Between the user aggregator and the LLM: stamps new user messages."""

        def __init__(self, clock: Callable[[], time.struct_time] = time.localtime,
                     voice: Callable[[], Awaitable[str | None]] | None = None,
                     screen: Callable[[], str | None] | None = None,
                     log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._clock = clock
            self._voice = voice           # voices.VoiceListener.who: who said it
            self._screen = screen         # screen.ScreenLog.since: what it showed
            self._log = log or (lambda m: None)

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMContextFrame):
                messages = frame.context.get_messages()
                person = unstamped_person(messages)
                voice = await self._who() if self._voice and person else None
                screen = self._screen() if self._screen and person else None
                stamp_messages(messages, self._clock(), voice, screen)
            await self.push_frame(frame, direction)

        async def _who(self) -> str | None:
            """The voice, or no voice: a failure there must not lose the message (an
            empty voiceprint raised in here and "Thank you." never reached the LLM
            )."""
            try:
                return await self._voice()
            except asyncio.CancelledError:
                raise
            except Exception as e:                  # anything: the stamp goes on without
                self._log(f"voices: failed — {type(e).__name__}: {e}; no voice in the stamp")
                return None

    from pipecat.frames.frames import (
        InterruptionFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )

    class StampScrubber(FrameProcessor):
        """Right after the LLM: a reply that begins with a time stamp — the LLM copying the
        "[18:29, voice: Alex]" before each message, spoken aloud (7 replies
        that day) — or with a copied note ("[Calculated exactly …]") has it
        removed before speech, the screen and the history see it. Only a reply's first
        characters wait, and only when they start with "[" (not the pacer's "[[").
        """

        HOLD = 200                    # past this with no "]", it is not a note: let it go

        def __init__(self, log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._log = log or (lambda m: None)
            self._head: str | None = None          # held text at a reply's start; None: done
            self._trim = False                     # a note was cut: "= 10" loses its "="

        async def _flush(self, direction: FrameDirection) -> None:
            text = (self._head or "").lstrip()
            if self._trim:                          # "[Calculated exactly 5 + 5] = 10"
                text = text.lstrip("=:;,- ")
            if text:                                # a reply's leading spaces: dropped
                await self.push_frame(LLMTextFrame(text), direction)
            self._head, self._trim = None, False

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMFullResponseStartFrame):
                self._head, self._trim = "", False
            elif isinstance(frame, LLMTextFrame) and self._head is not None:
                self._head += frame.text
                head = self._head.lstrip()
                if not head:
                    return
                if head[0] != "[" or head.startswith("[["):
                    await self._flush(direction)
                    return
                if "]" not in head and len(head) < self.HOLD:
                    return                          # wait for the rest of the bracket
                stamp = _REPLY_STAMP.match(head) or _REPLY_NOTE.match(head)
                if stamp:
                    what = "the time stamp" if _REPLY_STAMP.match(head) else "a copied note"
                    self._log(f"reply: removed {what} it began with: {stamp.group(0)!r}")
                    self._head = head[stamp.end():]
                    self._trim = what != "the time stamp"
                    if not self._head.strip():
                        return                      # the words come in the next piece
                await self._flush(direction)
                return
            elif isinstance(frame, LLMFullResponseEndFrame):
                await self._flush(direction)
            elif isinstance(frame, InterruptionFrame):
                self._head = None
            await self.push_frame(frame, direction)
except ModuleNotFoundError:  # pragma: no cover
    TimeStamper = StampScrubber = None  # type: ignore[assignment,misc]
