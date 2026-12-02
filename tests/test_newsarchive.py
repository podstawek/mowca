"""The news archive (mowca/newsarchive.py): several outlets' RSS and Atom feeds, kept
for good — feeds, regions, the archive and its upgrade, dates, the conversation, the
greeting and the tools, with a fixed clock and fake fetches."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import date, datetime, timedelta

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import external, headlines
from mowca import newsarchive as na

NOW = datetime(2026, 10, 2, 12, 0).timestamp()            # Friday 2 October 2026, noon
TODAY = date(2026, 10, 2)
STAMP = "[Friday 2 October 2026, 12:00 IST (UTC+01:00)] "


def rss(items: str, title: str = "Cork Beo - News") -> str:
    return (f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0" '
            f'xmlns:media="http://search.yahoo.com/mrss/"><channel><title>{title}</title>'
            f"{items}</channel></rss>")


def item(title, path, when, desc="", keyword="News"):
    link = f"https://www.corkbeo.ie/{path}"
    return (f"<item><title>{title}</title><link>{link}</link><guid>{link}</guid>"
            f"<description>{desc}</description><pubDate>{when}</pubDate>"
            f"<category>News</category><media:keywords>{keyword}</media:keywords></item>")


def atom(entries: str) -> str:
    return ('<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom">'
            "<id>https://www.irishexaminer.com/</id><title>IrishExaminer.com</title>"
            f"<updated>Fri, 02 Oct 2026 13:39:26 +0100</updated>{entries}</feed>")


def entry(title, section, aid, when, summary):
    link = f"https://www.irishexaminer.com/{section}/arid-{aid}.html"
    return (f"<entry><id>{link}</id><title>{title}</title><published>{when}</published>"
            f"<updated>{when}</updated><link href=\"{link}\" rel=\"alternate\"/>"
            f"<summary>{summary}</summary><content>{summary}</content>"
            f'<category term="ie-main"/><link href="https://www.irishexaminer.com/x.jpg" '
            f'rel="enclosure" type="image/jpeg"/></entry>')


NEWS = rss(
    item("LIVE: bus hits pedestrian on main Cork road at morning rush hour",
         "news/local-news/live-bus-hits-pedestrian-main-34705061",
         "Fri, 2 Oct 2026 10:27:16 +0000", "Lower Glanmire Road - serious traffic disruption",
         "Traffic")
    + item("Bus hits pedestrian on main Cork road at rush hour",
           "news/local-news/live-bus-hits-pedestrian-main-34705058",
           "Fri, 2 Oct 2026 10:20:00 +0000", "Lower Glanmire Road - traffic disruption",
           "Traffic")
    + item("Westlife contact family of mum injured after concert",
           "news/world-news/westlife-contact-family-mum-who-34705993",
           "Fri, 2 Oct 2026 09:11:52 +0000", "A crash after a concert")
    + item("Flooding closes Main Street after heavy rain",
           "news/local-news/flooding-closes-douglas-street-34000001",
           "Mon, 3 Aug 2026 08:00:00 +0000", "Homes and shops hit on Main Street")
    + item("Council plans new cycle lane for Western Road",
           "news/local-news/council-cycle-lane-western-road-34600001",
           "Sun, 27 Sep 2026 08:00:00 +0000", "Consultation opens next month"))
CULTURE = rss(
    item("Big K-pop tribute concert coming to Cork city this month",
         "culture/whats-on-news/k-pop-tribute-concert-coming-34702352",
         "Thu, 1 Oct 2026 13:29:09 +0000", "For all ages - launching a global tour here",
         "Things To Do In Cork")
    + item("Cork duo Wasps vs Humans launch new album in Crane Lane this Saturday",
           "culture/music-nightlife/cork-duo-wasps-vs-humans-34699057",
           "Thu, 1 Oct 2026 07:25:14 +0000", "Punk influenced - free gig", "Cork Loves"),
    "Cork Beo - Culture")
EMPTY = rss("", "Cork Beo - Commuter")
IE_IRELAND = atom(
    entry("Fundraiser launched for funeral of woman who died after Dublin balcony fall",
          "news", "41918650", "2026-10-02T10:30:00+01:00",
          "Kathleen Carey's family had buried her sister two weeks earlier")
    + entry("Status yellow wind warning for Cork and Kerry", "news", "41918700",
            "2026-10-02T09:00:00+01:00", "Met Éireann warns of gusts of up to 100km/h"))
IE_WORLD = atom(entry("Protesters demand Indian polling chief resign", "world", "41918887",
                      "2026-10-02T12:51:00+01:00", "Hundreds protested in Mumbai"))
IE_REPORTS = rss('<item><title>Traffic flow hindering Bus Éireann plans in Cork City</title>'
                 '<link>https://www.irishexaminer.com/news/spotlight/arid-41368606.html</link>'
                 '<guid isPermaLink="false">https://www.irishexaminer.com/news/spotlight/'
                 'arid-41368606.html</guid><pubDate>Mon, 8 Apr 2024 01:00:00 +0100</pubDate>'
                 '<description>Choices are made to inconvenience as few as possible'
                 '</description><category>ie-main</category></item>', "Special reports")
ARTICLE = ('<html><head><script type="application/ld+json">{"@type":"NewsArticle",'
           '"headline":"x","articleBody":"A tribute show comes to Cork City Hall on Monday, '
           'October 26 at 6pm. Tickets from 25 euro."}</script></head></html>')

INDEX = {   # what the fake indexer answers, by a word of the headline
    "pedestrian": {"gist": "A bus hit a pedestrian on Lower Glanmire Road this morning.",
                   "places": ["Lower Glanmire Road", "Cork"], "importance": 5,
                   "kind": "incident", "topics": ["road accident", "crash", "bus", "traffic"],
                   "event": {"start": "2026-10-02", "end": None, "when": "Friday morning"},
                   "summary": "A bus hit a pedestrian. Traffic is diverted."},
    "Westlife": {"gist": "Westlife contacted a fan's family.", "places": [], "importance": 1,
                 "event": None, "summary": "", "topics": ["celebrity"]},
    "Flooding": {"gist": "Flooding closed Main Street.", "places": ["Main Street"],
                 "importance": 5, "kind": "incident", "topics": ["flood", "weather"],
                 "event": {"start": "2026-08-02", "end": None, "when": "Sunday night"}},
    "cycle": {"gist": "A cycle lane is planned for Western Road.", "places": ["Western Road"],
              "importance": 3, "event": None, "topics": ["cycling", "planning"]},
    "K-pop": {"gist": "A K-pop tribute concert comes to Cork City Hall.",
              "places": ["Cork City Hall"], "importance": 3, "kind": "event",
              "topics": ["concert", "music"],
              "event": {"start": "2026-10-26", "end": None, "when": "Monday 26 October, 6pm"},
              "summary": "A tribute show comes to City Hall on Monday 26 October."},
    "Wasps": {"gist": "Wasps vs Humans launch an album at Crane Lane.",
              "places": ["Crane Lane"], "importance": 2, "kind": "event", "topics": ["gig"],
              "event": {"start": "2026-10-03", "end": None, "when": "Saturday"}},
    "balcony": {"gist": "A fundraiser for a woman who died after a balcony fall in Dublin.",
                "places": ["Dublin", "Ireland"], "importance": 3, "kind": "news",
                "topics": ["death", "fundraiser"], "event": None},
    "wind warning": {"gist": "A status yellow wind warning for Cork and Kerry.",
                     "places": ["Cork", "Kerry", "Ireland"], "importance": 5,
                     "kind": "news", "topics": ["weather warning", "storm", "wind"],
                     "event": {"start": "2026-10-03", "end": None, "when": "Saturday"}},
    "polling": {"gist": "Protesters in Mumbai demand the election chief resign.",
                "places": ["Mumbai", "India"], "importance": 3, "kind": "news",
                "topics": ["protest", "election"], "event": None},
    "Traffic flow": {"gist": "Traffic slows Bus Éireann's Cork plans.", "places": ["Cork"],
                     "importance": 3, "kind": "news", "topics": ["buses", "traffic"],
                     "event": None},
}


def sources() -> dict:
    return {
        "corkbeo": external.Source(
            "corkbeo", "CorkBeo", "", "CorkBeo", "", ("www.corkbeo.ie",),
            {"news": "https://www.corkbeo.ie/news/?service=rss",
             "commuter": "https://www.corkbeo.ie/all-about/commuter?service=rss",
             "culture": "https://www.corkbeo.ie/culture/?service=rss",
             "article": "https://www.corkbeo.ie/{path}"},
            refresh_s=900.0, feeds=("news", "commuter", "culture"), min_interval_s=10.0,
            meta={"kind": "news", "spoken": ["corkbeo", "cork beo"], "region": "ireland",
                  "read_articles": True,
                  "path_regions": {"news/local-news/": "cork", "culture/": "cork",
                                   "news/world-news/": "world"}}),
        "irishexaminer": external.Source(
            "irishexaminer", "Irish Examiner", "", "the Irish Examiner", "",
            ("feeds.feedburner.com",),
            {"ireland": "https://feeds.feedburner.com/ieireland",
             "world": "https://feeds.feedburner.com/ieworld",
             "specialreports": "https://feeds.feedburner.com/iespecialreports"},
            refresh_s=900.0, feeds=("ireland", "world", "specialreports"),
            meta={"kind": "news", "spoken": ["irish examiner", "the examiner"],
                  "region": "ireland", "read_articles": False, "paywall": True,
                  "feed_regions": {"world": "world"},
                  "feed_names": {"specialreports": ["special report", "special reports",
                                                    "spotlight"]}}),
        "wikipedia": external.Source("wikipedia", "Wikipedia", "", "Wikipedia", "",
                                     ("en.wikipedia.org",), {}),
    }


FEEDS = {("corkbeo", "news"): NEWS, ("corkbeo", "culture"): CULTURE,
         ("corkbeo", "commuter"): EMPTY, ("irishexaminer", "ireland"): IE_IRELAND,
         ("irishexaminer", "world"): IE_WORLD, ("irishexaminer", "specialreports"): IE_REPORTS}


class FakeExt:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail
        self.sources = sources()

    def source(self, sid):
        return self.sources[sid]

    async def aget_text(self, sid, endpoint, fallback=True, cache=True, polite=True, **params):
        self.calls.append((sid, endpoint, polite, params.get("path")))
        if self.fail:
            raise external.Unavailable(f"{sid} is not reachable right now")
        return FEEDS.get((sid, endpoint), ARTICLE), 0.0


async def fake_index(messages):
    prompt = messages[-1]["content"]
    headline = prompt.split("Headline: ", 1)[1].split("\n", 1)[0]
    key = next(k for k in INDEX if k in headline)
    data = dict(INDEX[key])
    if "(not read)" in prompt:
        data["summary"] = ""
    return json.dumps(data)


@pytest.fixture(autouse=True)
def nobody_told_yet():
    headlines.LAST_TOLD[0] = ""
    yield
    headlines.LAST_TOLD[0] = ""


def desk(indexed=True, ext=None):
    d = na.NewsDesk(ext or FakeExt(), na.Archive(":memory:"), fake_index,
                    clock=lambda: NOW, log=lambda m: None)

    async def fill():
        await d.refresh()
        if indexed:
            for it in d.archive.to_enrich():
                await d.index_one(it)

    asyncio.run(fill())
    return d


def ask(d, text, previous=None):
    messages = ([{"role": "assistant", "content": previous}] if previous else []) + \
        [{"role": "user", "content": STAMP + text}]
    context = LLMContext(messages=messages)
    asyncio.run(run_test(na.NewsInjector(d),
                         frames_to_send=[LLMContextFrame(context=context)]))
    return context.get_messages()[-1]["content"][len(STAMP + text):].strip()


def src(sid):
    return {s.id: s for s in na.news_sources(FakeExt())}[sid]


# ----------------------------------------------------------------- feeds ----

def test_only_news_sources_are_read():
    assert [s.id for s in na.news_sources(FakeExt())] == ["corkbeo", "irishexaminer"]
    assert src("corkbeo").article_host == "www.corkbeo.ie" and src("corkbeo").read_articles
    assert not src("irishexaminer").read_articles and src("irishexaminer").paywall


def test_rss_items_get_region_path_and_commuter():
    items = na.parse_feed(NEWS, "news", src("corkbeo"))
    assert [i.scope for i in items] == ["cork", "cork", "world", "cork", "cork"]
    assert items[0].path == "news/local-news/live-bus-hits-pedestrian-main-34705061"
    assert items[0].commuter and not items[2].commuter          # keyword Traffic
    assert items[0].source == "corkbeo"
    assert datetime.fromtimestamp(items[0].published).date() == TODAY
    assert na.parse_feed(EMPTY, "commuter", src("corkbeo")) == []


def test_atom_items_and_regions_by_feed():
    ireland = na.parse_feed(IE_IRELAND, "ireland", src("irishexaminer"))
    world = na.parse_feed(IE_WORLD, "world", src("irishexaminer"))
    assert [i.scope for i in ireland] == ["ireland", "ireland"] and world[0].scope == "world"
    first = ireland[0]
    assert first.link == "https://www.irishexaminer.com/news/arid-41918650.html"
    assert first.description.startswith("Kathleen Carey's family")
    assert first.keyword == "" and first.path == ""            # "ie-main"; paywalled: no path
    assert datetime.fromtimestamp(first.published) == datetime(2026, 10, 2, 10, 30)
    reports = na.parse_feed(IE_REPORTS, "specialreports", src("irishexaminer"))
    assert datetime.fromtimestamp(reports[0].published).year == 2024


def test_regions_by_path_for_corkbeo():
    s = src("corkbeo")
    assert s.region_of("news", "news/local-news/new-late-night-pharmacy-34700830") == "cork"
    assert s.region_of("culture", "culture/food-drink/gallery/x-34668085") == "cork"
    assert s.region_of("news", "news/budget-2027-75m-boost-pubs-34707055") == "ireland"
    assert s.region_of("news", "news/world-news/westlife-34705993") == "world"


def test_only_checked_article_links_can_be_fetched():
    host = "www.corkbeo.ie"
    assert na.article_path("https://www.corkbeo.ie/news/local-news/x-y-34705061", host)
    for bad in ("http://www.corkbeo.ie/news/x-34705061", "https://evil.ie/news/x-34705061",
                "https://www.corkbeo.ie/news/../etc/passwd-34705061",
                "https://www.corkbeo.ie/news/x?y=1", "https://www.corkbeo.ie/news//x"):
        assert na.article_path(bad, host) == "", bad
    assert na.article_path("https://www.corkbeo.ie/news/x-1", "") == ""


def test_the_article_text_comes_from_json_ld_but_never_around_a_paywall():
    assert na.parse_article(ARTICLE).startswith("A tribute show comes to Cork City Hall")
    assert na.parse_article("<html>no data</html>") == ""
    locked = ARTICLE.replace('"headline"', '"isAccessibleForFree": false, "headline"')
    assert na.parse_article(locked) == ""


# --------------------------------------------------------------- archive ----

def test_items_are_kept_once_and_commuter_feed_marks_them():
    a = na.Archive(":memory:")
    items = na.parse_feed(NEWS, "news", src("corkbeo"))
    assert len(a.add(items)) == 5 and a.add(na.parse_feed(NEWS, "news", src("corkbeo"))) == []
    assert a.add(na.parse_feed(NEWS, "commuter", src("corkbeo"))) == []
    assert len(a.published_between(0, 2e9, commuter=True)) == 5


def test_an_archive_from_the_cork_only_days_is_upgraded(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript("""
        create table items(id integer primary key, guid text unique, feed text, title text,
          description text, link text, path text, published real, keyword text, scope text,
          commuter integer, gist text default '', places text default '',
          event_start text default '', event_end text default '', event_when text default '',
          importance integer default 0, summary text default '', enriched integer default 0,
          tries integer default 0, greeted integer default 0, added real,
          kind text default '');
        create virtual table items_fts using fts5(title, description, gist, places, summary,
          content='items', content_rowid='id', tokenize='porter unicode61');
        insert into items(guid, feed, title, description, link, path, published, keyword,
          scope, commuter, gist, summary, enriched)
          values ('g', 'news', 'Bus hits pedestrian', 'd', 'l', 'p', 1790000000, '', 'local',
                  1, 'gist', 'kept summary', 1);
    """)
    db.commit()
    db.close()
    a = na.Archive(path)
    it = a.get(1)
    assert it.scope == "cork" and it.source == "corkbeo"
    assert not it.enriched and it.summary == "kept summary"     # indexed again, for topics
    a.enriched(1, {"gist": "g2", "tags": "road accident", "summary": ""})
    assert a.get(1).summary == "kept summary"                     # not wiped by a re-index
    assert a.search(["accident"])[0].id == 1                      # topics are searchable


def test_detail_fades_but_nothing_is_deleted():
    d = desk()
    flood = d.found("flood Main Street")[0]
    assert flood.gist and flood.places == "Main Street"
    d.archive.compact(NOW)
    flood = d.archive.get(flood.id)
    assert flood.gist == "" and flood.title.startswith("Flooding")      # 2 months old
    assert flood.event_start == "2026-08-02" and flood.places == "Main Street"
    assert d.archive.get(d.found("cycle lane Western Road")[0].id).gist   # 5 days: kept
    assert d.archive.count() == 11
    assert d.found("Main Street flooding")                            # still searchable


# ----------------------------------------------------------------- index ----

def test_index_prompt_carries_a_calendar_and_the_source():
    it = na.parse_feed(CULTURE, "culture", src("corkbeo"))[1]
    prompt = na.index_prompt(it, source="CorkBeo")
    assert "Source: CorkBeo (Cork news)" in prompt
    assert "Published: Thursday 1 October 2026" in prompt
    assert "Sat 3 Oct 2026" in prompt and "(not read)" in prompt and '"topics"' in prompt


def test_index_replies_are_checked():
    it = na.parse_feed(CULTURE, "culture", src("corkbeo"))[0]
    ok = na.check_index(json.dumps(INDEX["K-pop"]), it, with_body=True)
    assert ok["event_start"] == "2026-10-26" and ok["importance"] == 3 and ok["summary"]
    assert ok["tags"] == "concert; music"
    bad = na.check_index('<think>hm</think> {"gist": "x", "event": {"start": "3026-10-26", '
                         '"end": "2026-01-01"}, "importance": 9, "summary": "made up", '
                         '"topics": "Crash, Road Accident"}', it, with_body=False)
    assert bad["event_start"] == "" and bad["event_end"] == "" and bad["importance"] == 5
    assert bad["summary"] == "" and bad["tags"] == "crash; road accident"
    backwards = na.check_index('{"event": {"start": "2026-10-26", "end": "2026-10-20"}}', it,
                               False)
    assert backwards["event_start"] == "2026-10-26" and backwards["event_end"] == ""
    with pytest.raises(ValueError):
        na.check_index("no json here", it, False)


def test_fresh_cork_items_from_free_sources_have_their_article_read_politely():
    ext = FakeExt()
    d = desk(ext=ext)
    reads = [(sid, polite, path) for sid, e, polite, path in ext.calls if e == "article"]
    assert all(polite and sid == "corkbeo" for sid, polite, _ in reads)   # never the Examiner
    paths = {path for *_, path in reads}
    assert "news/local-news/live-bus-hits-pedestrian-main-34705061" in paths
    assert not any("world-news" in p or "douglas" in p for p in paths)   # world; too old
    bus = d.found("bus pedestrian")[0]
    assert bus.summary and bus.importance == 5


def test_an_unreachable_indexer_leaves_items_for_later():
    d = desk(indexed=False)

    async def down(messages):
        raise OSError("Spark not reachable")

    d._index = down
    it = d.archive.to_enrich()[0]
    assert asyncio.run(d.index_one(it)) is False
    assert len(d.archive.to_enrich()) == 11


def test_each_source_on_its_own_period():
    ext = FakeExt()
    d = desk(indexed=False, ext=ext)
    d._index = None
    ext.calls.clear()
    clock = [NOW]
    d._clock = lambda: clock[0]
    d._due = {"corkbeo": NOW + 100, "irishexaminer": NOW - 1}

    async def one_round():
        task = asyncio.create_task(d.run())
        await asyncio.sleep(0.05)
        task.cancel()
        await d.close()

    asyncio.run(one_round())
    assert {sid for sid, *_ in ext.calls} == {"irishexaminer"}


# ----------------------------------------------------------------- dates ----

@pytest.mark.parametrize("text,future,expected", [
    ("what happened yesterday", False, (date(2026, 10, 1), date(2026, 10, 1))),
    ("this weekend", True, (date(2026, 10, 3), date(2026, 10, 4))),
    ("last week", False, (date(2026, 9, 21), date(2026, 9, 27))),
    ("this week", False, (date(2026, 9, 28), TODAY)),
    ("this week", True, (TODAY, date(2026, 10, 4))),
    ("next week", True, (date(2026, 10, 5), date(2026, 10, 11))),
    ("on Monday", False, (date(2026, 9, 28), date(2026, 9, 28))),
    ("on Monday", True, (date(2026, 10, 5), date(2026, 10, 5))),
    ("3 days ago", False, (date(2026, 9, 29), date(2026, 9, 29))),
    ("in August", False, (date(2026, 8, 1), date(2026, 8, 31))),
    ("on the 26th of October", True, (date(2026, 10, 26), date(2026, 10, 26))),
    ("in the last few days", False, (date(2026, 9, 29), TODAY)),
    ("in the past few days", False, (date(2026, 9, 29), TODAY)),
    ("over the past week", False, (date(2026, 9, 25), TODAY)),
    ("anything on at Halloween", True, (date(2026, 10, 31), date(2026, 10, 31))),
    ("what happened at Christmas", False, (date(2025, 12, 25), date(2025, 12, 25))),
])
def test_windows(text, future, expected):
    assert na.window(text, TODAY, future)[:2] == expected


def test_ages_are_worked_out_here():
    assert na.ago(date(2026, 8, 2), TODAY) == "2 months ago"
    assert na.ago(date(2026, 10, 26), TODAY) == "in 3 weeks"
    assert na.ago(date(2026, 10, 1), TODAY) == "yesterday"
    assert na.day(date(2026, 10, 3), TODAY) == "Sat 3 Oct (tomorrow)"


def test_words_keep_acronyms_and_drop_the_window():
    assert "gp" in na.words("When did that Cork GP pass away?")
    assert "go" not in na.words("Did it go well?")
    assert na.words("anything about bus accidents in Cork in the past few days in the "
                    "news?") == ["bus", "accidents"]
    assert na.stem("passing") == na.stem("pass") and na.stem("floods") == na.stem("flooding")


# ---------------------------------------------------------- conversation ----

def test_your_question_bus_accidents_in_cork_in_the_past_few_days():
    d = desk()
    note = ask(d, "Was there anything about bus accidents in Cork in the past few days in "
                  "the news?")
    assert note.startswith('[News archive') and "bus accidents" in note
    assert note.count("bus hits pedestrian") + note.count("Bus hits pedestrian") == 1
    assert "1) " in note and "2) " not in note                # by its topics; one story
    assert "Reported Fri 2 Oct (today) by CorkBeo" in note
    assert "Flooding" not in note                               # August: outside the window


def test_cork_news_three_at_a_time():
    d = desk()
    note = ask(d, "What's the Cork news?")
    assert note.startswith("[Cork news, today and yesterday")
    assert "pedestrian" in note and "Westlife" not in note       # world: left out
    assert "Traffic is diverted" in note                          # today: the summary
    assert "wind warning" in note and "by the Irish Examiner" in note   # Cork in its places


def test_regions_and_outlets():
    d = desk()
    world = ask(d, "Any world news?")
    assert world.startswith("[World news") and "polling" in world
    assert "Westlife" in world and "balcony" not in world
    irish = ask(d, "What's the Irish news today?")
    assert irish.startswith("[Irish news") and "balcony" in irish and "Westlife" not in irish
    examiner = ask(d, "Anything new in the Irish Examiner?")
    assert examiner.startswith("[Irish Examiner news") and "pedestrian" not in examiner
    assert "polling" in examiner                                  # all of the Examiner's


def test_one_story_told_once_and_a_new_question_lists_it_again():
    d = desk()
    note = ask(d, "What's the Cork news?")
    assert "LIVE: bus hits" in note and "at rush hour\"" not in note    # two articles, one
    traffic = ask(d, "Any traffic news?")                     # told as news: listed again
    assert "pedestrian" in traffic and "told them all" not in traffic


def test_more_continues_the_same_listing():
    d = desk()
    note = ask(d, "Cork news from the past week")
    assert "Are you interested in more Cork news?" in note
    assert "setting the scene" in note and "one line per headline" in note   # the anchor's
    more = ask(d, "yes please", previous="… Are you interested in more Cork news?")
    assert "more, most important first" in more and "carrying on" in more


def test_a_named_feed_its_newest_first_and_searchable():
    d = desk()
    note = ask(d, "Any special reports from the Irish Examiner?")
    assert note.startswith("[Irish Examiner special reports, the latest")
    assert "Bus Éireann" in note and "Reported Mon 8 Apr 2024 (2 years ago)" in note
    found = ask(d, "Was there any special report about buses in Cork?")
    assert "special reports" in found and "Bus Éireann" in found and "pedestrian" not in found


def test_feed_titles_read_well():
    d = desk()
    d.sources["rte"] = na.NewsSource("rte", "RTÉ News", "RTÉ", ("munster",), 900.0,
                                     feed_names={"munster": ["munster"],
                                                 "business": ["business news"]})
    assert d.feed_title("rte") == "RTÉ News"
    assert d.feed_title("rte", "munster") == "RTÉ Munster news"
    assert d.feed_title("rte", "business") == "RTÉ business news"
    assert d.feed_title("corkbeo") == "CorkBeo news"
    assert d.feed_title("irishexaminer", "specialreports") == \
        "Irish Examiner special reports"


def test_buses_finds_bus_and_not_business():
    a = na.Archive(":memory:")
    items = [na.Item(f"g{i}", "news", t, "", f"l{i}", "", NOW) for i, t in
             enumerate(("New bus service", "Buses stoned at stop", "Business news"))]
    a.add(items)
    d = na.NewsDesk(FakeExt(), a, None, clock=lambda: NOW, log=lambda m: None)
    assert {it.title for it in d.found("buses")} == {"New bus service", "Buses stoned at stop"}


def test_a_place_the_archive_knows_is_enough():
    d = desk()
    note = ask(d, "What's happening on Western Road?")
    assert note.startswith("[News archive") and "cycle lane" in note
    assert ask(d, "What's happening on the road?") == ""      # no known place
    assert ask(d, "I walked down Western Road today") == ""   # not a question


def test_whats_on_means_things_to_go_to_in_cork():
    d = desk()
    note = ask(d, "What's on in Cork this weekend?")
    assert note.startswith("[What's on in Cork, this weekend")
    assert "Wasps" in note and "Sat 3 Oct (tomorrow)" in note and "K-pop" not in note
    assert "pedestrian" not in ask(d, "What's on in Cork today?")     # an incident
    assert "wind warning" not in note                                  # news, not an event
    assert "K-pop" in ask(desk(), "What's on in Cork in October?")
    assert "no events" in ask(desk(), "Any concerts in Cork next month?")


def test_traffic_news_is_commuter_items():
    d = desk()
    note = ask(d, "Any traffic news?")
    assert note.startswith("[Cork traffic and commuter news") and "pedestrian" in note
    assert ask(d, "how much network traffic is gpubox doing?") == ""


def test_when_did_it_happen():
    d = desk()
    note = ask(d, "When was the flood on Main Street in Cork?")
    assert "Flooding closes Main Street" in note
    assert "happened Sun 2 Aug (2 months ago)" in note
    assert "Reported Mon 3 Aug (2 months ago) by CorkBeo" in note
    assert "never work dates out yourself" in note
    nothing = ask(d, "Was there anything in Cork news about a volcano?")
    assert "nothing about \"volcano\"" in nothing


def test_more_detail_reads_free_articles_and_says_so_for_paywalled_ones():
    ext = FakeExt()
    d = desk(ext=ext)
    ask(d, "What's on in Cork in October?")
    ext.calls.clear()
    note = ask(d, "Tell me more about the K-pop concert")
    assert note.startswith("[News article (CorkBeo)")
    assert "comes to City Hall on Monday 26 October" in note       # yesterday's: the summary
    assert ext.calls == []
    note = ask(d, "Tell me more about the flood on Main Street in Cork")
    assert ext.calls == [("corkbeo", "article", False,           # older: read now, no wait
                          "news/local-news/flooding-closes-douglas-street-34000001")]
    assert "Tickets from 25 euro" in note
    ask(d, "What's the Irish news today?")
    ext.calls.clear()
    paywalled = ask(d, "Tell me more about the balcony fall")
    assert "for subscribers" in paywalled and ext.calls == []     # never fetched


def test_more_info_then_yes_to_the_full_article_reads_that_article():
    """"more info about the biomethane facility" was missed by the rule, and
    "yes please" to "Would you like the full article?" made the LLM call news_detail with
    a made-up id — it read out the Westlife story."""
    ext = FakeExt()
    d = desk(ext=ext)
    ask(d, "What's on in Cork in October?")
    ext.calls.clear()
    note = ask(d, "Can you give me more info about the K-pop concert?")
    assert note.startswith("[News article (CorkBeo)") and "City Hall" in note
    assert ext.calls == []                              # fresh: the stored summary first
    d._bodies.clear()                                   # as in a new run: not read yet
    note = ask(d, "Yes please", previous="… Would you like the full article?")
    assert ext.calls == [("corkbeo", "article", False,
                          "culture/whats-on-news/k-pop-tribute-concert-coming-34702352")]
    assert "Tickets from 25 euro" in note and "K-pop" in note and "Westlife" not in note
    assert ask(d, "Yes please", previous="Shall I set a timer?") == ""


def test_the_second_one_belongs_to_the_source_that_spoke_last():
    d = desk()
    ask(d, "What's the Cork news?")
    assert ask(d, "Tell me more about the second one").startswith("[News")
    headlines.LAST_TOLD[0] = "Wikipedia"
    assert ask(d, "Tell me more about the second one") == ""


def test_not_ours():
    d = desk()
    for text in ("How's your battery?", "What's in Wikipedia news?", "Tell me a joke",
                 "how full is bigpool?", "Any news?"):
        assert ask(d, text) == "", text


def test_nothing_read_yet_is_said_plainly():
    d = na.NewsDesk(FakeExt(fail=True), na.Archive(":memory:"), None, clock=lambda: NOW,
                    log=lambda m: None)
    asyncio.run(d.refresh())
    assert "has not read any yet" in ask(d, "What's the Cork news?")


# --------------------------------------------------------------- greeting ----

def test_one_sentence_of_the_most_important_news_on_arrival():
    d = desk()
    items = d.unannounced(NOW)
    texts = " ".join(t for _, t in items)
    assert len(items) == 2 and "pedestrian" in texts and "wind warning" in texts
    assert "— CorkBeo" in texts and "— the Irish Examiner" in texts
    assert "balcony" not in texts and "Mumbai" not in texts    # Irish/world: 3 is not enough
    d.mark_announced([k for k, _ in items])
    assert d.unannounced(NOW) == []                           # once
    assert "ONE short sentence" in na.greeting_addendum([items[0][1]])


# ------------------------------------------------------------------ tools ----

def test_tools_search_and_detail():
    d = desk()
    search, detail = (t.run for t in na.tools(d))
    found = search("bus accident", place="Cork")
    assert "today is Fri 2 Oct 2026" in found and "pedestrian" in found
    flood = search("flood Main Street")
    assert "happened Sun 2 Aug (2 months ago)" in flood
    assert "id " not in flood                          # nothing to make up a number from
    assert "The article:" in asyncio.run(detail("flood Main Street"))
    search("balcony fall")
    assert "for subscribers" in asyncio.run(detail("balcony fall"))
    assert "no news item about" in asyncio.run(detail("volcano eruption"))
    assert "invent nothing" in search("volcano eruption")
    assert "CorkBeo: cork, ireland, world" in na.tools(d)[0].description


# --------------------------------------------------------------- external ----

def test_background_requests_keep_the_crawl_delay(monkeypatch):
    import io

    slept = []
    monkeypatch.setattr(external.time, "sleep", slept.append)
    src_ = sources()["corkbeo"]
    ext = external.External({"corkbeo": src_}, opener=lambda r, timeout: io.BytesIO(b"<rss/>"),
                            log=lambda m: None)
    ext.get_text("corkbeo", "news")
    ext.get_text("corkbeo", "culture")                        # polite: waits ~10 s
    ext.get_text("corkbeo", "article", polite=False, cache=False, path="news/a-b-12345678")
    assert len(slept) == 1 and 9 < slept[0] <= 10


def test_the_real_allow_list_has_the_news_sources():
    from pathlib import Path

    loaded = external.load_sources(Path(__file__).parents[1] / "external.toml")
    news = {s.id for s in na.news_sources(type("E", (), {"sources": loaded})())}
    assert news == {"corkbeo", "rte"}                 # the Examiner: switched off
    assert loaded["irishexaminer"].meta["read_articles"] is False
    assert loaded["rte"].meta["read_articles"] == "on_request"    # only when asked
    rte = {s.id: s for s in na.news_sources(type("E", (), {"sources": loaded})())}["rte"]
    assert rte.read_articles and not rte.background and rte.article_host == "www.rte.ie"


def test_article_text_marked_as_microdata():
    page = ('<html><section class="article-body" itemprop="articleBody"><p>A man died.</p>'
            '<p>Gardaí are <b>appealing</b> for witnesses.</p></section></html>')
    assert na.parse_article(page) == "A man died. Gardaí are appealing for witnesses."
    assert na.parse_article(page.replace("<html>", '<html>"isAccessibleForFree": false')) \
        == ""


def test_on_request_articles_are_read_only_while_they_wait():
    ext = FakeExt()
    ext.sources["irishexaminer"] = external.Source(
        **{**ext.sources["irishexaminer"].__dict__,
           "endpoints": {**ext.sources["irishexaminer"].endpoints,
                         "article": "https://www.irishexaminer.com/{path}"},
           "meta": {**ext.sources["irishexaminer"].meta, "read_articles": "on_request",
                    "paywall": False}})
    d = desk(ext=ext)
    assert not any(sid == "irishexaminer" and e == "article" for sid, e, *_ in ext.calls)
    ext.calls.clear()
    note = ask(d, "Anything in the news about the balcony fall?")
    note = ask(d, "Tell me more about the balcony fall")
    assert ext.calls == [("irishexaminer", "article", False, "news/arid-41918650.html")]
    assert "Tickets from 25 euro" in note                # the page's text, to summarise


def test_a_switched_off_source_is_not_read_but_still_credited():
    ext = FakeExt()
    ext.sources["irishexaminer"] = external.Source(
        **{**ext.sources["irishexaminer"].__dict__, "enabled": False})
    d = desk(ext=ext)
    assert "irishexaminer" not in d.sources and not any(
        sid == "irishexaminer" for sid, *_ in ext.calls)
    ext2 = FakeExt()
    full = desk(ext=ext2)                               # an archive with Examiner items
    full.sources.pop("irishexaminer")
    note = ask(full, "Anything in the news about the balcony fall?")
    assert "by the Irish Examiner" in note


# ------------------------------------------------- written one day, said the next ----

def test_a_summary_written_yesterday_says_yesterday():
    """"A serious bus accident on Lower Glanmire Road this morning" — told the day after:
    the indexer's "this morning" is resolved against the day it wrote it."""
    yesterday = TODAY - timedelta(days=1)
    said = na.as_of("The incident happened at 6:30am this morning. Gardaí are currently at "
                    "the scene. Today's match was called off; tonight's vigil goes ahead.",
                    yesterday, TODAY)
    assert said == ("The incident happened at 6:30am yesterday morning. Gardaí are at the "
                    "time at the scene. Yesterday's match was called off; last night's "
                    "vigil goes ahead.")
    week = na.as_of("This morning and yesterday", TODAY - timedelta(days=3), TODAY)
    assert week == "On Tuesday morning and on Monday"
    old = na.as_of("this afternoon", TODAY - timedelta(days=12), TODAY)
    assert old == "on the afternoon of 20 September"
    assert na.as_of("Today the road reopened", TODAY, TODAY) == "Today the road reopened"


