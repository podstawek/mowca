# ruff: noqa: RUF001 — the IPA in the fixture is meant
"""Wikipedia's articles (mowca/encyclopedia.py): the ask found and its topic, the lead
read from the house's copy (kiwix-serve on gpubox), Wikipedia online as fallback, the
notes, the tool, and the Spark told to look there first."""

from __future__ import annotations

import asyncio
import json

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import encyclopedia as enc
from mowca import headlines, web
from mowca.external import Unavailable

STAMP = "[Tuesday 13 October 2026, 19:50 IST (UTC+01:00), voice: Alex] "

ARTICLE = """<!DOCTYPE html><html class="client-nojs vector-feature-toc-pinned-clientpref-0
skin-thumbsize-clientpref-standard"><head><title>Synesthesia - Wikipedia</title></head>
<body class="mediawiki mw-hide-empty-elt"><main id="content" class="mw-body"><header>
<h1 id="firstHeading" class="firstHeading mw-first-heading"><span class="mw-page-title-main">
Synesthesia</span></h1></header>
<div id="mw-content-text"><section data-mw-section-id="0">
<div role="note" class="hatnote">For other uses, see Synesthesia (disambiguation).</div>
<table class="infobox"><tr><th>Synesthesia</th></tr><tr><td>Specialty: Neurology</td></tr></table>
<p class="mw-empty-elt"></p>
<p><b>Synesthesia</b> (American English) or <b>synaesthesia</b> (British English) is a
perceptual phenomenon in which stimulation of one sensory or cognitive pathway leads to
involuntary experiences in a second sensory or cognitive pathway.<sup class="mw-ref reference">
<a href="#cite_note-1">[1]</a></sup> People who report a lifelong history of such experiences
are known as <i>synesthetes</i>.</p>
<figure><img src="x.png"><figcaption>How letters might be perceived.</figcaption></figure>
<p>Awareness of synesthetic perceptions varies from person to person.<sup class="reference">[2]
</sup> It is pronounced (/ˌsɪnɪsˈθiːziə/). In one common form, letters or numbers are perceived
as inherently colored.<br>Some see days of the week as coloured too.</p>
</section>
<section data-mw-section-id="1"><h2>Characteristics</h2><p>Not the lead.</p>
<section data-mw-section-id="2"><h3>Forms</h3><p>Grapheme-colour is the commonest form.</p>
<ul><li>Chromesthesia, sound to colour</li></ul></section></section>
<section data-mw-section-id="3"><h2 id="History">History<span class="mw-editsection">
<a href="#">edit</a></span></h2><p>Francis Galton described it in the 1880s.<sup class="reference">
[3]</sup></p></section>
<section data-mw-section-id="4"><h2>See also</h2><ul><li>Ideasthesia</li></ul></section>
<section data-mw-section-id="5"><h2>References</h2><ol class="references"><li>Cytowic 2002.</li>
</ol></section>
<div class="navbox"><h2>Topics</h2><p>Not the article.</p></div>
</div></body></html>"""

# Wikipedia's whole-page extract: "== Heading ==" lines (a one-sentence lead)
KILCOE = {"query": {"pages": [{"title": "Kilcoe Castle", "extract":
                               "Kilcoe Castle is a 15th-century coastal tower house on an "
                               "island called Mannin Beg, in Roaringwater Bay, County Cork.\n\n"
                               "\n== History ==\nThe castle was built around 1450 by the "
                               "McCarthy clan.[1] It held out until 1603.\n\n\n=== Restoration "
                               "===\nActor Jeremy Irons bought it in 1998 and restored it. The "
                               "walls were painted a peach colour.\n\n\n== See also ==\nList of "
                               "castles in County Cork\n\n\n== References ==\nCitations.\n"}]}}

CHOICES = """<html><head><title>Mercury</title></head><body><h1>Mercury</h1>
<p><b>Mercury</b> may refer to:</p>
<ul><li>Mercury (planet), the first planet from the Sun</li>
<li>Mercury (element), a chemical element</li><li>Mercury (mythology), a Roman god</li></ul>
<h2>Arts</h2><ul><li>Not the lead</li></ul></body></html>"""

