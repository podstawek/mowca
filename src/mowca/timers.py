"""Timers and alarms: "set a timer for 10 minutes", "pasta timer,
nine minutes", "remind me in 20 minutes to take the pizza out", "wake me at 7", "alarm for
tomorrow at 6:45", "every Tuesday at 8:32", "cancel the timer", "what timers are running?",
"how much time is left?", "list my alarms" — and Polish ("minutnik na 10 minut", "budzik
na 7:30", "co wtorek o 8:32").

Up to MAX_TIMERS timers (to a second, at most a week) and MAX_ALARMS alarms (once, or
repeating on days of the week); kept in ~/.mowca/timers.json, so a restart keeps them. A
rule answers here, never the LLM (TimerKeeper, before the LLM like counting.py): the
confirmation, the list, the cancelling are exact and spoken at once.

Each one is named after the person who set it — the voice in the time stamp (voices.py,
clock.voice_of) — and their number of it: "Alex's Timer 1", "Sam's Alarm 2", or with a
label "Alex's pasta timer" (a timer set by voice was "the you
timer", "you" taken for its name). The name is what is confirmed, listed, rung ("Time's
up — Alex's Timer 1.") and cancelled by ("cancel Alex's timer 2", "cancel my timer").
With no voice (text mode, a voice not recognised): "Timer 1", "the pasta timer".

When a timer runs out or an alarm comes: a chime (made here — three rising notes for a
timer, four beeps for an alarm — played as speech audio, so barge-in works on it), then
one spoken sentence; again every RING_EVERY_S up to RING_TIMES, or until someone speaks
(any turn opening) or says "stop", "okay", "thanks"; "snooze" / "five more minutes" sets
a short timer. The screen (panel.Painter): a flashing bell or hourglass with the time or
the label while ringing; the soonest timer's countdown whenever nothing else is on; the
screensaver, when it comes, carries a small hourglass and/or bell while timers or alarms
are set, and the countdown comes back for the last minute (saver.py, docs/DISPLAY.md).

A timer that ran out, or a one-off alarm that came, while Mowca was off is told once at
the next start (an alarm only within MISSED_ALARM_S); repeating alarms roll on.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import json
import math
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from datetime import time as dtime
from pathlib import Path

from mowca.announce import MOWCA_DIR

MAX_TIMERS = 8
MAX_ALARMS = 8
TIMER_MAX_S = 7 * 86400
TIMER_MIN_S = 1
RING_EVERY_S = 15.0           # the chime again, while nobody has answered
RING_TIMES = 4                # … this many times at most (a minute), then it gives up
LAST_MINUTE_S = 60.0          # the countdown over the screensaver for the last minute
MISSED_ALARM_S = 12 * 3600    # a one-off alarm missed while off is told within this
PENDING_S = 60.0              # "set a timer" — "for how long?" — the answer within this
ANOTHER_S = 120.0             # "and another one for 5 minutes" this long after a timer was set
SNOOZE_S = 5 * 60
PATH = MOWCA_DIR / "timers.json"

DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY_WORDS = {
    0: r"mondays?|mon|poniedzia[łl]\w*", 1: r"tuesdays?|tue|tues|wtor\w*",
    2: r"wednesdays?|wed|[śs]rod\w*", 3: r"thursdays?|thu|thur|thurs|czwart\w*",
    4: r"fridays?|fri|pi[ąa]t\w*", 5: r"saturdays?|sat|sobot\w*", 6: r"sundays?|sun|niedziel\w*",
}
_DAY_RE = "|".join(_DAY_WORDS.values())


def day_of(word: str) -> int | None:
    for d, pattern in _DAY_WORDS.items():
        if re.fullmatch(pattern, word.strip().lower()):
            return d
    return None


# ------------------------------------------------------------------ words ----

_TIMER = re.compile(r"\b(?:timers?|minutnik\w*|count ?down|odliczani\w*|stopwatch)\b", re.I)
_REMIND = re.compile(r"\b(?:remind me|let me know|tell me|przypomnij(?: mi)?|daj zna[ćc])\b"
                     r"(?: (?:in|za)\b)?", re.I)
_ALARM = re.compile(r"\b(?:alarms?|wake me(?: up)?|budzik\w*|alarm\w*|obud[źz] mnie)\b", re.I)
_SET = re.compile(r"\b(?:set|start|put on|make|create|add|new|schedule|ustaw|nastaw|w[łl][ąa]cz|"
                  r"za[łl][óo][żz]|dodaj)\b", re.I)
_CANCEL = re.compile(r"\b(?:cancel|stop|delete|remove|clear|turn off|switch off|kill|forget|"
                     r"disable|anuluj|usu[ńn]|wy[łl][ąa]cz|skasuj|zatrzymaj)\b", re.I)
_ALL = re.compile(r"\b(?:all|every|both|wszystkie|oba)\b", re.I)
_LIST = re.compile(
    r"\b(?:what|which|any|list|how many|do i have|have i|show|tell me|are there|is there)\b"
    r".*\b(?:timers?|alarms?|budzik\w*|minutnik\w*|alarm\w*)\b"
    r"|\b(?:timers?|alarms?)\b.*\b(?:running|set|active|left|remaining|going|on|do i have|"
    r"have i got)\b"
    r"|\bhow (?:much|long)\b.*\b(?:left|remaining|to go|on the timer|on the clock)\b"
    r"|\bwhen(?:'s| is) (?:my |the )?(?:next )?(?:alarm|timer)\b"
    r"|\bile (?:zosta[łl]o|czasu|mam)\b|\bjakie mam\b|\bco mam ustawione\b", re.I)
_LEFT = re.compile(r"\bhow (?:much|long)\b.*\b(?:left|remaining|to go)\b|\bile zosta[łl]o\b",
                   re.I)
# a question about what is set — "what alarms are set?", "did you set the alarm?" — even
# though the word "set" is in it
_ASKING = re.compile(r"^\W*(?:what|which|any|how many|do i have|have i|are there|is there|"
                     r"did you|have you|is (?:the|my|an?)|are (?:the|my|any)|show|list|"
                     r"tell me|jakie|czy|poka[żz])\b", re.I)
# one message, two requests: "set a timer for 10 minutes. Also, an alarm for 17:45"
# "cancel that alarm and set a new one for 7.55 pm" too: one request read as one set an
# alarm called "cancel" and cancelled nothing
_PARTS = re.compile(r"(?<![ap]\.m)[.;!?]+\s+|,?\s+(?:and\s+)?(?:also|then|and then|plus)\b,?\s+|"
                    r",?\s+and\s+(?=(?:set|start|make|create|add|put|cancel|delete|remove|"
                    r"stop)\b)|"
                    r",?\s+(?:i|oraz)\s+(?:te[żz]|także|jeszcze)\b,?\s+", re.I)
# told, not asked: "I have already set the timer." got "A timer — for how long?"
# — a timer someone set themselves, or one Mowca set before, is for the LLM to talk of
_DONE = re.compile(r"\b(?:i(?:'ve| have| had)?|we(?:'ve| have)?) (?:already |"
                   r"just )?(?:set|started|put on)\b|\balready (?:set|started|running)\b",
                   re.I)
# a duration put right just after it was set: "I said 45 seconds." was answered by the LLM
# "Ah — 45 seconds. Got it." and the timer stayed at 35
_CORRECT = re.compile(r"^\W*(?:(?:no|nope|sorry|oh|ok(?:ay)?|actually|wait)\W+)*"
                      r"(?:i said|i meant|i asked for|i wanted|make it|change it to|it should "
                      r"be|not \S+(?: \S+)?,? (?:but )?)\b", re.I)
_ONE = re.compile(r"\b(?:(?:a\s+)?new\s+(?:one|1)|another\s+(?:one|1)|one)\b", re.I)
_QUIET = re.compile(r"^\W*(?:ok(?:ay)?|stop|thanks|thank you|enough|quiet|shush|hush|got it|"
                    r"i'?m up|dismiss|yes|yeah|alright|fine|cicho|dobra|dzi[ęe]ki|wystarczy|"
                    r"ju[żz] wstaj[ęe]|tak)\b", re.I)
# "and another one to five minutes" right after a timer: no "timer" in it, so the music
# rule heard "another one" as "next track" and no timer was set; words()
# has made "one" 1 already
_ANOTHER = re.compile(r"^\W*(?:(?:and|also|plus|oh|ok(?:ay)?|now)\W+)*(?:another(?: 1)?|1 more|"
                      r"a second(?: 1)?|a third(?: 1)?|1)(?:\s+timers?)?\b"
                      r"(?:\s+(?:to|for|of|at|with))?", re.I)
_SNOOZE = re.compile(r"\b(?:snooze|(?P<n>\d+) more minutes?|jeszcze (?P<n2>\d+) minut\w*|"
                     r"drzemk\w*)\b", re.I)
_EVERY = re.compile(r"\b(?:every|each|co|ka[żz]d\w+)\b", re.I)
_DAILY = re.compile(r"\b(?:daily|every day|each day|every morning|each morning|codziennie|"
                    r"co ?dzie[ńn]|ka[żz]dego dnia|ka[żz]dego ranka|co rano)\b", re.I)
_WEEKDAYS = re.compile(r"\b(?:weekdays?|working days|on work ?days|w dni (?:powszednie|robocze)|"
                       r"od poniedzia[łl]ku do pi[ąa]tku)\b", re.I)
_WEEKENDS = re.compile(r"\b(?:weekends?|w weekendy?)\b", re.I)
_TOMORROW = re.compile(r"\b(?:tomorrow|jutro)\b", re.I)
_TODAY = re.compile(r"\b(?:today|tonight|this (?:morning|afternoon|evening)|dzi[śs]|dzisiaj)\b",
                    re.I)
_MORNING = re.compile(r"\b(?:wake|morning|am|a\.m\.|rano|obud)\b", re.I)
_UNITS = (("week", r"weeks?|wks?|tygodni\w*|tydzie[ńn]", 604800),
          ("day", r"days?|dni|dzie[ńn]|dob[aęy]", 86400),
          ("hour", r"hours?|hrs?|h|godzin\w*", 3600),
          ("minute", r"minutes?|mins?|m|minut\w*", 60),
          ("second", r"seconds?|secs?|s|sekund\w*", 1))
_DURATION = re.compile(r"(?P<n>\d+(?:\.\d+)?)[\s-]*(?P<u>" + "|".join(u for _, u, _ in _UNITS)
                       + r")\b(?P<half>\s+and\s+a\s+half)?", re.I)
_CLOCK_TIMER = re.compile(r"\b(?P<a>\d{1,2}):(?P<b>\d{2})(?::(?P<c>\d{2}))?\b")
_BARE_AFTER = re.compile(r"\d+(?:\.\d+)?\s*(?P<u>hours?|hrs?|h|godzin\w*|minutes?|mins?|minut\w*)"
                         r"\s+"
                         r"(?:and\s+)?(?P<n>\d{1,2})\b(?!\s*(?:\.\d|:|%|seconds?|secs?|s\b|minutes?|"
                         r"mins?|m\b|hours?|hrs?|h\b|minut|sekund|godzin|days?|weeks?))", re.I)
_LABEL_FOR = re.compile(r"\b(?:for|called|named|na|dla)\s+(?:the\s+|my\s+|a\s+|an\s+)?"
                        r"(?P<l>[a-ząćęłńóśźż][\w' -]{1,40}?)(?=[,.!?]|$| and\b| in\b| at\b)",
                        re.I)
_LABEL_TO = re.compile(r"\bto\s+(?P<l>[a-z][\w' -]{2,50}?)(?=[,.!?]|$)", re.I)
_LABEL_BEFORE = re.compile(r"(?P<l>[a-ząćęłńóśźż][\w'-]*(?: [a-ząćęłńóśźż][\w'-]*)?)\s+"
                           r"(?:timer|minutnik|alarm|budzik)\b", re.I)
_FILLER = {"a", "an", "the", "my", "me", "new", "set", "start", "please", "another", "one",
           "quick", "proszę", "mi", "nowy", "ustaw", "it", "this", "that", "up",
           "on", "wake",
           # "can you please set the timer to 1 minute 30" was the "you timer", "and now
           # another timer to 25 secs" the "now timer": the asking, not a name
           "you", "can", "could", "would", "will", "i", "we", "need", "want", "like", "just",
           "also", "now", "then", "again", "there", "here", "still", "too", "so", "ok", "okay",
           "hey", "hi", "hello", "mowca", "go", "ahead", "and", "to", "of", "czy", "możesz",
           "teraz", "jeszcze", "mnie", "nam", "us",
           # "I have already set the timer" made "the already timer"
           "already", "have", "has", "had", "i've", "ive", "did", "done", "was", "were"}


def words(text: str) -> str:
    from mowca.calc import words_to_digits

    low = words_to_digits(text).lower()
    low = re.sub(r"\ban hour and a half\b|\bone and a half hours?\b|\bp[óo][łl]torej godziny\b",
                 "90 minutes", low)
    low = re.sub(r"\bhalf an hour\b|\bhalf hour\b|\bp[óo][łl] godziny\b", "30 minutes", low)
    low = re.sub(r"\b(?:a )?quarter of an hour\b|\bkwadrans\b", "15 minutes", low)
    low = re.sub(r"\ban? (?=(?:hour|minute|second|day|week)\b)", "1 ", low)
    low = re.sub(r"\bhalf a minute\b", "30 seconds", low)
    return low


def duration(low: str) -> float | None:
    """Seconds in "10 minutes", "1 hour 30", "2 minutes and 30 seconds", "1 hour and a
    half", "90 seconds", "2:30" (minutes:seconds), "1:30:00"; None when there is none."""
    total = 0.0
    found = False
    for m in _DURATION.finditer(low):
        unit = next(s for _, pat, s in _UNITS if re.fullmatch(pat, m.group("u"), re.I))
        total += float(m.group("n")) * unit + (0.5 * unit if m.group("half") else 0)
        found = True
    for m in _BARE_AFTER.finditer(low):             # "1 hour 30", "2 minutes 30"
        unit = 60 if re.match(r"h|g", m.group("u"), re.I) else 1
        total += int(m.group("n")) * unit
    if not found:
        m = _CLOCK_TIMER.search(low)
        if m and not re.search(r"\b(?:at|o|am|pm)\b", low[max(0, m.start() - 4):m.end() + 3]):
            a, b, c = int(m.group("a")), int(m.group("b")), m.group("c")
            total = a * 3600 + b * 60 + int(c) if c else a * 60 + b
            found = True
    return total if found and total > 0 else None


