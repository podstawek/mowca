"""The news archive: news feeds from several outlets, kept
for good, searchable, and aware of when things happened.

Mowca's first long-term memory. Every news source in external.toml (`kind = "news"`:
CorkBeo for Cork, the Irish Examiner for Ireland and the world, more to come) is read
as RSS or Atom into one archive (SQLite with full-text search, ~/.mowca/news.db), and
every item stays there.

- **Reading:** each source's feeds on its own period (15 minutes: CorkBeo's news feed
  holds ~29 hours of items, the Examiner's Ireland feed ~17). Every item gets a
  region — cork, ireland, europe or world — from its feed or its link's section
  (external.toml: `region`, `feed_regions`, `path_regions`), and keeps its source —
  said only when asked where a story is from; "what are your sources?" is
  introspect.py's. Traffic stories count as commuter news. Two articles on one
  story are told as one.
- **Indexing, in the background on the Spark:** one small request per new item gives a
  one-sentence gist, the places, **topics** (the everyday words people would ask with —
  "road accident, crash" for "bus hits pedestrian": the search matches words, so the
  words are added), its kind (event, incident, news), how much it matters to someone in
  Cork, and **when the thing itself happened or will happen** — separate from when it
  was reported ("this Saturday" in an item from Thu 1 Oct is Sat 3 Oct: the prompt
  carries a calendar). Code checks every date; an unclear one is left out, never
  guessed. Fresh Cork articles from sources free to read (`read_articles`) are read
  too — one page at least `min_interval_s` after the last — for a 3–4 sentence
  summary. Paywalled sources (the Examiner) give their feed summary only; Mowca never
  reads around a paywall.
- **Detail fades with age; nothing is deleted:** today and yesterday — full detail;
  2–7 days — headlines with the gist; older — mentions (headline, date, place),
  searchable for good. Summaries go after 7 days, gists after 30; headline,
  description, places, topics, dates and link stay.
- **Asking:** rules first — "what's the Cork news?", "world news", "anything in the
  Irish Examiner?" (3 at a time, "more?"); "what's on in Cork this weekend?" (by the
  event's date); "any traffic news?"; "was there anything about bus accidents in Cork
  in the past few days in the news?" (every source, "in Cork" a place, "the past few
  days" a window); any question naming a place the archive knows; "tell me more about
  the second one" (an older free article is read while they wait). Tools for what the
  rules miss: news_search, news_detail.
- **When:** ages ("2 months ago", "in 3 weeks") are worked out here, like the
  calculator's — the LLM never does the date arithmetic.
- **Unprompted:** one sentence of the most important new news with the arrival
  greeting (`[news] greeting`), never at a pause.
"""

from __future__ import annotations

import asyncio
import contextlib
import email.utils
import html
import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from mowca import pacer
from mowca.calc import _NAMED_DAYS, _NAMED_RE  # Halloween, Christmas, St Patrick's Day
from mowca.external import Unavailable
from mowca.pacer import LIST_FORMAT, NO_SOURCE

NAME = "the news archive"        # headlines.LAST_TOLD: "the second one" is ours
REGIONS = ("cork", "ireland", "europe", "world")
REGION_NEWS = {"cork": "Cork news", "ireland": "Irish news", "europe": "European news",
               "world": "World news"}

BATCH = 3                    # items told at a time
DETAIL_DAYS = 1              # today and yesterday: full detail
HEADLINE_DAYS = 7            # 2–7 days: headlines with the gist; older: mentions
SUMMARY_KEEP_DAYS = 7        # summaries dropped after this
GIST_KEEP_DAYS = 30          # gists dropped after this
FETCH_BODY_HOURS = 48        # new Cork items this fresh get their article read
BODY_CHARS = 4000            # article text given to the indexer
DETAIL_CHARS = 2500          # article text given to the voice LLM for "tell me more"
GREETING_HOURS = 24          # news this fresh may go with the greeting
ENRICH_TRIES = 3
YEAR_SPAN = 400              # an event date further than this from the item: refused

# an article link's path: letters, digits and / _ . , - — nothing else is ever fetched
_SAFE_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9/_.,-]*$")
_COMMUTER_WORDS = {"traffic", "commuter", "transport", "travel", "roads", "road", "rail",
                   "bus", "buses", "parking"}
_MEDIA = "{http://search.yahoo.com/mrss/}"
_ATOM = "{http://www.w3.org/2005/Atom}"
_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"


# ------------------------------------------------------------------- the sources ----

@dataclass
class NewsSource:
    """A news source from external.toml, as the archive needs it."""
    id: str
    title: str                       # "Irish Examiner"
    attribution: str                 # "the Irish Examiner"
    feeds: tuple[str, ...]
    refresh_s: float
    region: str = "ireland"
    feed_regions: dict | None = None
    path_regions: dict | None = None
    read_articles: bool = False      # may its article pages be read at all
    background: bool = False         # …also ahead, for summaries (else only when asked)
    paywall: bool = False
    spoken: tuple[str, ...] = ()
    article_host: str = ""           # the host of its article endpoint, if any
    feed_names: dict | None = None   # feed -> how people name it ("special report")

    def region_of(self, feed: str, path: str) -> str:
        if self.feed_regions and feed in self.feed_regions:
            return self.feed_regions[feed]
        for prefix, region in (self.path_regions or {}).items():
            if path.startswith(prefix):
                return region
        return self.region


def news_sources(ext, switched_off: bool = False) -> list[NewsSource]:
    """The sources marked `kind = "news"` in external.toml: the enabled ones, or with
    switched_off also those no longer read (their items stay, credited to them)."""
    out = []
    for src in ext.sources.values():
        meta = src.meta or {}
        if meta.get("kind") != "news" or not src.feeds or (not src.enabled
                                                            and not switched_off):
            continue
        article = src.endpoints.get("article", "")
        mode = meta.get("read_articles", False)      # true | "on_request" | false
        readable = bool(article) and (mode is True or mode == "on_request")
        out.append(NewsSource(
            src.id, src.title, src.attribution or src.title, src.feeds,
            src.refresh_s or 900.0, meta.get("region", "ireland"), meta.get("feed_regions"),
            meta.get("path_regions"), readable, readable and mode is True,
            bool(meta.get("paywall")), tuple(s.lower() for s in meta.get("spoken", ())),
            urllib.parse.urlsplit(article.replace("{path}", "")).hostname or "",
            {f: [n.lower() for n in names] for f, names in meta.get("feed_names", {}).items()}))
    return out


# --------------------------------------------------------------------- the feeds ----


@dataclass
class Item:
    guid: str
    feed: str
    title: str
    description: str
    link: str
    path: str                 # the article's checked path, if its source may be read
    published: float
    keyword: str = ""
    scope: str = "ireland"    # the region: cork | ireland | europe | world
    commuter: bool = False
    source: str = ""          # external.toml id: corkbeo, irishexaminer
    id: int = 0
    gist: str = ""
    places: str = ""          # "Lower Glanmire Road; Cork"
    tags: str = ""            # topics: "road accident; crash; bus"
    event_start: str = ""     # ISO dates; "" = not known
    event_end: str = ""
    event_when: str = ""      # "Monday 26 October at 6pm", as the indexer put it
    importance: int = 0       # 1–5; 0 = not indexed yet
    kind: str = ""            # event (to go to or watch) | incident | news
    summary: str = ""
    enriched: bool = False


def article_path(link: str, host: str) -> str:
    """The checked path of an article link on `host`, or "" (never fetched)."""
    parts = urllib.parse.urlsplit(link.strip())
    path = parts.path.strip("/")
    if (not host or parts.scheme != "https" or parts.hostname != host or parts.query
            or not _SAFE_PATH.match(path) or ".." in path or "//" in path):
        return ""
    return path


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


def _when(text: str) -> float | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return email.utils.parsedate_to_datetime(text).timestamp()   # RSS: RFC 822
    except (TypeError, ValueError):
        pass
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()   # Atom
    except ValueError:
        return None


