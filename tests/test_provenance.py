"""What each answer was built from (mowca/provenance.py): the ledger, the question, the note."""

from __future__ import annotations

import asyncio

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import deep, inject, introspect, irish, provenance, tools

STAMP = "[Tuesday 13 October 2026, 20:40 IST (UTC+01:00)] "


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def _fresh():
    provenance.LEDGER.clear()
    provenance.NEWS_FEEDS, provenance.SPARK_MODEL = "", ""
    yield
    provenance.LEDGER.clear()
    provenance.NEWS_FEEDS, provenance.SPARK_MODEL = "", ""


@pytest.mark.parametrize("said", [
    "What resources did you use to check that?",
    "What resources did you use?",
    "Which sources did you consult?",
    "What dictionary did you use for that?",
    "Where did you get that from?",
    "Where did that come from?",
    "How did you check that?",
    "How do you know that?",
    "How do you know?",
    "Did you look that up?",
    "Did you check that anywhere?",
    "Did you just make that up?",
    "Is that from a dictionary?",
    "Is that from your own memory?",
    "What was that based on?",
    "What's your source for that?",
    "What's the source of this information?",
    "That's the source of this information.",            # Whisper's "What's"
    "Who told you that?",
    "Skąd to wiesz?",
    "Z czego korzystałeś?",
    "Jakich źródeł użyłeś?",
    "Czy to sprawdziłeś?",
])
def test_asks_what_was_used(said):
    assert provenance.asks_used(said), said
    assert introspect.asks_sources(said), said          # the news and weather rules bow out


@pytest.mark.parametrize("said", [
    "What are your sources of information for weather and news?",
    "Where do you get your news from?",
    "Who tells you about the weather?",
    "What's the weather in Cork?",
    "Where was the Bunker Vinyl story from?",
    "Can you check in Wikipedia what synesthesia is?",
    "How do you know Alex?",
    "That's the source of this information, and it is wrong.",
])
def test_not_about_a_recent_answer(said):
    assert not provenance.asks_used(said), said


def test_the_ledger_keeps_one_entry_per_answer():
    clock = Clock()
    ledger = provenance.Ledger(clock)
    a = ledger.turn("How would you say hello in Irish?")
    assert ledger.turn("How would you say hello in Irish?") is a    # every rule, same message
    ledger.used(provenance.TRANSLATED_SPARK)
    ledger.used(provenance.TRANSLATED_SPARK)                        # once
    ledger.used(None)                                               # not a fact source
    assert a.used == [provenance.TRANSLATED_SPARK]
    clock.t += 30
    b = ledger.turn("What about Dia dhuit?")                        # the LLM alone
    assert b is not a and b.used == []
    clock.t += 30
    ledger.turn("What resources did you use?")
    ledger.skip()                                                   # not an answer to list
    assert [x.question for x in ledger.recent()] == ["What about Dia dhuit?",
                                                     "How would you say hello in Irish?"]
    clock.t += 10
    spark = ledger.answered("why is the sky blue?", ["careful thinking on the DGX Spark",
                                                     "a DuckDuckGo web search for 'sky blue'"],
                            by="the Spark")
    assert ledger.recent()[0] is spark and ledger.current() is not spark   # own, not a turn
    assert ledger.turn("Is that right?") is not spark
    clock.t += provenance.RECENT_S + 1
    assert ledger.recent() == []                                    # too long ago
    clock.t = 1000.0
    c = ledger.turn("How would you say hello in Irish?")            # the same words, much later
    assert c is not a