CATALOG = """<feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Wikipedia</title><name>wikipedia_en_all_maxi_2026-02</name>
<language>eng</language><updated>2026-02-26T00:00:00Z</updated></entry>
<entry><title>Wikipedia</title><name>wikipedia_en_all</name>
<language>eng</language><updated>2026-09-08T00:00:00Z</updated>
<link type="text/html" href="/content/wikipedia_en_all_maxi_2026-08"/>
<author><name>Wikipedia</name></author></entry>
<entry><title>Wikipedia</title><name>wikipedia_pl_all</name>
<language>pol</language>
<link type="text/html" href="/content/wikipedia_pl_all_maxi_2026-08"/></entry>
<entry><title>Wiktionary</title><name>wiktionary_en_all_maxi_2026-05</name>
<language>eng</language></entry>
</feed>"""

SUGGEST = [{"value": "Synesthesia", "label": "Synesthesia", "kind": "path",
            "path": "A/Synesthesia"},
           {"value": "Synesthesia in art", "label": "Synesthesia in art", "kind": "path",
            "path": "A/Synesthesia_in_art"},
           {"value": "synesthesia", "label": "containing 'synesthesia'...", "kind": "pattern"}]

SEARCH = """<rss version="2.0"><channel><title>Search: synesthesis</title>
<item><title>Synesthesia</title>
<link>/content/wikipedia_en_all_maxi_2026-08/A/Synesthesia</link>
<description>…a perceptual phenomenon…</description><wordCount>7000</wordCount></item>
</channel></rss>"""
EMPTY_SEARCH = "<rss version=\"2.0\"><channel><title>Search</title></channel></rss>"

PUBLIC_SEARCH = {"query": {"searchinfo": {"suggestion": "synthesis"},
                           "search": [{"title": "Synesthesia", "snippet": "…"}]}}
PUBLIC_LEAD = {"query": {"pages": [{"title": "Synesthesia", "extract":
                                    "Synesthesia (American English) is a perceptual "
                                    "phenomenon.[1] People who report it are synesthetes. "
                                    "It varies from person to person. Letters may be seen "
                                    "as coloured. Numbers may be too. Days of the week as "
                                    "well. Research began in the 19th century."}]}}


class Src:
    def __init__(self, enabled=True):
        self.enabled = enabled


class FakeExt:
    """get_json / get_text by (source, endpoint): a value, or a function of the params."""

    def __init__(self, pages, local=True, public=True, down=()):
        self.sources = {enc.SOURCE_LOCAL: Src(local), enc.SOURCE_PUBLIC: Src(public)}
        self.pages, self.down, self.calls = pages, set(down), []

    def _answer(self, sid, endpoint, params):
        self.calls.append((sid, endpoint, params))
        if sid in self.down:
            raise Unavailable(f"{sid} is not reachable right now")
        page = self.pages[(sid, endpoint)]
        return (page(params) if callable(page) else page), 0.0

    def get_json(self, sid, endpoint, fallback=True, **params):
        return self._answer(sid, endpoint, params)

    def get_text(self, sid, endpoint, fallback=True, cache=True, polite=True, **params):
        return self._answer(sid, endpoint, params)


def pages(suggest_for=("synesthesia",), local_search=EMPTY_SEARCH):
    return {
        (enc.SOURCE_LOCAL, "catalog"): CATALOG,
        (enc.SOURCE_LOCAL, "suggest"): lambda p: SUGGEST if p["term"].lower() in suggest_for
        else [],
        (enc.SOURCE_LOCAL, "search"): local_search,
        (enc.SOURCE_LOCAL, "article"): lambda p: CHOICES if "Mercury" in p["path"] else ARTICLE,
        (enc.SOURCE_PUBLIC, "search"): lambda p: PUBLIC_SEARCH if "synesth" in p["q"].lower()
        else {"query": {"search": []}},
        (enc.SOURCE_PUBLIC, "article"): lambda p: KILCOE if p["title"] == "Kilcoe Castle"
        else PUBLIC_LEAD,
    }


