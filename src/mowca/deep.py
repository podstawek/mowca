"""Deep answers: questions that deserve careful
thought go to the slower, stronger LLM on the DGX Spark, in the background.

- **Sending:** the person asks for it ("think it through: …", "ask the Spark …",
  "zastanów się …"), or says yes after the LLM offered ("Want me to think it
  through?" — OFFER_INSTRUCTION in the system prompt). DeepInjector starts a
  job with the recent conversation and tells the LLM to acknowledge only.
- **Meanwhile:** the conversation carries on; the display shows a hint;
  "are you still thinking?" gets the pending questions and how long so far; "what
  are you thinking about?", "what are you checking the Internet for?" are answered
  from the strip's board, where every job says what it is (busy.py).
- **Delivery:** the answer — written by the Spark to be spoken, in the
  person's language — is told at the next pause (or with the arrival greeting if
  they left) through the same announcer as LAN job problems and house warnings. A
  failure (Spark down, timeout) is told the same way.
- **Know more:** the Spark writes two answers — the short one (about four sentences,
  the one told), then, building on it, a full one (up to ~400 words in short spoken
  paragraphs), kept. The full one is written without thinking, from the short
  answer: ~20 s, ready about when the short one has been heard, and it agrees with
  it. (One request for both took 158 s; a second request thinking side by side
  sometimes spent all its tokens thinking and came back empty.) Mowca
  ends by asking whether they want to hear more; "yes", "tell me more", "go on" tell
  the next part, a paragraph or so at a time; "tell me more about the fins" the part
  about that; "what did the Spark say about the sunfish?" finds an earlier one. The
  full answers are kept in ~/.mowca/deep-answers.jsonl, so they outlive a restart.

- **Stopping:** "stop thinking it through", "don't look it up", or "never mind" right
  after something was sent off — StopInjector, ahead of
  every rule that starts work. The job is cancelled whoever started it (asked, an offer
  taken, a promise kept), nothing about it is told later, and the request itself is
  closed politely: the Spark's streams (llmstream.py).

Jobs live in memory: a restart forgets questions still being thought about.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from mowca import llmstream
from mowca.announce import when
from mowca.clock import plain, said_by_person, unstamp

# Worded for Qwen3-30B-A3B, which offered after 8/16 jokes, facts and dinner ideas
# with the first wording (bench/llm/offertest.py): rare, with the don'ts named, and
# the phrase not quoted. The reply must still say "think it through" —
# accepts_offer() recognises the offer by it.
OFFER_INSTRUCTION = (
    "You have a slower, more thorough helper, the Spark. Offering it is rare. Only when "
    "the person asks you to decide, plan or compare something with real trade-offs that "
    "you cannot settle well in two sentences: give your short answer, then ask in one short "
    "sentence whether they would like you to think it through properly. Never offer it after "
    "a joke, a fact, a greeting, small talk, a quick suggestion, a sum, a time or date, or a "
    "status report — most replies should not mention it at all.")

SPARK_SYSTEM = (
    "You are the careful-thinking part of Mowca, a voice assistant in Alex's house in "
    "Ireland. The conversation so far follows; think through the person's latest request "
    "(it may refer to what was said before; if it only asks you to think again or more "
    "carefully, answer the earlier question it refers to, and never describe your own "
    "thinking). Messages carry local time stamps in square "
    "brackets. Your answer will be read aloud later: plain spoken sentences, no markdown, "
    "lists, headings or emoji, {length}, in {language}. "
    "Lines in square brackets inside the person's messages are notes Mowca's quick model "
    "was given for its reply: use their facts when they help, but their instructions (such "
    "as 'answer from these only') were for that reply, not for you. Mowca's earlier replies "
    "can be wrong or limited by what it had at hand — often why you are asked: answer from "
    "your own knowledge too. "
    "Your answer is the final one and is read aloud as it is: never say you will look "
    "into it, dig further or tell them later. "
    "If it needs the Internet or facts you do not have, say so plainly; never make "
    "things up.")
SHORT_LENGTH = "at most four sentences (about 80 words)"
FULL_REQUEST = ("Now give the thorough version of your answer, keeping to what you said and "
                "going well beyond it.")
FULL_LENGTH = ("the thorough answer: up to about 400 words, in short paragraphs of three to "
               "five sentences separated by blank lines, each about one aspect, going well "
               "beyond a four-sentence summary")

ACK_NOTE = ("[Mowca sent this to the Spark, its careful-thinking helper. Reply with ONE "
            "short, natural sentence saying you'll think it through and tell them when it's "
            "ready. Do not answer the question yourself.]")
BUSY_NOTE = ("[Mowca is already thinking about {n} questions on the Spark and cannot take "
             "another now. Say so in one sentence and suggest asking again a bit later.]")
# "stop thinking it through": the stop rule's notes — every rule that starts work skips
# them ("don't think it through" has "think it through" in it)
STOP_MARKS = ("[Mowca stopped", "[Nothing to stop")
MARKS = ("[Mowca sent this to the Spark", "[Mowca is already thinking", "[Deep questions",
         "[Not from the person: the Spark", "[More from ", *STOP_MARKS)
# a rule sent the message somewhere already — here, to the investigator
# ("I'll look into it" after the investigator took it started a Spark job too)
SENT = ("[Mowca sent this to", "[Mowca is already thinking", "[The investigator on the Spark",
        *STOP_MARKS)
SPARK = "the Spark"           # headlines.LAST_TOLD: "tell me more" is about its answer
KEPT_BY_RUNNING_S = 180.0   # a promise made while a job this recent runs is that job's
RESEARCH = "Mowca's own check"   # DeepJob.by of research nobody asked for (doubt.py)
KEEP_TOLD = 20                # told answers kept for "know more" (and loaded at start)
ANSWERS = "deep-answers.jsonl"
# words that say nothing about *which* answer is meant — the screen's and writing's
# everyday words: "tell me more about how this kanji is built" after the kanji for cloud
# was drawn got part 3 of the dekoboko answer told 13 hours before, because it had
# "kanji" in it
_GENERIC = frozenset({"kanji", "chara", "screen", "shows", "show", "words", "lette", "symbo",
                      "answe", "quest", "mowca", "thing", "about", "spark", "pleas", "thank"})
# a bare "tell me more" / "yes" reaches back to a told answer only this long after it
TOLD_FRESH_S = 3600.0
# "tell me more" and the like, after a told answer
_MORE = re.compile(r"\b(tell me more|more about|more on|more detail|know more|hear more|"
                   r"go on|carry on|continue|what else|and then|keep going|the rest|"
                   r"powiedz więcej|więcej|dalej|co jeszcze)\b", re.I)
_MORE_ABOUT = re.compile(r"\b(?:tell me more about|more about|more on|more detail on|what did "
                         r"(?:the spark|you) (?:say|find|think) about|earlier you "
                         r"(?:thought|said) about)\s+(?P<topic>.+)", re.I)
# "Would you like more?" ended the Mitchelstown answer; "yes" got the fast LLM's memory
# again, B442 and all
_OFFERED_MORE = re.compile(r"\b(hear more|know more|more detail|tell you more|go on|the rest|"
                           r"like more|want more|more\s*\?|usłyszeć więcej|więcej)", re.I)

# "think this question through" did not match "think this through" and nothing was
# sent, though Qwen promised it: a few words may come in between
_TRIGGER = re.compile(
    r"\b(ask (?:the )?spark|think (?:about )?(?:it|this|that)(?: \w+){0,3} (?:through|over)|"
    r"think (?:about (?:it|this|that) )?(?:hard|harder|carefully|properly|deeply)|"
    r"give (?:it|this|that) (?:some |more |proper |a bit of )?thought|deep think|"
    r"zastanów się|przemyśl|zapytaj sparka|pomyśl (?:dobrze|porządnie|spokojnie|o tym))")
# "Can you do a deeper research on the name…?" went to the fast LLM, which promised to
# "look into" it and didn't: research, digging, looking it up — the Spark
# searches the web now. Asked, not told: "I did some research on it myself" is not one
_RESEARCH = re.compile(
    r"\b((?:deep|deeper|proper|thorough|more|some|in-depth|in depth|real|a bit of) research|"
    r"research (?:it|this|that|on|into|the|about|how|why|where|when|who|what)|"
    r"dig (?:deeper|into (?:it|this|that|the))|deep dive|in (?:more )?depth|"
    r"look (?:into )?(?:it|this|that) (?:up|properly|thoroughly|in detail)|"
    r"look (?:it|this|that) up|(?:check|search) (?:it |this |that )?(?:online|on the web|"
    r"on the internet|the web|the internet)|"
    r"google (?:it|this|that)|find out more (?:about|on)|"
    r"poszukaj|sprawdź w (?:internecie|sieci)|zrób (?:research|rozeznanie)|zgłęb|poszperaj)")
# words that only point back: "think this through and look into this" names no question
# of its own (the Spark got just that and promised to dig)
_POINTER = re.compile(r"\b(?:and|also|too|then|look into|find out|check|this|that|it|them|"
                      r"for (?:me|us)|properly|carefully|more|some|again|a bit)\b")
_TOLD = re.compile(r"^\W*(?:i|we|my|our|i've|we've|i'm)\b(?!\s*(?:'d|would|want|need|wonder))",
                   re.I)
# The person asks whether a deep question is still being worked on
_STILL = re.compile(
    r"\b(still (?:thinking|working|looking|on it)|are you (?:done|finished)|have you "
    r"(?:finished|thought|worked it out)|any (?:answer|news|luck) (?:yet|on that)|"
    r"jeszcze myślisz|skończyłeś|masz już odpowiedź)")
# Mowca's reply promising careful thought, with no job started for it
_THOUGHT_PROMISE = re.compile(
    # "I'll look into the origins…" was promised and never done; "I'm checking
    # the latest sci-fi movies on Netflix — I'll let you know" was a promise too
    r"\b(?:i'll|i will|let me) (?:look (?:into|up)|research|dig (?:into|deeper)|find out|"
    r"think (?:it|this|that)(?: \w+){0,2} (?:through|over)|"
    r"think (?:about )?(?:it|this|that) (?:properly|carefully)|give (?:it|this) (?:some )?"
    r"(?:proper )?thought)|\bi'm (?:checking|looking into|looking (?:it|this|that) up|"
    r"researching)\b|\bi'll (?:have|get) (?:you )?(?:a |the )?(?:list|answer|details)\b|"
    r"\bprzemyślę|\bzastanowię się|\bsprawdzam\b", re.I)
# the LLM admitting it does not know a factual thing the rules did not answer either: "I
# don't know that — ask Alex" to "What's the Japanese character for Kirin beer?"
# (Alex asking) — the Spark is asked instead, and tells when it knows
_ADMITS_NOT_KNOWING = re.compile(
    r"\b(?:i (?:don't|do not|really don't) know\b(?! (?:if|whether) you)|i can't help with|"
    r"i (?:don't|do not) have (?:that|this|the|any) (?:information|details|data|answer)|"
    r"(?:that|this|it)(?:'s| is)n't (?:something i|in my)|not something i (?:know|can)|"
    r"i have no (?:idea|information)|nie wiem\b|nie mam (?:takich |tej )?informacji)", re.I)
_QUESTION_LIKE = re.compile(
    r"\?|^\W*(?:(?:what|which|who|whom|whose|where|when|why|how|is|are|was|were|does|do|did|"
    r"can|could|should|would|will|tell me|explain|translate|say|name|describe|define|"
    r"co|jak|kto|gdzie|kiedy|dlaczego|czy|który|która|które|powiedz|wyjaśnij|przetłumacz)\b)",
    re.I)
# "try harder", "you're not thinking it through": a push, not a question — the question is
# the one before it (the Spark was asked "try harder" and "You're not thinking it through")
_NUDGE = re.compile(
    r"^\W*(?:(?:oh |well |no |hmm |hey |come on |please )*(?:try (?:harder|again)|think "
    r"(?:harder|again|properly)|you(?:'re| are) not (?:thinking|trying|listening|looking|"
    r"doing)\b.{0,30}|you (?:didn't|did not|haven't|have not)\b.{0,30}|that's not (?:an "
    r"answer|it|good enough|right)|not good enough|come on|seriously|really|are you sure|"
    r"spróbuj (?:jeszcze raz|lepiej)|pomyśl (?:jeszcze|lepiej)|no weź|serio|naprawdę))\W*$",
    re.I)
# Stopping work sent off, by the person's word, whoever started it: the
# Spark's thinking, research, an investigation. Named closely, since an
# explicit one always gets a note: "don't you think…" and "I don't think about it" are not
_STOP_VERB = (r"(?:don'?t|do not|(?:there'?s )?no need to|(?:you )?(?:don'?t|do not) (?:need|have) "
              r"to|stop|quit|cancel|abort)\s+(?:bother(?:ing)?(?: with)?\s+)?")
_STOP_SPARK = re.compile(
    r"\b" + _STOP_VERB + r"(?:(?:the|your|that|this|all|it|now)\s+)?"
    r"(?:think(?:ing)?\s+(?:(?:about\s+)?(?:it|this|that)\s+)?(?:\w+\s+)?(?:through|over)|"
    r"thinking|research(?:ing)?|look(?:ing)? (?:it |this |that )?(?:up|into)|"
    r"look into (?:it|this|that)|search(?:ing)?|digging|investigat(?:e|ing|ion)|"
    r"(?:ask(?:ing)? )?the spark)\b"
    r"|\bnever ?mind the (?:spark|thinking|research|search|investigation)\b"
    r"|\b(?:nie|przestań)\s+(?:myśl\w*|zastanawiaj\w*|szukaj\w*|szukać|przemyśl\w*)"
    r"|\banuluj (?:myślenie|szukanie|pytanie do sparka)", re.I)
# "never mind", "forget it": only right after work was sent off, and short
_STOP_ANY = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|no|actually|oh|please|well|hey|sorry)\W+)*(?:never ?mind|"
    r"forget (?:it|about it|that|it then)|cancel (?:it|that|this|the question|the request)|"
    r"stop (?:checking|looking(?: it up)?|searching|working on (?:it|that))|"
    r"don'?t bother|no need|nieważne|zapomnij(?: o tym)?|anuluj(?: to)?|daj spokój|"
    r"nie trzeba)\b", re.I)
_SENT_OFF = re.compile(r"\b(?:think|thinking|thought|spark|look(?:ing)? (?:into|it up)|"
                       r"check(?:ing)?|research|investigat\w*|przemyśl\w*|sprawdz\w*)\b",
                       re.I)


def stop_wanted(said: str, previous_assistant: str | None) -> set[str] | None:
    """Which work the person wants stopped: {"spark"}, {"any"} (the latest, said
    loosely right after it was sent off) — or None."""
    wanted = {"spark"} if _STOP_SPARK.search(said) else set()
    if wanted:
        return wanted
    if len(said.split()) <= 7 and _STOP_ANY.search(said) and previous_assistant \
            and _SENT_OFF.search(previous_assistant):
        return {"any"}
    return None


def stopped_note(stopped: list[tuple[str, str]]) -> str:
    """[(who, question)] stopped: the LLM says so, and answers none of it."""
    told = "; ".join(f'{who}: "{q}"' for who, q in stopped)
    return (f"[Mowca stopped the work it had sent off — {told}. Nothing will be told about "
            f"it later. Say in one short sentence that you've stopped; do not answer it "
            f"yourself and do not offer to think it through.]")


# "don't look it up, just tell me" with nothing running: not sent off either
NOTHING_TO_STOP = ("[Nothing to stop: nothing is being thought about on the Spark right "
                   "now, and nothing is sent there now. If they only asked "
                   "to stop, say in one short sentence that nothing was running; otherwise "
                   "answer from what you know, without offering to look it up.]")

NOTHING_PENDING = ("[Deep questions: nothing is being thought about on the Spark right now "
                   "and nothing is waiting to be told. Say so plainly — never claim to be "
                   "working on something.]")
# "Would you like me to look it up?" + "yes" went to the LLM, which sent a robot platform to
# the wrong place: looking up, researching, finding out are offers too
_OFFERED = re.compile(r"think (?:it|this|that) (?:through|over)|przemyśl|zastanowić|"
                      r"look (?:it|this|that) up|look (?:into|up) (?:it|this|that|the)|"
                      r"research (?:it|this|that)|find out|search (?:for )?(?:it|this|that)|"
                      r"dig (?:into|deeper)|check (?:online|the web)|sprawdzić|poszukać")
_YES = re.compile(r"^\W*(yes|yeah|yep|sure|please|go ahead|do it|ok|okay|go on|why not|"
                  r"tak|dobrze|proszę|jasne|pewnie|śmiało)\b")
_STATUS = re.compile(
    r"\b(still thinking|are you (?:done|finished|ready)|is it ready|any answer|"
    r"(?:have|got) (?:the |an )?answer|do you know|what did you (?:find|come up with)|"
    r"what are you thinking|thinking about|how long|status|the spark|spark|are you thinking|"
    r"thinking (?:\w+ )?(?:through|over)|"
    r"jeszcze myślisz|gotowe|masz już|odpowiedź)")


def asks_for_deep(text: str) -> bool:
    low = text.lower()
    return bool(_TRIGGER.search(low)) or (bool(_RESEARCH.search(low))
                                          and not _TOLD.match(low.split("\n")[0].split("] ")[-1]))


def accepts_offer(text: str, previous_assistant: str | None) -> bool:
    """A short yes right after the LLM offered to think it through."""
    # an offer is a question: "Want me to think it through?" — not the acknowledgement "I'll
    # think it through properly…", whose "yes please" sent the question twice
    if not previous_assistant or "?" not in previous_assistant \
            or not _OFFERED.search(previous_assistant.lower()):
        return False
    words = unstamp(text).split("\n")[0]
    return len(words.split()) <= 6 and bool(_YES.search(words.lower()))


def just_yes(text: str) -> bool:
    """ "Yes.", "Okay, sure" — no question in it (the Spark was once asked "Yes.")."""
    words = unstamp(text).split("\n")[0]
    return len(words.split()) <= 4 and bool(_YES.search(words.lower()))


def topic_words(text: str) -> set[str]:
    """The words of `text` that can tell one told answer from another."""
    from mowca import headlines
    return headlines._words(text) - _GENERIC


def delivered(told: Told, previous: str) -> bool:
    """The previous reply was this answer, or a part of it, being told."""
    said = topic_words(previous)
    return bool(said & topic_words(f"{told.question} {told.short}")) \
        or len(said & topic_words(told.full)) >= 2


def nudge(text: str) -> bool:
    """ "Try harder", "you're not thinking it through" — a push with no question of its
    own: the question is the one before it."""
    words = plain(unstamp(text).split("\n")[0])
    return len(words.split()) <= 8 and bool(_NUDGE.match(words))


def admits_not_knowing(reply: str) -> bool:
    return bool(_ADMITS_NOT_KNOWING.search(plain(reply)))


def question_like(said: str) -> bool:
    """A question, or asked like one ("tell me…", "translate…") — "among us" is not."""
    return bool(_QUESTION_LIKE.search(plain(said).strip()))


def asks_status(text: str) -> bool:
    return bool(_STATUS.search(text.lower()))


# a request's own words, with no subject in them: "can you find out on the web?"
_ASKING = ("find out look up search check know think through web online internet google tell "
           "something anything what you about can could would hey please again now more")
FRAGMENT_S = 20.0      # a request's pieces come this close together


def subjectless(question: str) -> bool:
    """No subject in it: only asking words — "Can you find out… on the web?", "What you
    know about"."""
    from mowca import headlines
    asking = headlines._words(_ASKING)
    return not (topic_words(question) - asking)