def test_an_earlier_story_is_described_as_of_its_day():
    d = desk()
    it = d.archive.get(1)
    it.summary, it.published = "A crash this morning closed the road.", NOW - 86400
    assert "A crash yesterday morning closed the road" in d.describe(it, "full")
    it.published = NOW
    assert "A crash this morning closed the road" in d.describe(it, "full")


def test_the_indexer_is_asked_for_dates_not_today():
    prompt = na.index_prompt(na.Item("g", "news", "Crash", "", "l", "", NOW), "", "corkbeo")
    assert 'never "today", "this morning"' in prompt


@pytest.mark.parametrize("said,asks", [
    ("Can you tell me the news?", True), ("Give me the news", True),
    ("Read me the news please", True), ("What's the news?", True), ("Any news?", False),
    ("News.", True), ("I saw on the news that it rained", False),
    ("Good news, I passed", False),
])
def test_asking_for_the_news_in_other_words(said, asks):
    """"Can you tell me the news?" got a made-up headline from the LLM."""
    assert bool(na._IN_THE_NEWS.search(said)) == asks


def test_a_place_named_without_a_news_cue_is_not_an_archive_search():
    """"Who's the president of Poland?" got the archive's Polish items and "answer from these
    only" — the archive has nothing. A place with a news cue still searches."""
    d = desk()
    d.names_a_place = lambda said: True                  # whatever the archive's places are
    assert d.intent("Who's the president of Poland?", None) is None
    assert d.intent("What happened in Mallow?", None)[0] == "search"
    assert d.intent("Was there anything about floods in Clonakilty?", None)[0] == "search"