@pytest.fixture(autouse=True)
def _fresh():
    headlines.LAST_TOLD[0] = ""
    yield
    headlines.LAST_TOLD[0] = ""


@pytest.mark.parametrize("said,topic,lang", [
    ("Can you check in wikipedia what synesthesis is?", "synesthesis", "en"),
    ("What does Wikipedia say about the French Revolution?", "the French Revolution", "en"),
    ("Look up quarks in Wikipedia", "quarks", "en"),
    ("look up quarks on wikipedia please", "quarks", "en"),
    ("According to Wikipedia, who was Brian Boru?", "Brian Boru", "en"),
    ("check wikipedia: who is the president of Poland", "president of Poland", "en"),
    ("In Wikipedia, what is the capital of Mongolia?", "capital of Mongolia", "en"),
    ("Could you find in the encyclopedia when did the Battle of Clontarf happen?",
     "the Battle of Clontarf", "en"),
    ("Check in Wikipedia how photosynthesis works", "photosynthesis", "en"),
    ("Sprawdź w Wikipedii co to jest synestezja", "synestezja", "pl"),
    ("Co mówi Wikipedia o Mikołaju Koperniku?", "Mikołaju Koperniku", "pl"),
    ("Check that in Wikipedia", "that", "en"),
    ("Check Wikipedia", "", "en"),
    # "Hey, check for Ballycotton lighthouse" was looked up
    ("Hey, check wikipedia for Ballycotton lighthouse", "Ballycotton lighthouse", "en"),
    ("Mowca, look in Wikipedia about the Titanic", "the Titanic", "en"),
    ("ok so check wikipedia on Brian Boru please", "Brian Boru", "en"),
    ("Hej, sprawdź w Wikipedii Mikołaja Kopernika", "Mikołaja Kopernika", "pl"),
    ("Check Wikipedia for No Country for Old Men", "No Country for Old Men", "en"),
])
def test_the_ask_its_topic_and_its_language(said, topic, lang):
    assert enc.asks(said)
    assert enc.topic_of(said) == topic
    assert enc.language_of(said) == lang


@pytest.mark.parametrize("said", [
    "What's in Wikipedia news?", "Wikipedia headlines please", "did the wikipedia download work?",
    "What's the weather like?", "what is synesthesia?", "is the wikipedia job finished?",
    "tell me about the kiwix container",
])
def test_not_asked_of_the_encyclopedia(said):
    assert not enc.asks(said)


def test_wants_more():
    assert enc.wants_more("tell me more") and enc.wants_more("Go on.") and enc.wants_more("więcej")
    assert enc.wants_more("and what else?") and enc.wants_more("more about that please")
    # "more info" went to the LLM, which invented the castle's history
    for said in ("more info", "and more", "now give me details", "More details, please.",
                 "give me the details", "in more detail", "elaborate", "więcej szczegółów",
                 "szczegóły", "rozwiń"):
        assert enc.wants_more(said), said
    assert not enc.wants_more("tell me more about the fins")
    assert not enc.wants_more("more details about the owner")      # a specific ask: the tool
    assert not enc.wants_more("what's the weather")


def test_the_lead_is_read_without_the_furniture():
    title, text, items = enc.lead_of(ARTICLE)
    assert title == "Synesthesia"
    assert text.startswith("Synesthesia (American English) or synaesthesia (British English) "
                           "is a perceptual phenomenon")
    assert "[1]" not in text and "[2]" not in text                # reference marks
    assert "For other uses" not in text and "Neurology" not in text   # hatnote, infobox
    assert "How letters" not in text and "Not the lead" not in text   # figure, next section
    assert "ˌsɪnɪs" not in text and "It is pronounced." in text       # the IPA guide
    assert "colored. Some see days" in text                       # <br> is a space
    assert items == []
    assert len(enc.sentences(text)) == 6


