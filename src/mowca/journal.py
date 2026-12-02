"""Heard in passing: what is said near Mowca, kept without being asked, and summarised
by the Spark — less reliable than what it was asked to remember (memory.py), and kept
apart from it.

- **Heard:** every turn, as transcribed, with its voice and how it was heard — said to
  Mowca, Mowca's own replies, overheard while told to keep quiet, or not said to it
  (the address gate's, nobody in view: TV and talk across the room). Kept in a list and
  written out in the background (`flush`), never on a turn's path.
- **Summarised:** when the talk has been quiet for `quiet_s` and the Spark is free, a
  stretch of it (up to `max_span_s`) goes to the Spark: who said what and when, in a few
  sentences, and the facts it heard about the people and their plans, each with who
  said it and when. A stretch too short to matter is marked done unsent.
- **Known how:** a note when a message names a fact's subject ("[Heard in passing — not
  confirmed …]"), and "what did we talk about yesterday?" / "what did Sam say about
  the trip?" gets the summaries of the time asked about. Never the system prompt:
  these were never confirmed — misheard, the TV, a joke.
- **Where:** ~/.mowca/journal.db (mode 600). Review: `python -m mowca.journal`.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import sqlite3
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from mowca.clock import began, said_by_person, unstamp

TO_MOWCA, MOWCA, OVERHEARD, NOT_TO_MOWCA = "to Mowca", "Mowca", "overheard", "not to Mowca"
CHECK_S = 120.0               # how often the summariser looks
QUIET_S = 600.0               # a stretch is over after this long with nothing said
MAX_SPAN_S = 3600.0           # a stretch longer than this is summarised in parts
MAX_ROWS = 300                # … and so is one of more lines (the TV on for hours)
MIN_WORDS = 12                # people's words in a stretch worth sending
MAX_TRIES = 3                 # a stretch the Spark can't summarise is given up after
NOTES_SHOWN = 3               # heard facts in one note
SUMMARIES_SHOWN = 6           # summaries for "what did we talk about…?"
SKIPPED, FAILED = -1, -2      # summary ids for stretches not sent / given up
LOOSE_SHOWN = 12              # lines not summarised, with a recall
LAST_SHOWN = 6                # the last lines before this conversation, for "how long…"

_STOP = frozenset((
    "a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "at", "for", "from",
    "with", "about", "by", "is", "are", "was", "were", "be", "been", "it", "its", "this",
    "that", "these", "those", "there", "here", "what", "which", "who", "when", "where",
    "why", "how", "do", "does", "did", "i", "you", "he", "she", "we", "they", "me", "my",
    "your", "our", "their", "his", "her", "him", "us", "them", "have", "has", "had", "not",
    "no", "yes", "please", "mowca", "said", "says", "say", "tell", "told", "talk", "talked",
    "will", "would", "can", "could", "should", "going", "just", "like", "know", "think",
    "want", "get", "got", "some", "any", "all", "one", "out", "now", "then", "also", "very",
    "really", "okay", "yeah", "well", "today", "yesterday", "tomorrow"))
# capitalised but no name: a sentence's first word, days, months
_NOT_NAMES = frozenset((
    "what", "how", "can", "could", "tell", "please", "yes", "no", "ok", "okay", "hey", "so",
    "and", "the", "do", "does", "did", "is", "are", "i'm", "it's", "that's", "there",
    "here", "when", "where", "why", "who", "which", "mowca", "today", "tomorrow",
    "yesterday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday", "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "a", "an", "in", "on", "at", "to",
    "i", "you", "he", "she", "we", "they", "it", "my", "your", "our", "but", "if", "or",
    "let", "let's", "would", "will", "have", "has", "was", "were", "be", "just", "now",
    "well", "oh", "ah", "hmm", "right", "sure", "good", "great", "thanks", "thank"))


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-ząćęłńóśźż0-9']+", text.lower())
            if w not in _STOP and len(w) > 2}


def names(text: str) -> set[str]:
    return {w for w in re.findall(r"\b[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż']+", text)
            if w.lower() not in _NOT_NAMES}


@dataclass
class Heard:
    id: int
    ts: float
    who: str
    said: str
    how: str


@dataclass
class Note:
    id: int
    ts: float
    who: str
    about: str
    note: str
    keys: frozenset[str] = frozenset()
    named: frozenset[str] = frozenset()


@dataclass
class Summary:
    id: int
    start: float
    end: float
    text: str


def _when(ts: float, now: float | None = None) -> str:
    """ "today 14:52", "yesterday 09:10", "Sat 25 Oct 14:52"."""
    then = datetime.fromtimestamp(ts)
    today = datetime.fromtimestamp(time.time() if now is None else now).date()
    if then.date() == today:
        return f"today {then:%H:%M}"
    if then.date() == today - timedelta(days=1):
        return f"yesterday {then:%H:%M}"
    return f"{then:%a %-d %b %H:%M}"


# ---------------------------------------------------------------------- store ----

class Journal:
    def __init__(self, path: str | Path = "~/.mowca/journal.db") -> None:
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = not self.path.exists()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        if new:
            os.chmod(self.path, 0o600)
        self.db.executescript(
            "create table if not exists heard (id integer primary key, ts real not null, "
            "who text not null, said text not null, how text not null, summary integer);"
            "create index if not exists heard_open on heard (summary, ts);"
            "create table if not exists summaries (id integer primary key, start real not "
            "null, end real not null, made real not null, text text not null);"
            "create table if not exists notes (id integer primary key, summary integer not "
            "null, ts real not null, who text not null, about text not null, note text not "
            "null);")
        self.db.commit()
        self._queue: list[tuple[float, str, str, str]] = []
        self.last_ts = self.db.execute("select max(ts) from heard").fetchone()[0] or 0.0
        self.notes = [self._note(r) for r in self.db.execute(
            "select id, ts, who, about, note from notes order by ts")]

    @staticmethod
    def _note(r) -> Note:
        return Note(r[0], r[1], r[2], r[3], r[4], frozenset(words(f"{r[3]} {r[4]}")),
                    frozenset(names(f"{r[3]} {r[4]}")))

    # heard: queued on the turn's path, written in the background
    def add(self, who: str, said: str, how: str, ts: float | None = None) -> None:
        said = said.strip()
        if said:
            ts = time.time() if ts is None else ts
            self._queue.append((ts, who or "unknown", said, how))
            self.last_ts = max(self.last_ts, ts)

    def flush(self) -> int:
        rows, self._queue = self._queue, []
        if rows:
            self.db.executemany("insert into heard (ts, who, said, how) values (?, ?, ?, ?)",
                                rows)
            self.db.commit()
        return len(rows)

    def open_rows(self, limit: int = MAX_ROWS + 1) -> list[Heard]:
        return [Heard(*r) for r in self.db.execute(
            "select id, ts, who, said, how from heard where summary is null order by ts "
            "limit ?", (limit,))]

    def next_span(self, now: float, quiet_s: float = QUIET_S,
                  max_span_s: float = MAX_SPAN_S) -> list[Heard]:
        """The oldest stretch not summarised yet, once it is over: nothing said for
        quiet_s after it — or the part of it that fills max_span_s / MAX_ROWS."""
        rows = self.open_rows()
        span: list[Heard] = []
        for r in rows:
            if span and (r.ts - span[-1].ts >= quiet_s or r.ts - span[0].ts > max_span_s
                         or len(span) >= MAX_ROWS):
                return span
            span.append(r)
        return span if span and now - span[-1].ts >= quiet_s else []

    def close(self, span: list[Heard], summary: int) -> None:
        self.db.executemany("update heard set summary = ? where id = ?",
                            [(summary, r.id) for r in span])
        self.db.commit()

    def summarised(self, span: list[Heard], text: str, facts: list[dict],
                   now: float | None = None) -> int:
        cur = self.db.execute("insert into summaries (start, end, made, text) values "
                              "(?, ?, ?, ?)", (span[0].ts, span[-1].ts,
                                               time.time() if now is None else now, text))
        sid = cur.lastrowid
        for f in facts:
            row = (sid, f["ts"], f["who"], f["about"], f["fact"])
            nid = self.db.execute("insert into notes (summary, ts, who, about, note) values "
                                  "(?, ?, ?, ?, ?)", row).lastrowid
            self.notes.append(self._note((nid, *row[1:])))
        self.close(span, sid)
        return sid

    def summaries(self, start: float, end: float,
                  limit: int = SUMMARIES_SHOWN) -> list[Summary]:
        return list(reversed([Summary(*r) for r in self.db.execute(
            "select id, start, end, text from summaries where end >= ? and start <= ? "
            "order by start desc limit ?", (start, end, limit))]))

    def loose(self, start: float, end: float, limit: int = LOOSE_SHOWN) -> list[Heard]:
        """What was said to Mowca and its replies that no summary holds: not summarised
        yet, or skipped as too short ("I'm going out to… Harbour Market in Galway",
        9 words, under MIN_WORDS)."""
        return list(reversed([Heard(*r) for r in self.db.execute(
            "select id, ts, who, said, how from heard where ts >= ? and ts < ? and "
            "(summary is null or summary = ?) and how in (?, ?) order by ts desc limit ?",
            (start, end, SKIPPED, TO_MOWCA, MOWCA, limit))]))

    def last_said(self, before: float, limit: int = LAST_SHOWN) -> list[Heard]:
        """The last lines said to Mowca or by it before a time."""
        return list(reversed([Heard(*r) for r in self.db.execute(
            "select id, ts, who, said, how from heard where ts < ? and how in (?, ?) "
            "order by ts desc limit ?", (before, TO_MOWCA, MOWCA, limit))]))

    def about(self, text: str, limit: int = NOTES_SHOWN) -> list[Note]:
        """Heard facts whose subject the text names: two shared words, or a name."""
        said_words, said_names = words(text), names(text)
        found = [n for n in self.notes
                 if len(said_words & n.keys) >= 2 or said_names & n.named]
        return found[-limit:]


# ------------------------------------------------------------------ summaries ----

SUMMARY_PROMPT = (
    "You keep Mowca's diary. Mowca is a voice assistant in a plexiglass frame on a shelf in "
    "Alex's house in Ireland; below is what its microphone heard over a stretch of time, one "
    "line each: "
    "when, who (by voice — 'unknown' is a voice it doesn't know, perhaps a guest or the TV), "
    "how it was heard (to Mowca; Mowca's own reply; overheard while Mowca was told to keep "
    "quiet; not to Mowca — talk in the room, or the TV or radio), and the words, as "
    "transcribed (mistakes happen).\n\n"
    "Reply with JSON only, no prose around it:\n"
    '{"summary": "...", "facts": [{"at": "HH:MM", "who": "...", "about": "...", '
    '"fact": "..."}]}\n\n'
    "summary: who talked about what, and when — with the times (\"Around 17:05 Sam "
    "asked…\") — in two to six plain sentences; the household's talk, not the TV's; \"\" "
    "when nothing was said that matters.\n"
    "facts: what was said about the people of the house and their friends, their plans, "
    "dates, likes and dislikes, things they own or need — each a short, plain sentence in "
    "the third person that stands alone (\"Sam has a maths test on Friday 30 October\": "
    "a relative day made a date from the line's time), with who said it, at what time, and "
    "about whom or what (a name or a short thing). Only what someone in the house said "
    "about themselves or the household — never the TV's or the radio's, never what Mowca "
    "said unless a person agreed, never general knowledge, never a guess: a joke or a "
    "question is no fact. Usually none: then [].")


def transcript(span: list[Heard]) -> str:
    lines, day = [], None
    for r in span:
        t = datetime.fromtimestamp(r.ts)
        if t.date() != day:
            day = t.date()
            lines.append(f"{t:%A %-d %B %Y}:")
        lines.append(f"{t:%H:%M} — {r.who} ({r.how}): {r.said}")
    return "\n".join(lines)


def parse(reply: str, span: list[Heard]) -> tuple[str, list[dict]]:
    """The Spark's JSON: (summary, facts with a timestamp each); ValueError if none."""
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON in the reply")
    got = json.loads(m.group(0))
    summary = str(got.get("summary") or "").strip()
    facts = []
    for f in got.get("facts") or []:
        if not isinstance(f, dict) or not str(f.get("fact") or "").strip():
            continue
        facts.append({"ts": _at(str(f.get("at") or ""), span),
                      "who": str(f.get("who") or "unknown").strip(),
                      "about": str(f.get("about") or "").strip(),
                      "fact": str(f["fact"]).strip()})
    return summary, facts


