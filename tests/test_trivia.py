"""Trivia questions: from a resource, the answer kept and judged in code (trivia.py)."""

from __future__ import annotations

import asyncio

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import places, provenance, trivia
from mowca.encyclopedia import Article
from mowca.newsarchive import Item

STAMP = "[Thursday 15 October 2026, 20:10 IST (UTC+01:00), voice: Alex] "


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(trivia, "OPEN", [None])
    monkeypatch.setattr(trivia, "LAST_AT", [-1e9])
    monkeypatch.setattr(trivia, "LAST_KIND", [""])
    monkeypatch.setattr(trivia, "LAST_RESOURCE", [""])


# ------------------------------------------------------------------ asking ----

@pytest.mark.parametrize("said,recent,expected", [
    ("Can you give me any trivia question?", False, True),
    ("Some other trivia question please", False, True),
    ("More trivia questions please", False, True),
    ("Some world knowledge question please", False, True),
    ("quiz me", False, True),
    ("Test me on kanji", False, True),
    ("ask me something", False, True),
    ("Ask me a question", False, True),
    ("a language question, please", False, True),
    ("another one", True, True),
    ("Next!", True, True),
    ("ok, one more please", True, True),
    ("another one", False, False),                 # nothing asked lately
    ("I have a question about the weather", False, False),
    ("what's the news?", False, False),
    ("can I ask you a question?", False, False),
    ("what was the question?", False, False),
    ("set a timer for five minutes", False, False),
])
def test_asks(said, recent, expected):
    assert trivia.asks(said, recent) is expected


@pytest.mark.parametrize("said,kind", [
    ("Some world knowledge question please", "wikipedia"),
    ("a history question", "wikipedia"),
    ("quiz me on kanji", "kanji"),
    ("a Japanese question", "japanese"),
    ("an Irish word question", "irish"),
    ("a question from the news", "news"),
    ("quiz me on Irish towns", "places"),
    ("a language question", "language"),
    ("Can you give me any trivia question?", ""),
])
def test_the_kind_asked_for(said, kind):
    assert trivia.kind_of(said) == kind


def test_the_level_asked_for():
    assert trivia.level_of("quiz me on N5 kanji") == 5
    assert trivia.level_of("a JLPT 3 kanji") == 3 and trivia.level_of("quiz me") is None


# ----------------------------------------------------------------- judging ----

def q(accepted, check=None, kind="places", text="Which county is Kinsale in?"):
    return trivia.Question(kind, text, "County Cork", accepted, "Kinsale is in County Cork",
                           provenance.PLACES, "Ireland quiz", check=check)


@pytest.mark.parametrize("said,verdict", [
    ("Dublin", "right"), ("It's Dublin, I think.", "right"), ("dublin", "right"),
    ("County Dublin", "right"), ("Dubin", "right"),                 # as the recogniser heard
    ("Doblin", "close"), ("Paris", "wrong"), ("Cork", "wrong"),
    ("I don't know", "pass"), ("pass", "pass"), ("no idea", "pass"), ("nie wiem", "pass"),
    ("what's the weather like?", None), ("thanks", None), ("another one", None),
    ("quiz me", None), ("Can you set a timer for five minutes please?", None),
    ("I was thinking it might be somewhere in the south of the country near the coast", None),
])
def test_judging_against_the_record(said, verdict):
    assert trivia.judge(q(["Dublin"]), said) == verdict