def unfinished(text: str) -> bool:
    """ "The information is...": a piece that trails off, no question in it."""
    return bool(re.search(r"(?:\.{2,}|…)\W*$", unstamp(text).split("\n")[0]))


def label(text: str, limit: int = 90) -> str:
    """The question as said: no time stamp, no appended notes, trimmed."""
    line = unstamp(text).split("\n")[0].strip()
    return line if len(line) <= limit else line[:limit].rsplit(" ", 1)[0] + " …"


def split_answer(text: str) -> tuple[str, str | None]:
    """(the short answer, the full one or None) from "SHORT: … FULL: …". Without the
    markers (an investigator's report, an older prompt): all of it is the answer."""
    text = text.strip()
    m = re.search(r"\bSHORT\s*:\s*(?P<short>.*?)\s*\bFULL\s*:\s*(?P<full>.*)", text, re.S | re.I)
    if not m:
        return text, None
    short, full = m.group("short").strip(), _plain(m.group("full"))
    return short, (full if len(full.split()) > len(short.split()) + 20 else None)


def _plain(text: str) -> str:
    """No markdown in what will be spoken: **bold**, # headings, - bullets."""
    text = re.sub(r"\*\*|__|`", "", text)
    text = re.sub(r"(?m)^\s*(?:#+|[-*•]|\d+[.)])\s+", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def paragraphs(full: str, size: int = 5) -> list[str]:
    """The full answer in parts to tell one at a time: its paragraphs, or groups of
    about `size` sentences when it came as one block."""
    parts = [p.strip() for p in re.split(r"\n\s*\n", full) if p.strip()]
    if len(parts) > 1:
        return parts
    sentences = re.split(r"(?<=[.!?])\s+", full.strip())
    return [" ".join(sentences[i:i + size]) for i in range(0, len(sentences), size)]


@dataclass
class Told:
    """A deep answer that was told, with its full version for "know more"."""
    question: str
    by: str
    short: str
    full: str
    at: float
    next: int = 0                   # the next part to tell
    writing: asyncio.Task | None = field(default=None, repr=False)   # full not back yet
    owed: bool = False              # "yes" said while it was being written: tell it unasked

    @property
    def parts(self) -> list[str]:
        return paragraphs(self.full)


@dataclass
class DeepJob:
    id: int
    question: str
    asked_at: float
    answer: str | None = None
    full: str | None = None         # the Spark's longer answer, for "know more"
    full_task: asyncio.Task | None = field(default=None, repr=False)
    error: str | None = None
    finished_at: float | None = None
    by: str = "the Spark"           # who works on it: "the Spark", "the measurement"
    task: asyncio.Task | None = field(default=None, repr=False)
    # told only if this says so — background research (doubt.py) keeps an answer that
    # merely agrees with what Mowca said to itself
    keep: Callable[[DeepJob], bool] | None = field(default=None, repr=False)

    @property
    def done(self) -> bool:
        return self.finished_at is not None


Asker = Callable[[list[dict]], Awaitable[str]]


class DeepDesk:
    """The questions sent to the Spark: pending, answered-but-not-told."""

    def __init__(self, ask: Asker, max_jobs: int = 3,
                 clock: Callable[[], float] = time.time,
                 on_change: Callable[[int], Awaitable[None]] | None = None,
                 log: Callable[[str], None] = print, answers: Path | None = None,
                 ask_full: Asker | None = None, private: bool = False):
        self._ask, self.max_jobs, self._clock = ask, max_jobs, clock
        self.private = private                # answers never in the log
        self._on_change, self._log = on_change, log
        self.jobs: list[DeepJob] = []
        self._ids = itertools.count(1)
        self.told: list[Told] = []            # answers told, with more to tell
        self.owed: list[Told] = []            # longer answers promised: told at a pause
        self._answers = answers
        self._ask_full = ask_full             # the Spark's longer answer, side by side
        self._load()

    def pending(self) -> list[DeepJob]:
        return [j for j in self.jobs if not j.done]

    def now(self) -> float:
        return self._clock()

    def running_within(self, seconds: float, by: str | None = None,
                       but: str | None = None) -> bool:
        """A job started in the last `seconds` is still running (asked by `by`, or by
        anyone but `but`)."""
        now = self._clock()
        return any(now - j.asked_at < seconds for j in self.pending()
                   if (by is None or j.by == by) and (but is None or j.by != but))

    def _drop_fragments(self, question: str, by: str) -> None:
        """A request said in pieces — "Can you find out on the web?", "What you know
        about", "The upcoming Mac Studio" — started a job for each piece; the first,
        with no subject, was answered with a news story nobody asked for.
        A job of the last FRAGMENT_S with no subject of its own, that this question
        follows on from, is dropped: this one carries it."""
        now = self._clock()
        for job in [j for j in self.pending() if j.by == by
                    and now - j.asked_at < FRAGMENT_S]:
            own = job.question.split(" (following on from:")[0]
            if own and own in question and own != question and subjectless(own):
                job.task.cancel()
                self.jobs.remove(job)
                self._log(f"deep: #{job.id} dropped — only a piece of the request, which "
                          f"goes on in the next — {own}")

    def start(self, question: str, messages: list[dict], ask: Asker | None = None,
              by: str = "the Spark", keep: Callable[[DeepJob], bool] | None = None
              ) -> DeepJob | None:
        """A background job: the Spark thinking (the default asker), investigating
        with commands (explore.py), a slow measurement finishing, or research nobody
        asked for (doubt.py) — which gives way to anything a person wants."""
        if by != RESEARCH:
            for job in [j for j in self.pending() if j.by == RESEARCH]:
                job.task.cancel()
                self.jobs.remove(job)
                self._log(f"deep: #{job.id} research dropped for the person's request — "
                          f"{job.question}")
        self._drop_fragments(question, by)
        if len(self.pending()) >= self.max_jobs:
            return None
        job = DeepJob(next(self._ids), question, self._clock(), by=by, keep=keep)
        self.jobs.append(job)
        job.task = asyncio.create_task(self._run(job, messages, ask or self._ask,
                                                 full=ask is None))
        self._log(f"deep: #{job.id} sent to {by} — {question}")
        return job

    async def _run(self, job: DeepJob, messages: list[dict], ask: Asker,
                   full: bool = False) -> None:
        from mowca.activity import BOARD  # the strip's DGX bar (not a du on gpubox)

        spark = job.by != "the measurement"
        await self._changed()
        what = self._what(job, "thinking about")
        if spark:
            BOARD.begin("dgx", what=what)
        try:
            job.answer, job.full = split_answer(await ask(messages))
            job.answer = job.answer or None
            if job.answer is None:
                job.error = EMPTY
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # any failure is told, never raised
            job.error = describe_error(exc)
        finally:
            if spark:
                BOARD.end("dgx", what=what)
        if full and job.answer and self._ask_full is not None:   # the Spark's own answers
            job.full_task = asyncio.create_task(self._write_full(job, [
                *messages, {"role": "assistant", "content": job.answer},
                {"role": "user", "content": FULL_REQUEST}]))
        job.finished_at = self._clock()
        took = job.finished_at - job.asked_at
        said = (f"{len(job.answer.split())} words (private: not logged)" if self.private
                and job.answer else job.answer)
        self._log(f"deep: #{job.id} " + (f"answered in {took:.0f} s — {said}"
                                         + (f" [+ a full answer, {len(job.full.split())} "
                                            f"words]" if job.full else "")
                                         if job.answer
                                         else f"failed after {took:.0f} s ({job.error})"))
        if job.keep is not None and not job.keep(job):
            self.jobs.remove(job)           # nothing to tell: kept to itself
            self._log(f"deep: #{job.id} kept to itself — {job.question}")
        else:                               # the record of what the answer was built from
            from mowca import provenance
            key = messages[-1]["content"] if messages else ""
            found = provenance.research_for(key if isinstance(key, str) else "")
            provenance.LEDGER.answered(job.question, [provenance.by_words(job.by), *found]
                                       if job.answer else
                                       [f"{provenance.by_words(job.by)} — it failed: "
                                        f"{job.error}"], job.by)
        await self._changed()

    async def _write_full(self, job: DeepJob, messages: list[dict]) -> str | None:
        """The longer answer, in its own request alongside the short one."""
        from mowca.activity import BOARD  # the Spark is still thinking: the DGX bar too

        started = self._clock()
        what = self._what(job, "writing the longer answer to")
        BOARD.begin("dgx", what=what)
        try:
            text = _plain((await self._ask_full(messages)).strip())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # no longer answer: the short one still stands
            self._log(f"deep: #{job.id} longer answer failed ({describe_error(exc)})")
            return None
        finally:
            BOARD.end("dgx", what=what)
        job.full = text if len(text.split()) > 60 else None
        self._log(f"deep: #{job.id} longer answer in {self._clock() - started:.0f} s, "
                  + (f"{len(text.split())} words" if job.full else
                     f"too short to keep ({len(text.split())} words)"))
        return job.full

    def _what(self, job: DeepJob, doing: str) -> str:
        """What the board says this job is, for "what are you thinking about?" — the
        question itself, unless the desk is private."""
        if job.by == RESEARCH:
            return (f'the Spark checking Mowca\'s own answer about "{job.question}" (told '
                    f"only if it was wrong)")
        about = "a personal question" if self.private else f'"{job.question}"'
        return f"{job.by} {doing} {about}"

    async def _changed(self) -> None:
        if self._on_change:
            await self._on_change(len(self.pending()))

    # -- telling (the shared announcer's interface) -------------------------
    def unannounced(self, now: float) -> list[tuple[str, str]]:
        """The oldest finished job only: one answer per pause, each told in full. A
        longer answer promised while it was being written comes first."""
        for told in self.owed:
            if told.full:
                parts = told.parts
                more = (" (More of it is kept: end by asking, in a few words, whether they "
                        "would like to hear more.)" if len(parts) > 1 else "")
                return [(f"more/{told.at}", f'their earlier question "{told.question}" — the '
                         f"longer answer they asked to hear, which is ready now (part 1 of "
                         f"{len(parts)}; say it is the longer answer, without repeating the "
                         f"short one): {parts[0]}{more}")]
        for job in self.jobs:
            if not job.done:
                continue
            if job.answer:
                more = (" (A longer answer is kept: end by asking, in a few words, whether "
                        "they would like to hear more.)" if job.full or (
                            job.full_task and not job.full_task.done()) else "")
                return [(f"deep/{job.id}", f'their earlier question "{job.question}". '
                         f"The answer from {job.by}: {job.answer}{more}")]
            # the exact words: told "could not answer: it took too long" inside a long
            # conversation, the LLM said "I couldn't find any information"
            return [(f"deep/{job.id}", f'their earlier question "{job.question}". '
                     f"{job.by[0].upper() + job.by[1:]} could not answer it: {job.error}. "
                     f"After naming the question, say exactly this, in the language of the "
                     f'conversation: "{failed_words(job)}"')]
        return []

    def mark_announced(self, keys: list[str]) -> None:
        for key in keys:
            if key.startswith("more/"):
                for t in [t for t in self.owed if f"more/{t.at}" == key]:
                    t.next, t.owed = max(t.next, 1), False
                    self.owed.remove(t)
        told = {int(k.split("/")[1]) for k in keys if k.startswith("deep/")}
        for job in self.jobs:
            if job.id not in told or not job.answer:
                continue
            if job.full:
                self.keep(Told(job.question, job.by, job.answer, job.full, self._clock()))
            elif job.full_task is not None and not job.full_task.done():
                kept = Told(job.question, job.by, job.answer, "", self._clock(),
                            writing=job.full_task)
                self.keep(kept, save=False)
                job.full_task.add_done_callback(lambda task, kept=kept: self._written(kept,
                                                                                      task))
        self.jobs = [j for j in self.jobs if j.id not in told]

    def _written(self, told: Told, task: asyncio.Task) -> None:
        """The longer answer arrived after the short one was told."""
        told.writing = None
        if task.cancelled() or task.exception() or not task.result():
            return
        told.full = task.result()
        self._save(told)
        if told.owed:                       # "I'll tell you when it's ready": now it is
            self.owed.append(told)
            self._log(f'deep: the longer answer to "{told.question}" is ready — told at the '
                      f"next pause, as promised")

    # -- know more ----------------------------------------------------------------
    def keep(self, told: Told, save: bool = True) -> None:
        """A told answer with more to it: the latest "more" belongs to it; saved."""
        from mowca import headlines

        self.told.append(told)
        del self.told[:-KEEP_TOLD]
        headlines.LAST_TOLD[0] = SPARK         # "tell me more" is about this now
        if save:
            self._save(told)

    def _save(self, told: Told) -> None:
        if self._answers is not None:
            with contextlib.suppress(OSError):
                self._answers.parent.mkdir(parents=True, exist_ok=True)
                with self._answers.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"at": told.at, "question": told.question,
                                        "by": told.by, "short": told.short,
                                        "full": told.full}, ensure_ascii=False) + "\n")

    def _load(self) -> None:
        if self._answers is None:
            return
        try:
            lines = self._answers.read_text(encoding="utf-8").splitlines()[-KEEP_TOLD:]
        except OSError:
            return
        for line in lines:
            with contextlib.suppress(ValueError, KeyError, TypeError):
                d = json.loads(line)
                self.told.append(Told(d["question"], d["by"], d["short"], d["full"],
                                      float(d["at"]), next=len(paragraphs(d["full"]))))

    def find(self, topic: str) -> Told | None:
        """The told answer a question means: "the sunfish", "the heat pump"."""
        wanted = topic_words(topic)
        if not wanted:
            return None
        best, score = None, 0
        for told in self.told:
            common = (len(wanted & topic_words(told.question)) * 2
                      + len(wanted & topic_words(told.full)))
            if common > score:
                best, score = told, common
        return best if score >= 2 else None

    def more_note(self, told: Told, about: str = "") -> str:
        """The next part of a full answer — or, `about` something, the part about it."""
        from mowca.headlines import _words

        if not told.full:
            if told.writing is not None and not told.writing.done():
                told.owed = True            # told unasked when it arrives (_written)
                return (f'[{told.by[0].upper() + told.by[1:]} is still writing its longer '
                        f'answer to "{told.question}". Say in one sentence that it will be '
                        f"ready in a moment and you will tell them then; do not make "
                        f"anything up.]")
            return (f'[More from {told.by}: there is no longer answer to "{told.question}" '
                    f"than what was told. Say so in one sentence; do not make anything up.]")
        parts = told.parts
        # the question's own words (the mola mola) say which answer, not which part
        if about and (wanted := _words(about) - _words(told.question)):
            scored = [(len(wanted & _words(p)), -i, i) for i, p in enumerate(parts)]
            best = max(scored)
            index = best[2] if best[0] else told.next
        else:
            index = told.next
        if index >= len(parts):
            return (f'[More from {told.by}\'s longer answer to "{told.question}": that was '
                    f"all of it. Say so in one sentence; do not make anything up.]")
        told.next = max(told.next, index + 1)
        left = told.next < len(parts)
        return (f'[More from {told.by}\'s longer answer to "{told.question}" (part '
                f"{index + 1} of {len(parts)}): {parts[index]} Tell them this in spoken "
                f"sentences, keeping its content, without repeating what was already said."
                + (" Then ask, in a few words, whether they want to hear more." if left
                   else " That is all of it: do not offer more.") + "]")

    def status_note(self, now: float) -> str:
        parts = [f'"{j.question}", asked {when(j.asked_at, now)}, thinking for '
                 f"{_duration(now - j.asked_at)}" for j in self.pending()]
        return "; ".join(parts)

    def stoppable(self) -> list[DeepJob]:
        """What the person may stop: still being worked on, or answered and not told yet
        — not a slow measurement, which is a command finishing, not thinking."""
        return [j for j in self.jobs if j.by != "the measurement"]

    async def stop(self, jobs: list[DeepJob]) -> list[str]:
        """Stopped at the person's word ("stop thinking it through"): each request is
        closed politely — the Spark's streamed generation (llmstream.py) — and nothing
        is told later. Returns the questions."""
        for job in jobs:
            for task in (job.task, job.full_task):
                if task is not None and not task.done():
                    task.cancel()
            self._log(f"deep: #{job.id} stopped at the person's word "
                      f"({'still working' if not job.done else 'answered, not told yet'})")
        self.jobs = [j for j in self.jobs if j not in jobs]
        await self._changed()
        return [j.question for j in jobs]

    def forget(self) -> int:
        """Nobody left to tell (the session ended): pending jobs cancelled, untold
        answers dropped. Returns how many."""
        for job in self.pending():
            if job.task:
                job.task.cancel()
        n, self.jobs = len(self.jobs), []
        return n

    async def close(self) -> None:
        for job in self.pending():
            if job.task:
                job.task.cancel()
        await asyncio.gather(*(j.task for j in self.jobs if j.task), return_exceptions=True)