def parse_feed(xml: str, feed: str, source: NewsSource | None = None) -> list[Item]:
    """An RSS 2.0 or Atom document -> items (no title, link or date: skipped). The
    formats differ by outlet: CorkBeo and the Examiner's special reports are RSS, the
    Examiner's Ireland and world feeds Atom (with an RFC 822 date in <updated>)."""
    root = ET.fromstring(xml.encode() if isinstance(xml, str) else xml)
    entries = []
    if root.tag == f"{_ATOM}feed":
        for node in root.iterfind(f"{_ATOM}entry"):
            link = next((ln.get("href", "") for ln in node.iterfind(f"{_ATOM}link")
                         if ln.get("rel", "alternate") == "alternate"), "")
            entries.append((
                node.findtext(f"{_ATOM}title", ""), link, node.findtext(f"{_ATOM}id") or link,
                node.findtext(f"{_ATOM}summary") or node.findtext(f"{_ATOM}content", ""),
                node.findtext(f"{_ATOM}published") or node.findtext(f"{_ATOM}updated", ""),
                " ".join(c.get("term", "") for c in node.iterfind(f"{_ATOM}category"))))
    else:
        for node in root.iterfind("./channel/item"):
            link = (node.findtext("link") or "").strip()
            entries.append((
                node.findtext("title", ""), link, node.findtext("guid") or link,
                node.findtext("description") or node.findtext(_CONTENT, ""),
                node.findtext("pubDate", ""),
                node.findtext(f"{_MEDIA}keywords") or node.findtext("category", "")))
    items = []
    for title, link, guid, description, when, keyword in entries:
        title, link, published = _clean(title), link.strip(), _when(when)
        if not title or not link or published is None:
            continue
        keyword = _clean(keyword)
        if re.fullmatch(r"ie-\w+", keyword):       # the Examiner's internal tag, not a topic
            keyword = ""
        path = article_path(link, source.article_host) \
            if source is not None and source.read_articles else ""
        section = urllib.parse.urlsplit(link).path.strip("/")
        commuter = feed == "commuter" or bool(
            set(re.findall(r"[a-z]+", keyword.lower())) & _COMMUTER_WORDS)
        items.append(Item(guid=guid.strip(), feed=feed, title=title,
                          description=_clean(description), link=link, path=path,
                          published=published, keyword=keyword,
                          scope=source.region_of(feed, section) if source else "ireland",
                          commuter=commuter, source=source.id if source else ""))
    return items