def test_numbers_forms_and_the_resources_own_check():
    assert trivia.judge(q(["4"]), "four") == "right"           # "4" was called "Close"
    assert trivia.judge(q(["4"]), "4") == "right" and trivia.judge(q(["4"]), "five") == "wrong"
    jp = q(["月曜日", "げつようび", "getsuyoubi", "getsuyobi", "月曜", "getsuyou", "getsuyo"])
    assert trivia.judge(jp, "getsuyōbi") == "right" and trivia.judge(jp, "月曜日") == "right"
    assert trivia.judge(jp, "getsuyou") == "right" and trivia.judge(jp, "nichiyoubi") == "wrong"
    irish = q(["teach"], check=lambda s: s.strip().lower() in ("teach", "tigh", "tí", "tithe"))
    assert trivia.judge(irish, "tigh") == "right"              # was marked wrong
    assert trivia.judge(irish, "madra") == "wrong"
    assert trivia.norm("It's Dublin, I think") == "dublin"
    # the telling words: all of what was said is in the answer, at least half of its
    # telling words, and more than the question itself said
    pope = q(["Pope Adrian VI"], text="Which pope, the only Dutch one, was elected in 1522?")
    assert trivia.judge(pope, "Adrian") == "right" and trivia.judge(pope, "Adrian VI") == "right"
    assert trivia.judge(pope, "Pope") == "wrong" and trivia.judge(pope, "Pope Leo") == "wrong"
    nevada = q(["Tonopah, Nevada"], text="Which Nevada town boomed on silver after 1900?")
    assert trivia.judge(nevada, "Tonopah") == "right" and trivia.judge(nevada, "Nevada") == "wrong"
    show = q(["Stars in Their Eyes"], text="Which ITV show had singers impersonate stars?")
    assert trivia.judge(show, "Stars in Their Eyes") == "right"
    assert trivia.judge(show, "Stars in your eyes") == "close"
    assert trivia.judge(show, "stars") == "wrong"
    assert trivia.norm("Co. Mayo") == "mayo" and trivia.norm("twenty") == "20"


def test_leaks():
    assert trivia.leaks("What is the Kilcoe Castle?", "Kilcoe Castle")
    assert not trivia.leaks("Which pope, the only Dutch one, was elected in 1522?",
                            "Pope Adrian VI")
    assert trivia.leaks("Which pope called Adrian was elected in 1522?", "Pope Adrian VI")
    assert not trivia.leaks("Which Nevada town boomed on silver after 1900?", "Tonopah, Nevada")
    assert trivia.leaks("Which castle near Ballydehob did Kilcoe's owner restore?", "Kilcoe Castle")
    assert not trivia.leaks("Which castle near Ballydehob did Jeremy Irons restore?",
                            "Kilcoe Castle")
    assert not trivia.leaks("Which county is Kinsale in?", "County Cork")
    assert trivia.leaks("Is Cork a county?", "Cork")


def test_the_question_the_llm_writes_is_checked(monkeypatch):
    replies = []
    monkeypatch.setattr(trivia, "_chat", lambda *a, **k: replies.pop(0))
    llm = {"base_url": "http://x", "model": "m"}
    replies.append("Which castle near Ballydehob was restored by Jeremy Irons?")
    assert trivia.write_question(llm, "facts", "Kilcoe Castle") == \
        "Which castle near Ballydehob was restored by Jeremy Irons?"
    replies.append("Kilcoe Castle is near Ballydehob.")               # not a question
    assert trivia.write_question(llm, "facts", "Kilcoe Castle") is None
    replies.append("Which castle is Kilcoe Castle?")                  # the answer in it
    assert trivia.write_question(llm, "facts", "Kilcoe Castle") is None
    replies.append("Sure! Which castle near Ballydehob was restored by an actor? Answer: Kilcoe")
    assert trivia.write_question(llm, "facts", "Kilcoe Castle") is None
    text = "Russia struck Ukraine's Izmail port and two cargo vessels near Odesa on Thursday."
    replies.append("Q: Which Ukrainian port did Russia strike on Thursday? | A: Izmail")
    assert trivia.write_news_question(llm, text) == \
        ("Which Ukrainian port did Russia strike on Thursday?", "Izmail")
    replies.append("Q: Which port was struck? | A: Mariupol")          # not in the text
    assert trivia.write_news_question(llm, text) is None
    replies.append("Which port was struck? Izmail.")                   # not the shape
    assert trivia.write_news_question(llm, text) is None
    replies.append("")                                                 # the LLM down
    assert trivia.write_question(llm, "facts", "Kilcoe Castle") is None


# ------------------------------------------------------------- the desk ----

class FakeEnc:
    def __init__(self, article=True, up=True):
        self.article, self.up = article, up

    def local(self):
        return self.up

    def random(self):
        return Article("Kilcoe Castle", "Kilcoe Castle is a 15th-century castle near "
                       "Ballydehob in County Cork. It was restored by the actor Jeremy Irons.",
                       "the house's own copy, August 2026", "en", [],
                       [("History", "Built by the McCarthys."), ("Today", "A home.")]) \
            if self.article else None