def durations(low: str) -> list[float]:
    """Each separate duration in the sentence — "1 minute and another for 3 minutes" is
    two, "2 minutes and 30 seconds" one (adjacent parts joined by "and" or a comma are one
    span); "timers for 1 and 3 minutes" is two as well."""
    spans: list[tuple[int, int, int]] = []           # (start, end, the unit in seconds)
    for m in _DURATION.finditer(low):
        unit = next(sec for _, pat, sec in _UNITS if re.fullmatch(pat, m.group("u"), re.I))
        spans.append((m.start(), m.end(), unit))
    for m in _BARE_AFTER.finditer(low):              # "1 hour 30": the 30 is minutes
        spans.append((m.start(), m.end(), 60 if re.match(r"h|g", m.group("u"), re.I) else 1))
    spans.sort()
    groups: list[list[tuple[int, int, int]]] = []
    for span in spans:
        # "2 minutes and 30 seconds" is one span (a smaller unit follows); "1 minute and 3
        # minutes" is two timers
        if groups and span[2] < groups[-1][-1][2] \
                and re.fullmatch(r"\s*(?:and|,|i|oraz)?\s*", low[groups[-1][-1][1]:span[0]]):
            groups[-1].append(span)
        else:
            groups.append([span])
    out = []
    for group in groups:
        piece = low[group[0][0]:group[-1][1]]
        d = duration(piece)
        if d is not None:
            out.append(d)
    if len(out) == 1:
        m = re.search(r"\b(\d+(?:\.\d+)?)\s+(?:and|i)\s+(\d+(?:\.\d+)?)\s*(?P<u>"
                      + "|".join(u for _, u, _ in _UNITS) + r")\b", low)
        if m:                                       # "1 and 3 minutes"
            unit = next(sec for _, pat, sec in _UNITS if re.fullmatch(pat, m.group("u"), re.I))
            out = [float(m.group(1)) * unit, float(m.group(2)) * unit]
    return out