def _at(hhmm: str, span: list[Heard]) -> float:
    """The line's time the Spark named, as a timestamp: the first line at that minute;
    else the stretch's start."""
    for r in span:
        if time.strftime("%H:%M", time.localtime(r.ts)) == hhmm.strip():
            return r.ts
    return span[0].ts


def spark_summariser(cfg: dict) -> Callable[[str], Awaitable[str]]:
    """The [deep] endpoint (llama.cpp on the Spark), thinking off: a stretch's transcript
    -> the JSON reply."""
    from mowca import llmstream

    url = cfg["base_url"].rstrip("/") + "/chat/completions"

    async def ask(text: str) -> str:
        body = {"model": cfg["model"], "max_tokens": 2048, "temperature": 0.2,
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "system", "content": SUMMARY_PROMPT},
                             {"role": "user", "content": text}]}
        message = await llmstream.chat(url, body, cfg["timeout_s"])
        return message.get("content") or ""

    return ask


class Summariser:
    """In the background: writes out what was heard, and has each finished stretch
    summarised while the Spark is free and nobody is talking."""

    def __init__(self, journal: Journal, ask: Callable[[str], Awaitable[str]] | None,
                 spark_free: Callable[[], bool] = lambda: True,
                 log: Callable[[str], None] = print, quiet_s: float = QUIET_S,
                 max_span_s: float = MAX_SPAN_S, clock: Callable[[], float] = time.time):
        self.journal, self._ask, self._free, self._log = journal, ask, spark_free, log
        self.quiet_s, self.max_span_s, self._clock = quiet_s, max_span_s, clock
        self._tries: dict[int, int] = {}

    async def run(self, every: float = CHECK_S) -> None:
        while True:
            await asyncio.sleep(every)
            with contextlib.suppress(Exception):
                await self.once()

    async def once(self) -> int | None:
        """One round: the summary id made (SKIPPED for a stretch too short), or None."""
        await asyncio.to_thread(self.journal.flush)
        if self._ask is None or not self._free():
            return None
        span = await asyncio.to_thread(self.journal.next_span, self._clock(), self.quiet_s,
                                       self.max_span_s)
        if not span:
            return None
        spoken = sum(len(r.said.split()) for r in span if r.how != MOWCA)
        if spoken < MIN_WORDS:
            await asyncio.to_thread(self.journal.close, span, SKIPPED)
            return SKIPPED
        started = time.perf_counter()
        try:
            summary, facts = parse(await self._ask(transcript(span)), span)
        except Exception as exc:  # the Spark down or its reply unread: later, a few times
            tries = self._tries[span[0].id] = self._tries.get(span[0].id, 0) + 1
            self._log(f"journal: {len(span)} line(s) from {_when(span[0].ts)} not summarised "
                      f"({tries}/{MAX_TRIES}) — {exc!r}")
            if tries >= MAX_TRIES:
                await asyncio.to_thread(self.journal.close, span, FAILED)
            return None
        sid = await asyncio.to_thread(self.journal.summarised, span, summary, facts)
        self._log(f"journal: #{sid} — {len(span)} line(s) from {_when(span[0].ts)} to "
                  f"{_when(span[-1].ts)} summarised in "
                  f"{time.perf_counter() - started:.0f} s, {len(facts)} fact(s) heard")
        return sid