WINTER = {"id": 1, "kanji": ["冬"], "readings": ["ふゆ"], "common": True, "rank": 1,
          "senses": [{"pos": ["noun"], "misc": [], "gloss": ["winter"]}], "english": "winter"}
WINTER_TERM = {"id": 2, "kanji": ["冬期"], "readings": ["とうき"], "common": True, "rank": 9,
               "senses": [{"pos": ["noun"], "misc": [], "gloss": ["winter", "wintertime"]}]}
WATER = {"literal": "水", "meanings": ["water"], "kun": ["みず"], "on": ["スイ"], "jlpt": "4",
         "grade": "1", "strokes": "4", "freq": "223", "radical": "85", "nanori": []}


class FakeJapanese:
    def ready(self):
        return True

    def random_common(self):
        return WINTER

    def words_for(self, english, limit=3, kanji_first=False):
        return [WINTER, WINTER_TERM] if english == "winter" else []

    def random_kanji(self, level=None):
        return WATER if level in (None, 4) else None          # KANJIDIC's old scale

    def kanji(self, ch):
        return WATER if ch == "水" else None

    def components(self, ch):
        return None

    def word(self, text, limit=4):
        return []


TEACH = {"id": 7, "word": "teach", "pos": "noun", "gender": "masc", "forms": [], "ipa": [],
         "etymology": "", "senses": [{"glosses": ["house"], "tags": [], "examples": []}],
         "english": "house"}


class FakeGaeilge:
    def ready(self):
        return True

    def random_noun(self):
        return TEACH

    def words_for(self, english, limit=3):
        return [TEACH] if english == "house" else []

    def variant_of(self, said, word):
        return said.strip().lower() in ("teach", "tigh", "tí", "tithe")

    def headwords(self, text):
        return []


IZMAIL = Item(guid="g1", feed="world", title="Russia strikes Izmail port", description="",
              link="", path="", published=1_760_500_000.0, scope="world", source="rte", id=1322,
              gist="Russia struck Ukraine's Izmail port and two cargo vessels near Odesa on "
                   "Thursday", importance=4)


class FakeArchive:
    def published_between(self, start, end, **kw):
        return [IZMAIL]


class FakeNews:
    archive = FakeArchive()

    def credit(self, it):
        return "RTÉ News"


class Screen:
    def __init__(self):
        self.captions, self.drawn = [], []

    def show(self, text):
        self.captions.append(text)


class Writer:
    def __init__(self, screen):
        self.screen = screen

    def put(self, text, about="", colour="", quiz=False, pixels=None):
        self.screen.drawn.append((text, quiz))
        return (f'[Showing on the screen now: "{text}" — {about}. It is a quiz: ask what it '
                "means.]" if quiz else f'[Showing on the screen now: "{text}" — {about}.]')


def desk(monkeypatch, screen=None, **kw):
    monkeypatch.setattr(trivia, "write_question",
                        lambda llm, facts, answer, log=None: "Which castle near Ballydehob was "
                                                             "restored by the actor Jeremy Irons?")
    monkeypatch.setattr(trivia, "write_news_question",
                        lambda llm, text: ("Which Ukrainian port did Russia strike on "
                                           "Thursday?", "Izmail"))
    screen = screen or Screen()
    args = {"encyclopedia": FakeEnc(), "japanese": FakeJapanese(), "gaeilge": FakeGaeilge(),
            "news": FakeNews(), "gazetteer": places.Gazetteer(),
            "llm": {"base_url": "http://x", "model": "m"}, "show": screen.show,
            "writer": Writer(screen), "clock": lambda: 1_760_600_000.0}
    args.update(kw)
    return trivia.Desk(**args), screen