def test_the_sections_follow_the_lead():
    """A one-sentence lead ("Kilcoe Castle") left nothing for "more info":
    the sections are the article too — not its references, see-also, navboxes."""
    title, lead, _items, sections = enc.page_of(ARTICLE)
    assert "Not the lead" not in lead and "Galton" not in lead
    assert sections == [
        ("Characteristics", "Not the lead. Grapheme-colour is the commonest form. "
                            "Chromesthesia, sound to colour."),      # the h3 folded in, the
        ("History", "Francis Galton described it in the 1880s."),    # list item kept, no [3],
    ]                                                                # no "edit", no navbox
    article = enc.Article(title, lead, "x", sections=sections)
    assert article.headings == ["Characteristics", "History"]
    parts = article.parts()
    assert parts[6] == "Characteristics: Not the lead." and parts[-1].startswith("History: ")
    assert article.section("history") == sections[1] and article.section("the owners") is None
    assert article.section("Characteristics of it") == sections[0]
    body = article.body(10_000)
    assert "\n\n== Characteristics ==\nNot the lead." in body and body.startswith(lead)
    assert "== History ==" not in article.body(len(lead) + 40)   # cut, at a sentence
    # Wikipedia's whole-page extract
    lead, sections = enc.split_extract(KILCOE["query"]["pages"][0]["extract"])
    assert lead == ("Kilcoe Castle is a 15th-century coastal tower house on an island called "
                    "Mannin Beg, in Roaringwater Bay, County Cork.")
    assert sections == [("History", "The castle was built around 1450 by the McCarthy clan. It "
                                    "held out until 1603. Actor Jeremy Irons bought it in 1998 "
                                    "and restored it. The walls were painted a peach colour.")]
    assert enc.split_extract("Just a lead. Two sentences.") == ("Just a lead. Two sentences.", [])
    assert enc.keep_sections([("References", "x"), ("Przypisy", "y"), ("Life", "")]) == []
    kept = enc.keep_sections([("A", "One. " * 10), ("B", "Two. " * 10)], limit=60)
    assert kept[0][0] == "A" and len(kept) == 2 and kept[1][1].endswith(".")


def test_a_disambiguation_page_lists_its_choices():
    title, text, items = enc.lead_of(CHOICES)
    article = enc.Article(title, text, "the house's own copy", items=items)
    assert title == "Mercury" and text == "Mercury may refer to:"
    assert items[:2] == ["Mercury (planet), the first planet from the Sun",
                         "Mercury (element), a chemical element"] and "Not the lead" not in items
    assert article.choices
    assert enc.Article("Mercury", "Mercury most commonly refers to:", "x", items=["a"]).choices
    assert not enc.Article("Mercury", "Mercury is a planet.", "x", items=["a"]).choices


def test_the_catalogue_the_search_and_the_suggestions_are_parsed():
    assert enc.parse_catalog(CATALOG) == {"en": ("wikipedia_en_all_maxi_2026-08", "August 2026"),
                                          "pl": ("wikipedia_pl_all_maxi_2026-08", "August 2026")}
    assert enc.parse_search(SEARCH, "wikipedia_en_all_maxi_2026-08") == \
        [("Synesthesia", "A/Synesthesia")]
    assert enc.suggestions(SUGGEST) == [("Synesthesia", "A/Synesthesia"),
                                        ("Synesthesia in art", "A/Synesthesia_in_art")]
    assert enc.suggestions([{"value": "Cork", "label": "Cork"}]) == [("Cork", "A/Cork")]
    assert enc.month_words("wikipedia_pl_all_maxi") == ""