def test_notes_name_their_resources():
    d = provenance.describe_note
    assert d('[Wikipedia — "Kilcoe Castle" (the house\'s own copy, August 2026): the only '
             "facts …]") == ("Wikipedia — the house's own copy (the Kiwix file on gpubox, "
                             "August 2026), no Internet")
    assert d('[More from the Wikipedia article "X": …]') == "Wikipedia"
    assert d('[Wikipedia — "Synesthesia" (Wikipedia online): …]').startswith("Wikipedia online")
    assert d('[Wikipedia has no article on "dragons" (the house\'s own copy and online). Say '
             "so]") == "the house's own copy of Wikipedia and Wikipedia online was checked " \
                      "and has no such article"
    assert d("[Wikipedia cannot be reached right now …]").startswith("Wikipedia was tried")
    assert d('[An Gramadóir, the Irish grammar checker, on "tá mé": 1 issue(s) …]') == \
        provenance.GRAMADOIR
    assert d("[An Gramadóir, the Irish grammar checker, could not be reached (timed out); …]") \
        == provenance.GRAMADOIR_DOWN
    assert d("[An Gramadóir, the Irish grammar checker, is switched off, so …]") == \
        provenance.GRAMADOIR_OFF
    assert d("[Irish, from the dictionaries — BuNaMo …]") == provenance.IRISH_DICT
    assert d("[Japanese, from the dictionary …]") == provenance.JAPANESE_DICT
    assert d("[Calculated exactly for this question — use as given, do not recompute: 17 × "
             "23 = 391]") == provenance.ARITHMETIC
    assert d("[Calculated exactly for this question — use as given, do not recompute: 37 PLN "
             "= 8.70 EUR. Say the amount naturally…; the rate itself only if they asked for the "
             "rate…]") == provenance.CURRENCY
    assert d("[Weather for Cork: …]") == provenance.WEATHER
    assert d("[House machines: …]") == provenance.MACHINES
    assert d("[Your own battery — …]") == provenance.BATTERY
    assert d("[About Mowca itself — …]") == provenance.MYSELF
    assert d("[Wikipedia news: 1) …]") == provenance.WIKI_NEWS
    assert d("[Mowca sent this to the Spark …]") == provenance.TO_SPARK
    provenance.NEWS_FEEDS = "CorkBeo, RTÉ"
    note = d('[Cork news, today: "A story". Reported today by CorkBeo. "Another". Reported '
             "yesterday by RTÉ.]")
    assert note == ("my news archive on the Pi — the feeds of CorkBeo, RTÉ, read every quarter "
                    "of an hour (CorkBeo, RTÉ here)")
    assert d("[Showing on the screen: coral]") is None             # not a fact source
    assert d("[The person says your last answer may be wrong …]") is None
    assert d("[Who is speaking: Alex]") is None


def test_tools_name_their_resources():
    d = provenance.describe_tool
    assert d("calculate", "2 + 2 = 4") == provenance.ARITHMETIC
    assert d("convert_currency") == provenance.CURRENCY
    assert d("irish_check", "An Gramadóir finds 2 issue(s)") == provenance.GRAMADOIR
    assert d("irish_check", "An Gramadóir could not be reached") == provenance.GRAMADOIR_DOWN
    assert d("irish_lookup") == provenance.IRISH_DICT
    assert d("wikipedia", 'Wikipedia, "Kilcoe Castle" (the house\'s own copy, August 2026): …') \
        .startswith("Wikipedia — the house's own copy")
    assert d("wikipedia", 'Wikipedia, "X" (Wikipedia online): …').startswith("Wikipedia online")
    assert d("wikipedia", "Wikipedia has no article on 'dragons'; say so").endswith(
        "has no such article")
    assert d("wikipedia_detail", "headline: …") == provenance.WIKI_NEWS
    assert d("news_search").startswith("my news archive on the Pi")
    assert d("show_colour") is None
    assert d("something_new") == "the something_new tool"


def test_research_notes_become_resources():
    notes = ["search 'Kilcoe Castle owner': Kilcoe Castle - Wikipedia … | …",
             "page https://example.org/kilcoe (Kilcoe Castle, West Cork): The castle …",
             'Wikipedia "Kilcoe Castle" (the house\'s own copy, August 2026): Kilcoe …',
             'Wikipedia "Kilcoe Castle" (the house\'s own copy, August 2026): again']
    assert provenance.from_research(notes) == [
        "a DuckDuckGo web search for 'Kilcoe Castle owner', over the Internet",
        "the web page https://example.org/kilcoe (Kilcoe Castle, West Cork), over the Internet",
        'Wikipedia, "Kilcoe Castle" (Wikipedia — the house\'s own copy (the Kiwix file on '
        "gpubox, August 2026), no Internet)"]
    assert provenance.by_words("the Spark") == "careful thinking on the DGX Spark"
    provenance.SPARK_MODEL = "qwen3"
    assert provenance.by_words("Mowca's own check") == \
        "the DGX Spark checking my own earlier answer (qwen3)"
    assert provenance.by_words("the measurement").startswith("a measurement")
    assert provenance.by_words("the investigator on the Spark").startswith("the investigator")


