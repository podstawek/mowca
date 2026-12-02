"""What each answer was built from: "what resources did you use for that?"

Asked that after a translation, Mowca named "Wiktionary and Tatoeba" — nothing had been
consulted: the fast LLM had answered from its own memory, and then guessed at its
sources too. Asked after An Gramadóir had checked a sentence, it named An
Gramadóir — right, but only because the checker's note was still in the conversation.
Introspection cannot be left to the LLM's reading of its context: this module keeps the
record.

The ledger (LEDGER) has one entry per answer: the person's question (or Mowca's own
question thought through in the background), when, and the resources that went into
the answer, in plain words — written by the code that used them, never inferred:

- every rule's note, as it is appended (inject.ContextInjector): describe_note() turns
  the note's mark into the resource — the dictionaries on the Pi, An Gramadóir over the
  Internet, Wikipedia's house copy or Wikipedia online, Met Éireann, the news archive,
  the house's machines, the battery gauge, Mowca's own description, exact arithmetic;
- every tool call the LLM makes (tools.register): describe_tool();
- the Irish speaker (irish.py): who translated — the Spark, the fast LLM, the place
  list — the dictionaries' words, abair.ie's voice;
- the Spark's deep answers (deep.py), with what the research found on the way
  (web.py): a DuckDuckGo search and its words, a page read, a Wikipedia article;
- a turn with nothing recorded is an answer from the LLM's own memory, and the note
  says so: "nothing — your own language model's answer, unchecked".

"What resources did you use to check that?", "where did you get that from?", "how do
you know?", "did you look that up?", "skąd to wiesz?" get the last few entries, newest
first, each with its question, so "that" can be matched; the LLM is told to say exactly
what is listed and nothing else. The general "what are your sources?" (what Mowca can
reach at all) stays with introspect.py.
"""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

RECENT_S = 900.0        # answers this old are still told of
SAME_TURN_S = 60.0      # the same question again within this: the same entry
KEEP = 12               # entries kept
TOLD = 3                # entries told at once

MARKS = ("[What you used for", "[Nothing was answered")

NOTHING_RECENT = ("[Nothing was answered in the last quarter of an hour that this could be "
                  "about. Say so plainly: you have not looked anything up lately, and ask "
                  "which answer they mean.]")
OWN = "nothing — that answer was your own language model's, from memory, unchecked; say so plainly"

# the question: about a recent answer, past tense — not "what are your sources?"
_ASKS = re.compile(
    r"\b(?:what|which|whose|what kind of) (?:\w+ )?(?:resources?|sources?|references?|tools?|"
    r"data|information|material|dictionar(?:y|ies)|database|websites?) (?:did|have|had) you "
    r"(?:just )?(?:use|used|consult|consulted|check|checked|rely on|draw on|look at|refer to|"
    r"look (?:it|that|this) up in|base (?:that|this|it) on|go by)\b"
    r"|\b(?:where|how) did you (?:get|find|check|verify|learn|look up|come up with|work out|"
    r"know|source) (?:that|this|it|the answer|those|these|the translation|the information)\b"
    r"|\bwhere (?:did|does|is) (?:that|this|it|the answer|the information|the translation) "
    r"(?:come|came) from\b|\bwhere (?:is|was) (?:that|this|it) from\b"
    r"|\bdid you (?:actually |really |just )?(?:check|verify|look (?:that|this|it|anything) up|"
    r"consult|use|look (?:that|this|it) up|make (?:that|this|it) up|invent (?:that|this|it)|"
    r"guess)(?: (?:that|this|it|anything|any (?:source|resource|dictionary|website)))?"
    r"(?: (?:anywhere|somewhere|with anything|with anyone|first|before answering))?\s*\??$"
    r"|\bhow do you know(?: (?:that|this|it|all that))?\s*\??$|\bhow (?:sure|certain) are you"
    r"\b.*\b(?:source|check)"
    r"|\b(?:what|which) (?:is|was|were) (?:that|this|it|the answer|your answer) (?:based on|"
    r"from|taken from|drawn from)\b|\bwhat(?:'s| is) (?:your|the) source (?:for|of) (?:that|"
    r"this|it)\b|^\W*that(?:'s| is) the source (?:for|of) (?:that|this|it)(?: information)?\W*$"
    r"|\bis (?:that|this) from (?:a |the )?(?:dictionary|wikipedia|spark|memory|"
    r"your (?:own )?(?:memory|knowledge|head)|an? (?:source|book|website))\b"
    r"|\bwho (?:told you|says so|says that|said that)\b"
    r"|\bskąd (?:to )?(?:wiesz|masz|to masz|to wiesz|ta informacja|to wziął[ae]ś|to wzięł[ae]ś)"
    r"\b|\bz czego (?:to )?(?:korzystał[ae]ś|skorzystał[ae]ś)\b|\bjakich (?:źródeł|zasobów|"
    r"słowników|narzędzi) (?:użył[ae]ś|użyłeś|użyłaś)\b|\bczy (?:to )?sprawdził[ae]ś\b|"
    r"\bna czym (?:to )?(?:oparł[ae]ś|opierał[ae]ś)\b|\bjakie (?:było|jest) (?:twoje )?źródło\b",
    re.I)