def test_each_kind_of_question(monkeypatch):
    d, screen = desk(monkeypatch)
    assert d.kinds() == ["wikipedia", "japanese", "kanji", "irish", "news", "places"]
    w = d.make("wikipedia")
    assert w.text == "Which castle near Ballydehob was restored by the actor Jeremy Irons?"
    assert w.answer == "Kilcoe Castle" and "Kilcoe Castle" in w.accepted
    assert w.resource == 'Wikipedia, "Kilcoe Castle" (the house\'s own copy, August 2026)'
    assert w.facts.startswith("Kilcoe Castle is a 15th-century castle")
    j = d.make("japanese")
    assert j.text == 'What is the Japanese word for "winter"?' and j.answer == "冬 (ふゆ, fuyu)"
    assert {"冬", "ふゆ", "fuyu", "冬期", "touki", "toki"} <= set(j.accepted) and j.draw == "冬"
    assert j.resource == provenance.JAPANESE_DICT and "冬 (ふゆ, fuyu) — winter" in j.facts
    k = d.make("kanji", level=5)                        # N5 asked: the old scale's 4
    assert k.text == "What does the kanji on the screen mean?" and k.answer.startswith("水 — water")
    assert "water" in k.accepted and screen.drawn == [("水", True)]
    assert k.shown.startswith('\n[Showing on the screen now: "水" — a kanji to guess (JLPT level '
                              '4 of 4, 4 the easiest)') and "It is a quiz" in k.shown
    assert d.make("kanji", level=1) is None and "kanji resource gave no question" in d.why
    i = d.make("irish")
    assert i.text == 'What is the Irish for "house"?' and i.answer == "teach (masculine)"
    assert i.check("tigh") and not i.check("madra") and i.resource == provenance.IRISH_DICT
    n = d.make("news")
    assert n.text == "From this week's news: Which Ukrainian port did Russia strike on Thursday?"
    assert n.answer == "Izmail" and n.accepted == ["Izmail"]
    assert n.resource.startswith("my news archive on the Pi") and n.resource.endswith("(RTÉ News)")
    assert "Izmail port" in n.facts and "RTÉ News, Wednesday 15 October" in n.facts
    p = d.make("places")
    assert p.text.startswith("Which county is ") and p.answer.startswith("County ")
    assert p.answer[len("County "):] in p.accepted and p.resource == provenance.PLACES
    town = p.text[len("Which county is "):-len(" in?")]
    assert p.answer[len("County "):].lower() not in town.lower()     # not Cork in Cork
    lang = d.make("language")
    assert lang.kind in ("japanese", "irish")
    for _ in range(8):
        assert d.make("", last="wikipedia").kind != "wikipedia"


def test_towns_and_county_names():
    g = places.Gazetteer()
    towns = g.towns(5000)
    assert 100 < len(towns) < 200 and towns[0].name == "Dublin"
    assert all(t.population >= 5000 and t.kind.startswith("P.PPL") for t in towns)
    assert not any(t.kind == "P.PPLX" for t in towns)                 # no districts
    names = {t.name for t in towns}
    assert {"Kinsale", "Carrigaline", "Mallow", "Galway", "Letterkenny"} <= names
    assert trivia.county_name("Mayo County") == "Mayo"
    assert trivia.county_name("Dublin City") == "Dublin"
    assert trivia.county_name("South Dublin") == "Dublin"
    assert trivia.county_name("Fingal") == "Dublin"
    assert trivia.county_name("Dún Laoghaire-Rathdown") == "Dublin"
    assert trivia.county_name("Cork") == "Cork"


def test_no_resource_no_question(monkeypatch):
    d, _ = desk(monkeypatch, encyclopedia=None, japanese=None, gaeilge=None, news=None,
                gazetteer=None)
    assert d.kinds() == [] and d.make() is None
    assert d.why == "none of the house's resources for questions is available"
    d, _ = desk(monkeypatch, japanese=None, gaeilge=None)
    assert d.make("language") is None
    assert d.why == "there is no resource for language questions here"
    d, _ = desk(monkeypatch, encyclopedia=FakeEnc(article=False), japanese=None, gaeilge=None,
                news=None, gazetteer=None)
    assert d.make() is None and d.why == "the wikipedia resource gave no question"
    d, _ = desk(monkeypatch, encyclopedia=FakeEnc(up=False), japanese=None, gaeilge=None,
                news=None)
    assert d.kinds() == ["places"]
    d, _ = desk(monkeypatch, llm=None)
    assert d.kinds() == ["japanese", "kanji", "irish", "places"]    # the LLM writes those


# ---------------------------------------------------------------- the rule ----