def label_of(low: str) -> str:
    """The timer's or alarm's name in the sentence, if any: "pasta timer", "timer for the
    eggs", "remind me to take the pizza out"."""
    rest = _DURATION.sub(" ", low)
    rest = _CLOCK_TIMER.sub(" ", rest)
    rest = re.sub(r"\b(?:set|start|put on|make|please|new|ustaw|nastaw|prosz[ęe])\b", " ", rest)
    rest = re.sub(r"\s+", " ", rest).strip(" ,.!?")
    m = _LABEL_TO.search(rest)
    if m and re.search(r"\b(?:remind|let me know|tell me|przypomnij)\b", low):
        return _tidy(m.group("l"))
    m = _LABEL_FOR.search(rest)
    if m:
        name = _tidy(m.group("l"))
        if name and not duration(name) and not _alarm_time(name) and not _TIMER.search(name):
            return name
    m = _LABEL_BEFORE.search(rest)
    if m:
        name = _tidy(m.group("l"))
        if name:
            return name
    return ""


def _skip(w: str) -> bool:
    return (w in _FILLER or bool(re.fullmatch(r"\d+", w)) or bool(re.fullmatch(_DAY_RE, w, re.I))
            or bool(re.fullmatch(r"every|each|at|in|for|to|on|and|co|o|w|za|tomorrow|today|"
                                 r"tonight|jutro|dzisiaj|dzi[śs]|weekends?|weekdays?|daily|"
                                 r"morning|evening|night|rano", w)))


def _tidy(name: str) -> str:
    """A label's words, the filler trimmed from both ends ("the pizza" stays whole)."""
    parts = [w for w in re.split(r"\s+", name.strip(" ,.!?'\"")) if w]
    while parts and _skip(parts[0]):
        parts.pop(0)
    while parts and _skip(parts[-1]):
        parts.pop()
    return " ".join(parts[:5])


_SPOKEN = re.compile(
    r"\b(?:(?P<past>\d{1,2}|half|quarter)\s+(?P<dir>past|to|po)\s+(?P<h>\d{1,2})"
    r"|(?P<h2>\d{1,2})(?:[:.](?P<m2>\d{2}))?\s*(?P<ap>am|pm|a\.m\.?|p\.m\.?|o'?clock|rano|wieczorem|"
    r"po po[łl]udniu|w nocy)"
    r"|(?P<h3>\d{1,2})[:.](?P<m3>\d{2})"
    r"|(?P<noon>noon|midday|midnight|po[łl]udnie|p[óo][łl]noc)"
    r"|(?:at|for|o|na)\s+(?P<h4>\d{1,2})(?!\s*(?:minutes?|mins?|seconds?|hours?|days?|weeks?|"
    r"minut|sekund|godzin|%|:|\.|am\b|pm\b|a\.m|p\.m|o'?clock|rano|wieczorem)))"
    # not \b: after "p.m." comes a space, no word boundary — "7.55 p.m. today" fell to the
    # bare 7.55 and was set for 7:55 am tomorrow
    r"(?:\b|(?<=\.))", re.I)