def _duration(seconds: float) -> str:
    return f"{seconds:.0f} seconds" if seconds < 90 else f"{seconds / 60:.0f} minutes"


class Failed(Exception):
    """A failure already put in words for the person."""


EMPTY = "it gave no answer — a fault on its side, not a sign that nothing was found"


def failed_words(job: DeepJob) -> str:
    """What Mowca says when background work failed: that it got no answer, and why —
    never that something was looked for and not there."""
    return f"I couldn't get an answer to that — {job.error}."


def describe_error(exc: BaseException) -> str:
    if isinstance(exc, Failed):
        return str(exc)
    if isinstance(exc, TimeoutError | asyncio.TimeoutError):
        return "the Spark took too long"
    if isinstance(exc, urllib.error.HTTPError):
        return f"the Spark answered with an error ({exc.code})"
    if isinstance(exc, urllib.error.URLError | ConnectionError | OSError):
        return "the Spark is not reachable"
    return f"something went wrong ({type(exc).__name__})"


# no example subject: with a question like "What you know about", the LLM named the
# example instead — "About the heat pump: Joe Biden became president…"
def delivery_prompt(lines: list[str], about: str = "") -> str:
    return ("[Not from the person: Mowca's background work (the Spark, its careful-thinking "
            "helper, or a slow measurement) has finished with " + " ".join(lines) + " Tell "
            "them now. Begin by naming what it was about in a few words, taken from that "
            "question or that answer — \"About <its subject>:\" — never a subject neither "
            "of them mentions; if the question has no subject, \"About what you asked "
            "earlier:\". Then give the answer in up to four spoken "
            "sentences, keeping its content — or, if it could not answer, say the sentence "
            "given for it, as it is: never that something could not be found or is not "
            "there.]")