def test_the_houses_copy_first_then_online_when_it_has_nothing():
    ext = FakeExt(pages())
    desk = enc.Encyclopedia(ext, clock=lambda: 1000.0)
    article, checked = desk.lookup("synesthesia")
    assert article.title == "Synesthesia" and article.where == "the house's own copy, August 2026"
    assert checked == ["local"] and article.lang == "en"
    assert [c[:2] for c in ext.calls] == [
        ("kiwix", "catalog"), ("kiwix", "suggest"), ("kiwix", "article")]
    assert ext.calls[1][2] == {"book": "wikipedia_en_all_maxi_2026-08", "term": "synesthesia"}
    # misspelt: no title starts with it, the full-text search has nothing — online, whose
    # search corrects it
    ext.calls.clear()
    article, checked = desk.lookup("synesthesis")
    assert article.where == "Wikipedia online" and article.title == "Synesthesia"
    assert checked == ["local", "online"] and "[1]" not in article.lead
    assert [c[:2] for c in ext.calls] == [                        # the catalogue is kept
        ("kiwix", "suggest"), ("kiwix", "search"), ("wikipedia", "search"),
        ("wikipedia", "article")]
    # "the French Revolution": tried without the article too
    ext.calls.clear()
    ext.pages[(enc.SOURCE_LOCAL, "suggest")] = lambda p: SUGGEST if p["term"] == "X" else []
    desk.lookup("the X")
    assert [c[2]["term"] for c in ext.calls if c[1] == "suggest"] == ["the X", "X"]
    ext.calls.clear()
    ext.pages[(enc.SOURCE_LOCAL, "suggest")] = lambda p: SUGGEST if p["term"] == "The X" else []
    desk.lookup("X")                                              # "The Beatles" for "Beatles"
    assert [c[2]["term"] for c in ext.calls if c[1] == "suggest"] == ["X", "The X"]
    # the full-text search finds what no title starts with
    ext.pages[(enc.SOURCE_LOCAL, "search")] = SEARCH
    article, checked = desk.lookup("colored letters")
    assert article.title == "Synesthesia" and checked == ["local"]


def test_the_copy_down_falls_back_and_is_not_tried_again_at_once():
    ext = FakeExt(pages(), down=(enc.SOURCE_LOCAL,))
    now = [1000.0]
    desk = enc.Encyclopedia(ext, clock=lambda: now[0])
    article, checked = desk.lookup("synesthesia")
    assert article.where == "Wikipedia online" and checked == ["online"]
    ext.down.clear()
    article, checked = desk.lookup("synesthesia")                 # within RETRY_S: online
    assert checked == ["online"]
    now[0] += enc.RETRY_S + 1
    article, checked = desk.lookup("synesthesia")
    assert checked == ["local"]
    # nothing reachable, nothing found
    ext = FakeExt(pages(), down=(enc.SOURCE_LOCAL, enc.SOURCE_PUBLIC))
    assert enc.Encyclopedia(ext).lookup("synesthesia") == (None, [])
    ext = FakeExt(pages(), local=False)
    assert enc.Encyclopedia(ext).lookup("dragons") == (None, ["online"])
    assert enc.Encyclopedia(FakeExt(pages(), local=False, public=False)).describe() \
        == "the house's copy off; off"


def test_the_notes_and_tell_me_more():
    now = [1000.0]
    desk = enc.Encyclopedia(FakeExt(pages()), clock=lambda: now[0])
    article, checked = desk.lookup("synesthesia")
    note = desk.note_for(article, "synesthesia", checked, n=2)
    assert note.startswith('[Wikipedia — "Synesthesia" (the house\'s own copy, August 2026): '
                           "the only facts to use about it. Answer in up to 2 spoken sentences")
    assert note.endswith("known as synesthetes.]") and "varies from person" not in note
    assert headlines.LAST_TOLD[0] == enc.NAME
    more = desk.more_note(n=2)
    assert more.startswith('[More from the Wikipedia article "Synesthesia": Awareness')
    assert desk.more_note(n=2).startswith("[More from")
    assert desk.more_note(n=3).startswith('[More from the Wikipedia article "Synesthesia": '
                                          "Characteristics: Not the lead. Grapheme")
    assert desk.more_note(n=2).startswith('[More from the Wikipedia article "Synesthesia": '
                                          "History: Francis Galton")
    assert desk.more_note(n=2) == enc.ALL_TOLD_NOTE.format(title="Synesthesia")
    headlines.LAST_TOLD[0] = "the Spark"                          # the Spark spoke since
    assert desk.more_note() is None
    headlines.LAST_TOLD[0] = enc.NAME
    now[0] += enc.RECENT_S + 1
    assert desk.more_note() is None                               # too long ago
    assert desk.note_for(None, "dragons", ["local", "online"]) == enc.NOT_FOUND.format(
        topic="dragons", checked="the house's own copy and online")
    assert desk.note_for(None, "dragons", []) == enc.UNREACHABLE
    article, checked = desk.lookup("Mercury")
    desk._ext.pages[(enc.SOURCE_LOCAL, "suggest")] = lambda p: [
        {"value": "Mercury", "kind": "path", "path": "A/Mercury"}]
    article, checked = desk.lookup("Mercury")
    note = desk.note_for(article, "Mercury", checked)
    assert note.startswith('[Wikipedia — "Mercury" (the house\'s own copy, August 2026) is a '
                           "disambiguation page: Mercury may refer to: It lists Mercury (planet)")