# ------------------------------------------------------------------- recall ----

_RECALL = re.compile(
    r"\bwhat (?:did|were|have) (?:we|you|i|they|[A-Z][a-z]+)(?: and [A-Z][a-z]+)? "
    r"(?:been )?(?:talk|talking|speak|speaking|chat|chatting|say|saying|discuss|discussing|"
    r"hear|heard)\b|\bwhat (?:was|were) (?:said|talked about)\b|"
    r"\bwhat have you (?:heard|overheard)\b|\bdid you (?:hear|overhear)\b|"
    # "anything that we talked about this morning", "what we discussed earlier"
    r"\b(?:anything|everything|what)(?: (?:that|of what))? (?:we|you|i|they|[A-Z][a-z]+)"
    r"(?: and [A-Z][a-z]+)? (?:have |had )?(?:talked|spoke|spoken|chatted|discussed|said)"
    r"\b|"
    r"\bo czym (?:rozmawialiśmy|rozmawiali|mówiliśmy|mówili)\b|\bco (?:mówił|mówiła|"
    r"mówili|słyszałeś|słyszałaś|słyszałe[sś])\b", re.I)
# … only with a time or a name: "what did you say?" is "say it again", and "what were we
# talking about?" is the conversation the LLM has in front of it
_TIME_WORDS = re.compile(r"\b(?:yesterday|today|this (?:morning|afternoon|evening|week)|"
                         r"in the (?:morning|afternoon|evening)|"
                         r"last (?:night|week)|earlier|recently|the other day|on (?:monday|"
                         r"tuesday|wednesday|thursday|friday|saturday|sunday)|wczoraj|dzisiaj|"
                         r"dziś|rano|ostatnio|w tym tygodniu)\b", re.I)