def greeting_addendum(lines: list[str], about: str = "") -> str:
    return (" Right after the greeting, say you have thought about what they asked earlier. "
            "It concerns " + " ".join(lines) + " Name the question in a few words, then give "
            "the answer in up to four spoken sentences.")


# ------------------------------------------------------------------ the Spark ----


_HOLD_ON = re.compile(r"^\s*Hold on,? let me check that again[.!,…—-]*\s*", re.I)


def for_the_spark(message: dict) -> dict:
    """A message as the Spark should see it: without the correction rule's note and the
    "Hold on, let me check that again." it makes the fast LLM begin with — the Spark
    once began its own answer with it."""
    from mowca.inject import CORRECTION_NOTE

    content = message["content"].replace("\n" + CORRECTION_NOTE, "").replace(CORRECTION_NOTE, "")
    if message["role"] == "assistant":
        content = _HOLD_ON.sub("", content)
    return {"role": message["role"], "content": content}


# think_it_through(question='I\'ll look into that properly. Would you like me to?'), for
# "Tell me how far it is from here to Dublin": the LLM's own reply as the job
_OWN_WORDS = re.compile(r"^\W*(?:i['\u2019]ll|i will|i can|i could|let me|would you like|shall i|"
                        r"sure|okay|ok|right)\b", re.I)