def parse_article(page: str) -> str:
    """The article's text from the page's JSON-LD (NewsArticle.articleBody), or "" —
    also when the page marks it for subscribers (isAccessibleForFree: false)."""
    for block in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
                            page, re.S):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        entries = data if isinstance(data, list) else data.get("@graph", [data]) \
            if isinstance(data, dict) else []
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("articleBody"):
                continue
            if str(entry.get("isAccessibleForFree", True)).lower() == "false":
                return ""
            return _clean(str(entry["articleBody"]))
    if re.search(r'"isAccessibleForFree"\s*:\s*"?false', page):
        return ""
    # the same text marked as schema.org microdata (RTÉ): the paragraphs inside the
    # element with itemprop="articleBody"
    m = re.search(r'<(\w+)[^>]*itemprop="articleBody"[^>]*>(.*?)</\1>', page, re.S)
    if m:
        paragraphs = [_clean(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", m.group(2), re.S)]
        return " ".join(p for p in paragraphs if p)
    return ""


# ------------------------------------------------------------------ the archive ----

_FTS_COLUMNS = ("title", "description", "gist", "places", "tags", "summary")
_FTS = ", ".join(_FTS_COLUMNS)
_NEW = ", ".join(f"new.{c}" for c in _FTS_COLUMNS)
_OLD = ", ".join(f"old.{c}" for c in _FTS_COLUMNS)
_SCHEMA = """
create table if not exists items(
    id integer primary key, guid text unique, feed text, title text, description text,
    link text, path text, published real, keyword text, scope text, commuter integer,
    gist text default '', places text default '', event_start text default '',
    event_end text default '', event_when text default '', importance integer default 0,
    summary text default '', enriched integer default 0, tries integer default 0,
    greeted integer default 0, added real, kind text default '', source text default '',
    tags text default '');
create index if not exists items_published on items(published);
create index if not exists items_event on items(event_start);
"""
_FTS_SCHEMA = f"""
create virtual table items_fts using fts5({_FTS}, content='items', content_rowid='id',
    tokenize='porter unicode61');
create trigger items_ai after insert on items begin
    insert into items_fts(rowid, {_FTS}) values (new.id, {_NEW}); end;
create trigger items_ad after delete on items begin
    insert into items_fts(items_fts, rowid, {_FTS}) values ('delete', old.id, {_OLD}); end;
create trigger items_au after update on items begin
    insert into items_fts(items_fts, rowid, {_FTS}) values ('delete', old.id, {_OLD});
    insert into items_fts(rowid, {_FTS}) values (new.id, {_NEW}); end;
"""
_FIELDS = ("id", "guid", "feed", "title", "description", "link", "path", "published",
           "keyword", "scope", "commuter", "source", "gist", "places", "tags", "event_start",
           "event_end", "event_when", "importance", "kind", "summary", "enriched")
_SELECT = "select " + ", ".join(_FIELDS) + " from items"
_TEXT = ("gist", "places", "tags", "event_start", "event_end", "event_when", "summary",
         "kind", "source")


def _item(row) -> Item:
    values = dict(zip(_FIELDS, row, strict=True))
    values["commuter"], values["enriched"] = bool(values["commuter"]), bool(values["enriched"])
    for key in _TEXT:
        values[key] = values[key] or ""
    return Item(**values)


class Archive:
    """Every item ever read, in SQLite with full-text search. Used from the event
    loop's thread only (each call is a millisecond)."""

    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            path = Path(path).expanduser()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(_SCHEMA)
        self._upgrade()

    def _upgrade(self) -> None:
        """An archive from the CorkBeo-only days: regions renamed, the
        source and topics added; the search index rebuilt with topics, and every item
        indexed again so it gets them."""
        columns = {row[1] for row in self.db.execute("pragma table_info(items)")}
        with self.db:
            for column in ("kind", "source", "tags"):
                if column not in columns:
                    self.db.execute(f"alter table items add column {column} text default ''")
            self.db.execute("update items set source = 'corkbeo' where source = ''")
            self.db.execute("update items set scope = 'cork' where scope = 'local'")
            self.db.execute("update items set scope = 'ireland' where scope = 'irish'")
        fts = {row[1] for row in self.db.execute("pragma table_info(items_fts)")}
        if fts != set(_FTS_COLUMNS):
            with self.db:
                for name in ("items_ai", "items_ad", "items_au"):
                    self.db.execute(f"drop trigger if exists {name}")
                self.db.execute("drop table if exists items_fts")
            self.db.executescript(_FTS_SCHEMA)
            with self.db:
                self.db.execute("insert into items_fts(items_fts) values ('rebuild')")
                if fts:
                    self.db.execute("update items set enriched = 0, tries = 0 "
                                    "where tags = ''")

    def close(self) -> None:
        self.db.close()

    def add(self, items: list[Item], now: float | None = None) -> list[Item]:
        """Store what is new; returns those. An item seen again in a commuter feed is
        marked commuter news."""
        new = []
        with self.db:
            for it in items:
                cur = self.db.execute(
                    "insert or ignore into items(guid, feed, title, description, link, path, "
                    "published, keyword, scope, commuter, source, added) "
                    "values (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (it.guid, it.feed, it.title, it.description, it.link, it.path,
                     it.published, it.keyword, it.scope, int(it.commuter), it.source,
                     now if now is not None else time.time()))
                if cur.rowcount:
                    it.id = cur.lastrowid or 0
                    new.append(it)
                elif it.commuter:
                    self.db.execute("update items set commuter = 1 where guid = ? and "
                                    "commuter = 0", (it.guid,))
        return new

    def get(self, item_id: int) -> Item | None:
        row = self.db.execute(_SELECT + " where id = ?", (item_id,)).fetchone()
        return _item(row) if row else None

    def count(self) -> int:
        return self.db.execute("select count(*) from items").fetchone()[0]

    def since(self) -> float | None:
        """When the archive's oldest item was published."""
        return self.db.execute("select min(published) from items").fetchone()[0]

    def to_enrich(self, limit: int = 50) -> list[Item]:
        rows = self.db.execute(_SELECT + " where enriched = 0 and tries < ? order by "
                               "published desc limit ?", (ENRICH_TRIES, limit)).fetchall()
        return [_item(r) for r in rows]

    def enriched(self, item_id: int, fields: dict) -> None:
        """Store an index; an empty summary never replaces one already kept."""
        keys = [k for k in ("gist", "places", "tags", "event_start", "event_end",
                            "event_when", "importance", "kind") if k in fields]
        sets = [f"{k} = ?" for k in keys] + ["enriched = 1"]
        args = [fields[k] for k in keys]
        if fields.get("summary"):
            sets.append("summary = ?")
            args.append(fields["summary"])
        with self.db:
            self.db.execute(f"update items set {', '.join(sets)} where id = ?",
                            (*args, item_id))

    def failed(self, item_id: int) -> None:
        with self.db:
            self.db.execute("update items set tries = tries + 1 where id = ?", (item_id,))

    def published_between(self, start: float, end: float, scopes=REGIONS,
                          commuter: bool | None = None, source: str = "",
                          feed: str = "") -> list[Item]:
        """Most important first, then newest."""
        sql = (_SELECT + f" where published >= ? and published < ? and scope in "
               f"({','.join('?' * len(scopes))})")
        args: list = [start, end, *scopes]
        if commuter is not None:
            sql += " and commuter = ?"
            args.append(int(commuter))
        if source:
            sql += " and source = ?"
            args.append(source)
        if feed:
            sql += " and feed = ?"
            args.append(feed)
        rows = self.db.execute(sql + " order by importance desc, published desc", args)
        return [_item(r) for r in rows.fetchall()]

    def events_between(self, first: date, last: date) -> list[Item]:
        """Things to go to or watch on a day in [first, last], soonest first."""
        rows = self.db.execute(
            _SELECT + " where event_start != '' and event_start <= ? and "
            "(case when event_end != '' then event_end else event_start end) >= ? and "
            "(kind = 'event' or (kind = '' and feed = 'culture')) "
            "order by event_start, importance desc", (last.isoformat(), first.isoformat()))
        return [_item(r) for r in rows.fetchall()]

    def search(self, words: list[str], since: float | None = None,
               until: float | None = None, limit: int = 40) -> list[Item]:
        """Items matching any of the words (best first; the caller keeps those that
        match enough of them)."""
        terms = [w for w in words if re.fullmatch(r"[\w'-]+", w)]
        if not terms:
            return []
        # each word's stem as a prefix: "buses" -> "bus"* finds "bus service" too, which
        # the search's own stemming keeps apart ("buses" ~ "buse", "bus" ~ "bu"); the
        # caller's word check drops what only shares letters ("business")
        query = " OR ".join(sorted({f'"{s}"*' if len(s) >= 3 else f'"{w}"'
                                    for w in terms for s in [stem(w.lower()).strip("'-")]
                                    if s}))
        sql = ("select " + ", ".join(f"items.{f}" for f in _FIELDS) + " from items_fts join "
               "items on items.id = items_fts.rowid where items_fts match ?")
        args: list = [query]
        if since is not None:
            sql += " and items.published >= ?"
            args.append(since)
        if until is not None:
            sql += " and items.published < ?"
            args.append(until)
        try:
            rows = self.db.execute(sql + " order by bm25(items_fts) limit ?",
                                   (*args, limit)).fetchall()
        except sqlite3.OperationalError:
            return []
        return [_item(r) for r in rows]

    def places(self) -> list[str]:
        rows = self.db.execute("select distinct places from items where places != ''")
        return sorted({p.strip() for (ps,) in rows.fetchall() for p in ps.split(";")
                       if p.strip()})

    def compact(self, now: float) -> int:
        """Detail fades: summaries after SUMMARY_KEEP_DAYS, gists after GIST_KEEP_DAYS."""
        with self.db:
            a = self.db.execute("update items set summary = '' where summary != '' and "
                                "published < ?", (now - SUMMARY_KEEP_DAYS * 86400,)).rowcount
            b = self.db.execute("update items set gist = '' where gist != '' and "
                                "published < ?", (now - GIST_KEEP_DAYS * 86400,)).rowcount
        return a + b

    def for_greeting(self, now: float) -> list[Item]:
        rows = self.db.execute(
            _SELECT + " where greeted = 0 and published >= ? "
            "order by importance desc, published desc", (now - GREETING_HOURS * 3600,))
        return [_item(r) for r in rows.fetchall()]

    def greeted(self, ids: list[int]) -> None:
        with self.db:
            self.db.executemany("update items set greeted = 1 where id = ?",
                                [(i,) for i in ids])


# ------------------------------------------------------------------- indexing ----

INDEX_SYSTEM = ("You index news items for the archive of a voice assistant in Cork, "
                "Ireland. Reply with one JSON object only, no other text.")


def index_prompt(item: Item, body: str = "", source: str = "") -> str:
    pub = datetime.fromtimestamp(item.published)
    days = [pub.date() + timedelta(days=d) for d in range(-7, 43)]
    calendar = ", ".join(f"{d:%a} {d.day} {d:%b} {d.year}" for d in days)
    return (
        f"Source: {source or item.source or '-'} ({REGION_NEWS.get(item.scope, 'news')}).\n"
        f"Published: {pub:%A} {pub.day} {pub:%B %Y}, {pub:%H:%M} (Irish time).\n"
        f"Calendar (to resolve 'yesterday', 'this Saturday', 'next week'): {calendar}.\n"
        f"Headline: {item.title}\n"
        f"Standfirst: {item.description or '-'}\n"
        f"Section: {item.keyword or '-'}\n"
        f"Article: {body[:BODY_CHARS] if body else '(not read)'}\n\n"
        "Return a JSON object with:\n"
        '"gist": one plain sentence of at most 20 words: what happened or will happen, '
        "where, and when if known;\n"
        '"places": up to 6 places named or clearly meant — streets, areas, venues, and the '
        "town or city and country they are in — [] if none;\n"
        '"topics": 3 to 8 short lowercase words or phrases for what it is about, including '
        "the everyday words people would use to ask about it (a bus hitting a pedestrian: "
        '"road accident", "crash", "collision", "bus", "pedestrian injured", "traffic");\n'
        '"event": when the thing itself happened or will happen — {"start": "YYYY-MM-DD", '
        '"end": "YYYY-MM-DD" or null, "when": a short spoken phrase such as "Monday 26 '
        'October at 6pm"} — resolving relative days against the publication date with '
        "the calendar; null when the item does not say (never guess);\n"
        '"kind": "event" for something the public can go to or watch (a gig, show, festival, '
        "match, parade, exhibition, market, a shop or venue opening its doors, something in "
        'the sky), "incident" for something that happened (a crash, fire, flood, crime, '
        'closure, death), "news" for anything else (a business or building opening is news);'
        "\n"
        '"importance": 1 to 5 for someone living in Cork, Ireland: 5 = serious and affects '
        "many in Cork or all of Ireland (major road closure or traffic disruption, flooding, "
        "weather warning, serious incident, water or power outage), or a major world event "
        "(war, disaster, a big election); 4 = notable Cork or Irish news, or significant "
        "world news; 3 = ordinary news or a local event; 2 = features, reviews, lifestyle, "
        "shopping; 1 = celebrity gossip, advertising, trivia;\n"
        '"summary": only when the article text is given: 3 to 4 plain spoken sentences '
        'with the key facts (who, what, where, when); otherwise "".\n'
        "The gist and the summary are read days later: name days as dates from the "
        "calendar (\"on Friday 2 October at 6:30am\"), never \"today\", \"this morning\", "
        "\"yesterday\", \"tonight\", \"currently\" or \"now\".")


def _date(value, around: date) -> str:
    """A checked ISO date, or "" — within YEAR_SPAN days of the item."""
    try:
        d = date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return ""
    return d.isoformat() if abs((d - around).days) <= YEAR_SPAN else ""


def _list(value, n: int, size: int) -> str:
    if isinstance(value, str):
        value = re.split(r"[;,]", value)
    if not isinstance(value, list):
        return ""
    return "; ".join(_clean(str(v))[:size] for v in value[:n] if str(v).strip())


def check_index(reply: str, item: Item, with_body: bool) -> dict:
    """The indexer's JSON, checked: what is wrong is left out, never kept."""
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("no JSON object in the reply")
    data = json.loads(m.group(0))
    around = datetime.fromtimestamp(item.published).date()
    out: dict = {"gist": _clean(str(data.get("gist") or ""))[:240],
                 "places": _list(data.get("places") or [], 6, 60),
                 "tags": _list(data.get("topics") or [], 8, 40).lower()}
    event = data.get("event") if isinstance(data.get("event"), dict) else {}
    start = _date(event.get("start"), around) if event else ""
    end = _date(event.get("end"), around) if start and event.get("end") else ""
    if end and end < start:
        end = ""
    out["event_start"], out["event_end"] = start, end if end != start else ""
    out["event_when"] = _clean(str(event.get("when") or ""))[:80] if start else ""
    try:
        out["importance"] = min(5, max(1, int(data.get("importance") or 2)))
    except (TypeError, ValueError):
        out["importance"] = 2
    out["summary"] = _clean(str(data.get("summary") or ""))[:1200] if with_body else ""
    kind = str(data.get("kind") or "").lower()
    out["kind"] = kind if kind in ("event", "incident", "news") else "news"
    return out


Indexer = Callable[[list[dict]], Awaitable[str]]


INDEXING = "the Spark indexing new news articles for the archive"   # the board's words


def indexer(cfg: dict, spark: bool, log: Callable[[str], None] = print) -> Indexer:
    """An OpenAI-compatible endpoint ([deep] on the Spark, or [llm]) answering in JSON."""
    url = cfg["base_url"].rstrip("/") + "/chat/completions"

    def post(messages: list[dict]) -> str:
        body = {"model": cfg["model"], "max_tokens": 800, "temperature": 0,
                "response_format": {"type": "json_object"},
                "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "system", "content": INDEX_SYSTEM}, *messages]}
        request = urllib.request.Request(url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=float(cfg.get("timeout_s", 120))) as r:
            return json.load(r)["choices"][0]["message"].get("content") or ""

    async def ask(messages: list[dict]) -> str:
        from mowca.activity import BOARD  # the strip's DGX bar while the Spark indexes

        if spark:
            BOARD.begin("dgx", what=INDEXING)
        try:
            return await asyncio.to_thread(post, messages)
        finally:
            if spark:
                BOARD.end("dgx", what=INDEXING)

    return ask


# ------------------------------------------------------------------------ dates ----

_N = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
      "seven": 7, "eight": 8, "nine": 9, "ten": 10, "couple": 2, "couple of": 2, "few": 3}
_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december"]


def _on(d: date, today: date) -> str:
    """How a past day is said: "yesterday", "on Thursday", "on 24 September"."""
    n = (today - d).days
    return "today" if n == 0 else "yesterday" if n == 1 else \
        f"on {d:%A}" if n < 7 else f"on {d.day} {d:%B}"


_RELATIVE = re.compile(r"\b(this (?:morning|afternoon|evening)|tonight|today|yesterday|"
                       r"tomorrow|currently|right now)\b", re.I)


def as_of(text: str, reported: date, today: date) -> str:
    """A summary written the day it was reported, said on a later day: its relative
    words resolved — "happened at 6:30am this morning" is "yesterday morning" a day
    later. The LLM kept the indexer's "this morning" even beside "When: yesterday";
    summaries indexed since are written with dates."""
    def swap(m: re.Match) -> str:
        word = m.group(1).lower()
        if word.startswith("this "):
            part = word.split()[1]
            n = (today - reported).days
            out = (f"yesterday {part}" if n == 1 else f"on {reported:%A} {part}" if n < 7
                   else f"on the {part} of {reported.day} {reported:%B}")
        elif word == "tonight":
            n = (today - reported).days
            out = ("last night" if n == 1 else f"on {reported:%A} night" if n < 7
                   else f"on the night of {reported.day} {reported:%B}")
        elif word == "today":
            out = _on(reported, today)
        elif word == "yesterday":
            out = _on(reported - timedelta(days=1), today)
        elif word == "tomorrow":
            out = _on(reported + timedelta(days=1), today) if reported + timedelta(days=1) \
                <= today else "the next day"
        else:                                   # currently, right now
            out = "at the time"
        return out[0].upper() + out[1:] if m.group(1)[0].isupper() else out
    return _RELATIVE.sub(swap, text)


def ago(d: date, today: date) -> str:
    """ "today", "yesterday", "3 days ago", "in 3 weeks", "2 months ago"."""
    n = (today - d).days
    if n == 0:
        return "today"
    if n == 1:
        return "yesterday"
    if n == -1:
        return "tomorrow"
    days = abs(n)
    if days < 14:
        span = f"{days} days"
    elif days < 60:
        span = f"{round(days / 7)} weeks"
    elif days < 730:
        span = f"{round(days / 30.44)} months"
    else:
        span = f"{round(days / 365.25)} years"
    return f"{span} ago" if n > 0 else f"in {span}"


def day(d: date, today: date) -> str:
    """ "Sat 3 Oct (tomorrow)" — the year only when it is not this one."""
    year = f" {d.year}" if d.year != today.year else ""
    return f"{d:%a} {d.day} {d:%b}{year} ({ago(d, today)})"


def window(text: str, today: date, future: bool = False) -> tuple[date, date, str] | None:
    """The days a question means: "yesterday", "last week", "this weekend", "on
    Monday", "3 days ago", "in August", "on 26 October", "at Halloween". future: "this
    week" and a bare weekday look forward (what's on), else back (what happened)."""
    t = text.lower()
    m = re.search(rf"\b({_NAMED_RE})\b", t)
    if m:
        name, fn = _NAMED_DAYS[m.group(1)]
        d = fn(today.year)
        if future and d < today:
            d = fn(today.year + 1)
        elif not future and d > today:
            d = fn(today.year - 1)
        return d, d, name
    if re.search(r"\b(today|tonight|this (?:morning|afternoon|evening))\b", t):
        return today, today, "today"
    if re.search(r"\btomorrow\b", t):
        return today + timedelta(1), today + timedelta(1), "tomorrow"
    if re.search(r"\byesterday\b", t):
        return today - timedelta(1), today - timedelta(1), "yesterday"
    if re.search(r"\bnext weekend\b", t):
        sat = today + timedelta((5 - today.weekday()) % 7 + 7)
        return sat, sat + timedelta(1), "next weekend"
    if re.search(r"\blast weekend\b", t):
        sat = today - timedelta((today.weekday() - 5) % 7 or 7)
        return sat, sat + timedelta(1), "last weekend"
    if re.search(r"\b(?:this |the )?weekend\b", t):
        if today.weekday() >= 5:
            return today, today + timedelta(6 - today.weekday()), "this weekend"
        sat = today + timedelta(5 - today.weekday())
        return sat, sat + timedelta(1), "this weekend"
    if re.search(r"\b(?:past|recent) (?:week|seven days)\b", t):
        return today - timedelta(7), today, "the past week"
    monday = today - timedelta(today.weekday())
    if re.search(r"\bnext week\b", t):
        return monday + timedelta(7), monday + timedelta(13), "next week"
    if re.search(r"\blast week\b", t):
        return monday - timedelta(7), monday - timedelta(1), "last week"
    if re.search(r"\bthis week\b", t):
        return (today, monday + timedelta(6), "this week") if future \
            else (monday, today, "this week")
    m = re.search(r"\b(\d+|a|an|one|two|three|four|five|six|seven|eight|nine|ten) "
                  r"(day|week|month)s? ago\b", t)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _N[m.group(1)]
        unit = {"day": 1, "week": 7, "month": 30}[m.group(2)]
        d = today - timedelta(n * unit)
        return (d, d, f"{n} days ago") if unit == 1 else \
            (d - timedelta(unit // 2), d + timedelta(unit // 2), m.group(0))
    m = re.search(r"\b(?:last|past) (\d+|few|couple of|two|three|four|five|six|seven) "
                  r"(day|week|month)s\b", t)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _N[m.group(1)]
        unit = {"day": 1, "week": 7, "month": 30}[m.group(2)]
        return today - timedelta(n * unit), today, m.group(0)
    if re.search(r"\b(?:last|past) month\b", t):
        return today - timedelta(30), today, "the last month"
    if re.search(r"\bnext month\b", t):
        first = (today.replace(day=1) + timedelta(32)).replace(day=1)
        return first, (first + timedelta(32)).replace(day=1) - timedelta(1), "next month"
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?(?: of)? (" + "|".join(_MONTHS) + r")\b", t) \
        or re.search(r"\b(" + "|".join(_MONTHS) + r") (\d{1,2})(?:st|nd|rd|th)?\b", t)
    if m:
        a, b = m.groups()
        dd, month = (int(a), b) if a.isdigit() else (int(b), a)
        with contextlib.suppress(ValueError):
            d = date(today.year, _MONTHS.index(month) + 1, dd)
            if not future and d > today:
                d = d.replace(year=d.year - 1)
            elif future and d < today:
                d = d.replace(year=d.year + 1)
            return d, d, f"{d.day} {d:%B}"
    m = re.search(r"\b(?:in|during|from|of) (" + "|".join(_MONTHS) + r")\b", t)
    if m:
        month = _MONTHS.index(m.group(1)) + 1
        year = today.year - (1 if not future and month > today.month else 0) \
            + (1 if future and month < today.month else 0)
        first = date(year, month, 1)
        last = (first + timedelta(32)).replace(day=1) - timedelta(1)
        return first, last, m.group(1).capitalize()
    m = re.search(r"\b(?:on |last |this |next )?(" + "|".join(_DAYS) + r")\b", t)
    if m:
        wd = _DAYS.index(m.group(1))
        if future or re.search(rf"\b(?:this|next) {m.group(1)}\b", t):
            d = today + timedelta((wd - today.weekday()) % 7)
        else:
            d = today - timedelta((today.weekday() - wd) % 7)
        return d, d, f"{d:%A}"
    return None


def _ts(d: date) -> float:
    return datetime(d.year, d.month, d.day).timestamp()


# ------------------------------------------------------------------- the words ----

CORK = re.compile(r"\b(cork(?:beo)?|cork beo|local (?:news|headlines|stories|events|"
                  r"traffic)|news (?:from|in|around) (?:cork|town)|around (?:cork|town))\b",
                  re.I)
_REGION_WORDS = (("europe", re.compile(r"\b(europe|european|eu)\b", re.I)),
                 ("world", re.compile(r"\b(world|international|global|abroad|foreign)\b",
                                      re.I)),
                 ("ireland", re.compile(r"\b(irish|ireland|national|nationally)\b", re.I)))
_NEWSY = re.compile(r"\b(news|headlines?|stories|latest|new|updates?|happening|happened|"
                    r"going on|reported|reports?)\b", re.I)
_IN_THE_NEWS = re.compile(r"\b(in the news|the news today|today'?s news|news today|"
                          r"news headlines|the headlines)\b"
                          # "Can you tell me the news?" went to the LLM, which made up a
                          # headline: asking for the news, not mentioning it
                          r"|\b(?:tell|give|read|bring|share)\s+(?:me|us)\s+(?:the |some |"
                          r"today'?s |the latest )?news\b|\bread (?:out )?the news\b|"
                          # not "any news?": that asks after a pending answer (the Spark)
                          r"\bwhat'?s (?:the )?(?:latest )?news\b|"
                          r"^\W*(?:the |latest )?news\W*$", re.I)
_EVENTS = re.compile(r"\b(what'?s on|events?|things to do|gigs?|concerts?|festivals?|shows?|"
                     r"exhibitions?|anything on|going on (?:this|next|at the|on))\b", re.I)
# "What's on your mind?" searched the archive on "mind" and read a 2024 dark-web article:
# not the events in Cork
_NOT_EVENTS = re.compile(r"\bon (?:your|my|his|her|their|the) mind\b|"
                         r"\bwhat'?s on (?:tv|telly|the telly|netflix|the radio)\b", re.I)
# the words of an events question that name no particular event: what's left names it
# ("the upcoming October jazz festival" -> jazz; "any concerts next week?" -> nothing)
_EVENT_WORDS = frozenset({"event", "events", "concert", "concerts", "gig", "gigs", "show",
                          "shows", "festival", "festivals", "exhibition", "exhibitions",
                          "upcoming", "coming", "soon", "things", "thing", "anything", "happening",
                          "on", "going", "do", "fun", "music", "live", "local", "city", "know"})
_TRAFFIC = re.compile(r"\b(traffic|commut\w*|road ?works|road closures?|roads? (?:closed|"
                      r"blocked)|diversions?|tailbacks?|gridlock|crash(?:es)? on)\b", re.I)
_NOT_ROADS = re.compile(r"\b(network|lan|wi-?fi|bandwidth|router|packets?|gpubox|spark|"
                        r"macbox|nasbox|bigpool|synology|machines?)\b", re.I)
_SEARCH = re.compile(r"\b(when (?:was|were|did|is|will|does)|was there|were there|has there|"
                     r"have there|did (?:they|anyone|it|corkbeo|the examiner)|any(?:thing)? "
                     r"(?:news )?(?:about|on|regarding)|news (?:about|on|regarding)|heard "
                     r"(?:about|of)|remember (?:the|when)|anything (?:new )?(?:about|on))\b",
                     re.I)
_DETAIL = re.compile(
    r"\b(?:(?:more |some )?details? (?:about|on|of|for)|tell me more about|more about|"
    r"more on|expand on|what happened (?:with|to|at|on)|read me|"
    r"(?:more |some )?info(?:rmation)? (?:about|on|regarding)|"
    r"(?:the )?(?:full|whole) (?:article|story|report) (?:about|on|for)|"
    r"(?:read|get|open) (?:me )?the article (?:about|on|for))\s+(?P<topic>.+)", re.I)
# Mowca offering more on the item it just talked about: "Would you like the full article?"
_OFFERED_MORE = re.compile(r"\b(full (?:article|story|report)|the article|more details?|"
                           r"hear more|read (?:you )?(?:more|it|the rest)|know more)\b", re.I)
_YES = re.compile(r"^\W*(yes|yeah|yep|sure|please|go on|go ahead|ok|okay|more)\b", re.I)
_MORE = re.compile(r"\b(more (?:\w+ )?(?:news|headlines|stories)|what else|"
                   r"anything else)\b", re.I)
_ORDINAL = {"first": 0, "1st": 0, "second": 1, "2nd": 1, "third": 2, "3rd": 2,
            "fourth": 3, "4th": 3, "fifth": 4, "last": -1}
_STOP = {
    "the", "a", "an", "and", "or", "of", "in", "on", "at", "to", "for", "from", "by", "with",
    "about", "into", "over", "after", "before", "is", "was", "were", "are", "be", "been",
    "did", "does", "do", "has", "have", "had", "will", "would", "could", "can", "there",
    "that", "this", "these", "those", "what", "when", "where", "which", "who", "how", "why",
    "any", "anything", "some", "news", "cork", "corkbeo", "beo", "local", "story", "stories",
    "headline", "headlines", "item", "article", "tell", "me", "more", "detail", "details",
    "please", "you", "your", "my", "we", "our", "it", "its", "they", "them", "happen",
    "happened", "happening", "reported", "report", "heard", "hear", "remember", "regarding",
    "say", "said", "know", "there's", "what's", "today", "yesterday", "week", "weekend",
    "month", "ago", "last", "next", "one", "ones", "again", "just", "recent",
    "recently", "latest", "new", "city", "county", "town", "ireland", "irish", "mowca",
    "him", "her", "his", "she", "he", "time", "times", "lot", "get", "got",
    "like", "find", "look", "check", "search", "archive",
    # the window, not the topic: "in the past few days"
    "past", "few", "couple", "days", "weeks", "months", "year", "years", "coming", "since",
    "tonight", "morning", "evening", "afternoon", "earlier", "lately",
    # regions and outlets: they choose where to look, not what
    "world", "europe", "european", "international", "global", "national", "abroad",
    "foreign", "examiner", "outlet", "paper", "papers", "newspaper", "media",
}
_GENERIC_PLACE = {"cork", "city", "county", "ireland", "munster", "centre", "center", "north",
                  "south", "east", "west", "northside", "southside", "the", "europe",
                  "world", "uk", "us", "usa"}
_STREET = {"road", "street", "avenue", "lane", "quay", "hill", "park", "square", "bridge",
           "place", "terrace", "drive", "way", "estate", "station", "hospital", "school"}


def words(text: str) -> list[str]:
    """The words of a question that say what it is about."""
    out = []
    for token in re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", text):
        w = token.lower().removesuffix("'s")
        short = len(w) == 2 and token.isupper()          # GP, TD, UK: a word, not filler
        if (len(w) > 2 or short) and w not in _STOP and w not in _DAYS and w not in _MONTHS \
                and not w.isdigit() and w not in out:
            out.append(w)
    return out


def stem(w: str) -> str:
    """ "passing" ~ "pass", "floods" ~ "flooding": a common ending off, 5 letters kept."""
    for ending in ("ing", "ed", "es", "s"):
        if w.endswith(ending) and len(w) - len(ending) >= 3 and not w.endswith("ss"):
            w = w[:-len(ending)]
            break
    return w[:5]


def _stems(text: str) -> set[str]:
    return {stem(w) for w in words(text)}


def _echoes(topic: str, reply: str) -> bool:
    """Every word of the topic (but the small ones) is in the reply."""
    stems = _stems(topic)
    return bool(stems) and stems <= _stems(reply)


def _text(it: Item) -> str:
    return " ".join((it.title, it.description, it.gist, it.places, it.tags, it.summary))


def distinct(items: list[Item]) -> list[Item]:
    """One item per story: CorkBeo ran two live articles on one bus collision
     and "the second one" then meant the duplicate, not what Mowca had said."""
    kept: list[tuple[Item, set[str]]] = []
    for it in items:
        stems = _stems(f"{it.title} {it.gist}")
        if any(other.event_start == it.event_start and stems and seen
               and len(stems & seen) >= 0.5 * min(len(stems), len(seen))
               for other, seen in kept):
            continue
        kept.append((it, stems))
    return [it for it, _ in kept]


def in_place(it: Item, region: str) -> bool:
    """Is the item about that region? cork: filed under Cork, or Cork among its places
    or in its headline (the Examiner's "wind warning for Cork and Kerry"); ireland: Cork
    or Irish news, or Ireland among its places; europe, world: anything."""
    named = f"{it.places} {it.title}".lower()
    if region == "cork":
        return it.scope == "cork" or bool(re.search(r"\bcork\b", named))
    if region == "ireland":
        return it.scope in ("cork", "ireland") or bool(re.search(r"\b(ireland|irish)\b",
                                                                 named))
    return region in ("", "europe", "world") or it.scope == region


# ----------------------------------------------------------------- the desk ----


class NewsDesk:
    """The archive, the background reading and indexing, and this session's
    conversation about it."""

    def __init__(self, ext, archive: Archive, index: Indexer | None,
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        self.ext, self.archive, self._index = ext, archive, index
        self._clock, self._log = clock, log
        self.sources = {s.id: s for s in news_sources(ext)}
        self.known = {s.id: s for s in news_sources(ext, switched_off=True)}  # for credits
        self.told: list[int] = []                     # item ids, in the order told
        self.batch: list[int] = []                    # the last few told: "the second one"
        self.last_item: int | None = None             # the item whose details were told
        self._shown: set[int] = set()                 # this listing so far: what "more" skips
        self._places: tuple[int, list[set[str]]] = (-1, [])
        self._listing: tuple | None = None            # what "more" continues
        self._bodies: dict[int, str] = {}             # articles read this session
        self._due: dict[str, float] = {}
        self._wake = asyncio.Event()
        self._tasks: set[asyncio.Task] = set()

    # -- reading and indexing (background) ------------------------------------
    async def refresh(self, only: str = "") -> int:
        new = 0
        for src in self.sources.values():
            if only and src.id != only:
                continue
            for feed in src.feeds:
                try:
                    xml, _ = await self.ext.aget_text(src.id, feed)
                    items = parse_feed(xml, feed, src)
                except Unavailable as exc:
                    self._log(f"newsarchive: {src.id}.{feed}: {exc}")
                    continue
                except ET.ParseError as exc:
                    self._log(f"newsarchive: {src.id}.{feed}: not RSS or Atom ({exc})")
                    continue
                new += len(self.archive.add(items, self._clock()))
        if new:
            self._log(f"newsarchive: {new} new item(s); {self.archive.count()} in the archive")
            self._wake.set()
        return new

    async def run(self) -> None:
        indexing = asyncio.create_task(self._index_loop())
        self._tasks.add(indexing)
        while True:
            now = self._clock()
            for src in self.sources.values():
                if now < self._due.get(src.id, 0.0):
                    continue
                self._due[src.id] = now + src.refresh_s
                try:
                    await self.refresh(src.id)
                except Exception as exc:  # a bad day on one site must not stop the others
                    self._log(f"newsarchive: {src.id}: refresh error "
                              f"({type(exc).__name__}: {exc})")
            with contextlib.suppress(Exception):
                dropped = self.archive.compact(self._clock())
                if dropped:
                    self._log(f"newsarchive: {dropped} older summary/gist field(s) let go")
            await asyncio.sleep(60)

    async def _index_loop(self) -> None:
        self._wake.set()                 # index what an earlier run left
        while True:
            await self._wake.wait()
            self._wake.clear()
            if self._index is None:
                continue
            while True:
                batch = self.archive.to_enrich(10)
                if not batch:
                    break
                for item in batch:
                    if not await self.index_one(item):
                        break                    # the indexer is down: try next round
                else:
                    continue
                break

    async def index_one(self, item: Item, body: str | None = None) -> bool:
        """Index one item (reading its article first when it is fresh Cork news from a
        source free to read). False when the indexer could not be reached."""
        src = self.sources.get(item.source)
        if body is None and item.scope == "cork" and item.path and src and src.background \
                and self._clock() - item.published < FETCH_BODY_HOURS * 3600:
            body = await self._read_article(item, polite=True)
        try:
            reply = await self._index([{"role": "user", "content": index_prompt(
                item, body or "", src.title if src else item.source)}])
        except (OSError, TimeoutError) as exc:
            self._log(f"newsarchive: indexer not reachable ({exc}); will retry")
            return False
        try:
            fields = check_index(reply, item, bool(body))
        except (ValueError, TypeError) as exc:
            self.archive.failed(item.id)
            self._log(f"newsarchive: #{item.id} not indexed ({exc})")
            return True
        self.archive.enriched(item.id, fields)
        self._log(f"newsarchive: #{item.id} indexed — {fields['gist'][:80]} | "
                  f"{fields['tags'][:50]} | when {fields['event_start'] or '-'} | "
                  f"importance {fields['importance']}{' | summary' if fields['summary'] else ''}")
        return True

    async def _read_article(self, item: Item, polite: bool) -> str:
        if item.id in self._bodies:
            return self._bodies[item.id]
        src = self.sources.get(item.source)
        if src is None or not src.read_articles or (polite and not src.background):
            return ""
        path = item.path or article_path(item.link, src.article_host)  # read before allowed
        if not path:
            return ""
        try:
            page, _ = await self.ext.aget_text(src.id, "article", fallback=False, cache=False,
                                               polite=polite, path=path)
        except Unavailable:
            return ""
        body = parse_article(page)
        if body:
            self._bodies[item.id] = body
            while len(self._bodies) > 30:
                self._bodies.pop(next(iter(self._bodies)))
        return body

    def reset(self) -> None:
        """The session ended: the next person starts from the top stories again."""
        self.told.clear()
        self.batch.clear()
        self.last_item = None
        self._shown.clear()
        self._listing = None

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # -- what to say ---------------------------------------------------------------
    def _today(self) -> date:
        return datetime.fromtimestamp(self._clock()).date()

    def credit(self, it: Item) -> str:
        """The outlet, for when they ask where a story is from: "CorkBeo", "the Irish Examiner"."""
        src = self.known.get(it.source)
        return src.attribution if src else (it.source or "the news")

    def describe(self, it: Item, detail: str) -> str:
        """One item for a note. detail: "full" | "headline" | "mention"."""
        today = self._today()
        reported = datetime.fromtimestamp(it.published).date()
        text = f'"{it.title}"'
        more = ""
        if detail in ("full", "headline"):
            more = (it.summary or it.gist or it.description) if detail == "full" \
                else (it.gist or it.description)
        if more and reported < today:
            more = as_of(more, reported, today)
        text += f" — {more.rstrip('.')}" if more else ""
        if it.places and detail != "full":
            text += f" (places: {it.places})"
        if it.event_start:
            start = date.fromisoformat(it.event_start)
            end = date.fromisoformat(it.event_end) if it.event_end else None
            span = (f"from {day(start, today)} to {day(end, today)}" if end
                    else day(start, today))
            verb = "happened" if (end or start) < today else \
                "is happening" if start <= today else "happens"
            text += f". When: {verb} {span}"
            if it.event_when and detail != "mention":
                text += f" — {it.event_when}"
        return text + f". Reported {day(reported, today)} by {self.credit(it)}."

    def _tier(self, it: Item) -> str:
        age = (self._today() - datetime.fromtimestamp(it.published).date()).days
        return "full" if age <= DETAIL_DAYS else "headline" if age <= HEADLINE_DAYS \
            else "mention"

    def _told(self, items: list[Item]) -> None:
        self.batch = [it.id for it in items]
        self.told += [i for i in self.batch if i not in self.told]
        from mowca import headlines
        headlines.LAST_TOLD[0] = NAME

    def _not_read(self) -> str:
        if self.archive.count():
            return ""
        return (" (Mowca has not read any yet: the sources could not be reached, or it has "
                "only just started)")

    def listing(self, region: str, first: date, last: date, label: str, more: bool = False,
                source: str = "", traffic: bool = False, feed: str = "") -> str:
        """Headlines published in [first, last]: of a region ("" = all), a source, or
        Cork's traffic and commuter news."""
        scopes = (region,) if region and region != "cork" else REGIONS
        items = self.archive.published_between(_ts(first), _ts(last + timedelta(1)), scopes,
                                               commuter=True if traffic else None,
                                               source=source, feed=feed)
        if feed:                                   # a named feed: its newest first
            items.sort(key=lambda it: -it.published)
        if region == "cork" or traffic:
            items = [it for it in items if in_place(it, "cork")]
        src = self.sources.get(source)
        what = ("Cork traffic and commuter news" if traffic
                else self.feed_title(source, feed) if src and feed
                else self.feed_title(source) if src and not region
                else f"{src.title}, {REGION_NEWS[region]}" if src
                else REGION_NEWS.get(region, "News"))
        pacer.settle()                    # stories of a bulletin cut short are still to tell
        if not more:
            self._shown = set()
        fresh = [it for it in distinct(items) if it.id not in self._shown]
        if not items:
            return (f"[{what}, {label}: nothing in Mowca's news archive{self._not_read()}. "
                    f"Say so plainly; do not make up any news.]")
        if not fresh:
            return f"[{what}, {label}: no more — you have told them all. Say so briefly.]"
        tier = self._tier(fresh[0])
        n = {"full": BATCH, "headline": 5, "mention": 8}[tier]
        batch = fresh[:n]
        self._told(batch)
        self._shown |= {it.id for it in batch}
        self._listing = (region, first, last, label, source, traffic, feed)
        pacer.PENDING[0] = lambda k: self._shown.difference_update(it.id for it in batch[k:])
        lines = " ".join(f"{i}) {self.describe(it, self._tier(it))}"
                         for i, it in enumerate(batch, 1))
        how = {"full": "the gist of each, not every detail",
               "headline": "a few words each are enough",
               "mention": "these are only mentions from Mowca's archive: name them with "
                          "their dates, and offer to look up the details of one"}[tier]
        question = f"Are you interested in more {re.sub(r'^(World|News)', lambda m: m.group(1).lower(), what)}?"  # noqa: E501
        ask = f' Then ask exactly: "{question}"' if len(fresh) > len(batch) else \
            " Do not offer more: that is all."
        pacer.TITLE[0] = what
        return (f"[{what}, {label}, {'more, ' if more else ''}most important first: {lines} "
                f"{pacer.opening(len(fresh), more)} {LIST_FORMAT} — {how}. {NO_SOURCE}.{ask} "
                f"(in the language you are replying in)]")

    def event_about(self, topic: str, said: str) -> str:
        """A particular event asked about: the archive's items on it — or, when it has none,
        leave the LLM free to say what it knows, as general knowledge, or offer to look it
        up — never the coming week's listing instead."""
        items = distinct(self.found(topic, limit=5)) or distinct(self.found(said, limit=5))
        if not items:
            return (f"[What's on in Cork: Mowca's news archive has nothing about \"{topic}\". "
                    f"Say so in a few words; then, if you know it as general knowledge (what it "
                    f"is, when it usually happens), say that — saying this year's dates may "
                    f"differ — or offer to look it up. Never list other events instead.]")
        self._told(items)
        lines = " ".join(f"{i}) {self.describe(it, 'headline')}"
                         for i, it in enumerate(items, 1))
        return (f"[What's on in Cork — the news archive on \"{topic}\": {lines} Answer about "
                f"it from these, with the days as given here (never work dates out yourself). "
                f"{NO_SOURCE}. If none is about it, say the archive has nothing on it; then, if "
                f"you know it as general knowledge (what it is, when it usually happens), say "
                f"that — this year's dates may differ — or offer to look it up.]")

    def events(self, first: date, last: date, label: str) -> str:
        items = [it for it in self.archive.events_between(first, last)
                 if in_place(it, "cork")]
        if not items:
            return (f"[What's on in Cork, {label}: no events with that date in Mowca's news "
                    f"archive{self._not_read()}. Say so; do not invent any.]")
        batch = distinct(items)[:6]
        self._told(batch)
        lines = " ".join(f"{i}) {self.describe(it, 'headline')}"
                         for i, it in enumerate(batch, 1))
        pacer.TITLE[0] = "What's on"
        return (f"[What's on in Cork, {label}, soonest first: {lines} "
                f"{pacer.opening(len(distinct(items)))} {LIST_FORMAT} — briefly, with the days "
                f"as given here (never work dates out yourself). {NO_SOURCE}.]")

    def found(self, text: str, first: date | None = None, last: date | None = None,
              region: str = "", source: str = "", limit: int = 5,
              feed: str = "") -> list[Item]:
        """Archive items about what the question names, best first."""
        wanted = words(self._unnamed(text))
        if not wanted:
            return []
        hits = self.archive.search(wanted, _ts(first) if first else None,
                                   _ts(last + timedelta(1)) if last else None)
        stems = {stem(w) for w in wanted}
        needed = 1 if len(stems) <= 2 else 2
        scored = []
        for rank, it in enumerate(hits):
            if (region and not in_place(it, region)) or (source and it.source != source) \
                    or (feed and it.feed != feed):
                continue
            common = len(stems & _stems(_text(it)))
            if common >= needed:
                scored.append((-common, rank, it))
        return [it for *_, it in sorted(scored, key=lambda s: (s[0], s[1]))][:limit]

    def search_note(self, text: str, first: date | None = None, last: date | None = None,
                    label: str = "", region: str = "", source: str = "", feed: str = "") -> str:
        items = distinct(self.found(text, first, last, region, source, feed=feed))
        since = self.archive.since()
        kept = (f"kept since {datetime.fromtimestamp(since):%-d %b %Y}" if since
                else "empty so far")
        topic = " ".join(words(self._unnamed(text))) or text
        where = (f", {self.feed_label(source, feed)}" if feed else "") + \
            (f", {REGION_NEWS[region].replace(' news', '')}" if region else "") + \
            (f", {label}" if label else "")
        if not items:
            return (f"[News archive ({kept}): nothing about \"{topic}\"{where}. Say Mowca's "
                    f"news archive has nothing on it; do not guess.]")
        self._told(items)
        lines = " ".join(f"{i}) {self.describe(it, self._tier(it))}"
                         for i, it in enumerate(items, 1))
        return (f"[News archive ({kept}), items about \"{topic}\"{where}: {lines} Answer "
                f"from these only, with the dates as given here — never work dates out "
                f"yourself. {NO_SOURCE}. If the question is not about news at all, answer it "
                f"from your own knowledge instead. If none is what they mean, say "
                f"the archive has nothing on it. Offer more detail if they want.]")

    def pick(self, topic: str) -> Item | None:
        """The item "the K-pop one" / "the second one" means: just told first, then the
        whole archive."""
        low = topic.lower()
        for word, index in _ORDINAL.items():
            if re.search(rf"\b{word}\b", low) and self.batch:
                try:
                    return self.archive.get(self.batch[index])
                except IndexError:
                    return None
        stems = _stems(topic)
        if not stems:
            return None
        needed = 1 if len(stems) <= 2 else 2
        best, best_score = None, 0.0
        for item_id in self.told:
            it = self.archive.get(item_id)
            if it is None:
                continue
            common = len(stems & _stems(_text(it)))
            if common >= needed and common + 0.5 > best_score:
                best, best_score = it, common + 0.5
        if best is not None:
            return best
        hits = self.found(topic, limit=1)
        return hits[0] if hits else None

    async def detail(self, it: Item, fetch: bool = False) -> str:
        """The article behind an item: the stored summary while fresh, else the page,
        read now (no crawl-delay wait: the person is waiting) — free sources only."""
        from mowca import headlines

        self.last_item = it.id                     # "yes" to "the full article?" means it
        headlines.LAST_TOLD[0] = NAME
        body = ""
        if fetch or not (it.summary and self._tier(it) == "full"):
            body = await self._read_article(it, polite=False)
        return body[:DETAIL_CHARS] if body else it.summary

    def detail_note(self, it: Item | None, text: str, topic: str) -> str:
        if it is None:
            return (f"[News archive: no item about \"{topic}\". Say so; do not make anything "
                    f"up.]")
        about = self.describe(it, "headline")
        src = self.known.get(it.source)
        if text:
            return (f"[News article ({self.credit(it)}) — more detail on {about} The "
                    f"article: {text} Tell them the details in four to six spoken sentences, "
                    f"keeping to these facts, with the dates as given here. {NO_SOURCE}.]")
        why = (f"{src.title}'s articles are for subscribers, so Mowca has only what the "
               f"feed gives" if src and src.paywall else
               f"Mowca does not read {src.title}'s article pages, only its feed" if src and
               not src.read_articles else "the article could not be read right now")
        return (f"[News archive ({self.credit(it)}) — more detail on {about} {why}: tell "
                f"them what is known here, and say so.]")

    # -- the greeting (the announcer's interface; greeting only) ------------------
    def unannounced(self, now: float) -> list[tuple[str, str]]:
        """The most important new news: one item, two when both matter. Cork news from
        "ordinary" up (3); Irish and world news only when notable (4)."""
        items = distinct([it for it in self.archive.for_greeting(now)
                          if it.importance >= (3 if it.scope == "cork" else 4)])
        if not items:
            return []
        picked = [items[0]] + [it for it in items[1:2] if it.importance >= 4]
        today = self._today()
        out = []
        for it in picked:
            line = (it.gist or it.title).rstrip(".")
            if it.event_start:
                line += f" ({day(date.fromisoformat(it.event_start), today)})"
            out.append((f"newsarchive/{it.id}", f"{line} — {self.credit(it)}"))
        return out

    def mark_announced(self, keys: list[str]) -> None:
        """Told with a greeting: those, and the less important news of the same hours,
        are not greeting news any more."""
        if not any(k.startswith("newsarchive/") for k in keys):
            return
        self.archive.greeted([it.id for it in self.archive.for_greeting(self._clock())])

    # -- which question it is ------------------------------------------------------
    def _unnamed(self, said: str) -> str:
        """The question without the outlets' and feeds' names ("Irish Examiner" is not
        Irish; "special report" is the feed, not the topic)."""
        for src in self.sources.values():
            names = [*src.spoken, src.title.lower()]
            names += [n for ns in (src.feed_names or {}).values() for n in ns]
            for name in sorted(names, key=len, reverse=True):
                said = re.sub(rf"\b{re.escape(name)}\b", " ", said, flags=re.I)
        return said

    def named_feed(self, said: str) -> tuple[str, str]:
        """(source, feed) when the question names a feed ("special reports"), else ("", "")."""
        low = said.lower()
        for src in self.sources.values():
            for feed, names in (src.feed_names or {}).items():
                if any(re.search(rf"\b{re.escape(n)}\b", low) for n in names):
                    return src.id, feed
        return "", ""

    def feed_title(self, source: str, feed: str = "") -> str:
        """ "RTÉ News", "RTÉ Munster news", "RTÉ business news", "CorkBeo news",
        "Irish Examiner special reports"."""
        src = self.sources.get(source)
        title = src.title if src else source
        if not feed:
            return title if title.lower().endswith("news") else f"{title} news"
        base = title.removesuffix(" News")
        name = self.feed_label(source, feed)
        if "news" in name or "report" in name:
            return f"{base} {name}"
        return f"{base} {name[0].upper() + name[1:]} news"

    def feed_label(self, source: str, feed: str) -> str:
        src = self.sources.get(source)
        names = (src.feed_names or {}).get(feed, []) if src else []
        return next((n for n in names if n.endswith("s")), names[0] if names else feed)

    def named_source(self, said: str) -> str:
        low = said.lower()
        for src in self.sources.values():
            if any(re.search(rf"\b{re.escape(n)}\b", low) for n in (*src.spoken,
                                                                     src.title.lower())):
                return src.id
        return ""

    @staticmethod
    def region(said: str) -> str:
        if CORK.search(said):
            return "cork"
        for name, pattern in _REGION_WORDS:
            if pattern.search(said):
                return name
        return ""

    def names_a_place(self, said: str) -> bool:
        """A question naming a place the archive knows ("the flats on Noonan Road"):
        news even without "Cork" — the LLM answered "I don't have information"
        instead of searching."""
        if "?" not in said and not re.match(r"\W*(what|when|is|are|was|were|any|did|how|"
                                            r"tell|why|where)\b", said, re.I):
            return False
        count = self.archive.count()
        if self._places[0] != count:
            self._places = (count, [set(words(p)) - _GENERIC_PLACE
                                    for p in self.archive.places()])
        said_words = set(words(said))
        return any(ws and ws <= said_words and ws - _STREET for ws in self._places[1])

    def intent(self, said: str, previous_assistant: str | None) -> tuple[str, str] | None:
        """("detail" | "traffic" | "events" | "search" | "news" | "more", topic)."""
        from mowca import headlines

        source = self.named_source(said) or self.named_feed(said)[0]
        region = self.region(self._unnamed(said))
        from mowca.deep import SPARK

        ours = headlines.LAST_TOLD[0] == NAME and bool(self.told)
        newsy = bool(source or region or _IN_THE_NEWS.search(said))
        # after the Spark's answer, a place is not the news: "tell me more about Ireland
        # specifically" about the best months to climb read a Dublin school story, and the
        # "yes" after it its full article — a source or "the news" still is
        spark = headlines.LAST_TOLD[0] == SPARK and not (source or _IN_THE_NEWS.search(said))
        m = _DETAIL.search(said)
        # "tell me more about that plotting for world domination", after Mowca's joke that
        # it was plotting world domination: its own words, not the news — "world" was read
        # as world news and "domination" found the Domino maternity scheme;
        # unless that reply was the news, or the news is asked for
        if m and not ours and not (source or _IN_THE_NEWS.search(said)) and \
                previous_assistant and _echoes(m.group("topic"), previous_assistant):
            return None
        # "tell me more about your face", the news told a few minutes before: Mowca's own
        # face — "face" found "Pike may face execution" and read a murder
        if m and re.match(r"(?:your|yours|yourself|you)\b", m.group("topic"), re.I) \
                and not (source or _IN_THE_NEWS.search(said)):
            return None
        if m and (newsy or ours) and not spark:
            topic = m.group("topic").strip(" ?.!")
            # "tell me more about the sunfish" after the news: not ours unless an item fits
            if newsy or self.pick(topic) is not None:
                return "detail", topic
        # "yes" to "Would you like the full article?": that item's article, read now — the
        # LLM had called news_detail with a made-up id and read out another story
        if self.last_item is not None and headlines.LAST_TOLD[0] == NAME \
                and previous_assistant and _OFFERED_MORE.search(previous_assistant) \
                and len(said.split()) <= 6 and _YES.search(said):
            return "full", ""
        if _TRAFFIC.search(said) and not _NOT_ROADS.search(said):
            return "traffic", ""
        if _EVENTS.search(said) and not _NOT_EVENTS.search(said) and (
                region == "cork" or re.search(r"what'?s on\b", said, re.I)):
            # a particular event: searched for — "the upcoming October jazz festival in Cork"
            # got the coming week's listing, none of it jazz
            topic = [w for w in words(self._unnamed(said)) if w.lower() not in _EVENT_WORDS
                     and w.lower() not in _MONTHS]
            return "events", " ".join(topic)
        if _SEARCH.search(said) and words(self._unnamed(said)) and newsy:
            return "search", said
        # a place named with a news cue ("what happened in Mallow?", "anything about floods
        # in Clonakilty?") — not any question naming a place: "Who's the president of
        # Poland?" got the archive's Polish items and "answer from these only"
        if not region and not source and self.names_a_place(said) \
                and (_SEARCH.search(said) or _NEWSY.search(said)):
            return "search", said
        if newsy and (_NEWSY.search(said) or len(said.split()) <= 4):
            if words(self._unnamed(said)) and re.search(r"\b(about|on|regarding)\b", said,
                                                       re.I):
                return "search", said
            return ("more", "") if _MORE.search(said) and ours else ("news", "")
        if ours and previous_assistant and "interested in more" in previous_assistant.lower() \
                and len(said.split()) <= 6 and _YES.search(said):
            return "more", ""
        if ours and _MORE.search(said) and previous_assistant \
                and "news" in previous_assistant.lower():
            return "more", ""
        return None


# ------------------------------------------------------------------ greeting ----


def greeting_addendum(lines: list[str], about: str = "") -> str:
    return (" Right after the greeting, add ONE short sentence with the most important "
            "news: " + "; ".join(lines) + ". Nothing more about it unless they ask.")


# --------------------------------------------------------------------- tools ----


def tools(desk: NewsDesk) -> list:
    from mowca.tools import Tool

    def regions(s: NewsSource) -> str:
        return ", ".join(sorted({s.region, *(s.feed_regions or {}).values(),
                                 *(s.path_regions or {}).values()}))

    outlets = "; ".join(f"{s.title}: {regions(s)}" for s in desk.sources.values())

    def search(query: str, place: str = "", from_date: str = "", to_date: str = "") -> str:
        today = desk._today()
        first = last = None
        with contextlib.suppress(ValueError):
            first = date.fromisoformat(from_date[:10]) if from_date else None
        with contextlib.suppress(ValueError):
            last = date.fromisoformat(to_date[:10]) if to_date else None
        region = desk.region(place) if place else ""
        items = distinct(desk.found(f"{query} {place if not region else ''}", first, last,
                                    region, limit=6))
        since = desk.archive.since()
        if not items:
            return (f"nothing about {query!r} in the news archive (kept since "
                    f"{datetime.fromtimestamp(since):%-d %b %Y})" if since else
                    "the news archive is empty so far") + "; say so, invent nothing"
        desk._told(items)
        lines = [desk.describe(it, desk._tier(it)) for it in items]
        return (f"today is {today:%a %-d %b %Y}. " + " | ".join(lines)
                + f" — use the dates as given. {NO_SOURCE}")

    async def detail(about: str) -> str:
        it = desk.pick(about)        # by its words: an id the LLM made up read out another story
        if it is None:
            return f"no news item about {about!r} among those told or in the archive; say so"
        text = await desk.detail(it, fetch=True)
        src = desk.known.get(it.source)
        missing = (" Only the feed's summary: the article is for subscribers." if src and
                   src.paywall else " Only the feed's summary: Mowca does not read this "
                   "outlet's article pages." if src and not src.read_articles else
                   " The article can't be read right now.")
        return (desk.describe(it, "headline") + (f" The article: {text}" if text else missing)
                + f" — {NO_SOURCE}")

    return [
        Tool("news_search", "Search Mowca's news archive, kept for good (" + outlets + "): "
             "what happened or will happen, where and when — incidents, accidents, floods, "
             "closures, traffic, politics, events, gigs. Use it for any question about past "
             "or upcoming news.",
             {"query": {"type": "string", "description": "what it is about: a few words, "
                                                         "e.g. 'bus accident'"},
              "place": {"type": "string", "description": "where, if said: Cork, Ireland, "
                                                         "Europe, a town or street"},
              "from_date": {"type": "string", "description": "YYYY-MM-DD, optional"},
              "to_date": {"type": "string", "description": "YYYY-MM-DD, optional"}},
             ["query"], search),
        Tool("news_detail", "More on one news item already told or found: the article, read "
             "now where the outlet allows it.",
             {"about": {"type": "string", "description": "words from its headline, e.g. "
                                                         "'biomethane facility Mitchelstown'"}},
             ["about"], detail),
    ]


# ------------------------------------------------------------------ the rules ----

try:
    from mowca.inject import ContextInjector

    class NewsInjector(ContextInjector):
        """News by region or outlet, what's on, traffic, the archive, an item's detail."""

        marks = ("[Cork news", "[Irish news", "[European news", "[World news", "[News",
                 "[What's on in Cork", "[Cork traffic")

        def __init__(self, desk: NewsDesk, log: Callable[[str], None] | None = None):
            super().__init__()
            self._desk, self._log = desk, log
            self.marks = self.marks + tuple(f"[{s.title}" for s in desk.sources.values())

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp

            said = unstamp(text).split("\n")[0]
            from mowca.glyphs import wants_picture
            from mowca.introspect import asks_sources
            if asks_sources(said) or wants_picture(said):   # "emoji for ireland": glyphs
                return None                       # about Mowca's sources: introspect.py
            previous = next((m.get("content") for m in reversed(messages[:-1])
                             if m.get("role") == "assistant"), None)
            d = self._desk
            found = d.intent(said, previous if isinstance(previous, str) else None)
            if found is None:
                return None
            kind, topic = found
            today = d._today()
            feed_source, feed = d.named_feed(said)
            source = d.named_source(said) or feed_source
            region = d.region(d._unnamed(said))
            recent = (today - timedelta(1), today, "today and yesterday")
            if feed:                                  # a named feed: all of it, newest first
                recent = (date(2000, 1, 1), today, "the latest")
            if kind == "detail":
                it = d.pick(topic)
                note = d.detail_note(it, await d.detail(it) if it else "", topic)
            elif kind == "full":
                it = d.archive.get(d.last_item) if d.last_item is not None else None
                note = d.detail_note(it, await d.detail(it, fetch=True) if it else "",
                                     "the story just mentioned")
            elif kind == "traffic":
                note = d.listing("cork", *(window(said, today) or recent), traffic=True)
            elif kind == "events" and topic:
                note = d.event_about(topic, said)
            elif kind == "events":
                first, last, label = window(said, today, future=True) or (
                    today, today + timedelta(7), "the coming week")
                note = d.events(first, last, label)
            elif kind == "search":
                span = window(said, today) or (None, None, "")
                note = d.search_note(said, *span, region=region, source=source, feed=feed)
            elif kind == "more" and d._listing:
                region, first, last, label, source, traffic, feed = d._listing
                note = d.listing(region, first, last, label, True, source, traffic, feed)
            else:
                note = d.listing(region, *(window(said, today) or recent), source=source,
                                 feed=feed)
            if self._log:
                self._log(f"newsarchive: {kind}{' ' + repr(topic[:60]) if topic else ''} — "
                          f"{note[:140]}")
            return note
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    NewsInjector = None  # type: ignore[assignment,misc]