def test_the_spark_is_not_bound_by_the_quick_models_notes():
    from mowca import deep

    assert "were for that reply, not for you" in deep.SPARK_SYSTEM
    assert "answer from your own knowledge too" in deep.SPARK_SYSTEM


def test_a_particular_event_is_searched_not_listed():
    """"the upcoming October jazz festival in Cork" got the coming week's listing:
    a named event is looked for; with nothing on it, general knowledge is allowed."""
    d = desk()
    kind, topic = d.intent("Do you know about the upcoming October Jazz festival in Cork?", None)
    assert (kind, topic) == ("events", "jazz")
    assert d.intent("What's on in Cork this weekend?", None) == ("events", "")
    assert d.intent("Any concerts in Cork next week?", None) == ("events", "")
    # "What's on your mind?" read a 2024 dark-web article found on "mind"
    for said in ("What's on your mind?", "What's on TV tonight?"):
        found = d.intent(said, None)
        assert found is None or found[0] != "events", said
    note = d.event_about("zebra parade", "the zebra parade in Cork")
    assert "has nothing about" in note and "general knowledge" in note
    assert "Never list other events" in note


def test_a_place_after_the_sparks_answer_is_not_the_news():
    """"Tell me more about Ireland specifically", about the best months to climb, read a
    Dublin school story, and "yes" its full article. Asked for the news, it
    still is."""
    from mowca import deep, headlines

    d = desk()
    said = "Tell me more about Ireland specifically"
    headlines.LAST_TOLD[0] = ""
    assert d.intent(said, None)[0] == "detail"            # a news region, nothing else said
    headlines.LAST_TOLD[0] = deep.SPARK
    try:
        assert d.intent(said, None) is None
        assert d.intent("Tell me more about Ireland in the news", None)[0] == "detail"
    finally:
        headlines.LAST_TOLD[0] = ""