def injected(desk, said, shown=None):
    inj = enc.EncyclopediaInjector(desk, show=shown.append if shown is not None else None)
    context = LLMContext(messages=[{"role": "user", "content": STAMP + said}])
    asyncio.run(run_test(inj, frames_to_send=[LLMContextFrame(context=context),
                                              SleepFrame(0.2)]))
    content = context.get_messages()[-1]["content"]
    return content.split("\n", 1)[1] if "\n" in content else ""


def test_the_rule_reads_the_article_before_the_llm():
    desk = enc.Encyclopedia(FakeExt(pages()), clock=lambda: 1000.0)
    shown = []
    note = injected(desk, "Can you check in wikipedia what synesthesis is?", shown)
    assert note.startswith('[Wikipedia — "Synesthesia" (Wikipedia online)')
    assert shown == ["Synesthesia"]
    assert injected(desk, "tell me more").startswith("[More from the Wikipedia article")
    assert injected(desk, "Check Wikipedia") == enc.WHAT_NOTE
    assert injected(desk, "check that in Wikipedia") == ""      # the tool knows what "that" is
    assert injected(desk, "What's the weather like?") == ""
    assert injected(desk, "What's in Wikipedia news?") == ""
    desk = enc.Encyclopedia(FakeExt(pages(), down=(enc.SOURCE_LOCAL, enc.SOURCE_PUBLIC)))
    assert injected(desk, "look up quarks in wikipedia") == enc.UNREACHABLE


def test_the_tool():
    desk = enc.Encyclopedia(FakeExt(pages()), clock=lambda: 1000.0)
    t = enc.tool(desk)
    assert t.name == "wikipedia" and t.required == ["topic"]
    out = asyncio.run(t.run("Synesthesia"))
    assert out.startswith('Wikipedia, "Synesthesia" (the house\'s own copy, August 2026): '
                          "Synesthesia (American English)")
    assert "the article goes on; its sections: Characteristics; History (for one of them" in out
    assert headlines.LAST_TOLD[0] == enc.NAME and desk.more_note() is not None
    assert "no article on 'dragons'" in asyncio.run(t.run("dragons"))
    assert asyncio.run(t.run("  ")) == "no topic given"


def test_the_tool_reads_a_section_for_the_details():
    """"Do you have any info about Kilcoe Castle?" got its one-sentence lead; "more info"
    went to the news tool and the LLM invented the O'Driscolls."""
    ext = FakeExt(pages())
    ext.pages[(enc.SOURCE_PUBLIC, "search")] = lambda p: {"query": {"search": [
        {"title": "Kilcoe Castle"}]}} if "kilcoe" in p["q"].lower() else {"query": {"search": []}}
    desk = enc.Encyclopedia(ext, clock=lambda: 1000.0)
    t = enc.tool(desk)
    out = asyncio.run(t.run("Kilcoe Castle"))
    assert out.startswith('Wikipedia, "Kilcoe Castle" (Wikipedia online): Kilcoe Castle is a '
                          "15th-century coastal tower house")
    assert "History: The castle was built around 1450" in out          # a short lead: on
    assert out.endswith("its sections: History (for one of them, call wikipedia again with "
                        "section=…).")
    fetched = len(ext.calls)
    out = asyncio.run(t.run("Kilcoe Castle", section="history"))
    assert out == ('Wikipedia, "Kilcoe Castle", section History (Wikipedia online): The castle '
                   "was built around 1450 by the McCarthy clan. It held out until 1603. Actor "
                   "Jeremy Irons bought it in 1998 and restored it. The walls were painted a "
                   "peach colour.")
    assert len(ext.calls) == fetched                                    # the article kept
    assert desk.more_note() == enc.ALL_TOLD_NOTE.format(title="Kilcoe Castle")
    assert asyncio.run(t.run("Kilcoe Castle", section="owners")) == \
        'Wikipedia, "Kilcoe Castle" has no section \'owners\'; its sections: History'
    assert "section" in t.properties and t.required == ["topic"]