def asks_used(said: str) -> bool:
    """Is this a question about what a recent answer was built from?"""
    return bool(_ASKS.search(said.split("\n")[0]))


# ------------------------------------------------------------------ the ledger ----

@dataclass
class Answer:
    question: str                 # what the person said, plain; or the question answered
    at: float                     # when it was answered (or the question came)
    used: list[str] = field(default_factory=list)   # the resources, in order, no repeats
    by: str = ""                  # "" the voice loop; else who answered in the background
    meta: bool = False            # this very question ("what did you use?"): not listed

    def add(self, what: str | None) -> None:
        if what and what not in self.used:
            self.used.append(what)


class Ledger:
    """The answers lately, with what went into each. Thread-safe: the external client
    and the tools run in worker threads."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.answers: deque[Answer] = deque(maxlen=KEEP)

    def clear(self) -> None:
        with self._lock:
            self.answers.clear()

    def turn(self, question: str) -> Answer:
        """The entry for the person's question being answered now: the newest one when
        it is the same question (every rule sees the same message), else a new one."""
        question = question.strip()
        with self._lock:
            now = self._clock()
            last = self.answers[-1] if self.answers else None
            if last is not None and not last.by and last.question == question \
                    and now - last.at <= SAME_TURN_S:
                return last
            entry = Answer(question, now)
            self.answers.append(entry)
            return entry

    def current(self) -> Answer | None:
        with self._lock:
            for a in reversed(self.answers):
                if not a.by:
                    return a
            return None

    def used(self, what: str | None, question: str | None = None) -> None:
        """A resource went into the answer being given now (or to `question`)."""
        if not what:
            return
        entry = self.turn(question) if question is not None else self.current()
        if entry is None:
            entry = self.turn("")
        with self._lock:
            entry.add(what)

    def skip(self) -> None:
        """The current question is about the ledger itself: not an answer to list."""
        entry = self.current()
        if entry is not None:
            with self._lock:
                entry.meta = True

    def answered(self, question: str, used: list[str], by: str) -> Answer:
        """An answer worked out in the background (the Spark, a measurement)
        — its own entry, told of by the question it answers."""
        with self._lock:
            entry = Answer(question.strip(), self._clock(), [], by)
            for u in used:
                entry.add(u)
            self.answers.append(entry)
            return entry

    def recent(self, n: int = TOLD, within: float = RECENT_S) -> list[Answer]:
        """The last answers (not the ledger's own questions), newest first."""
        with self._lock:
            now = self._clock()
            return [a for a in reversed(self.answers)
                    if not a.meta and now - a.at <= within][:n]


LEDGER = Ledger()

# the Spark's research notes (web.py), by the question's message, for the deep answer
_research: dict[str, list[str]] = {}
_research_lock = threading.Lock()


def research(key: str, notes: list[str]) -> None:
    """What a deep answer's research found (web.py's notes), kept for its record."""
    with _research_lock:
        _research[key] = list(notes)
        while len(_research) > 8:
            _research.pop(next(iter(_research)))


def research_for(key: str) -> list[str]:
    with _research_lock:
        return from_research(_research.pop(key, []))


# ---------------------------------------------------------------- describing ----

NEWS_FEEDS = ""            # the news feeds read (pipeline.py sets it: "CorkBeo, RTÉ")
SPARK_MODEL = ""           # the Spark's model name (pipeline.py sets it)

ARITHMETIC = "my own arithmetic, computed in code on the Pi — not the language model"
CURRENCY = ("the European Central Bank's reference rates, from frankfurter.app (read every "
            "three hours), and my own arithmetic")
WEATHER = ("Met Éireann's forecast and observations, from weather.apis.ie (fetched every "
           "half hour)")
MACHINES = "readings from the house's machines, through my own read-only account on the LAN"
JOBS = "the LAN jobs' own reports over MQTT"
BATTERY = "my battery gauge — the LTC2944 chip's daemon on the Pi"
MYSELF = "my own description file and live readings from the Pi"
IRISH_DICT = ("the Irish dictionaries kept on the Pi — BuNaMo (Foras na Gaeilge), Wiktionary "
              "and Tatoeba — no network")
GRAMADOIR = ("An Gramadóir, Kevin Scannell's Irish grammar checker at cadhan.com, over the "
             "Internet")
GRAMADOIR_DOWN = "An Gramadóir (cadhan.com) was asked but could not be reached: nothing checked"
GRAMADOIR_OFF = "An Gramadóir is switched off: nothing was checked"
JAPANESE_DICT = ("the Japanese dictionaries kept on the Pi — JMdict, KANJIDIC2, Tatoeba and "
                 "KanjiVG — no network")
WIKI_NEWS = "Wikipedia's Current events portal (en.wikipedia.org), over the Internet"
MEMORY = "what I was told earlier in this house and kept"
BOARD = "the status strip's own ledger of background work"
PLACES = "the GeoNames list of Irish place names kept on the Pi"
ABAIR = "abair.ie's Neasa voice (Trinity College Dublin, over the Internet) to say the Irish"
VOICEVOX = "the VOICEVOX engine on macbox, on the LAN, to say the Japanese"  # pipeline: + voice
AS_GIVEN_JA = "nothing to translate: the Japanese was said as written"
SPOKEN_OF_JA = "nothing to translate: the Japanese just spoken of, said"
NUMBER_JA = "the number in the last reply, read in Japanese by the Japanese voice"
TO_SPARK = ("the question was handed to the DGX Spark for careful thinking (its answer has "
            "its own record)")
TO_INVESTIGATOR = ("the question was handed to the investigator on the Spark (its answer has "
                   "its own record)")
TRANSLATED_SPARK = "the DGX Spark's model translated it (thinking off)"
TRANSLATED_FAST = "my own fast language model translated it — unchecked by any dictionary"
SPARK_CHECK = "the DGX Spark's model, asked to check the Irish"
AS_GIVEN = "nothing to translate: the Irish was said as given"
WEB_SEARCH = "a DuckDuckGo web search for {q}, over the Internet"
WEB_PAGE = "the web page {url}{title}, over the Internet"
WIKI_ARTICLE = 'Wikipedia, "{title}" ({where})'

_WHERE = re.compile(r"\((the house's own copy[^)]*|Wikipedia online)\)")
_CHECKED = re.compile(r"\[Wikipedia has no article on \"[^\"]*\" \(([^)]*)\)")
_NEWS_BY = re.compile(r"\bby (CorkBeo|RTÉ(?: News)?|the Irish Examiner|Irish Examiner|"
                      r"[A-Z][\w'.-]+(?: [A-Z][\w'.-]+){0,2}) ?\b")
_SEARCH = re.compile(r"^search (.+?): ")
_PAGE = re.compile(r"^page (\S+) \((.*?)\): ", re.S)
_WIKI = re.compile(r'^Wikipedia "(.+?)" \((.+?)\): ', re.S)


def wikipedia_where(text: str) -> str:
    """"the house's own copy, August 2026" -> "the house's own copy (the Kiwix file on
    gpubox, August 2026) — no Internet"; "Wikipedia online" -> "… over the Internet"."""
    m = _WHERE.search(text)
    where = m.group(1) if m else ""
    if where.startswith("the house's own copy"):
        month = where[len("the house's own copy"):].strip(", ")
        return ("Wikipedia — the house's own copy (the Kiwix file on gpubox"
                + (f", {month}" if month else "") + "), no Internet")
    if where:
        return "Wikipedia online (en.wikipedia.org / pl.wikipedia.org), over the Internet"
    return "Wikipedia"


def news_archive() -> str:
    feeds = f" — the feeds of {NEWS_FEEDS}" if NEWS_FEEDS else ""
    return f"my news archive on the Pi{feeds}, read every quarter of an hour"


def describe_note(note: str) -> str | None:
    """The resource behind a rule's note (by its mark), or None for a note that is not a
    fact source (the screen, the voice, a correction)."""
    n = note.lstrip()
    if n.startswith(("[Wikipedia —", "[More from the Wikipedia", "[That was all of the Wikipedia")):
        return wikipedia_where(n)
    if n.startswith("[Wikipedia has no"):
        m = _CHECKED.search(n)
        words = {"the house's own copy": "the house's own copy of Wikipedia",
                 "online": "Wikipedia online"}
        checked = " and ".join(words.get(c.strip(), c.strip())
                               for c in (m.group(1).split(" and ") if m else []))
        return f"{checked or 'Wikipedia'} was checked and has no such article"
    if n.startswith("[Wikipedia cannot"):
        return "Wikipedia was tried (the house's copy and online) but could not be reached"
    if n.startswith("[Asked to check Wikipedia"):
        return None
    if n.startswith("[An Gramadóir"):
        if "could not be reached" in n:
            return GRAMADOIR_DOWN
        if "switched off" in n:
            return GRAMADOIR_OFF
        return GRAMADOIR
    if n.startswith("[Irish, from the dictionaries"):
        return IRISH_DICT
    if n.startswith("[Japanese, from the dictionary"):
        return JAPANESE_DICT
    if n.startswith(("[Calculated exactly", "[This asks for an exact calculation")):
        return CURRENCY if re.search(r"\b(?:rate|rates|currency|exchange)\b", n) else ARITHMETIC
    if n.startswith(("[Weather for", "[Weather:")):
        return WEATHER
    if n.startswith("[House machines"):
        return MACHINES
    if n.startswith("[Scheduled jobs"):
        return JOBS
    if n.startswith("[Your own battery"):
        return BATTERY
    if n.startswith("[About Mowca itself"):
        return MYSELF
    if n.startswith("[Remembered"):
        return MEMORY
    if n.startswith(("[What Mowca is doing", "[Nothing is running in the background")):
        return BOARD
    if n.startswith("[Mowca sent this to the Spark"):
        return TO_SPARK
    if n.startswith("[Mowca sent this to its investigator"):
        return TO_INVESTIGATOR
    if n.startswith("[Wikipedia news") or n.startswith("[Wikipedia article"):
        return WIKI_NEWS
    if n.startswith("[Trivia"):            # the question's resource, as trivia.py kept it
        from mowca import trivia

        return trivia.LAST_RESOURCE[0] or None
    if re.match(r"\[(?:Cork|Irish|European|World) news|\[News\b", n) or \
            (NEWS_FEEDS and any(n.startswith(f"[{f.strip()}") for f in NEWS_FEEDS.split(","))):
        outlets = sorted({m.group(1).rstrip() for m in _NEWS_BY.finditer(n)})
        return news_archive() + (f" ({', '.join(outlets)} here)" if outlets else "")
    return None


_TOOLS = {
    "calculate": ARITHMETIC, "convert_units": ARITHMETIC, "world_time": ARITHMETIC,
    "time_until": ARITHMETIC, "time_since": ARITHMETIC, "day_of_week": ARITHMETIC,
    "date_after": ARITHMETIC, "number_base": ARITHMETIC,
    "convert_currency": CURRENCY, "weather": WEATHER, "house_facts": MACHINES,
    "job_status": JOBS, "battery_status": BATTERY, "about_myself": MYSELF,
    "news_search": None, "news_detail": None,          # filled in below (the feeds)
    "japanese_lookup": JAPANESE_DICT, "japanese_examples": JAPANESE_DICT,
    "irish_lookup": IRISH_DICT, "irish_conjugate": IRISH_DICT, "irish_examples": IRISH_DICT,
    "think_it_through": TO_SPARK, "investigate": TO_INVESTIGATOR,
    "folder_size": MACHINES, "list_folders": MACHINES, "top_processes": MACHINES,
    "lan_addresses": MACHINES, "ping_hosts": MACHINES,
    "show_colour": None, "show_text": None,
}


def describe_tool(name: str, result: str = "") -> str | None:
    """The resource behind a tool call, or None for a tool that is not a fact source."""
    if name in ("news_search", "news_detail"):
        return news_archive()
    if name in _TOOLS:
        return _TOOLS[name]
    if name == "irish_check":
        if "could not be reached" in result or "not reachable" in result:
            return GRAMADOIR_DOWN
        return GRAMADOIR_OFF if "switched off" in result else GRAMADOIR
    if name == "wikipedia":
        if "cannot be reached" in result:
            return "Wikipedia was tried (the house's copy and online) but could not be reached"
        if "has no article" in result or "no Wikipedia article" in result:
            return "Wikipedia (the house's copy, then online) was checked and has no such article"
        return wikipedia_where(result)
    if name.endswith(("_headlines", "_detail")):
        return WIKI_NEWS if name.startswith("wikipedia") else \
            f"{name.split('_')[0].title()}'s news, over the Internet"
    if name == "search_web":
        return "a DuckDuckGo web search, over the Internet"
    if name == "fetch_url":
        return "a web page read, over the Internet"
    return f"the {name} tool"


def from_research(notes: list[str]) -> list[str]:
    """web.py's notes of a deep answer's research, as resources."""
    out: list[str] = []
    for note in notes:
        if m := _SEARCH.match(note):
            text = WEB_SEARCH.format(q=m.group(1))
        elif m := _PAGE.match(note):
            text = WEB_PAGE.format(url=m.group(1), title=f" ({m.group(2)})" if m.group(2) else "")
        elif m := _WIKI.match(note):
            text = WIKI_ARTICLE.format(title=m.group(1), where=wikipedia_where(f"({m.group(2)})"))
        else:
            text = note.split(":")[0][:80]
        if text not in out:
            out.append(text)
    return out


def by_words(by: str) -> str:
    """Who worked an answer out in the background, as a resource."""
    low = by.lower()
    if "measure" in low:
        return "a measurement run on the machine itself, over the LAN"
    if "investigat" in low:
        return "the investigator on the DGX Spark, running read-only commands on the machines"
    if "check" in low:
        return "the DGX Spark checking my own earlier answer" + \
            (f" ({SPARK_MODEL})" if SPARK_MODEL else "")
    return "careful thinking on the DGX Spark" + (f" ({SPARK_MODEL})" if SPARK_MODEL else "")


# ------------------------------------------------------------------- the note ----

def _ago(seconds: float) -> str:
    s = max(0, round(seconds))
    if s < 20:
        return "just now"
    if s < 60:
        return f"{s} s ago"
    m = round(s / 60)
    return f"{m} min ago"


def describe(answers: list[Answer], now: float) -> str:
    """The note for the LLM: the recent answers, newest first, each with its question
    and what went into it."""
    if not answers:
        return NOTHING_RECENT
    items = []
    for i, a in enumerate(answers, 1):
        q = a.question or "(the last thing said)"
        head = (f"your answer, worked out by {a.by}, to \"{q}\"" if a.by
                else f"your answer to \"{q}\"")
        used = "; ".join(a.used) if a.used else OWN
        latest = " — the latest, the one \"that\" or \"this\" means" if i == 1 else ""
        items.append(f"{i}) {head} ({_ago(now - a.at)}{latest}): {used}.")
    return ("[What you used for your recent answers — tell them exactly this, in the first "
            "person and plain words: the resources as listed, nothing else, never a guess, "
            "and never what you said of an earlier one; \"that\" means the latest answer "
            "unless they say which. " + " ".join(items) + "]")


def given(messages: list[dict]) -> tuple[set[str], set[str]]:
    """(questions answered, questions said): each person message as the ledger keeps it,
    and whether a reply came after it — "Hey." cut in on by the next question was listed
    as an answer from the weather, and "that" was taken to be it."""
    from mowca.clock import plain, unstamp

    answered, said = set(), set()
    for i, m in enumerate(messages):
        content = m.get("content")
        if m.get("role") != "user" or not isinstance(content, str):
            continue
        question = plain(unstamp(content).split("\n")[0]).strip()
        said.add(question)
        after = next((n for n in messages[i + 1:] if n.get("role") != "tool"), None)
        if after is not None and after.get("role") == "assistant" \
                and (after.get("content") or after.get("tool_calls")):
            answered.add(question)
    return answered, said


try:
    from mowca.inject import ContextInjector

    class ProvenanceInjector(ContextInjector):
        """"What resources did you use for that?" — the ledger, not the LLM's guess."""

        marks = MARKS

        def __init__(self, ledger: Ledger | None = None,
                     log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._ledger = ledger or LEDGER
            self._log = log or (lambda m: None)

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp

            said = unstamp(text).split("\n")[0]
            if not asks_used(said):
                return None
            self._ledger.skip()                   # this question is not an answer to list
            answered, heard = given(messages)     # a question never answered: not listed
            answers = [a for a in self._ledger.recent(KEEP) if a.by or a.question in answered
                       or a.question not in heard][:TOLD]
            note = describe(answers, self._ledger._clock())
            self._log(f"provenance: asked — {len(answers)} recent answer(s): "
                      + " | ".join(f"{a.question[:40]!r}: {'; '.join(a.used) or 'own'}"
                                   for a in answers))
            return note
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    ProvenanceInjector = None  # type: ignore[assignment,misc]