def test_more_about_what_mowca_just_said_is_not_the_news():
    """"Tell me more about that plotting for world domination", after Mowca's "just
    sipping coffee and plotting world domination": "world" was read as world news and
    "domination" found the Domino maternity scheme."""
    from mowca import headlines

    d = desk()
    said = "tell me more about that plotting for world domination"
    joke = "Not bad — just sipping coffee and plotting world domination, as usual."
    headlines.LAST_TOLD[0] = ""
    assert d.intent(said, joke) is None
    assert d.intent(said + " in the news", joke)[0] == "detail"     # the news asked for
    assert d.intent("Tell me more about Ireland specifically", joke)[0] == "detail"


def test_more_about_your_face_is_mowca_not_the_news():
    """"Yeah, but tell me more about your face", the news told minutes before: "face"
    found "Pike may face execution" and Mowca read a murder."""
    from mowca import headlines

    d = desk()
    headlines.LAST_TOLD[0] = na.NAME
    d.told = [1]                                   # the news was told: "ours"
    d.pick = lambda topic: object()                # an item "fits": Pike may face …
    assert d.intent("Tell me more about the face transplant", None)[0] == "detail"
    assert d.intent("Yeah, but tell me more about your face.", "My face is a sad mouth.") \
        is None
    assert d.intent("Tell me more about yourself", None) is None