def ask(rule, messages):
    context = LLMContext(messages=messages)
    asyncio.run(run_test(rule, frames_to_send=[LLMContextFrame(context=context)]))
    return context.get_messages()[-1]["content"]


def test_the_rule_asks_from_a_resource_keeps_the_answer_and_judges(monkeypatch):
    """the LLM quizzed Alex on what it had just said and on family matters,
    and called "4" close. The question comes from a resource, the answer never reaches
    the LLM until it is judged here."""
    d, screen = desk(monkeypatch, japanese=None, gaeilge=None, news=None, gazetteer=None)
    now = [1000.0]
    logged = []
    rule = lambda: trivia.TriviaInjector(d, log=logged.append, clock=lambda: now[0])  # noqa: E731
    note = ask(rule(), [{"role": "user",
                        "content": STAMP + "Can you give me any trivia question?"}])
    assert "[Trivia question, from Wikipedia, \"Kilcoe Castle\" (the house's own copy, " \
           "August 2026): ask them exactly this, and nothing else" in note
    assert '"Which castle near Ballydehob was restored by the actor Jeremy Irons?"' in note
    assert "Kilcoe" not in note.split("ask them exactly")[1].split("Ballydehob")[0]
    assert note.count("Kilcoe") == 1                   # only in the resource's name
    assert '[Showing on the screen now: "Wikipedia quiz"' in note
    assert screen.captions == ["Wikipedia quiz"]
    assert trivia.OPEN[0] is not None and trivia.LAST_KIND[0] == "wikipedia"
    assert provenance.describe_note(note.split("\n", 1)[1]) == \
        'Wikipedia, "Kilcoe Castle" (the house\'s own copy, August 2026)'
    # a wrong answer
    now[0] += 20
    note = ask(rule(), [{"role": "user", "content": STAMP + "Blarney Castle"}])
    assert note.startswith(STAMP + "Blarney Castle\n[Trivia — your question \"Which castle")
    assert 'was answered "Blarney Castle": WRONG. Say plainly it is wrong — never \'close\' — ' \
           "and give the answer: Kilcoe Castle. The facts: Kilcoe Castle is a 15th-century" in note
    assert screen.captions[-1] == "Kilcoe Castle" and trivia.OPEN[0] is None
    assert '[Showing on the screen now: "Kilcoe Castle"' in note
    assert logged[-1] == "trivia: wrong — 'Blarney Castle' for 'Kilcoe Castle' (wikipedia)"
    # "another one" right after: a new question; a right answer, by its first word too
    now[0] += 20
    note = ask(rule(), [{"role": "user", "content": STAMP + "another one"}])
    assert "[Trivia question, from" in note and trivia.OPEN[0] is not None
    now[0] += 20
    note = ask(rule(), [{"role": "user", "content": STAMP + "Kilcoe, I think"}])
    assert 'was answered "Kilcoe, I think": RIGHT. Say they are right, and give the answer ' \
           "in full: Kilcoe Castle." in note
    # something else said while a question is open: dropped, nothing judged
    ask(rule(), [{"role": "user", "content": STAMP + "quiz me"}])
    now[0] += 20
    note = ask(rule(), [{"role": "user", "content": STAMP + "What's the weather like?"}])
    assert "[Trivia" not in note and trivia.OPEN[0] is None
    assert logged[-1] == "trivia: \"What's the weather like?\" is no answer — the question dropped"
    # an answer long after is nobody's
    ask(rule(), [{"role": "user", "content": STAMP + "quiz me"}])
    now[0] += trivia.RECENT_S + 1
    note = ask(rule(), [{"role": "user", "content": STAMP + "Kilcoe Castle"}])
    assert "[Trivia" not in note
    # "another one" long after the last question is not a request either
    assert "[Trivia" not in ask(rule(), [{"role": "user", "content": STAMP + "another one"}])


