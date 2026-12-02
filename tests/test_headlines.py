"""Headlines, a few at a time: the conversation (mowca/headlines.py)."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date
from pathlib import Path

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import headlines as hl
from mowca import wikipedia as w
from mowca.external import Unavailable

FIX = Path(__file__).parent / "fixtures" / "wikipedia"
STAMP = "[Wednesday 30 September 2026, 13:30 IST (UTC+01:00)] "
ASKED = f"Floods in Bangkok, chess in Samarkand. {hl.MORE_QUESTION}"


def headlines() -> list[w.Headline]:
    itn = w.parse_in_the_news(json.loads((FIX / "in_the_news.json").read_text())["parse"]
                              ["wikitext"], date(2026, 9, 30))
    ce = w.parse_current_events(json.loads((FIX / "current_events_2026_September_29.json")
                                           .read_text())["parse"]["wikitext"], date(2026, 9, 29))
    return itn + ce


def desk(items=None, fail=False, details=None):
    async def fetch():
        if fail:
            raise Unavailable("no network")
        return (headlines() if items is None else items), 0.0

    async def detail(title):
        return (details or {}).get(title, f"Lead of {title}.")

    source = hl.NewsSource("Wikipedia", re.compile(r"\bwiki\w*", re.I), fetch, detail,
                           credit="Wikipedia (Current events and In the news)")
    d = hl.HeadlineDesk(source, log=lambda m: None)
    asyncio.run(d.refresh())
    return d


def ask(d, text, previous=None):
    messages = ([{"role": "assistant", "content": previous}] if previous else []) + \
        [{"role": "user", "content": STAMP + text}]
    context = LLMContext(messages=messages)
    asyncio.run(run_test(hl.HeadlinesInjector(d),
                         frames_to_send=[LLMContextFrame(context=context)]))
    content = context.get_messages()[-1]["content"]
    return content[len(STAMP + text):].strip()


def test_asked_by_name_only():
    d = desk()
    for text in ("What's in Wikipedia news?", "Wikipedia headlines please",
                 "What are the latest from Wikipedia?", "Anything new on Wikipedia?",
                 "Read me the Wikipedia news", "Wiadomości z Wikipedii", "Co nowego na Wikipedii?"):
        assert d.intent(STAMP + text, None) == ("headlines", ""), text
    for text in ("What's in the news?", "any news?", "Tell me a joke", "Did the Wikipedia "
                 "download work?", "yes please", "more detail about the floods",
                 "Is the latest Wikipedia dump done?"):
        assert d.intent(STAMP + text, None) is None, text          # nothing told yet


def test_the_whole_conversation():
    d = desk()
    note = ask(d, "What's in Wikipedia news?")
    assert note.startswith("[Wikipedia news — headlines from Wikipedia")
    assert "1) Flooding in Bangkok" in note and "3) In Australian rules football" in note
    assert "4)" not in note                                        # at most three
    assert f'ask exactly: "{hl.MORE_QUESTION}"' in note and "gist" in note
    more = ask(d, "Yes please", previous=ASKED)
    assert more.startswith("[Wikipedia news — more headlines") and "Kohat" in more
    assert "Flooding in Bangkok" not in more                        # never repeated
    detail = ask(d, "Give me more detail about the chess news")
    assert detail.startswith("[Wikipedia article — more detail on the headline "
                             "\"The Chess Olympiad concludes")
    assert 'Wikipedia article "46th Chess Olympiad": Lead of 46th Chess Olympiad.' in detail
    assert "four to six" in detail
    second = ask(d, "Tell me more about the second one")
    assert "46th Chess Olympiad" in second


def test_runs_out_honestly_and_a_new_session_starts_over():
    d = desk(items=headlines()[:4])
    ask(d, "What's in Wikipedia news?")
    ask(d, "yes", previous=ASKED)
    assert "no more headlines" in ask(d, "yes", previous=ASKED)
    d.reset()
    assert "1) Flooding in Bangkok" in ask(d, "What's in Wikipedia news?")


def test_yes_counts_only_after_the_question():
    d = desk()
    ask(d, "What's in Wikipedia news?")
    assert ask(d, "yes", previous="The Brisbane Lions won.") == ""  # no question asked
    assert "more headlines" in ask(d, "more headlines")               # but asking works


def test_unreachable_says_so_never_invents():
    d = desk(fail=True)
    assert "can't be reached right now" in ask(d, "What's in Wikipedia news?")


def test_detail_on_an_unknown_topic_says_so_but_other_topics_pass_by():
    d = desk()
    ask(d, "What's in Wikipedia news?")
    note = ask(d, "tell me more about the volcano news from Iceland")
    assert note.startswith("[Wikipedia news: no headline about")
    assert ask(d, "tell me more about your battery") == ""        # not a news question


def test_details_are_prefetched_when_headlines_are_told():
    fetched = []

    d = desk()

    async def detail(title):
        fetched.append(title)
        return "x"

    d.source.fetch_detail = detail

    async def scenario():
        d.next_batch()
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert fetched == ["2026 Bangkok floods", "46th Chess Olympiad", "2026 AFL Grand Final"]


def test_a_question_racing_the_background_refresh_shares_its_fetch():
    d = desk()
    calls = []
    fetch = d.source.fetch

    async def counted():
        calls.append(1)
        await asyncio.sleep(0.01)
        return await fetch()

    d.source.fetch = counted

    async def scenario():
        return await asyncio.gather(d.refresh(), d.refresh())

    assert asyncio.run(scenario()) == [True, True] and len(calls) == 1


def test_yes_to_the_llms_own_offer_gets_the_real_headlines():
    d = desk()
    offer = "I can check the latest Wikipedia headlines for you. Would you like to hear them?"
    note = ask(d, "Yes, please.", previous=offer)
    assert note.startswith("[Wikipedia news — headlines") and "Flooding in Bangkok" in note


def test_a_request_split_in_two_is_read_as_one():
    d = desk()
    context = LLMContext(messages=[
        {"role": "user", "content": STAMP + "Any recent news from week two?"},
        {"role": "user", "content": STAMP + "Wikipedia"}])
    asyncio.run(run_test(hl.HeadlinesInjector(d),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert "[Wikipedia news — headlines" in context.get_messages()[-1]["content"]


def test_naming_the_source_after_a_news_offer_counts_as_yes():
    d = desk()
    note = ask(d, "Wikipedia", previous="Would you like me to check the latest headlines instead?")
    assert note.startswith("[Wikipedia news — headlines")
    assert ask(desk(), "Yes", previous="Would you like me to check the latest headlines?") == ""


def test_one_shared_word_does_not_make_a_match():
    d = desk()
    ask(d, "What's in Wikipedia news?")
    assert d.find("the solid-state batteries") is None            # "State" alone
    assert d.find("the chess news").article == "46th Chess Olympiad"


def test_details_come_with_the_background_refresh():
    """Asking for headlines must not reach the Internet when the background refresh
    already has their articles (the strip's red bar)."""
    fetched = []

    d = desk()

    async def detail(title):
        fetched.append(title)
        return "x"

    d.source.fetch_detail = detail

    async def scenario():
        await d.prefetch_top()
        before = len(fetched)
        d.next_batch()                        # telling the first three: nothing fetched
        await asyncio.sleep(0.05)
        return before

    before = asyncio.run(scenario())
    assert before == len(fetched) == len({h.article for h in d.headlines[:hl.PREFETCH]
                                          if h.article})


def test_stories_not_heard_are_told_next_time():
    """Four requests cut short passed over twelve stories."""
    from mowca import pacer

    d = desk(headlines() * 1)
    asyncio.run(d.refresh())
    pacer.UNHEARD[0] = None
    first = d.next_batch(2)
    d.headlines_note(first, more=False)
    give_back, pacer.PENDING[0] = pacer.PENDING[0], None
    pacer.UNHEARD[0] = lambda: give_back(1)                # one heard, then cut off
    again = d.next_batch(2)
    assert again[0] == first[1]                            # the unheard one comes first
    assert first[0] not in again and d.told[0] == first[0]