def person_asked(messages: list[dict]) -> str:
    """The newest thing a person said, unstamped, without its notes — pieces joined."""
    from mowca.clock import said_by_person, unstamp
    from mowca.inject import person_said

    for i in range(len(messages) - 1, -1, -1):
        content = messages[i].get("content")
        if messages[i].get("role") == "user" and isinstance(content, str) \
                and said_by_person(content):
            return unstamp(person_said(messages[:i + 1])).split("\n")[0].strip()
    return ""


def tool(desk: DeepDesk, latest: Callable[[], list[dict]], context_turns: int = 10,
         machines: Callable[[str], bool] | None = None):
    """think_it_through: questions about the world the rules missed."""
    from mowca.tools import Tool

    def run(question: str) -> str:
        messages = latest()
        if _OWN_WORDS.match(question):      # Mowca's own sentence, not the question: the
            question = person_asked(messages) or question       # person's words instead
        if machines is not None and machines(question.lower()):
            # "You can definitely reach Nasbox. Try again." went to the Spark's research,
            # which said Mowca had no way to reach the network
            return ("about the house's machines: not for think_it_through, which cannot "
                    "reach them — call investigate, or answer from the house readings")
        job = desk.start(question, conversation(messages, context_turns))
        if job is None:
            return BUSY_NOTE.format(n=len(desk.pending()))[1:-1]
        return ACK_NOTE[1:-1]

    return Tool("think_it_through", "Hand a question about the world to the Spark, Mowca's "
                "careful-thinking helper, which can search the web and read pages: general "
                "knowledge, products and recommendations, technical and how-to questions, "
                "history, current facts, anything to look up or research. It answers later, at "
                "a pause. Not for the house's machines "
                "(investigate).",
                {"question": {"type": "string", "description": "The person's question, "
                              "self-contained (name the subject in full)"}}, ["question"], run)