def test_the_spark_looks_in_wikipedia_first(monkeypatch):
    replies = [
        {"tool_calls": [{"id": "1", "function": {"name": "wikipedia", "arguments":
                                                 json.dumps({"topic": "synesthesia"})}}]},
        {"content": "Synesthesia is a perceptual phenomenon."},
    ]
    bodies = []

    def fake_post(req, timeout=None):
        bodies.append(json.loads(req.data))
        reply = replies.pop(0)

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": reply}]}).encode()

        return R()

    monkeypatch.setattr(web.urllib.request, "urlopen", fake_post)
    desk = enc.Encyclopedia(FakeExt(pages()), clock=lambda: 1000.0)
    logs = []
    cfg = {"base_url": "http://spark", "model": "m", "timeout_s": 60}
    ask, _ = web.researcher(cfg, object(), "English", log=logs.append, encyclopedia=desk)
    q = [{"role": "user", "content": "[19:50] What is synesthesia?"}]
    assert asyncio.run(ask(q)) == "Synesthesia is a perceptual phenomenon."
    names = [t["function"]["name"] for t in bodies[0]["tools"]]
    assert names == ["search_web", "fetch_url", "wikipedia"]
    system = bodies[0]["messages"][0]["content"]
    assert "look there FIRST, before any web search" in system and "Today is" in system
    result = json.loads(json.loads(bodies[1]["messages"][-1]["content"])["result"])
    assert result["title"] == "Synesthesia" and "perceptual phenomenon" in result["text"]
    assert result["sections"] == ["Characteristics", "History"]      # the body, headed
    assert "\n\n== History ==\nFrancis Galton" in result["text"]
    assert "section" in [p for p in bodies[0]["tools"][2]["function"]["parameters"]["properties"]]
    assert any("web: wikipedia 'synesthesia' -> \"Synesthesia\"" in m for m in logs)
    from mowca.activity import BOARD

    assert BOARD._active["outside"] == 0           # the house's copy: never the red bar
    # without the web, Wikipedia alone
    replies[:] = [{"content": "From Wikipedia."}]
    bodies.clear()
    ask, _ = web.researcher(cfg, None, "English", log=logs.append, encyclopedia=desk,
                            web=False)
    assert asyncio.run(ask(q)) == "From Wikipedia."
    assert [t["function"]["name"] for t in bodies[0]["tools"]] == ["wikipedia"]
    assert "Use it for anything an encyclopedia covers" in bodies[0]["messages"][0]["content"]


def test_a_random_article_worth_a_question(monkeypatch):
    """trivia.py: kiwix-serve's /random, skipping pages no question is made from."""
    monkeypatch.setattr(enc, "RANDOM_LEAD", 100)
    monkeypatch.setattr(enc, "RANDOM_SECTIONS", 1)
    served = [CHOICES, ARTICLE]                      # a disambiguation page, then an article
    ext = FakeExt(pages())
    ext.pages[(enc.SOURCE_LOCAL, "random")] = lambda p: served.pop(0)
    desk = enc.Encyclopedia(ext, clock=lambda: 1000.0)
    article = desk.random()
    assert article is not None and article.title == "Synesthesia"
    assert article.where == "the house's own copy, August 2026" and article.sections
    assert [c[1] for c in ext.calls if c[0] == enc.SOURCE_LOCAL and c[1] == "random"] == \
        ["random", "random"]
    assert ext.calls[-1][2] == {"book": "wikipedia_en_all_maxi_2026-08"}
    served[:] = [CHOICES] * 3
    assert desk.random(tries=3) is None
    # the copy off, or down: nothing
    assert enc.Encyclopedia(FakeExt(pages(), local=False), clock=lambda: 1000.0).random() is None
    down = enc.Encyclopedia(FakeExt(pages(), down=(enc.SOURCE_LOCAL,)), clock=lambda: 1000.0)
    assert down.random() is None