def _alarm_time(low: str) -> tuple[int, int, bool] | None:
    """(hour, minute, ambiguous) of the clock time in an alarm request."""
    m = _SPOKEN.search(low)
    if not m:
        return None
    ap = (m.group("ap") or "").lower().replace(".", "")
    if m.group("past"):
        word = m.group("past")
        mi = 30 if word == "half" else 15 if word == "quarter" else int(word)
        h = int(m.group("h"))
        if m.group("dir") == "to":
            h, mi = h - 1, 60 - mi
        return h % 24, mi, h <= 12
    if m.group("noon"):
        return (0, 0, False) if m.group("noon").lower() in ("midnight", "północ", "polnoc") \
            else (12, 0, False)
    h = int(m.group("h2") or m.group("h3") or m.group("h4"))
    mi = int(m.group("m2") or m.group("m3") or 0)
    if h > 23 or mi > 59:
        return None
    if ap in ("pm", "wieczorem", "po południu", "po poludniu", "w nocy") and h < 12:
        return h + 12, mi, False
    if ap in ("am", "rano") and h == 12:
        return 0, mi, False
    if ap:
        return h, mi, False
    return h, mi, h <= 12


def say_duration(seconds: float) -> str:
    """"10 minutes", "1 hour 30 minutes", "2 minutes 5 seconds", "3 days 2 hours"."""
    s = round(seconds)
    parts = []
    for name, _, unit in _UNITS:
        n, s = divmod(s, unit)
        if n:
            parts.append(f"{n} {name}{'s' if n != 1 else ''}")
    parts = parts[:2]
    return " ".join(parts) if parts else "0 seconds"


def say_clock(h: int, m: int) -> str:
    return f"{h % 12 or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def cap(text: str) -> str:
    """The first letter up, for a name that opens a sentence."""
    return text[:1].upper() + text[1:]


def thing_name(owner: str, label: str, kind: str, number: int) -> str:
    """What a timer or an alarm is called: after the person who set it (the voice in
    the time stamp) and their number of it — "Alex's Timer 1", "Sam's Alarm 3" — or
    their label, "Alex's pasta timer"; set in text mode, with no voice, "Timer 1" and
    "the pasta timer"."""
    if owner:
        return f"{owner}'s " + (f"{label} {kind.lower()}" if label else f"{kind} {number}")
    return f"the {label} {kind.lower()}" if label else f"{kind} {number}"


def countdown_text(seconds: float) -> str:
    """"MM:SS", "H:MM:SS", "2d 03:14" for the screen."""
    s = max(0, math.ceil(seconds))
    if s >= 86400:
        d, rest = divmod(s, 86400)
        h, rest = divmod(rest, 3600)
        return f"{d}d {h:02d}:{rest // 60:02d}"
    if s >= 3600:
        h, rest = divmod(s, 3600)
        return f"{h}:{rest // 60:02d}:{rest % 60:02d}"
    return f"{s // 60:02d}:{s % 60:02d}"


# ------------------------------------------------------------------ the things ----

@dataclass
class Timer:
    id: int
    seconds: float
    ends_at: float
    set_at: float
    label: str = ""
    missed: bool = False          # ran out while Mowca was off: told once
    owner: str = ""               # who set it — the voice in the time stamp
    number: int = 0               # the owner's n-th one running: "Alex's Timer 2"

    def left(self, now: float) -> float:
        return self.ends_at - now

    @property
    def name(self) -> str:
        return thing_name(self.owner, self.label, "Timer", self.number)

    def describe(self, now: float | None = None) -> str:
        return f"{self.name}, {say_duration(self.seconds)}"


@dataclass
class Alarm:
    id: int
    hour: int
    minute: int
    label: str = ""
    days: tuple[int, ...] = ()    # repeating: weekdays (0 = Monday); () = once
    at: float = 0.0               # once: when; repeating: the next time it rings
    missed: bool = False
    owner: str = ""
    number: int = 0

    @property
    def name(self) -> str:
        return thing_name(self.owner, self.label, "Alarm", self.number)

    def describe(self, now: float | None = None) -> str:
        return f"{self.name}, {self.when_words(now)}"

    def when_words(self, now: float | None = None) -> str:
        clock = say_clock(self.hour, self.minute)
        if self.days:
            if set(self.days) == set(range(7)):
                return f"every day at {clock}"
            if set(self.days) == set(range(5)):
                return f"weekdays at {clock}"
            if set(self.days) == {5, 6}:
                return f"weekends at {clock}"
            return "every " + " and ".join(DAYS[d].title() for d in self.days) + f" at {clock}"
        then = datetime.fromtimestamp(self.at, _zone())
        if now is not None:
            today = datetime.fromtimestamp(now, _zone()).date()
            delta = (then.date() - today).days
            if delta == 0:
                return f"today at {clock}"
            if delta == 1:
                return f"tomorrow at {clock}"
            if delta < 7:
                return f"on {then.strftime('%A')} at {clock}"
        return f"on {then.strftime('%A %-d %B')} at {clock}"

    def next_at(self, now: float) -> float | None:
        """When it rings next; None for a one-off that has passed."""
        if not self.days:
            return self.at if self.at > now else None
        start = datetime.fromtimestamp(now, _zone())
        for d in range(8):
            day = start.date() + timedelta(days=d)
            if day.weekday() in self.days:
                cand = datetime.combine(day, dtime(self.hour, self.minute), tzinfo=_zone())
                if cand.timestamp() > now:
                    return cand.timestamp()
        return None


@dataclass
class Ringing:
    kind: str                     # "timer" | "alarm"
    item: Timer | Alarm
    started: float
    rings: int = 0
    last_ring: float = -1e9
    text: str = ""


@dataclass
class View:
    """What the screen needs to know (panel.Painter), cheaply."""
    ringing: tuple[str, str, float] | None = None   # (kind, words, since)
    countdown: tuple[str, float] | None = None       # (label, seconds left) — the soonest
    timers: int = 0
    alarms: int = 0


def _zone():
    from mowca.calc import local_zone
    return local_zone()


# ------------------------------------------------------------------ the keeper ----