def test_giving_up_and_the_kanji_drawn_as_the_question(monkeypatch):
    d, screen = desk(monkeypatch, encyclopedia=None, gaeilge=None, news=None, gazetteer=None)
    now = [1000.0]
    rule = lambda: trivia.TriviaInjector(d, clock=lambda: now[0])  # noqa: E731
    note = ask(rule(), [{"role": "user", "content": STAMP + "Test me on N5 kanji"}])
    assert '"What does the kanji on the screen mean?"' in note and "water" not in note
    assert '[Showing on the screen now: "水"' in note and "It is a quiz" in note
    assert screen.drawn == [("水", True)] and screen.captions == []
    now[0] += 5
    note = ask(rule(), [{"role": "user", "content": STAMP + "I don't know"}])
    assert 'was answered "I don\'t know": NOT ANSWERED. They gave up: give the answer: 水 — ' \
           "water, read みず (mizu), スイ (sui)." in note
    assert screen.drawn[-1] == ("水", False)           # the answer drawn, with its reading
    # a Japanese word: judged by the dictionary's forms, in romaji too
    note = ask(rule(), [{"role": "user", "content": STAMP + "a Japanese question"}])
    assert '"What is the Japanese word for "winter"?"' in note and "fuyu" not in note
    now[0] += 5
    note = ask(rule(), [{"role": "user", "content": STAMP + "fuyu"}])
    assert 'RIGHT. Say they are right, and give the answer in full: 冬 (ふゆ, fuyu).' in note
    assert screen.drawn[-1] == ("冬", False)


def test_no_question_is_said_so_never_invented(monkeypatch):
    d, _ = desk(monkeypatch, encyclopedia=FakeEnc(article=False), japanese=None, gaeilge=None,
                news=None, gazetteer=None)
    note = ask(trivia.TriviaInjector(d, clock=lambda: 1.0),
               [{"role": "user", "content": STAMP + "quiz me"}])
    assert "[Trivia: no question could be made right now — the wikipedia resource gave no " \
           "question. Say so in one sentence; never make one up" in note
    assert trivia.OPEN[0] is None
    # asked for a kind the house has no resource for
    d, _ = desk(monkeypatch, japanese=None, gaeilge=None)
    note = ask(trivia.TriviaInjector(d, clock=lambda: 1.0),
               [{"role": "user", "content": STAMP + "a language question"}])
    assert "there is no resource for language questions here" in note


def test_a_long_title_is_no_answer(monkeypatch):
    """"Venues of the 2012 Summer Olympics and Paralympics" is a phrase; the next article."""
    titles = iter(["Venues of the 2012 Summer Olympics and Paralympics", "Kilcoe Castle"])

    class Enc(FakeEnc):
        def random(self):
            a = super().random()
            a.title = next(titles)
            return a

    d, _ = desk(monkeypatch, encyclopedia=Enc(), japanese=None, gaeilge=None, news=None,
                gazetteer=None)
    assert d.make("wikipedia").answer == "Kilcoe Castle"


def test_an_unsuitable_article_is_passed_over(monkeypatch):
    """A random article may be about anything (one was "Rape"): not for a
    household quiz; the next article."""
    articles = iter([Article("Rape", "Rape is sexual intercourse without consent.",
                             "the house's own copy, August 2026", "en", [], [("Law", "x")]),
                     Article("Kilcoe Castle", "Kilcoe Castle is a castle. It was restored.",
                             "the house's own copy, August 2026", "en", [], [("History", "x")])])

    class Enc(FakeEnc):
        def random(self):
            return next(articles)

    logged = []
    d, _ = desk(monkeypatch, encyclopedia=Enc(), japanese=None, gaeilge=None, news=None,
                gazetteer=None, log=logged.append)
    assert d.make("wikipedia").answer == "Kilcoe Castle"
    assert logged == ['trivia: "Rape" is not for a household quiz']


def test_the_rule_runs_before_the_request_rules():
    """Its note claims the message (inject.CLAIMS), so it must come before every rule
    that would read the answer as a request — the news rule did."""
    from pathlib import Path
    source = (Path(__file__).parents[1] / "src/mowca/pipeline.py").read_text()
    trivia_at = source.index("trivia.TriviaInjector(")
    for later in ("currency.CurrencyInjector(", "calc.CalcInjector(", "explore.ExploreInjector(",
                  "house.HouseInjector(", "weather.WeatherInjector(",
                  "newsarchive.NewsInjector(", "encyclopedia.EncyclopediaInjector("):
        assert trivia_at < source.index(later), later