@pytest.mark.parametrize("title,skipped", [
    ("Category:Tango in Finland", True), ("List of rivers of Ireland", True),
    ("1987 in film", True), ("1987", True), ("March 4", True), ("Smith (surname)", True),
    ("Mercury (disambiguation)", True), ("Kentucky State Capitol", False),
    ("Brothers of Italy (film)", False), ("Kilcoe Castle", False),
])
def test_pages_no_question_is_made_from(title, skipped):
    assert bool(enc._NOT_QUIZ.search(title)) is skipped


def test_the_subject_without_the_ask_or_the_correction_around_it():
    assert enc.topic_of("No, I meant melancholic and look it up in Wikipedia.") == \
        "melancholic"
    assert enc.topic_of("No, no. Tell me about balencolic. Look it up in "
                                 "Wikipedia.") == "balencolic"
    assert enc.topic_of("Tell me about... Kinsale. Look it up in Wikipedia.") \
        == "Kinsale"
    assert enc.topic_of("Can you look up quarks in Wikipedia and read it?") == "quarks"
    assert enc.topic_of("Can you check Wikipedia? For the same thing, Amiga 2000.") == \
        "Amiga 2000"                                  # not the Amiga Ranger


def injected_after(desk, pieces):
    """The newest of these person messages through the rule, the others before it."""
    inj = enc.EncyclopediaInjector(desk)
    context = LLMContext(messages=[{"role": "user", "content": STAMP + p} for p in pieces])
    asyncio.run(run_test(inj, frames_to_send=[LLMContextFrame(context=context),
                                              SleepFrame(0.2)]))
    content = context.get_messages()[-1]["content"]
    return content.split("\n", 1)[1] if "\n" in content else ""


def test_an_ask_said_in_pieces_is_one_ask():
    """"Can you look up? Nikon F1." / "In Wikipedia.": nothing was looked up, and the LLM
    answered from memory, then spoke of "the Wikipedia article"."""
    desk = enc.Encyclopedia(FakeExt(pages()), clock=lambda: 1000.0)
    note = injected_after(desk, ["Can you look up? Synesthesia.", "In Wikipedia."])
    assert note.startswith('[Wikipedia — "Synesthesia"')
    assert enc.flat("Can you look up? Nikon F1. In Wikipedia.") == \
        "Can you look up Nikon F1 In Wikipedia"


def test_no_and_the_subject_after_an_article_looks_that_up():
    """"No, Amiga 2000." after the Amiga Ranger article was answered from memory."""
    now = [1000.0]
    desk = enc.Encyclopedia(FakeExt(pages()), clock=lambda: now[0])
    assert injected(desk, "No, Synesthesia.") == ""                  # no article before
    assert injected(desk, "Check Wikipedia for synesthesia").startswith("[Wikipedia —")
    assert injected(desk, "No, Synesthesia.") == ""                  # the same one
    assert injected(desk, "No, Synesthesia in art.").startswith('[Wikipedia — "Synesthesia"')
    assert injected(desk, "No, thanks.") == ""
    assert injected(desk, "No, it was 1987.") == ""
    now[0] += enc.CORRECTION_S + 1
    assert injected(desk, "No, Mercury.") == ""                      # long after: a reply
    assert enc.correction("Nope, the Commodore 64!") == "Commodore 64"
    assert enc.correction("No, I don't.") is None and enc.correction("No.") is None