class Timekeeper:
    """The timers and alarms: set, listed, cancelled, due, ringing; kept on disk."""

    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] | None = None, ring_times: int = RING_TIMES,
                 ring_every_s: float = RING_EVERY_S):
        self._path = PATH if path is None else path
        self._clock, self._log = clock, log or (lambda m: None)
        self.ring_times, self.ring_every_s = ring_times, ring_every_s
        self.timers: list[Timer] = []
        self.alarms: list[Alarm] = []
        self.ringing: list[Ringing] = []
        self._ids = 1
        self._pending: tuple[str, float, str] | None = None   # ("timer"|"alarm", asked, label)
        self._set_at = -1e9                # when the last timer was set: "and another one"
        self.screen: str | None = None     # a few characters for the matrix with the reply
        self._load()

    # -- the person's words ------------------------------------------------------------
    def handle(self, said: str, who: str | None = None) -> str | None:
        """What to say back to a message about timers or alarms; None when it is not one.
        `who` is the person recognised by voice (clock.voice_of): what they set is named
        after them."""
        now = self._clock()
        low = words(said)
        who = (who or "").split(",")[0].strip()
        self.screen = None
        if self.ringing:
            reply = self._while_ringing(low, now, who)
            if reply is not None:
                return reply
        if self._pending and now - self._pending[1] <= PENDING_S:
            kind, _, label = self._pending
            self._pending = None
            if kind == "timer" and not _ALARM.search(low) and duration(low) is not None:
                return self._set_timers(durations(low), label or label_of(low), now, who)
            if kind == "alarm" and not _TIMER.search(low) and _alarm_time(low):
                return self._set_alarm(low, label or label_of(low), now, who)
        if now - self._set_at <= ANOTHER_S and not _ALARM.search(low) \
                and _CORRECT.match(low) and len(durations(low)) == 1:
            return self._correct(durations(low)[0], now)
        if now - self._set_at <= ANOTHER_S and not _ALARM.search(low):
            m = _ANOTHER.match(low)
            rest = low[m.end():] if m else ""
            if m and durations(rest):
                return self._set_timers(durations(rest), label_of(rest), now, who)
        parts = [p for p in _PARTS.split(low) if p and p.strip(" ,")]
        for i in range(1, len(parts)):           # "… and set a new one": the alarm before
            kind = "alarm" if _ALARM.search(parts[i - 1]) else \
                "timer" if _TIMER.search(parts[i - 1]) else ""
            if kind and not (_TIMER.search(parts[i]) or _ALARM.search(parts[i])) \
                    and _ONE.search(parts[i]):
                parts[i] = _ONE.sub(f"an {kind}" if kind == "alarm" else f"a {kind}",
                                    parts[i], count=1)
        if len(parts) > 1 and sum(bool(_TIMER.search(p) or _ALARM.search(p)
                                       or _REMIND.search(p)) for p in parts) > 1:
            replies, screens = [], []          # "a timer for 10 minutes. Also an alarm for 17:45"
            for part in parts:
                reply = self._one(part.strip(" ,"), now, who)
                if reply is not None:
                    replies.append(reply)
                    screens.append(self.screen)
            if replies:
                self.screen = next((sc for sc in reversed(screens) if sc), None)
                return " ".join(replies)
        return self._one(low, now, who)

    def _one(self, low: str, now: float, who: str = "") -> str | None:
        """One request about timers or alarms; None when `low` is not one."""
        about_timer, about_alarm = bool(_TIMER.search(low)), bool(_ALARM.search(low))
        remind = bool(_REMIND.search(low)) and duration(low) is not None
        if not (about_timer or about_alarm or remind):
            if self.timers and _LEFT.search(low):
                return self.listing(now)
            return None
        if _DONE.search(low) and duration(low) is None and not _CANCEL.search(low) \
                and not _ASKING.search(low) and not low.rstrip().endswith("?") \
                and not re.match(r"\W*(?:did|have|has|do|does)\b", low):
            return None
        asking = bool(_ASKING.search(low)) and duration(low) is None \
            and not (about_alarm and _alarm_time(low))
        if _ALL.search(low) and about_timer and not about_alarm and not _CANCEL.search(low) \
                and _LIST.search(low):
            return self.listing(now, about_timer, about_alarm)
        if _CANCEL.search(low) and not _SET.search(low):
            return self._cancel(low, about_timer, about_alarm, now, who)
        if asking or (_LIST.search(low) and not _SET.search(low) and duration(low) is None
                      and not (about_alarm and _alarm_time(low))):
            return self.listing(now, about_timer, about_alarm)
        if about_alarm and not about_timer:
            if _alarm_time(low) is None:
                self._pending = ("alarm", now, label_of(low))
                self.screen = "What time?"
                return "An alarm — for what time?"
            return self._set_alarm(low, label_of(low), now, who)
        d = duration(low)
        if d is None:
            if (about_timer and _SET.search(low)) or (about_timer and len(low.split()) <= 4):
                self._pending = ("timer", now, label_of(low))
                self.screen = "How long?"
                return "A timer — for how long?"
            return self.listing(now, about_timer, about_alarm) if about_timer else None
        return self._set_timers(durations(low) or [d], label_of(low), now, who)

    def _set_timers(self, seconds: list[float], label: str, now: float, who: str = "") -> str:
        """One timer, or several asked for at once ("1 minute and another for 3")."""
        if len(seconds) <= 1:
            return self._set_timer(seconds[0], label, now, who)
        replies = [self._set_timer(d, label if i == 0 else "", now, who)
                   for i, d in enumerate(seconds)]
        done = [r for r in replies if " set for " in r]
        failed = [r for r in replies if " set for " not in r]
        said = (f"{len(done)} timers set: " + " and ".join(say_duration(d) for d, r in
                                                            zip(seconds, replies, strict=True)
                                                            if " set for " in r) + "."
                if done else "")
        return (said + (" " + failed[0] if failed else "")).strip()

    def _while_ringing(self, low: str, now: float, who: str = "") -> str | None:
        m = _SNOOZE.search(low)
        if m:
            minutes = int(m.group("n") or m.group("n2") or SNOOZE_S // 60)
            what = self.ringing[0]
            self.hush("snoozed")
            reply = self._set_timer(minutes * 60, "snooze", now, who or what.item.owner)
            return f"Snoozed. {reply}" if what.kind == "alarm" else reply
        if _QUIET.search(low) and len(low.split()) <= 4:
            self.hush("told to stop")
            return "Okay."
        if _CANCEL.search(low) and len(low.split()) <= 6:
            self.hush("told to stop")
            return "Okay."
        self.hush("spoken to")                 # anything else: quiet, and the words go on
        return None

    # -- setting ------------------------------------------------------------------------
    @staticmethod
    def _number(pool: list, owner: str) -> int:
        """The owner's next free number: their first timer is 1, the second 2; a number
        comes free again when that one is over."""
        used = {p.number for p in pool if p.owner == owner}
        n = 1
        while n in used:
            n += 1
        return n

    def _correct(self, seconds: float, now: float) -> str:
        """The timer set last, set again for `seconds` from now — same name and number."""
        timer = max(self.timers, key=lambda t: t.set_at, default=None)
        if timer is None:
            return self._set_timer(seconds, "", now)
        if not TIMER_MIN_S <= seconds <= TIMER_MAX_S:
            return self._set_timer(seconds, timer.label, now, timer.owner)
        timer.seconds, timer.ends_at, timer.set_at = seconds, now + seconds, now
        self.timers.sort(key=lambda t: t.ends_at)
        self._set_at = now
        self._save()
        self._log(f"timers: {timer.name} put right — {say_duration(seconds)}, ends "
                  f"{time.strftime('%H:%M:%S', time.localtime(timer.ends_at))}")
        self.screen = None
        return f"Sorry — {timer.name} is now set for {say_duration(seconds)}."

    def _set_timer(self, seconds: float, label: str, now: float, who: str = "") -> str:
        if seconds < TIMER_MIN_S:
            return "A timer needs at least a second."
        if seconds > TIMER_MAX_S:
            return ("A timer can run for a week at most — for something further off, set "
                    "an alarm for the day.")
        if len(self.timers) >= MAX_TIMERS:
            return (f"You already have {MAX_TIMERS} timers running; cancel one first.")
        timer = Timer(self._ids, seconds, now + seconds, now, label, owner=who,
                      number=self._number(self.timers, who))
        self._ids += 1
        self.timers.append(timer)
        self.timers.sort(key=lambda t: t.ends_at)
        self._set_at = now
        self._save()
        self._log(f"timers: set {timer.name} — {say_duration(seconds)}, ends "
                  f"{time.strftime('%H:%M:%S', time.localtime(timer.ends_at))}")
        others = len(self.timers) - 1
        self.screen = None                          # the countdown says it
        return (f"{cap(timer.name)} set for {say_duration(seconds)}."
                + (f" That's {others + 1} timers running." if others else ""))

    def _set_alarm(self, low: str, label: str, now: float, who: str = "") -> str:
        parsed = _alarm_time(low)
        if parsed is None:
            return "An alarm — for what time?"
        h, m, ambiguous = parsed
        days: tuple[int, ...] = ()
        if _DAILY.search(low):
            days = tuple(range(7))
        elif _WEEKDAYS.search(low):
            days = tuple(range(5))
        elif _WEEKENDS.search(low):
            days = (5, 6)
        named = [d for w in re.findall(rf"\b(?:{_DAY_RE})\b", low) if (d := day_of(w)) is not None]
        if _EVERY.search(low) and named:
            days = tuple(sorted(set(named)))
        if len(self.alarms) >= MAX_ALARMS:
            return f"You already have {MAX_ALARMS} alarms; cancel one first."
        here = datetime.fromtimestamp(now, _zone())
        if ambiguous:
            first = here.replace(hour=h, minute=m, second=0, microsecond=0)
            if _TODAY.search(low) and not _MORNING.search(low) and first <= here \
                    and h + 12 <= 23 and first + timedelta(hours=12) > here:
                h += 12                                # "7.55 today" at 19:51: this evening
            elif _MORNING.search(low) or 4 <= h <= 11:
                pass                                   # "alarm at 7": the morning, as alarms are
            else:                                      # "alarm at 1", "at 12": the next of the two
                first = here.replace(hour=h, minute=m, second=0, microsecond=0)
                if first <= here and h + 12 <= 23:
                    later = here.replace(hour=h + 12, minute=m, second=0, microsecond=0)
                    if later > here:
                        h += 12
        alarm = Alarm(self._ids, h, m, label, days, owner=who,
                      number=self._number(self.alarms, who))
        if days:
            alarm.at = alarm.next_at(now) or 0.0
        else:
            day = here.date()
            if _TOMORROW.search(low):
                day += timedelta(days=1)
            elif named:
                ahead = (named[0] - day.weekday()) % 7
                day += timedelta(days=ahead)
            when = datetime.combine(day, dtime(h, m), tzinfo=_zone())
            if when.timestamp() <= now:
                when += timedelta(days=7 if named else 1)
            alarm.at = when.timestamp()
        self._ids += 1
        self.alarms.append(alarm)
        self.alarms.sort(key=lambda a: a.at)
        self._save()
        self._log(f"timers: set {alarm.name} — {alarm.when_words(now)}")
        self.screen = f"Alarm {alarm.hour:02d}:{alarm.minute:02d}"
        return f"{cap(alarm.name)} set for {alarm.when_words(now)}."

    # -- listing and cancelling ------------------------------------------------------
    def listing(self, now: float, about_timer: bool = False, about_alarm: bool = False) -> str:
        """What is running and set; asked about alarms alone with none set, it says so
        first ("No alarms set. One timer, 9 minutes left.")."""
        parts = []
        only_alarms, only_timers = about_alarm and not about_timer, about_timer and not about_alarm
        if only_alarms and not self.alarms:
            parts.append("No alarms set.")
        if only_timers and not self.timers:
            parts.append("No timers running.")
        # asked about alarms alone, the timers are left out — unless there is no alarm to tell
        if self.timers and not (only_alarms and self.alarms):
            items = [f"{t.name}, {say_duration(t.left(now))} left" for t in self.timers]
            parts.append((f"{len(items)} timers: " if len(items) > 1 else "One timer: ")
                         + "; ".join(items) + ".")
        if self.alarms and not (only_timers and self.timers):
            items = [a.describe(now) for a in self.alarms]
            parts.append((f"{len(items)} alarms: " if len(items) > 1 else "One alarm: ")
                         + "; ".join(items) + ".")
        self.screen = (f"{len(self.timers)} timer{'s' if len(self.timers) != 1 else ''}, "
                       f"{len(self.alarms)} alarm{'s' if len(self.alarms) != 1 else ''}")
        if parts == ["No alarms set."] or parts == ["No timers running."]:
            return "No timers running and no alarms set."
        return " ".join(parts) if parts else "No timers running and no alarms set."

    def _cancel(self, low: str, about_timer: bool, about_alarm: bool, now: float,
                who: str = "") -> str:
        if not about_timer and not about_alarm:
            return "Cancel what — a timer or an alarm?"
        if about_timer:
            pool: list = list(self.timers)
            what = "timer"
        else:
            pool, what = list(self.alarms), "alarm"
        self.screen = "Cancelled"
        if not pool:
            self.screen = f"No {what}"
            return f"There is no {what} to cancel."
        if _ALL.search(low) or (len(pool) == 1 and not _LIST.search(low)):
            gone = pool
        else:
            gone = self._pick(pool, low, now, who)
            if gone is None:
                names = "; ".join(p.describe(now) for p in pool)
                self.screen = "Which one?"
                return f"Which one? You have {len(pool)} {what}s: {names}."
        for item in gone:
            if what == "timer":
                self.timers.remove(item)
            else:
                self.alarms.remove(item)
        self._save()
        self._log(f"timers: cancelled {len(gone)} {what}(s) — "
                  + "; ".join(p.name for p in gone))
        if len(gone) == 1:
            return f"Cancelled {gone[0].describe(now)}."
        return f"Cancelled all {len(gone)} {what}s."

    def _pick(self, pool: list, low: str, now: float, who: str = "") -> list | None:
        """The one meant by its owner ("Alex's timer", "my alarm"), its number ("timer
        2"), a duration ("the 10 minute timer"), a time ("the 7:30 alarm"), a day ("the
        Tuesday alarm"), or a label."""
        owners = {p.owner.lower(): p.owner for p in pool if p.owner}
        owner = next((o for o in owners if re.search(rf"\b{re.escape(o)}(?:'s)?\b", low)), None)
        if owner is None and who and who.lower() in owners \
                and re.search(r"\b(?:my|mine|m[óo]j|moj[ąa]|moje)\b", low):
            owner = who.lower()
        if owner is not None:
            pool = [p for p in pool if p.owner.lower() == owner]
        m = re.search(r"\b(?:timer|alarm|minutnik|budzik|number|numer)\s+(?P<n>\d+)\b", low)
        if m:
            found = [p for p in pool if p.number == int(m.group("n"))]
            if found:
                return found
        d = duration(low)
        if d is not None:
            found = [t for t in pool if isinstance(t, Timer) and abs(t.seconds - d) < 1]
            if found:
                return found
        t = _alarm_time(low)
        if t is not None:
            h, m, amb = t
            found = [a for a in pool if isinstance(a, Alarm) and a.minute == m
                     and (a.hour == h or (amb and a.hour == h + 12))]
            if found:
                return found
        named = [d for w in re.findall(rf"\b(?:{_DAY_RE})\b", low) if (d := day_of(w)) is not None]
        if named:                                    # "the Tuesday alarm": the one on just
            alarms = [a for a in pool if isinstance(a, Alarm)]    # that day, else any
            for found in ([a for a in alarms if set(a.days) == set(named)],   # on that day
                          [a for a in alarms if set(named) & set(a.days)],    # too
                          [a for a in alarms if not a.days and datetime.fromtimestamp(
                              a.at, _zone()).weekday() in named]):           # a one-off then
                if found:
                    return found
        for item in pool:
            if item.label and item.label in low:
                return [item]
        if re.search(r"\b(?:the )?(?:first|last|next|nearest|soonest)\b", low):
            return [pool[-1] if "last" in low else pool[0]]
        if owner is not None and len(pool) == 1:        # "cancel my timer": their only one
            return pool
        return None

    # -- time passing --------------------------------------------------------------------
    def due(self, now: float) -> list[Ringing]:
        """What starts ringing now: timers run out, alarms come (and the missed ones, once).
        A repeating alarm is moved on to its next time."""
        started = []
        for t in list(self.timers):
            if t.ends_at <= now:
                self.timers.remove(t)
                text = (f"{cap(t.name)} ran out at "
                        f"{time.strftime('%H:%M', time.localtime(t.ends_at))} while I was off."
                        if t.missed else f"Time's up — {t.name}.")
                started.append(Ringing("timer", t, now, text=text))
        for a in list(self.alarms):
            if a.at and a.at <= now:
                clock = say_clock(a.hour, a.minute)
                if a.missed:
                    text = f"{cap(a.name)} for {clock} came while I was off."
                else:
                    text = f"It's {clock}. {cap(a.name)}."
                started.append(Ringing("alarm", a, now, text=text))
                if a.days:
                    a.at = a.next_at(now) or 0.0
                    a.missed = False
                else:
                    self.alarms.remove(a)
        if started:
            for r in started:
                self._log(f"timers: ringing — {r.text}")
            self.ringing.extend(started)
            self._save()
        return started

    def to_ring(self, now: float) -> list[Ringing]:
        """The ringing things whose chime is due now (first, then every ring_every_s, up
        to ring_times); the ones that have rung enough are let go."""
        out = []
        for r in list(self.ringing):
            if r.rings >= self.ring_times:
                self.ringing.remove(r)
                self._log(f"timers: gave up ringing — {r.text}")
                continue
            if now - r.last_ring >= self.ring_every_s:
                r.rings += 1
                r.last_ring = now
                out.append(r)
        return out

    def hush(self, why: str = "") -> bool:
        if not self.ringing:
            return False
        self._log(f"timers: quiet ({why}) — {len(self.ringing)} ringing")
        self.ringing = []
        return True

    def view(self) -> View:
        now = self._clock()
        v = View(timers=len(self.timers), alarms=len(self.alarms))
        if self.ringing:
            r = self.ringing[0]
            words_ = (say_clock(r.item.hour, r.item.minute).split(" ")[0]
                      if isinstance(r.item, Alarm) else (r.item.label or r.item.owner or "UP!"))
            v.ringing = (r.kind, words_, r.started)
        if self.timers:
            t = self.timers[0]                          # "pasta", "Alex's Timer 1", or nothing
            v.countdown = (t.label or (t.name if t.owner else ""), max(0.0, t.left(now)))
        return v

    # -- disk ---------------------------------------------------------------------------
    def _save(self) -> None:
        data = {"next_id": self._ids,
                "timers": [asdict(t) for t in self.timers],
                "alarms": [{**asdict(a), "days": list(a.days)} for a in self.alarms]}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data))
            os.replace(tmp, self._path)
        except OSError as exc:
            self._log(f"timers: not saved ({exc})")

    def _load(self) -> None:
        try:
            data = json.loads(self._path.read_text())
        except (OSError, ValueError):
            return
        now = self._clock()
        self._ids = int(data.get("next_id", 1))
        for t in data.get("timers", []):
            try:
                timer = Timer(int(t["id"]), float(t["seconds"]), float(t["ends_at"]),
                              float(t["set_at"]), str(t.get("label", "")),
                              owner=str(t.get("owner", "")), number=int(t.get("number", 0)))
            except (KeyError, TypeError, ValueError):
                continue
            if timer.ends_at <= now:
                if now - timer.ends_at > MISSED_ALARM_S:
                    self._log(f"timers: {timer.name} ran out long ago — dropped")
                    continue
                timer.missed = True             # told once, at the first tick
            self.timers.append(timer)
        for a in data.get("alarms", []):
            try:
                alarm = Alarm(int(a["id"]), int(a["hour"]), int(a["minute"]),
                              str(a.get("label", "")), tuple(int(d) for d in a.get("days", [])),
                              float(a.get("at", 0.0)), owner=str(a.get("owner", "")),
                              number=int(a.get("number", 0)))
            except (KeyError, TypeError, ValueError):
                continue
            if alarm.days:
                if alarm.at and alarm.at <= now:
                    alarm.at = alarm.next_at(now) or 0.0    # came while off: rolls on
                elif not alarm.at:
                    alarm.at = alarm.next_at(now) or 0.0
            elif alarm.at <= now:
                if now - alarm.at > MISSED_ALARM_S:
                    self._log(f"timers: alarm {alarm.when_words()} missed long ago — dropped")
                    continue
                alarm.missed = True
            self.alarms.append(alarm)
        self.timers.sort(key=lambda t: t.ends_at)
        self.alarms.sort(key=lambda a: a.at)
        if self.timers or self.alarms:
            self._log(f"timers: {len(self.timers)} timer(s) and {len(self.alarms)} alarm(s) "
                      f"kept from before")