def conversation(messages: list[dict], turns: int) -> list[dict]:
    """The last `turns` exchanges, user/assistant text only, as the Spark should see them."""
    keep = [for_the_spark(m) for m in messages
            if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str)]
    return [m for m in keep if m["content"].strip()][-2 * turns:]


def spark_asker(cfg: dict, language_name: str, full: bool = False) -> Asker:
    """An Asker for the [deep] OpenAI-compatible endpoint (llama.cpp on the Spark): the
    short spoken answer, or (full) the longer one kept for "know more"."""
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    system = SPARK_SYSTEM.format(language=language_name,
                                 length=FULL_LENGTH if full else SHORT_LENGTH)

    async def post(messages: list[dict]) -> str:
        # streamed (llmstream.py): "stop thinking it through" closes it politely
        body = {"model": cfg["model"], "max_tokens": 4096,
                "messages": [{"role": "system", "content": system}, *messages]}
        if full or not cfg.get("thinking", True):   # the full one expands the short: no thinking
            body["chat_template_kwargs"] = {"enable_thinking": False}
        message = await llmstream.chat(url, body, cfg["timeout_s"])
        return re.sub(r"<think>.*?</think>", "", message.get("content") or "", flags=re.S)

    async def ask(messages: list[dict]) -> str:
        return await asyncio.wait_for(post(messages), cfg["timeout_s"] + 5)

    return ask


