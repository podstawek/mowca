"""Wikipedia as a news source: parsing real saved pages."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, date, datetime
from pathlib import Path

from mowca import wikipedia as w

FIX = Path(__file__).parent / "fixtures" / "wikipedia"


def wikitext(name: str) -> str:
    return json.loads((FIX / name).read_text())["parse"]["wikitext"]


def test_in_the_news_stories_with_their_bold_article():
    itn = w.parse_in_the_news(wikitext("in_the_news.json"), date(2026, 9, 30))
    assert [h.article for h in itn] == ["2026 Bangkok floods", "46th Chess Olympiad",
                                        "2026 AFL Grand Final", "2026 Kohat attack"]
    assert itn[0].text == ("Flooding in Bangkok, Thailand, and the surrounding area leaves at "
                           "least 23 people dead.")                 # "(pictured)" dropped
    assert itn[0].day == date(2026, 9, 29) and all(h.top for h in itn)
    assert not any("Maureen Jones" in h.text for h in itn)         # not the recent deaths


def test_current_events_events_topics_and_articles():
    ce = w.parse_current_events(wikitext("current_events_2026_September_29.json"),
                                date(2026, 9, 29))
    assert len(ce) == 19
    first = ce[0]
    assert first.category == "Armed conflicts and attacks"
    assert first.topic == "Gaza war / Israeli settler violence"
    assert first.article == "Israeli settler violence"
    assert first.text.startswith("More than 100 Israeli settlers attack the Palestinian village")
    assert "[" not in first.full and "Reuters" not in first.full   # no refs or sources
    fda = next(h for h in ce if "Food and Drug" in h.text)
    assert fda.text.startswith("The U.S. Food and Drug Administration issues two recalls")


def test_clean_and_sentences():
    assert w.clean("'''[[2026 Bangkok floods|Flooding]]''' ''(pictured)'' in "
                   "[[Bangkok]] [https://x.org (Reuters)]") == "Flooding in Bangkok"
    assert w.sentences("Dr. Smith went to the U.S. today. He left.") == \
        ["Dr. Smith went to the U.S. today.", "He left."]


class FakeExternal:
    def __init__(self, pages):
        self.pages = pages

    async def aget_json(self, sid, endpoint, fallback=True, **params):
        key = endpoint + ("/" + params["day"] if "day" in params else "") + \
            ("/" + params["title"] if "title" in params else "")
        if key not in self.pages:
            raise KeyError(key)
        return self.pages[key], 0.0


def test_fetch_ranks_top_stories_first_and_merges_one_story_per_article():
    ext = FakeExternal({
        "in_the_news": json.loads((FIX / "in_the_news.json").read_text()),
        "current_events/2026_September_30":
            json.loads((FIX / "current_events_2026_September_30.json").read_text()),
        "current_events/2026_September_29":
            json.loads((FIX / "current_events_2026_September_29.json").read_text()),
    })
    now = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)
    try:
        headlines, _ = asyncio.run(w.fetch_headlines(ext, now))
    except KeyError:
        raise AssertionError("a missing day must not break the fetch") from None
    assert [h.top for h in headlines[:4]] == [True] * 4
    assert headlines[4].day == date(2026, 9, 30)                   # then newest day first
    piracy = [h for h in headlines if h.article == "Piracy off the coast of Somalia"]
    assert len(piracy) == 1 and "Five crew members" in piracy[0].full   # merged, not repeated


def test_article_lead_is_plain_sentences():
    ext = FakeExternal({"article_lead/2026 Bangkok floods":
                        json.loads((FIX / "article_lead_bangkok.json").read_text())})
    lead = asyncio.run(w.fetch_lead(ext, "2026 Bangkok floods", count=2))
    assert lead and "<" not in lead and len(w.sentences(lead)) <= 2