_DAY = {d: i for i, d in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday",
                                     "saturday", "sunday"))}


# the asking and the time asked about, not the subject: "anything that we discussed
# earlier in the morning" is about nothing in particular (it kept 1 of 5)
_ASKING = frozenset((
    "heard", "overheard", "remember", "recall", "anything", "everything", "talked",
    "talking", "discussed", "discussing", "spoke", "spoken", "chatted", "chatting", "saying",
    "earlier", "morning", "afternoon", "evening", "night", "week", "last", "other", "day",
    "recently", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday",
    "sunday"))


def period(said: str, now: float) -> tuple[float, float, str]:
    """The time asked about: (start, end, in words) — the last day when nothing says."""
    low = said.lower()
    t = datetime.fromtimestamp(now)
    midnight = t.replace(hour=0, minute=0, second=0, microsecond=0)

    def part(day: datetime, words: str) -> tuple[float, float, str]:
        for name, (a, b) in {"morning": (5, 12), "afternoon": (12, 18),
                             "evening": (18, 24), "night": (18, 30)}.items():
            if name in low:
                return ((day + timedelta(hours=a)).timestamp(),
                        min(now, (day + timedelta(hours=b)).timestamp()), f"{words} {name}")
        return day.timestamp(), min(now, (day + timedelta(days=1)).timestamp()), words

    if re.search(r"\b(?:yesterday|wczoraj|last night)\b", low):
        return part(midnight - timedelta(days=1), "yesterday")
    if re.search(r"\blast week\b|\bthis week\b|\bw tym tygodniu\b|\bostatnio\b|\brecently\b",
                 low):
        return now - 7 * 86400, now, "the last week"
    for name, i in _DAY.items():
        if re.search(rf"\b(?:on |last )?{name}\b", low):
            back = (t.weekday() - i) % 7 or 7
            return part(midnight - timedelta(days=back), name.capitalize())
    if re.search(r"\b(?:today|this morning|this afternoon|this evening|earlier|in the "
                 r"(?:morning|afternoon|evening)|dzisiaj|"
                 r"dziś|rano)\b", low):
        return part(midnight, "today")
    return now - 7 * 86400, now, "the last week"