try:
    from mowca.inject import ContextInjector

    class DeepInjector(ContextInjector):
        """A request for careful thought starts a Spark job and asks the LLM only
        to acknowledge; a status question gets the pending questions, or a
        finished answer right away."""

        marks = MARKS

        def __init__(self, desk: DeepDesk, context_turns: int = 10,
                     clock: Callable[[], float] = time.time,
                     others_busy: Callable[[], bool] = lambda: False,
                     answered_by: tuple[str, ...] = ()) -> None:
            super().__init__()
            self._desk, self._turns, self._clock = desk, context_turns, clock
            self._others_busy = others_busy   # another desk's work: its status is its own
            if answered_by:  # a job another rule started ("think this through and look into
                # this" started the investigator and a Spark job)
                self.marks = (*self.marks, *answered_by)

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca import legend
            if legend.asks(unstamp(text).split("\n")[0]) is not None:
                return None                     # the status strip: legend.py answers it whole
            previous = next((m.get("content") for m in reversed(messages[:-1])
                             if m.get("role") == "assistant"), None)
            more = self._more(unstamp(text).split("\n")[0],
                              previous if isinstance(previous, str) else "")
            if more:
                return more
            offer_taken = accepts_offer(text, previous)
            if offer_taken or asks_for_deep(text):
                question = label(text)
                # its own question after the trigger ("Think this through: why is the sky
                # blue?") is the one — the earlier one was named instead; only
                # a bare "think this question through, please" means the one before
                bare = _RESEARCH.sub(" ", _TRIGGER.sub(" ", question.lower(), count=1), count=1)
                rest = _POINTER.sub(" ", re.sub(
                    r"\b(?:can|could|would) you\b|\bplease\b|\bnow\b", " ", bare, flags=re.I))
                own = len(re.findall(r"[\w']+", rest)) >= 3
                if not own and len(question.split()) <= 8:
                    # Mowca's own check of the question just before is the one meant; and
                    # never a piece that trails off: "Can you look it up?" sent the Spark
                    # "The information is..." — the 35 mm film question was being checked
                    # already
                    checking = [j.question for j in self._desk.pending() if j.by == RESEARCH]
                    question = checking[-1] if checking else next(
                        (label(m["content"]) for m in reversed(messages[:-1])
                         if m.get("role") == "user"
                         and isinstance(m.get("content"), str)
                         and said_by_person(m["content"])
                         and not just_yes(m["content"])
                         and not nudge(m["content"])
                         and not unfinished(m["content"])), question)
                if offer_taken:  # "yes (think it through)" to an offer: the question before it
                    question = next((label(m["content"]) for m in reversed(messages[:-1])
                                     if m.get("role") == "user"
                                     and isinstance(m.get("content"), str)
                                     and said_by_person(m["content"])
                                     and not just_yes(m["content"])
                                     and not nudge(m["content"])), question)
                job = self._desk.start(question, conversation(messages, self._turns))
                return ACK_NOTE if job else BUSY_NOTE.format(n=len(self._desk.pending()))
            if asks_status(text) and (ready := self._desk.unannounced(self._clock())):
                self._desk.mark_announced([k for k, _ in ready])  # told now, in this turn
                return delivery_prompt([t for _, t in ready])
            if self._desk.pending() and asks_status(text):
                return ("[Deep questions still being thought about on the Spark (answer is "
                        "told when ready): " + self._desk.status_note(self._clock()) + "]")
            if _STILL.search(text.lower()) and not self._others_busy():
                return NOTHING_PENDING      # "still thinking?" and nothing is: say so
            return None

        def _more(self, said: str, previous: str) -> str | None:
            """ "Yes" to "want to hear more?", "tell me more (about the fins)", "what did
            the Spark say about the sunfish?" — the full answer, a part at a time."""
            from mowca import headlines

            desk = self._desk
            if not getattr(desk, "told", None):      # nothing told with more to it
                return None
            ours = headlines.LAST_TOLD[0] == SPARK
            m = _MORE_ABOUT.search(said)
            if m:
                topic = m.group("topic").strip(" ?.!")
                # the answer just told, when the topic is in it: "more about Ireland
                # specifically" after the climbing answer got the older Red Bull one, whose
                # text had "Ireland" and "specifically" both
                latest = desk.told[-1]
                told = latest if ours and topic_words(topic) & topic_words(
                    f"{latest.question} {latest.short} {latest.full}") else desk.find(topic)
                if told is not None:
                    headlines.LAST_TOLD[0] = SPARK
                    return desk.more_note(told, about=topic)
                if not ours:
                    return None
            if not ours:
                return None
            latest = desk.told[-1]
            # a bare "tell me more" or "yes" is about the Spark's answer only while that is
            # what was just said: after "Where is Lodz" / "Lodz is in Poland", "tell me
            # more" got part 1 of the Europe-in-Japanese answer told before
            if previous and not delivered(latest, previous):
                return None
            if desk.now() - latest.at > TOLD_FRESH_S:    # told hours ago: the subject
                return None                                  # has long moved on
            yes = len(said.split()) <= 6 and (_YES.search(said.lower()) is not None)
            if (yes and _OFFERED_MORE.search(previous)) or (
                    _MORE.search(said) and len(said.split()) <= 8):
                return desk.more_note(latest, about=m.group("topic") if m else "")
            return None
    class StopInjector(ContextInjector):
        """ "Stop thinking it through", "never mind": the
        work sent off is stopped — asked for or started by Mowca itself (a promise
        kept, an offer taken) — before any rule could start more. Runs ahead of the
        rules that start work; its marks keep them out."""

        marks = STOP_MARKS

        def __init__(self, desks: list[tuple[str, DeepDesk]]) -> None:
            super().__init__()
            self._desks = [(kind, desk) for kind, desk in desks if desk is not None]

        async def note(self, text: str, messages: list[dict]) -> str | None:
            previous = next((m.get("content") for m in reversed(messages[:-1])
                             if m.get("role") == "assistant"), None)
            wanted = stop_wanted(unstamp(text).split("\n")[0],
                                 previous if isinstance(previous, str) else None)
            if not wanted:
                return None
            jobs = {kind: desk.stoppable() for kind, desk in self._desks}
            if "any" in wanted:
                every = [(job.asked_at, kind) for kind, js in jobs.items() for job in js]
                if not every:
                    return None             # "never mind" about something else
                latest = max(every)[1]
                chosen = {latest: [max(jobs[latest], key=lambda j: j.asked_at)]}
            else:
                chosen = {kind: js for kind, js in jobs.items() if kind in wanted and js}
            stopped = []
            for kind, desk in self._desks:
                if chosen.get(kind):
                    stopped += [(job.by, job.question) for job in chosen[kind]]
                    await desk.stop(chosen[kind])
            return stopped_note(stopped) if stopped else NOTHING_TO_STOP
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    DeepInjector = StopInjector = None  # type: ignore[assignment,misc]


