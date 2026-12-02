"""Wikipedia as a news source (external.toml `wikipedia`).

Headlines come from two structured pages, fetched as wikitext through the
MediaWiki API (no HTML scraping):

- Portal:Current_events/<day> — the portal's daily pages (UTC days): category
  headings, topic lines (`*[[Gaza war]]`) and event lines (full sentences with
  source references). Mowca reads today and the two days before.
- Template:In_the_news — the Main Page's box of the most significant stories;
  their bold link is the story's article. Ranked first.

"More detail" reads the lead section of the headline's article as plain text
(prop=extracts). Everything here is parsing; the network goes through
external.External, and the conversation through headlines.py.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from mowca.external import External, Unavailable

SOURCE = "wikipedia"
DAYS = 3  # today and the two days before (today's page is thin until evening)

_LINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")
_BOLD_LINK = re.compile(r"'''\s*\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")
_EXT_LINK = re.compile(r"\[https?://[^\s\]]+(?:\s+[^\]]*)?\]")
_TEMPLATE = re.compile(r"\{\{(?:nowrap\|)?([^{}]*)\}\}")
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_REF = re.compile(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", re.S)


@dataclass
class Headline:
    text: str                  # one clean spoken sentence
    day: date
    category: str = ""
    topic: str = ""            # the story it belongs to ("Gaza war / Israeli settler violence")
    article: str = ""          # the article behind it, for "more detail"
    full: str = ""             # the whole event text, clean
    top: bool = False          # a Main Page "In the news" story
    links: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return (self.article or self.text).lower()


def clean(wikitext: str) -> str:
    """Wikitext -> plain spoken text: no refs, templates, markup or sources."""
    text = _COMMENT.sub("", wikitext)
    text = _REF.sub("", text)
    text = _EXT_LINK.sub("", text)
    for _ in range(3):
        text = _TEMPLATE.sub(lambda m: m.group(1) if "|" not in m.group(1) else "", text)
    text = _LINK.sub(lambda m: m.group(2) or m.group(1), text)
    text = text.replace("'''", "").replace("''", "")
    text = re.sub(r"\s*\((?:pictured|shown)\)", "", text)
    text = text.replace("​", "").replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", text).strip()


_ABBREV = re.compile(r"(?:\b(?:[A-Z]\.){1,3}|\b(?:Mr|Mrs|Ms|Dr|St|Jr|Sr|Gen|Lt|Col|Sgt|No|vs|"
                     r"etc|Inc|Ltd|Co|Corp|approx|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|"
                     r"Dec)\.)$")


def sentences(text: str) -> list[str]:
    """Split into sentences, not at "U.S." or "Dr." (abbreviations)."""
    out, start = [], 0
    for m in re.finditer(r"[.!?](?=\s+[A-Z\"“(]|$)", text):
        if _ABBREV.search(text[start:m.end()]) and m.end() < len(text):
            continue
        out.append(text[start:m.end()].strip())
        start = m.end()
    rest = text[start:].strip()
    return out + ([rest] if rest else [])


def first_sentence(text: str, max_words: int = 45) -> str:
    parts = sentences(text)
    sentence = parts[0] if parts else text
    words = sentence.split()
    return sentence if len(words) <= max_words else " ".join(words[:max_words]) + " …"


def _links(wikitext: str) -> list[str]:
    return [m.group(1).strip() for m in _LINK.finditer(wikitext)
            if not m.group(1).lower().startswith(("file:", "image:", "category:"))]


def _is_event(line: str) -> bool:
    """A sentence (an event), not just a topic link like `[[Gaza war]]`."""
    plain = clean(line)
    return (len(plain.split()) >= 5 and not re.fullmatch(r"[^.!?]*(,\s*[^.!?]*)*", plain)) \
        or plain.endswith((".", "!", "?"))


def parse_current_events(wikitext: str, day: date) -> list[Headline]:
    """One daily page of Portal:Current events -> its events, in page order."""
    body = wikitext
    if "All news items below this line" in body:
        body = body.split("All news items below this line", 1)[1]
    if "All news items above this line" in body:
        body = body.split("All news items above this line", 1)[0]
    headlines: list[Headline] = []
    category = ""
    topics: dict[int, tuple[str, str]] = {}  # depth -> (label, first link)
    for line in body.splitlines():
        line = line.rstrip()
        m = re.fullmatch(r"\s*'''([^']+)'''\s*", line)
        if m:
            category, topics = m.group(1).strip(), {}
            continue
        m = re.match(r"(\*+)\s*(.*)", line)
        if not m or not m.group(2).strip():
            continue
        depth, content = len(m.group(1)), m.group(2)
        topics = {d: t for d, t in topics.items() if d < depth}
        if not _is_event(content):
            links = _links(content)
            topics[depth] = (clean(content), links[0] if links else "")
            continue
        parents = [topics[d] for d in sorted(topics)]
        full = clean(content)
        links = _links(content)
        article = next((link for _, link in reversed(parents) if link), "") or \
            (links[0] if links else "")
        headlines.append(Headline(first_sentence(full), day, category,
                                  " / ".join(label for label, _ in parents), article, full,
                                  links=links))
    return headlines


def parse_in_the_news(wikitext: str, today: date) -> list[Headline]:
    """Template:In_the_news -> its stories (not the ongoing list or deaths)."""
    body = wikitext.split("{{In the news/footer", 1)[0]
    headlines = []
    for line in body.splitlines():
        m = re.match(r"\*\s*(?:<!--\s*(\w{3})\s+(\d{1,2})\s*-->)?\s*(.+)", line)
        if not m:
            continue
        month, dom, content = m.groups()
        day = today
        if month and dom:
            try:
                day = datetime.strptime(f"{month} {dom} {today.year}", "%b %d %Y").date()
                if day > today:
                    day = day.replace(year=today.year - 1)
            except ValueError:
                pass
        bold = _BOLD_LINK.search(content)
        links = _links(content)
        article = bold.group(1).strip() if bold else (links[0] if links else "")
        text = clean(content)
        headlines.append(Headline(first_sentence(text), day, "In the news", "", article, text,
                                  top=True, links=links))
    return headlines


def day_page(day: date) -> str:
    return f"{day.year}_{day.strftime('%B')}_{day.day}"


async def fetch_headlines(ext: External, now: datetime | None = None
                          ) -> tuple[list[Headline], float]:
    """Top stories first, then the portal's events newest day first; one per article.
    Returns (headlines, age of the oldest part used: 0 = all fresh)."""
    today = (now or datetime.now(UTC)).astimezone(UTC).date()
    days = [today - timedelta(days=back) for back in range(DAYS)]
    # the four pages are independent: fetch them together (~0.3 s, not ~1.1 s)
    results = await asyncio.gather(
        ext.aget_json(SOURCE, "in_the_news"),
        *(ext.aget_json(SOURCE, "current_events", day=day_page(d)) for d in days),
        return_exceptions=True)
    top, events, ages = [], [], [0.0]
    for i, result in enumerate(results):
        if isinstance(result, BaseException):
            if isinstance(result, Unavailable) and i == 0 and all(
                    isinstance(r, BaseException) for r in results):
                raise result                     # nothing at all: say it can't be reached
            continue                             # e.g. a day with no page yet
        data, age = result
        try:
            wikitext = data["parse"]["wikitext"]
        except (KeyError, TypeError):
            continue
        ages.append(age)
        if i == 0:
            top = parse_in_the_news(wikitext, today)
        else:
            events += parse_current_events(wikitext, days[i - 1])
    # one headline per story (article): later events about it join its full text
    by_key: dict[str, Headline] = {}
    ranked = []
    for h in sorted(top, key=lambda h: h.day, reverse=True) + events:
        first = by_key.get(h.key)
        if first is None:
            by_key[h.key] = h
            ranked.append(h)
        elif h.full and h.full not in first.full:
            first.full = f"{first.full} {h.full}"
    return ranked, max(ages)


async def fetch_lead(ext: External, title: str, count: int = 7) -> str:
    """The first sentences of an article's lead, plain text ('' if none)."""
    data, _ = await ext.aget_json(SOURCE, "article_lead", title=title)
    pages = data.get("query", {}).get("pages", [])
    extract = (pages[0].get("extract") or "") if pages else ""
    extract = re.sub(r"\s+", " ", extract).strip()
    return " ".join(sentences(extract)[:count])