# "Do you remember anything from our conversations?" (only the remembered
# facts answered it)
_OURS = re.compile(r"\b(?:our|the) (?:conversations?|chats?|talks?)\b|\bnaszych rozmów\b|"
                   r"\bnaszych rozmowach\b", re.I)


def recall_asked(said: str) -> bool:
    if _OURS.search(said):
        return True
    if not _RECALL.search(said):
        return False
    return bool(_TIME_WORDS.search(said)) or bool(names(said) - {"I"})


# "How long was I away?": when someone leaves, the session's end clears the
# conversation, so the LLM coming back saw only the greeting and guessed "about three
# hours" for 1 h 40 min. The diary knows when the last talk was.
_AWAY = re.compile(
    r"\bhow long (?:was i|were we|have i been|i was|i've been|was i gone|were you alone)\b"
    r".*\b(?:away|gone|out|absent|alone)\b|"
    r"\bwhen did (?:i|we) (?:last )?(?:leave|go out|go|talk|speak|chat)\b|"
    r"\bwhen (?:was i|were we) (?:last )?(?:here|talking|speaking)\b|"
    r"\bhow long (?:since|ago) (?:i|we) (?:last )?(?:left|went out|went|talked|spoke)\b|"
    r"\bwhen did you last (?:see|hear|talk to) (?:me|us)\b|"
    r"\bjak długo mnie nie było\b|\bkiedy (?:ostatnio )?rozmawialiśmy\b", re.I)


def away_asked(said: str) -> bool:
    return bool(_AWAY.search(said))