def test_the_note_lists_the_answers_newest_first():
    now = 1000.0
    answers = [provenance.Answer("Is this correct: Conas ata tu?", now - 5,
                                 [provenance.GRAMADOIR]),
               provenance.Answer("What about Conas ata an aimsir?", now - 100, []),
               provenance.Answer("why is the sky blue?", now - 400,
                                 ["careful thinking on the DGX Spark"], by="the Spark")]
    note = provenance.describe(answers, now)
    assert note.startswith("[What you used for your recent answers — tell them exactly this")
    assert ('1) your answer to "Is this correct: Conas ata tu?" (just now — the latest, the '
            'one "that" or "this" means): An Gramadóir') in note
    assert ('2) your answer to "What about Conas ata an aimsir?" (2 min ago): nothing — that '
            "answer was your own language model's, from memory, unchecked") in note
    assert ('3) your answer, worked out by the Spark, to "why is the sky blue?" (7 min ago): '
            "careful thinking on the DGX Spark.") in note
    assert provenance.describe([], now) == provenance.NOTHING_RECENT


class Gramadoir(inject.ContextInjector):
    """A rule that answers from An Gramadóir — its note, as gaeilge.py's."""

    marks = ("[An Gramadóir",)

    async def note(self, text, messages):
        if "correct" in text:
            return '[An Gramadóir, the Irish grammar checker, on "Conas ata tu?": 2 issue(s).]'
        return None


def ask(context, *rules):
    """The person's newest message through these rules (classes: a processor lives in one
    event loop), in order; the message after."""
    from pipecat.pipeline.pipeline import Pipeline

    asyncio.run(run_test(Pipeline([r() for r in rules]),
                         frames_to_send=[LLMContextFrame(context=context)]))
    return context.get_messages()[-1]["content"]


def test_the_rule_answers_from_the_record_not_the_context():
    """asked what it used, Mowca named "Wiktionary and Tatoeba" for an answer
    nothing had checked; the record says what each answer was really built from."""
    said = ["How would you say hello in Irish?", "What about Dia dhuit?",
            "Is this sentence correct: Conas ata tu?", "What resources did you use?"]
    messages = []
    rule, asker = Gramadoir, provenance.ProvenanceInjector
    # a translation by the Irish speaker: the Spark translated, abair.ie said it
    provenance.LEDGER.turn(said[0])
    for what in irish.used_for(irish.Said("hello", "Dia dhuit", "spark"), "new"):
        provenance.LEDGER.used(what)
    provenance.LEDGER.used(provenance.ABAIR)
    messages += [{"role": "user", "content": STAMP + said[0]},
                 {"role": "assistant", "content": "In Irish, hello is: Dia dhuit"}]
    # the LLM alone: the rules ran, none answered
    messages.append({"role": "user", "content": STAMP + said[1]})
    ask(LLMContext(messages=messages), rule, asker)
    messages.append({"role": "assistant", "content": "Dia dhuit is also right."})
    # An Gramadóir
    messages.append({"role": "user", "content": STAMP + said[2]})
    content = ask(LLMContext(messages=messages), rule, asker)
    assert "[An Gramadóir" in content
    messages[-1]["content"] = content
    messages.append({"role": "assistant", "content": "Two issues: ata and tu."})
    # the question
    messages.append({"role": "user", "content": STAMP + said[3]})
    content = ask(LLMContext(messages=messages), rule, asker)
    note = content.split("\n", 1)[1]
    assert note.startswith("[What you used for your recent answers")
    assert ('1) your answer to "Is this sentence correct: Conas ata tu?" (just now — the '
            'latest, the one "that" or "this" means): '
            "An Gramadóir, Kevin Scannell's Irish grammar checker at cadhan.com, over the "
            "Internet.") in note
    assert ('2) your answer to "What about Dia dhuit?" (just now): nothing — that answer was '
            "your own language model's, from memory, unchecked; say so plainly.") in note
    assert ('3) your answer to "How would you say hello in Irish?" (just now): the DGX Spark\'s '
            "model translated it (thinking off); abair.ie's Neasa voice (Trinity College "
            "Dublin, over the Internet) to say the Irish.") in note
    assert "Wiktionary" not in note and "4)" not in note          # this question is not listed
    # nothing lately: say so
    provenance.LEDGER.clear()
    messages.append({"role": "user", "content": STAMP + "Where did you get that from?"})
    content = ask(LLMContext(messages=messages), asker)
    assert content.endswith(provenance.NOTHING_RECENT)


