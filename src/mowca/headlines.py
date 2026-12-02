"""News headlines from a curated external source, told a few at a time.

The first source is Wikipedia (wikipedia.py); every source is asked for by
name — "What's in Wikipedia news?", "Wikipedia headlines", "wiadomości z
Wikipedii" — because there will be several. The conversation:

1. headlines: up to three not yet told this session, top stories first; the LLM
   summarises them (the gist, not a list) and asks exactly "Are you interested
   in more news headlines?";
2. "yes" right after that question (or "more headlines"): the next few, same
   question; "nothing more" when they run out;
3. "more detail about the <x> news" / "tell me more about the second one":
   the matching headline's article lead, told in four to six sentences.

Headlines refresh in the background, so asking never waits for the Internet;
the leads of told headlines are fetched right after they are told, so "more
detail" is ready too. What was told is forgotten when the presence session
ends. Offline: the last good copy ("as of 08:00"), or an honest "can't reach".
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from mowca import pacer
from mowca.external import Unavailable
from mowca.pacer import LIST_FORMAT, NO_SOURCE
from mowca.wikipedia import Headline

BATCH = 3
PREFETCH = 4 * BATCH    # articles fetched in the background with each refresh
MORE_QUESTION = "Are you interested in more news headlines?"
# which news source told something last (its name: "Wikipedia", "Cork news"): "the
# second one" and "more" belong to it, not to every source that has told something
LAST_TOLD: list[str] = [""]

_NEWS = r"(?:news|headlines?|current events|what'?s happening|happening|stories|wiadomo\w*|" \
        r"nowo\w*|nowego|wydarze\w*|nagłów\w*|aktualno\w*)"
# With the source named, these ask for its news too: "What are the latest from
# Wikipedia?" matched nothing and Qwen invented a battery breakthrough
_NEWS_NAMED = _NEWS[:-1] + r"|latest|newest|new|recent|updates?|going on|najnowsz\w*)"
_ABOUT_THE_JOB = re.compile(r"\b(dump|download\w*|job|pobieran\w*|zrzut\w*|pobrani\w*)\b",
                            re.I)
_ASKED_MORE = re.compile(r"more news headlines|more headlines|more news|więcej wiadomo|"
                         r"więcej nagłów", re.I)
_YES = re.compile(r"^\W*(yes|yeah|yep|sure|please|go on|go ahead|ok|okay|more|tak|jasne|"
                  r"poproszę|proszę|dawaj)\b", re.I)
_MORE = re.compile(r"\b(more (?:news|headlines|stories)|other (?:news|headlines)|next headlines|"
                   r"what else|więcej (?:wiadomo\w*|nagłów\w*)|co jeszcze)\b", re.I)
_DETAIL = re.compile(
    r"\b(?:(?:more |some )?details? (?:about|on|of|for)|tell me more about|more about|more on|"
    r"expand on|więcej (?:o|na temat)|szczegół\w* (?:o|na temat|dotycząc\w*)|opowiedz więcej o)"
    r"\s+(?P<topic>.+)", re.I)
_ORDINAL = {"first": 0, "1st": 0, "pierwsz": 0, "second": 1, "2nd": 1, "drug": 1,
            "third": 2, "3rd": 2, "trzeci": 2, "fourth": 3, "czwart": 3, "last": -1,
            "ostatni": -1}
# words that say nothing about which headline is meant (EN + PL)
_STOP = {
    "the", "a", "an", "news", "about", "that", "this", "these", "those", "story", "stories",
    "headline", "headlines", "one", "in", "on", "of", "and", "or", "more", "detail", "details",
    "wikipedia", "please", "tell", "me", "give", "was", "is", "are", "were", "with", "from",
    "into", "onto", "over", "under", "after", "before", "during", "for", "to", "at", "by", "as",
    "its", "it's", "their", "there", "here", "what", "which", "who", "whom", "whose", "how",
    "why", "when", "where", "can", "could", "would", "should", "will", "shall", "may", "might",
    "have", "has", "had", "been", "being", "does", "did", "done", "said", "says", "say", "also",
    "than", "then", "them", "they", "you", "your", "our", "some", "any", "all", "just", "only",
    "very", "much", "many", "most", "other", "another", "same", "such", "like", "latest",
    "today", "yesterday", "week", "o", "tej", "tym", "ta", "te", "ten", "tych", "z", "ze", "w",
    "we", "na", "do", "od", "po", "przy", "dla", "oraz", "lub", "czy", "jak", "jaki", "jaka",
    "jakie", "jest", "są", "był", "była", "było", "więcej", "szczegóły", "proszę", "opowiedz",
    "powiedz", "wiadomości", "wiadomość",
}


@dataclass
class NewsSource:
    """One named news source: how people say it, how to fetch it."""
    name: str                                            # "Wikipedia"
    words: re.Pattern                                    # its name as people say it
    fetch: Callable[[], Awaitable[tuple[list[Headline], float]]]
    fetch_detail: Callable[[str], Awaitable[str]]        # article -> lead text
    refresh_s: float = 1800.0
    credit: str = ""                                     # "Wikipedia's Current events"


def wikipedia_source(ext) -> NewsSource:
    from mowca import wikipedia

    src = ext.source(wikipedia.SOURCE)
    return NewsSource(
        "Wikipedia", re.compile(r"\bwiki\w*", re.I),
        lambda: wikipedia.fetch_headlines(ext),
        lambda title: wikipedia.fetch_lead(ext, title),
        src.refresh_s or 1800.0,
        "Wikipedia (Current events and In the news)")


def _words(text: str) -> set[str]:
    """Meaningful words, as 5-letter stems: Australian ~ Australia, floods ~ flooding."""
    words = (w.removesuffix("'s") for w in re.findall(r"[a-ząćęłńóśźż0-9']+", text.lower()))
    return {w[:5] for w in words if len(w) > 3 and w not in _STOP}


class HeadlineDesk:
    """A source's headlines, what this session has heard, and the details."""

    def __init__(self, source: NewsSource, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.source, self._clock, self._log = source, clock, log
        self.headlines: list[Headline] = []
        self.fetched_at = 0.0     # when the headlines were current (clock time)
        self.told: list[Headline] = []
        self._details: dict[str, str] = {}
        self._tasks: set[asyncio.Task] = set()
        self._refreshing: asyncio.Future[bool] | None = None

    # -- fetching --------------------------------------------------------------
    async def refresh(self) -> bool:
        """Fetch the headlines. Callers at the same time share one fetch (the
        first question can race the background refresh at startup)."""
        if self._refreshing is None or self._refreshing.done():
            self._refreshing = asyncio.ensure_future(self._fetch())
        return await asyncio.shield(self._refreshing)

    async def _fetch(self) -> bool:
        try:
            headlines, age = await self.source.fetch()
        except Unavailable as exc:
            self._log(f"headlines: {self.source.name}: {exc}; keeping "
                      f"{len(self.headlines)} earlier headline(s)")
            return False
        if headlines:
            self.headlines, self.fetched_at = headlines, self._clock() - age
            self._log(f"headlines: {self.source.name}: {len(headlines)} headline(s)"
                      + (f", from a copy {age / 60:.0f} min old" if age else ""))
        return bool(headlines)

    async def run(self) -> None:
        while True:
            if await self.refresh():
                await self.prefetch_top()
            await asyncio.sleep(self.source.refresh_s)

    async def prefetch_top(self, n: int = PREFETCH) -> None:
        """With the background refresh, the articles behind the top headlines: asked
        for, the headlines and their details then come from memory — no request
        leaves the house while the person waits (the strip's red bar lit at every
        "what's in Wikipedia news?"). Details of articles no longer in
        the headlines are dropped."""
        current = {h.article for h in self.headlines if h.article}
        self._details = {a: d for a, d in self._details.items() if a in current}
        wanted = list(dict.fromkeys(h.article for h in self.headlines[:n]
                                    if h.article and h.article not in self._details))
        await asyncio.gather(*(self._prefetch(a) for a in wanted))

    def reset(self) -> None:
        """The session ended: the next person starts from the top stories again."""
        self.told.clear()

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()

    # -- the conversation --------------------------------------------------------
    def next_batch(self, n: int = BATCH) -> list[Headline]:
        pacer.settle()                    # stories of a bulletin cut short are still to tell
        told = {h.key for h in self.told}
        batch = [h for h in self.headlines if h.key not in told][:n]
        self.told += batch
        if batch:
            LAST_TOLD[0] = self.source.name
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return batch      # no event loop (a script): details are fetched when asked
        for h in batch:   # beyond the background prefetch: fetched now, while telling
            if h.article and h.article not in self._details:
                task = loop.create_task(self._prefetch(h.article))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        return batch

    def untell(self, batch: list[Headline]) -> None:
        """These were not heard after all: the next listing starts with them."""
        keys = {h.key for h in batch}
        self.told[:] = [h for h in self.told if h.key not in keys]

    async def _prefetch(self, article: str) -> None:
        try:
            self._details[article] = await self.source.fetch_detail(article)
        except (Unavailable, KeyError, TypeError, ValueError):
            self._details[article] = ""

    def find(self, topic: str) -> Headline | None:
        """The told headline "the flood news" / "the second one" means (or any)."""
        low = topic.lower()
        for word, index in _ORDINAL.items():
            if re.search(rf"\b{word}", low) and self.told:
                try:
                    return self.told[index]
                except IndexError:
                    return None
        wanted = _words(topic)
        told = {h.key for h in self.told}
        # one word in common is not enough for a longer topic: "the solid-state batteries"
        # matched "… the Islamic State"
        needed = 1 if len(wanted) <= 2 else 2
        best, best_score = None, 0.0
        for h in self.headlines:
            common = len(wanted & (_words(h.text) | _words(h.article) | _words(h.topic)))
            if common < needed:
                continue
            score = common + (0.5 if h.key in told else 0)      # a tie goes to what was said
            if score > best_score:
                best, best_score = h, score
        return best

    async def detail(self, h: Headline) -> str:
        if h.article and h.article not in self._details:
            await self._prefetch(h.article)
        return self._details.get(h.article, "")

    # -- notes for the LLM ---------------------------------------------------------
    def _as_of(self) -> str:
        age = self._clock() - self.fetched_at
        return f", as of {time.strftime('%H:%M', time.localtime(self.fetched_at))}" \
            if age > 3 * 3600 else ""

    def unavailable_note(self) -> str:
        return (f"[{self.source.name} news: {self.source.name} can't be reached right now and "
                f"no earlier copy is kept. Say so plainly; do not make up any news.]")

    def headlines_note(self, batch: list[Headline], more: bool) -> str:
        if not self.headlines:
            return self.unavailable_note()
        if not batch:
            return (f"[{self.source.name} news: no more headlines from the last three days — "
                    f"you have told them all. Say so briefly.]")
        lines = " ".join(f"{i}) {h.text}" for i, h in enumerate(batch, 1))
        told = {h.key for h in self.told}
        left = len({h.key for h in self.headlines if h.key not in told})
        pacer.TITLE[0] = f"{self.source.name} news"
        pacer.PENDING[0] = lambda k: self.untell(batch[k:])
        return (f"[{self.source.name} news — {'more ' if more else ''}headlines from "
                f"{self.source.credit}{self._as_of()}, most important first: {lines} "
                f"{pacer.opening(left + len(batch), more)} {LIST_FORMAT} — the gist of each, "
                f"not every detail. {NO_SOURCE}. Then ask exactly: \"{MORE_QUESTION}\" (in "
                f"the language you are replying in).]")

    def detail_note(self, h: Headline | None, lead: str, topic: str) -> str:
        if h is None:
            return (f"[{self.source.name} news: no headline about \"{topic}\" among today's. "
                    f"Say so, and offer the latest headlines instead.]")
        article = f" Wikipedia article \"{h.article}\": {lead}" if lead else ""
        return (f"[{self.source.name} article — more detail on the headline \"{h.text}\". "
                f"As reported: {h.full}.{article} Tell them the details in four to six "
                f"spoken sentences, keeping to these facts. {NO_SOURCE}.]")

    def about_news(self, text: str) -> bool:
        """The words point at news: the source's name, "news", or "the second one"."""
        low = text.lower()
        return bool(self.source.words.search(low) or re.search(_NEWS, low)
                    or any(re.search(rf"\b{w}", low) for w in _ORDINAL))

    # -- which of the three the message is ------------------------------------------
    def intent(self, text: str, previous_assistant: str | None) -> tuple[str, str] | None:
        """("headlines" | "more" | "detail", topic) or None."""
        from mowca.clock import unstamp

        said = unstamp(text).split("\n")[0]
        ours = bool(self.told) and LAST_TOLD[0] in ("", self.source.name)
        m = _DETAIL.search(said)
        if m and (ours or self.source.words.search(said)):
            return "detail", m.group("topic").strip(" ?.!")
        if self.source.words.search(said) and re.search(_NEWS_NAMED, said, re.I) \
                and not _ABOUT_THE_JOB.search(said):
            return ("more", "") if _MORE.search(said) and self.told else ("headlines", "")
        if ours and previous_assistant and _ASKED_MORE.search(previous_assistant) \
                and len(said.split()) <= 6 and _YES.search(said):
            return "more", ""
        # "yes" to the LLM's own offer ("Would you like to hear the latest Wikipedia
        # headlines?"): Qwen offered, got a yes, and invented three
        # …or naming the source after an offer of news ("…the latest headlines?" —
        # "Wikipedia")
        if previous_assistant and "?" in previous_assistant \
                and (self.source.words.search(previous_assistant)
                     or self.source.words.search(said)) \
                and re.search(_NEWS, previous_assistant, re.I) \
                and len(said.split()) <= 6 \
                and (_YES.search(said) or self.source.words.search(said)):
            return ("more", "") if self.told else ("headlines", "")
        if ours and _MORE.search(said):
            return "more", ""
        return None


try:
    from mowca.inject import ContextInjector

    class HeadlinesInjector(ContextInjector):
        """Headlines, more headlines, or an article's detail — from one source."""

        def __init__(self, desk: HeadlineDesk, log: Callable[[str], None] | None = None):
            super().__init__()
            self._desk, self._log = desk, log
            name = desk.source.name
            self.marks = (f"[{name} news", f"[{name} article")

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp
            from mowca.glyphs import wants_picture
            from mowca.introspect import asks_sources
            if asks_sources(unstamp(text).split("\n")[0]) \
                    or wants_picture(unstamp(text).split("\n")[0]):
                return None                       # about Mowca's sources: introspect.py
            previous = next((m.get("content") for m in reversed(messages[:-1])
                             if m.get("role") == "assistant"), None)
            found = self._desk.intent(text, previous if isinstance(previous, str) else None)
            if found is None:
                return None
            kind, topic = found
            if kind == "detail":
                h = self._desk.find(topic)
                if h is None and not self._desk.about_news(text):
                    return None     # "tell me more about your battery": not ours to answer
                note = self._desk.detail_note(h, await self._desk.detail(h) if h else "", topic)
            else:
                if not self._desk.headlines:
                    await self._desk.refresh()      # first question before the first refresh
                batch = self._desk.next_batch() if self._desk.headlines else []
                note = self._desk.headlines_note(batch, more=kind == "more")
            if self._log:
                self._log(f"headlines: {kind}{' ' + repr(topic) if topic else ''} — "
                          f"{note[:140]}")
            return note
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    HeadlinesInjector = None  # type: ignore[assignment,misc]