def _span(seconds: float) -> str:
    from mowca.calc import span_seconds

    return span_seconds(max(60, round(seconds / 60) * 60))


def _lines(rows: list[Heard], now: float) -> str:
    return "\n".join(f"- {_when(r.ts, now)[-5:]} {r.who}: {r.said}" for r in rows)


try:
    from pipecat.frames.frames import BotStoppedSpeakingFrame, Frame, LLMContextFrame
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.inject import ContextInjector

    _VOICE = re.compile(r"^\[[^\]]*?, voice: (?P<name>[^\],]+)")

    class Recorder(FrameProcessor):
        """Right after the time stamp: each turn said to Mowca, with its voice, and
        Mowca's replies (rules' and the LLM's), into the journal. The turns not said to
        it come from the address gate (`heard`)."""

        def __init__(self, journal: Journal, typed: str | None = None) -> None:
            super().__init__()
            self._journal = journal
            self._typed = typed              # --text: whose the typed turns are
            self._context = None
            self._seen: set[tuple[int, str]] = set()

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                self._context = frame.context
                messages = frame.context.get_messages()
                self.catch_up(messages[:-1])
                last = messages[-1] if messages else None
                content = last.get("content") if last else None
                if last is not None and last.get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    m = _VOICE.match(content)
                    self._journal.add(m.group("name").strip() if m else self._typed or "unknown",
                                      unstamp(content).split("\n")[0], TO_MOWCA)
            elif isinstance(frame, BotStoppedSpeakingFrame) and self._context is not None:
                self.catch_up(self._context.get_messages())
            await self.push_frame(frame, direction)

        def catch_up(self, messages: list[dict] | None = None) -> None:
            """Mowca's replies not kept yet."""
            from mowca.irish import _SOUND

            if messages is None:
                messages = self._context.get_messages() if self._context is not None else []
            for m in messages:
                content = m.get("content")
                if m.get("role") != "assistant" or not isinstance(content, str):
                    continue
                key = (id(m), content[:40])
                if key in self._seen:
                    continue
                self._seen.add(key)
                text = re.sub(r"\[\[.*?\]\]", "", _SOUND.sub("", content)).strip()
                if text:
                    self._journal.add(MOWCA, text, MOWCA)

        def forget_seen(self) -> None:
            """The conversation is cleared: what was seen of it no longer exists."""
            self._seen.clear()

    def gate_hook(journal: Journal, who: Callable[[], Awaitable[str | None]] | None
                  ) -> Callable[[str, str], Awaitable[None]]:
        """For the address gate: a turn it kept from the rules (overheard, not to Mowca,
        "be quiet"), with its voice — asked here, as no stamp asks for it; that also
        starts the next turn's voiceprint afresh."""
        async def heard(said: str, how: str) -> None:
            voice = None
            if who is not None:
                with contextlib.suppress(Exception):
                    voice = await who()
            journal.add(voice or "unknown", said, how)
        return heard

    class JournalInjector(ContextInjector):
        """What was heard in passing, as a note: facts on the message's subject, or the
        summaries of the time asked about ("what did we talk about yesterday?")."""

        marks = ("[Heard in passing", "[Before this conversation")

        def __init__(self, journal: Journal, log: Callable[[str], None] | None = None,
                     clock: Callable[[], float] = time.time) -> None:
            super().__init__()
            self._journal, self._log, self._clock = journal, log or (lambda m: None), clock

        async def note(self, text: str, messages: list[dict]) -> str | None:
            said = unstamp(text).split("\n")[0]
            now = self._clock()
            # this conversation is in front of the LLM: the diary's part is before it
            began_at = began(messages) or now - 60
            if away_asked(said):
                return self._away(began_at, now)
            if recall_asked(said):
                start, end, when = period(said, now)
                found = self._journal.summaries(start, end, limit=50)
                asked_names, asked_words = names(said), words(said) - _ASKING
                if asked_names or asked_words:       # "what did Sam say about the trip?"
                    found = [x for x in found if names(x.text) & asked_names
                             or len(words(x.text) & asked_words) >= 2] or \
                        ([] if asked_names else found)
                found = found[-SUMMARIES_SHOWN:]
                loose = [] if asked_names else self._journal.loose(
                    max(start, found[-1].end if found else start), min(end, began_at))
                self._log(f"journal: recall — {len(found)} "
                          f"summar{'y' if len(found) == 1 else 'ies'} and {len(loose)} "
                          f"line(s) not summarised for {when}")
                after = ("" if not loose else "\nSaid after that, not summarised (exact "
                         f"lines):\n{_lines(loose, now)}")
                if not found and loose:
                    return (f"[Heard in passing — Mowca's own diary, {when}: nothing "
                            "summarised, only these lines said to Mowca or by it; answer "
                            f"from them, what is not here you don't recall:{after}]")
                if not found:
                    return (f"[Heard in passing: nothing summarised for {when} — Mowca's diary "
                            "of what it heard has nothing then (the latest talk may not be "
                            "summarised yet). Say you don't recall anything from then; never "
                            "make it up.]")
                lines = "\n".join(f"- {_when(s.start, now)}–{_when(s.end, now)[-5:]}: {s.text}"
                                  for s in found if s.text)
                return (f"[Heard in passing — Mowca's own diary of talk it heard, {when}, "
                        "summarised later; not checked — it may be misheard, include the TV, "
                        "or be wrong. Answer from it as what you think you heard, never as "
                        f"certain; what is not here, you don't recall:\n{lines}{after}]")
            found = self._journal.about(said)
            if not found:
                return None
            self._log(f"journal: {len(found)} fact(s) heard in passing about it")
            lines = "\n".join(f"- {n.note} ({n.who} said it, {_when(n.ts, now)})" for n in found)
            return ("[Heard in passing — not told to remember, only overheard, so it may be "
                    "misheard or out of date; use it only if it helps, as something you think "
                    f"you heard, never as certain:\n{lines}]")

        def _away(self, began_at: float, now: float) -> str:
            last = self._journal.last_said(began_at)
            self._log(f"journal: away — {len(last)} line(s) before this conversation")
            if not last:
                return ("[Before this conversation: Mowca's diary has nothing said to it "
                        "earlier, so it can't tell how long they were away — say so; never "
                        "guess a time.]")
            gap = began_at - last[-1].ts
            return (f"[Before this conversation (Mowca's diary): the last talk with Mowca was "
                    f"{_when(last[-1].ts, now)}, {_span(gap)} before this conversation began "
                    f"at {_when(began_at, now)[-5:]} ({_span(now - last[-1].ts)} ago now). Its "
                    f"last lines:\n{_lines(last, now)}\nThat is how long since they last "
                    "talked to Mowca — the time they were away, if they left then; the "
                    "sensor doesn't know who left or when. Use these times exactly; never "
                    "guess.]")