def test_an_answer_never_given_is_not_listed():
    """"Hey." cut in on the Wikipedia answer and was cut off in turn: listed newest, with the
    weather note it got, so "this information" was taken for it — and Mowca said its own
    memory."""
    messages = []
    provenance.LEDGER.turn("Check Wikipedia for Amiga 2000.")
    provenance.LEDGER.used(provenance.wikipedia_where("(the house's own copy, August 2026)"))
    messages += [{"role": "user", "content": STAMP + "Check Wikipedia for Amiga 2000."},
                 {"role": "assistant", "content": "The Amiga 2000 is a personal computer —"}]
    provenance.LEDGER.turn("Hey.")
    provenance.LEDGER.used("Met Éireann's forecast")
    messages.append({"role": "user", "content": STAMP + "Hey."})
    messages.append({"role": "user", "content": STAMP + "What's the source of this information?"})
    note = ask(LLMContext(messages=messages), provenance.ProvenanceInjector).split("\n", 1)[1]
    assert '1) your answer to "Check Wikipedia for Amiga 2000." (just now — the latest' in note
    assert "Hey." not in note and "Met Éireann" not in note


def test_the_irish_speakers_record():
    s = irish.Said
    u = irish.used_for
    assert u(s("hello", "Dia dhuit", "spark"), "new") == [provenance.TRANSLATED_SPARK]
    assert u(s("hello", "Dia dhuit", "fast"), "new", ["dictionary"]) == [
        provenance.TRANSLATED_FAST, provenance.IRISH_DICT + " — for the words"]
    assert u(s("Clonakilty", "Cloich na Coillte", "place"), "new", ["places", "spark"]) == [
        provenance.TRANSLATED_FAST, provenance.PLACES, provenance.SPARK_CHECK]
    assert u(s("Dia dhuit", "Dia dhuit", "as given"), "new") == [provenance.AS_GIVEN]
    assert u(s("hello", "Dia dhuit", "spark"), "spark") == [provenance.SPARK_CHECK]
    assert u(s("hello", "Dia dhuit", "fast"), "again") == ["the translation already given, "
                                                           "said again"]


def test_a_tool_call_is_recorded():
    registered = {}

    class FakeLLM:
        def register_function(self, name, handler):
            registered[name] = handler

    tools.register(FakeLLM(), tools.calc_tools(), log=lambda m: None)

    class Params:
        def __init__(self):
            self.arguments = {"expression": "2+2"}

        async def result_callback(self, result):
            pass

    provenance.LEDGER.turn("what's 2 + 2?")
    asyncio.run(registered["calculate"](Params()))
    assert provenance.LEDGER.recent()[0].used == [provenance.ARITHMETIC]


def test_a_deep_answer_is_recorded_with_its_research():
    NOW = 1000.0

    async def spark(messages):
        provenance.research(messages[-1]["content"], ["search 'sky blue': …"])
        return "SHORT: Rayleigh scattering. FULL: Sunlight scatters off air molecules."

    async def scenario():
        desk = deep.DeepDesk(spark, clock=lambda: NOW, log=lambda m: None)
        desk.start("why is the sky blue?", [{"role": "user", "content": "why is the sky blue?"}])
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    a = provenance.LEDGER.recent()[0]
    assert a.by == "the Spark" and a.question == "why is the sky blue?"
    assert a.used == ["careful thinking on the DGX Spark",
                      "a DuckDuckGo web search for 'sky blue', over the Internet"]


def test_introspect_leaves_a_recent_answers_sources_to_the_ledger():
    known = introspect.load()
    me = introspect.Self({}, sources=lambda: "from the Internet: …")
    context = LLMContext(messages=[{"role": "user",
                                    "content": STAMP + "What's your source for that?"}])
    asyncio.run(run_test(introspect.SelfInjector(me),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert "[About Mowca itself" not in context.get_messages()[-1]["content"]
    assert introspect.topics_in("What are your sources for the weather?", known) == ["sources"]