# ------------------------------------------------------------------ the chime ----

def chime(kind: str, rate: int = 24000) -> bytes:
    """16-bit mono PCM: three rising notes for a timer, four beeps for an alarm."""
    notes = ([(660, 0.12), (0, 0.04), (880, 0.12), (0, 0.04), (1100, 0.18), (0, 0.25)] * 2
             if kind == "timer" else
             [(1000, 0.1), (0, 0.1)] * 4 + [(0, 0.3)] + [(1000, 0.1), (0, 0.1)] * 4)
    out = array.array("h")
    for freq, secs in notes:
        n = int(rate * secs)
        for i in range(n):
            if freq == 0:
                out.append(0)
                continue
            env = min(1.0, i / (rate * 0.01), (n - i) / (rate * 0.02))   # soft edges
            out.append(int(0.45 * 32767 * env * math.sin(2 * math.pi * freq * i / rate)))
    return out.tobytes()


# ------------------------------------------------------------------ the processor ----

try:
    from pipecat.frames.frames import (
        Frame,
        InterruptionFrame,
        LLMContextFrame,
        SpeechOutputAudioRawFrame,
        TTSSpeakFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.clock import said_by_person, unstamp, voice_of
    from mowca.inject import person_said

    class TimerKeeper(FrameProcessor):
        """Before the LLM: timers and alarms are set, listed and cancelled here, and rung
        from here — a chime as speech audio, then one sentence."""

        def __init__(self, keeper: Timekeeper, paced: bool = True,
                     log: Callable[[str], None] | None = None,
                     show: Callable[[str], object] | None = None) -> None:
            super().__init__()
            self._keeper, self._paced = keeper, paced
            self._log = log or (lambda m: None)
            self._show = show or (lambda s: None)      # display.show_answer: a few characters
            self._out_rate = 24000
            self._task: asyncio.Task | None = None
            self._context = None
            self._since: float | None = None      # when the ringing began (monotonic)
            self._chimes: dict[str, bytes] = {}

        async def setup(self, setup) -> None:
            await super().setup(setup)
            self._out_rate = getattr(setup, "audio_out_sample_rate", None) or self._out_rate

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if self._task is None:
                self._task = asyncio.create_task(self._watch())
            if isinstance(frame, InterruptionFrame):
                self._keeper.hush("talked over")
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                self._context = frame.context
                messages = frame.context.get_messages()
                last = messages[-1] if messages else None
                content = last.get("content") if last else None
                if last is not None and last.get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    said = unstamp(person_said(messages)).split("\n")[0]
                    who = voice_of(content)             # "…, voice: Alex]": Alex's timer
                    reply = self._keeper.handle(said, who)
                    if reply is not None:
                        self._log(f"timers: heard {said!r}" + (f" from {who}" if who else ""))
                        await self._reply(frame.context, reply)
                        return                       # answered here: not for the LLM
            await self.push_frame(frame, direction)

        async def _reply(self, context, text: str) -> None:
            from mowca.activity import BOARD  # a rules-only turn: the strip finishes it

            BOARD.begin("rules", mark=False)
            BOARD.end("rules", used=True)
            BOARD.answered()
            context.add_message({"role": "assistant", "content": text})
            self._log(f"timers: {text}")
            if self._keeper.screen:
                self._show(self._keeper.screen)
            await self.push_frame(TTSSpeakFrame(text, append_to_context=False))

        async def _watch(self) -> None:
            from mowca.activity import BOARD

            while True:
                try:
                    now = self._keeper._clock()
                    if self._keeper.due(now):
                        self._since = time.monotonic()
                    if self._keeper.ringing and self._since is not None \
                            and BOARD.heard_since(self._since):
                        self._keeper.hush("someone spoke")   # that's an answer
                    for r in self._keeper.to_ring(now):
                        await self._ring(r)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # a bug here must not stop the clock
                    self._log(f"timers: watch error ({type(exc).__name__}: {exc})")
                await asyncio.sleep(0.5)

        async def _ring(self, r: Ringing) -> None:
            if self._paced:
                pcm = self._chimes.get(r.kind)
                if pcm is None:
                    pcm = self._chimes[r.kind] = chime(r.kind, self._out_rate)
                step = self._out_rate // 50 * 2              # 20 ms chunks: barge-in can cut in
                for i in range(0, len(pcm), step):
                    await self.push_frame(SpeechOutputAudioRawFrame(pcm[i:i + step],
                                                                    self._out_rate, 1))
            else:
                self._log(f"timers: [sound] {r.kind} chime")
            if r.rings == 1 and self._context is not None:
                self._context.add_message({"role": "assistant", "content": r.text})
            await self.push_frame(TTSSpeakFrame(r.text, append_to_context=False))

        async def cleanup(self) -> None:
            if self._task and not self._task.done():
                self._task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._task
            await super().cleanup()
except ModuleNotFoundError:  # pragma: no cover
    TimerKeeper = None  # type: ignore[assignment,misc]