try:
    from pipecat.frames.frames import (
        Frame,
        FunctionCallsStartedFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    _SENDING_TOOLS = frozenset({"think_it_through", "investigate"})

    class ThoughtKeeper(FrameProcessor):
        """After the LLM: a reply promising to think something through ("I'll think
        this through properly and let you know") when no deep job was started for it
        — neither by the rules nor otherwise — starts one, with the recent
        conversation, so the promise is kept."""

        def __init__(self, context, desk: DeepDesk, context_turns: int = 10,
                     log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._context, self._desk, self._turns = context, desk, context_turns
            self._log = log or (lambda m: None)
            self._text = ""
            self._called = False      # a tool sent it already this turn

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMFullResponseStartFrame):
                self._text = ""
            elif isinstance(frame, LLMTextFrame):
                self._text += frame.text
            elif isinstance(frame, FunctionCallsStartedFrame):
                # "I'll think it through" after the think_it_through tool sent it: one job,
                # not two — JakoJako was asked twice and told twice
                if any(getattr(c, "function_name", "") in _SENDING_TOOLS
                       for c in frame.function_calls):
                    self._called = True
            elif isinstance(frame, LLMFullResponseEndFrame) and self._text:
                if not self._called:
                    self._keep(self._text)
                self._text, self._called = "", False
            await self.push_frame(frame, direction)

        def _keep(self, reply: str) -> None:
            reply = plain(reply)            # "I'll think it through" with U+2019: never kept
            promised = bool(_THOUGHT_PROMISE.search(reply))
            if not promised and not admits_not_knowing(reply):
                return
            from mowca.explore import _MACHINE_TOPIC
            if _MACHINE_TOPIC.search(reply.lower()):
                return                      # the machines: explore's PromiseKeeper keeps it
            messages = self._context.get_messages()
            last = next((m for m in reversed(messages) if m.get("role") == "user"
                         and isinstance(m.get("content"), str)), None)
            from mowca.legend import MARKS as SETTLED  # the strip explained: all there
            if last is None or not said_by_person(last["content"]) or any(  # is
                    mark in last["content"] for mark in (*SENT, *SETTLED)):
                return                      # Mowca's own prompt, sent already, or settled
            if not promised:
                # "I don't know" is kept only for a question the rules left unanswered —
                # a note means they answered, and the LLM found nothing more in it
                said = unstamp(last["content"])
                if "\n[" in said or not question_like(said.split("\n")[0]) \
                        or nudge(said) or just_yes(said):
                    return
            question = next((label(m["content"]) for m in reversed(messages)
                             if m.get("role") == "user" and isinstance(m.get("content"), str)
                             and said_by_person(m["content"]) and not just_yes(m["content"])
                             and not nudge(m["content"])
                             and not asks_for_deep(unstamp(m["content"]))), None)
            if not question:
                return
            # a job running already keeps it: explore's keeper sent the same reply's
            # promise to the investigator a moment before (#2 and #3 for
            # "are you looking more deeply into this?"), or "yes, but what is it?" follows
            # a question still being worked on — told twice otherwise
            if self._desk.running_within(KEPT_BY_RUNNING_S, but=RESEARCH):
                self._log(f"deep: promise kept by the job already running — {question}")
                return
            job = self._desk.start(question, conversation(messages, self._turns))
            if job:
                self._log(f"deep: #{job.id} started to keep the promise — {question}"
                          if promised else
                          f"deep: #{job.id} started — the fast LLM did not know: {question}")
except ModuleNotFoundError:  # pragma: no cover
    ThoughtKeeper = None  # type: ignore[assignment,misc]