except ModuleNotFoundError:  # pragma: no cover
    Recorder = JournalInjector = gate_hook = None  # type: ignore[assignment,misc]


# ---------------------------------------------------------------------- review ----

def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m mowca.journal",
                                     description="What Mowca heard in passing.")
    parser.add_argument("--path", default="~/.mowca/journal.db")
    sub = parser.add_subparsers(dest="cmd")
    s = sub.add_parser("summaries", help="the summaries (default)")
    s.add_argument("--days", type=float, default=2.0)
    sub.add_parser("facts", help="the facts heard")
    h = sub.add_parser("heard", help="the lines heard, newest last")
    h.add_argument("--lines", type=int, default=40)
    args = parser.parse_args(argv)
    j = Journal(args.path)
    now = time.time()
    if args.cmd == "facts":
        for n in j.notes:
            print(f"{_when(n.ts, now):>18}  {n.who}: {n.note}  [{n.about}]")
    elif args.cmd == "heard":
        rows = j.db.execute("select ts, who, how, said, summary from heard order by ts desc "
                            "limit ?", (args.lines,)).fetchall()
        for ts, who, how, said, summary in reversed(rows):
            mark = " " if summary is None else "✓" if summary > 0 else "-"
            print(f"{mark} {_when(ts, now):>18}  {who} ({how}): {said}")
    else:
        days = getattr(args, "days", 2.0)
        for s_ in j.summaries(now - days * 86400, now, limit=1000):
            print(f"#{s_.id} {_when(s_.start, now)} – {_when(s_.end, now)}\n  {s_.text}\n")
        left = j.db.execute("select count(*) from heard where summary is null").fetchone()[0]
        print(f"{left} line(s) not summarised yet")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
