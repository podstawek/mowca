"""Writing on the matrix (mowca/glyphs.py): a character, word or symbol, drawn as large as
fits — and never a colour by mistake ("the Japanese for water" showed blue)."""

from __future__ import annotations

import asyncio

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import colours, glyphs

STAMP = "[Friday 2 October 2026, 22:40 IST (UTC+01:00)] "
DEJAVU = glyphs.font_for("π") is not None


@pytest.fixture(autouse=True)
def nothing_on_the_screen(monkeypatch):
    """Each test starts with a blank screen (the shown-last state is module-wide)."""
    monkeypatch.setattr(glyphs, "SHOWN_AT", [-1e9])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", [""])
    monkeypatch.setattr(glyphs, "LAST_TEXT", [""])
    monkeypatch.setattr(glyphs, "LAST_ABOUT", [""])


@pytest.mark.parametrize("said,before,expected", [
    ("Show me the japanese character for water", "", True),
    ("Please show me the japanese for water", "", True),
    ("No, I mean Japanese kanji which means water",
     "Show me the japanese character for water", True),       # a follow-up
    ("Show me the Greek letter pi", "", True),
    ("write HELLO on the screen", "", True),
    ("Show me the word 'cześć'", "", True),
    ("show me coral", "", False),
    ("show me the news", "", False),
    ("What's the Japanese for water?", "", False),             # asked, not shown
    ("No, I mean Japanese kanji which means water", "What time is it?", False),
])
def test_requests(said, before, expected):
    assert glyphs.asks(said, before) is expected


def test_the_writer_records_what_the_writing_is():
    shown = []
    glyphs.Writer(lambda t, p, rgb: shown.append(t)).put("雲", "the kanji for cloud, read kumo")
    assert shown == ["雲"] and glyphs.LAST_TEXT[0] == "雲"
    assert glyphs.LAST_ABOUT[0] == "the kanji for cloud, read kumo"


def test_as_said():
    assert glyphs.as_said("write HELLO on the screen") == "HELLO"
    assert glyphs.as_said("Show me the word 'cześć'") == "cześć"
    assert glyphs.as_said("Show me the japanese character for water") is None


@pytest.mark.skipif(not DEJAVU, reason="no DejaVu font here")
def test_drawn_as_large_as_fits_and_crisp():
    pixels = glyphs.render("π")
    xs, ys = [x for x, _ in pixels], [y for _, y in pixels]
    assert max(ys) - min(ys) >= 14 and min(xs) >= 0 and max(xs) < 64 and max(ys) < 30
    assert glyphs.render("cześć") and glyphs.render("Ωμέγα")


def test_a_character_no_font_has_is_said_not_boxed(monkeypatch):
    monkeypatch.setattr(glyphs, "FONTS", [])
    shown = []
    note = glyphs.Writer(lambda t, px, rgb=None: shown.append(t)).put("水", "the kanji for water")
    assert shown == [] and "can't show it on your screen" in note and "fonts-unifont" in note


def test_the_rule_asks_the_fast_llm_and_colours_keep_out(monkeypatch):
    monkeypatch.setattr(glyphs, "pick", lambda *a, **k: ("π", "the Greek letter pi", ""))
    shown, coloured = [], []
    writer = glyphs.Writer(lambda t, px, rgb=None: shown.append(t),
                           llm={"base_url": "x", "model": "q"})
    palette = colours.Palette(lambda n, rgb: coloured.append(n))
    palette.put(colours.parse("blue"))                          # a colour shown just before
    coloured.clear()
    context = LLMContext(messages=[{"role": "user",
                                    "content": STAMP + "Show me the Greek letter pi"}])
    asyncio.run(run_test(glyphs.GlyphInjector(writer), frames_to_send=[
        LLMContextFrame(context=context)]))
    context2 = LLMContext(messages=[{"role": "user", "content": STAMP +
                                     "Please show me the japanese for water"}])
    asyncio.run(run_test(colours.ColourInjector(palette), frames_to_send=[
        LLMContextFrame(context=context2)]))
    if DEJAVU:
        assert shown == ["π"]
    assert coloured == []                                       # not "ocean blue" again


def test_the_tool():
    shown = []
    run = glyphs.tool(glyphs.Writer(lambda t, px, rgb=None: shown.append(t))).run
    assert "too long" in run("x" * 20)
    if DEJAVU:
        assert "Showing on the screen now" in run("π", "pi") and shown == ["π"]


UNIFONT = glyphs.font_for("水") is not None


@pytest.mark.parametrize("said,recent,expected", [
    ("Now the letter A", True, True),                 # missed without "show"
    ("And now the kanji for tree", True, True),
    ("Now the letter A", False, False),               # nothing shown lately: not a request
    ("I like the letter A", True, False),
])
def test_follow_ups_after_something_was_shown(said, recent, expected):
    assert glyphs.asks(said, recent=recent) is expected


def test_the_pick_sees_the_conversation(monkeypatch):
    import io
    import json

    sent = []

    def reply(request, timeout):
        sent.append(json.loads(request.data)["messages"][-1]["content"])
        return io.BytesIO(json.dumps({"choices": [{"message": {
            "content": "水 | the kanji for water, read mizu"}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    talk = glyphs.recent_talk([
        {"role": "user", "content": STAMP + "What's japanese for water\n[a note]"},
        {"role": "assistant", "content": "The Japanese word for water is mizu (水)."},
        {"role": "user", "content": STAMP + "Show me the kanji character"}])
    assert talk == ("Person: What's japanese for water\n"
                    "Mowca: The Japanese word for water is mizu (水).")
    assert glyphs.pick("http://x", "q", "Show me the kanji character", 5.0, talk) == \
        ("水", "the kanji for water, read mizu", "")
    assert "Conversation so far:" in sent[0] and "mizu" in sent[0]


def test_show_it_after_mowca_named_the_character(monkeypatch):
    """"Polish letter A ogonek" / "The screen shows the letter A with an ogonek: ą" / "Show it
    on the screen" showed the previous short answer again."""
    asked = []

    def pick(base, model, request, timeout, conversation=""):
        asked.append((request, conversation))
        return ("ą", "the letter A with an ogonek", "")

    monkeypatch.setattr(glyphs, "pick", pick)
    monkeypatch.setattr(glyphs, "SHOWN_AT", [-1e9])
    shown = []
    writer = glyphs.Writer(lambda t, px, rgb=None: shown.append(t),
                           llm={"base_url": "x", "model": "q"})
    context = LLMContext(messages=[
        {"role": "user", "content": STAMP + "Polish letter A ogonek"},
        {"role": "assistant", "content": "The screen shows the letter A with an ogonek: ą."},
        {"role": "user", "content": STAMP + "Show it on the screen"}])
    asyncio.run(run_test(glyphs.GlyphInjector(writer),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert asked and "ogonek" in asked[0][1]
    if DEJAVU:
        assert shown == ["ą"]
    # with nothing named before it, "show it" is the screen's own business
    asked.clear()
    context = LLMContext(messages=[
        {"role": "assistant", "content": "Lodz is in Poland."},
        {"role": "user", "content": STAMP + "Show it on the screen"}])
    asyncio.run(run_test(glyphs.GlyphInjector(writer),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert asked == []


def test_unclear_is_asked_not_claimed(monkeypatch):
    monkeypatch.setattr(glyphs, "pick", lambda *a, **k: ("", "", ""))
    context = LLMContext(messages=[{"role": "user",
                                    "content": STAMP + "Show me the kanji character"}])
    writer = glyphs.Writer(lambda t, px, rgb=None: None, llm={"base_url": "x", "model": "q"})
    asyncio.run(run_test(glyphs.GlyphInjector(writer),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert "Ask which one they mean" in context.get_messages()[-1]["content"]


def test_claims_of_showing():
    for reply in ("I've shown the letter A on the screen.", "The kanji for tree is on the "
                  "screen now.", "Here's the kanji for water on my display.",
                  "The screen shows the kanji for coal: 煤.", "The display now shows 水."):
        assert glyphs.claims_shown(reply), reply
    for reply in ("The Japanese word for water is mizu.", "It's eight in the evening."):
        assert not glyphs.claims_shown(reply), reply


def test_a_claim_with_nothing_shown_is_made_true(monkeypatch):
    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.tests.utils import SleepFrame

    monkeypatch.setattr(glyphs, "pick", lambda *a, **k: ("A", "the letter A", ""))
    monkeypatch.setattr(glyphs, "SHOWN_AT", [-1e9])
    shown = []
    writer = glyphs.Writer(lambda t, px, rgb=None: shown.append(t),
                           llm={"base_url": "x", "model": "q"})
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "Now the letter A"}])
    keeper = glyphs.ScreenKeeper(context, writer, colours.Palette(lambda n, rgb: None))
    asyncio.run(run_test(keeper, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame("I've shown the letter A on the screen."),
        LLMFullResponseEndFrame(), SleepFrame(0.3)]))
    if DEJAVU:
        assert shown == ["A"]


@pytest.mark.skipif(not UNIFONT, reason="Unifont is not installed here")
def test_a_kanji_is_nearly_doubled_and_crisp():
    pixels = glyphs.render("水")
    xs, ys = {x for x, _ in pixels}, {y for _, y in pixels}
    assert max(xs) - min(xs) + 1 == 30 and max(ys) - min(ys) + 1 == 30
    assert len(glyphs.render("日本")) > 0 and max(x for x, _ in glyphs.render("日本")) < 64


def test_stretch_keeps_every_row():
    rows = [[i % 3 == 0] for i in range(16)]
    tall = glyphs._stretch(rows, 30)
    assert len(tall) == 30
    assert [r for i, r in enumerate(tall) if i == 0 or r != tall[i - 1]] != []


def test_show_this_after_writing_is_writing_not_the_last_colour(monkeypatch):
    """blue, then 天気, then "show this to me in kana" — blue came back."""
    monkeypatch.setattr(glyphs, "LAST_SHOWN", [""])
    palette = colours.Palette(lambda n, rgb: None)
    palette.put(colours.parse("blue"))
    assert palette.request("show it again").name == "blue"     # a colour was last: again
    glyphs.Writer(lambda t, px, rgb=None: None).put("π")                  # then writing
    if DEJAVU:
        assert palette.request("show this to me in kana") is None
        assert palette.request("even darker") is None
    assert glyphs.asks("show this to me in kana")
    assert glyphs.asks("Can you write it in romaji?")
    assert glyphs.asks("and in romaji", recent=True)          # a follow-up, after writing
    assert not glyphs.asks("and in romaji", recent=False)


def test_a_word_too_wide_for_one_line_takes_two():
    """ありがとう is 80 px at Unifont's 16: it was said to have "no font"."""
    if glyphs.font_for("あ") is None or "unifont" not in glyphs.font_for("あ")[0]:
        pytest.skip("Unifont not installed")
    pixels = glyphs.render("ありがとう")
    assert pixels and all(0 <= x < 64 and 0 <= y < 30 for x, y in pixels)
    assert {y for _, y in pixels} & set(range(15)) and {y for _, y in pixels} & set(range(16, 30))
    assert glyphs.render("ありがとうございます") is None
    note = glyphs.note("ありがとうございます", "thank you very much", drawn=False)
    assert "too long for the screen" in note and "no font" not in note


@pytest.mark.parametrize("said,wanted", [
    ("show me a dog", "dog"), ("draw a dragon", "dragon"),
    ("can you show me a picture of a car?", "car"), ("pokaż mi psa", "psa"),
    ("show me a nice blue", None), ("show me coral", None), ("show me the news", None),
    ("show me your battery", None), ("show me what you can do", None),
])
def test_a_thing_to_show(said, wanted):
    """"show me a dog" is a request for its emoji."""
    assert glyphs.thing(said) == wanted


@pytest.mark.skipif(not UNIFONT, reason="Unifont is not installed here")
def test_emoji_are_drawn_in_their_colour():
    """Every emoji to Unicode 15.1 is in Unifont Upper; a picture gets the
    colour the LLM named, writing stays white."""
    for ch in "🐕🚗🐉🌳":
        assert glyphs.render(ch), ch
    drawn = []
    writer = glyphs.Writer(lambda t, px, rgb=None: drawn.append((t, rgb)))
    writer.put("🐕", "a dog", "brown")
    writer.put("水", "the kanji for water", "blue")          # writing: no colour
    writer.put("🐈\u200d⬛", "a black cat", "black")         # joined: its first picture;
    assert drawn == [("🐕", (165, 42, 42)), ("水", None), ("🐈", None)]  # black: white


@pytest.mark.parametrize("reply", ["none", "<emoji> | Mario | red", "Mario | a game character"])
def test_no_emoji_is_no_picture(monkeypatch, reply):
    """"for mario": the LLM gave back the format's own "<emoji>", and it was drawn.
    No emoji: nothing drawn, and Mowca says it can't draw it."""
    import io
    import json as _json

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    body = _json.dumps({"choices": [{"message": {"content": reply}}]}).encode()
    monkeypatch.setattr(glyphs.urllib.request, "urlopen", lambda *a, **k: Reply(body))
    assert glyphs.pick("http://x", "m", f"Show me Mario {glyphs.THING_HINT}") == \
        ("", glyphs.NO_PICTURE, "")
    note = glyphs.no_picture_note("Mario")
    assert "don't know how to draw Mario" in note and "never say something is on" in note


def test_an_emoji_turned_down_is_picked_again_without_it_or_there_is_none(monkeypatch):
    """🪑 was drawn for a table, twice; told "that's not a table" the LLM said
    "a table is 🪑, let me fix that". A rejection right after an emoji asks the picker
    again without it; the same one again, or none, is no picture."""
    import time

    monkeypatch.setattr(glyphs, "SHOWN_AT", [time.monotonic()])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["🪑"])
    monkeypatch.setattr(glyphs, "LAST_ABOUT", ["a table"])
    monkeypatch.setattr(glyphs, "REJECTED", ["", ""])
    assert glyphs.rejects("that's not a table") == "table"
    assert glyphs.rejects("still not table") == "table"
    assert glyphs.rejects("wrong one") == "table"                  # what it was drawn for
    assert glyphs.rejects("no, not that") == "table"
    assert glyphs.rejects("show me a cat") is None
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["水"])
    assert glyphs.rejects("that's not a table") is None            # writing: not this
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["🪑"])

    requests, answers = [], [("🪑", "a chair", "brown"), ("", glyphs.NO_PICTURE, "")]

    def pick(base, model, request, timeout=5.0, conversation=""):
        requests.append(request)
        return answers.pop(0)

    monkeypatch.setattr(glyphs, "pick", pick)
    writer = glyphs.Writer(lambda t, px, rgb=None: None, llm={"base_url": "x", "model": "q"})

    def injected(text):
        context = LLMContext(messages=[{"role": "user", "content": STAMP + text}])
        asyncio.run(run_test(glyphs.GlyphInjector(writer),
                             frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"]

    note = injected("that's not a table")
    assert "not 🪑, which was shown for it and turned down" in requests[0]
    assert "don't know how to draw table" in note                  # the same one again: none
    assert glyphs.REJECTED == ["🪑", "table"]
    note = injected("show me the emoji for table now")              # asked again: still excluded
    assert "not 🪑" in requests[1] and "don't know how to draw" in note
    note = injected("show me a cat")                                # another thing: as usual
    assert "not 🪑" not in requests[2]


def test_a_short_follow_up_after_an_emoji(monkeypatch):
    import time

    monkeypatch.setattr(glyphs, "SHOWN_AT", [time.monotonic()])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["🚀"])
    assert glyphs.another("for mail") == "mail" and glyphs.asks("for mario")
    assert glyphs.another("and a cat") == "cat"
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["水"])         # after writing: not an emoji
    assert glyphs.another("for mail") is None


def test_a_question_about_this_kanji_names_what_is_on_the_screen(monkeypatch):
    """"how is this kanji built?" after 雲 was drawn — the LLM, told nothing
    about the screen, explained a kanji from the day before instead."""
    import time

    monkeypatch.setattr(glyphs, "SHOWN_AT", [time.monotonic()])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["雲"])
    monkeypatch.setattr(glyphs, "LAST_ABOUT", ["the kanji for 'cloud', read kumo"])
    note = glyphs.about_this("Can you tell me more about how this kanji is built? What parts "
                             "does it consist of?")
    assert note == ('[The person\'s "this kanji" is what is on the screen: "雲" — the kanji '
                    "for 'cloud', read kumo. Answer about that, from what you know of it; "
                    "nothing else was asked about.]")
    assert glyphs.about_this("what does it mean?") and glyphs.about_this("how is that read?")
    assert glyphs.about_this("show this in kana") is None          # a request to draw
    assert glyphs.about_this("what's in the news?") is None
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["🚀"])                 # an emoji: no reading
    assert glyphs.about_this("what does it mean?") is None
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["雲"])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["answer"])          # covered by a caption
    assert glyphs.about_this("what does it mean?") is None
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "SHOWN_AT", [time.monotonic() - glyphs.RECENT_S - 1])
    assert glyphs.about_this("what does it mean?") is None


def test_and_for_coal_after_a_kanji_is_the_kanji_for_coal(monkeypatch):
    """"show me the kanji for rock" → 岩; "and for coal" was no request, so
    the LLM said the kanji for coal was on the screen while the screen said "Coal"."""
    import time

    monkeypatch.setattr(glyphs, "SHOWN_AT", [time.monotonic()])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["岩"])
    before = "show me the kanji for rock"
    assert glyphs.more_writing("and for coal", before) and glyphs.asks("and for coal", before)
    assert glyphs.another("and for coal") is None             # writing, not an emoji
    assert glyphs.asks("and for mercury", "and for coal")     # a chain of them
    assert not glyphs.asks("and for coal", "what's in the news?")
    assert not glyphs.asks("and for me", before)
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["answer"])     # the caption covered it
    assert glyphs.asks("and for coal", before)
    monkeypatch.setattr(glyphs, "SHOWN_AT", [-1e9])
    assert not glyphs.asks("and for coal", before)


def test_the_pick_names_the_screen_only_while_the_writing_is_up(monkeypatch):
    import io
    import json
    import time

    sent = []

    def reply(request, timeout):
        sent.append(json.loads(request.data)["messages"][-1]["content"])
        return io.BytesIO(json.dumps({"choices": [{"message": {
            "content": "炭 | the kanji for coal, read sumi"}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    monkeypatch.setattr(glyphs, "SHOWN_AT", [time.monotonic()])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["岩"])
    glyphs.pick("http://x", "q", "no, show me the kanji", 5.0, "Person: and for coal")
    assert "On the screen now: 岩" in sent[-1]
    from mowca import screen

    screen.answer_shown()                      # the caption "Coal" replaced the rock
    assert glyphs.LAST_SHOWN[0] == "answer"
    glyphs.pick("http://x", "q", "no, show me the kanji", 5.0, "Person: and for coal")
    assert "On the screen now" not in sent[-1]



def test_an_emoji_asked_for_by_name_is_not_the_news():
    """"emoji for ireland" read the Irish news."""
    from mowca import newsarchive  # noqa: F401 — the news rule checks glyphs.wants_picture

    for said in ("emoji for ireland", "the icon for mail", "flag of Poland"):
        assert glyphs.wants_picture(said) and glyphs.asks(said)
    assert not glyphs.wants_picture("What's the Irish news?")


def test_a_flag_is_not_drawn_as_letters():
    """Unifont draws 🇮🇪 as two boxed letters: flags come from flags.py's pictures."""
    assert glyphs.is_flag("🇮🇪") and not glyphs.is_flag("🐶")


def test_a_flag_code_from_the_llm_becomes_its_emoji(monkeypatch):
    """The LLM wrote Wales's hidden tags for Scotland: it gives the code, the emoji is
    built here."""
    import io
    import json as _json

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    body = _json.dumps({"choices": [{"message": {"content": "flag:gb-sct | the Scottish flag"}}]})
    monkeypatch.setattr(glyphs.urllib.request, "urlopen", lambda *a, **k: Reply(body.encode()))
    text, about, colour = glyphs.pick("http://x", "m", "Show me the Scottish flag")
    from mowca import flags

    assert flags.code_of(text) == "gb-sct" and about == "the Scottish flag" and colour == ""


def test_a_question_about_the_screen_is_not_the_news_and_draws_nothing():
    """"and what's on your screen now?" read the events in Cork."""
    for said in ("and what's on your screen now?", "What did you just show on your screen?"):
        assert glyphs.wants_picture(said) and not glyphs.asks(said)
    assert not glyphs.wants_picture("What's on in Cork this weekend?")


def test_several_at_once_are_drawn_together(monkeypatch):
    """"Show me 3 characters in Japanese: Man, Woman, Child": one line each from the
    LLM, only 男 drawn, and "all three" said."""
    import io
    import json

    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: io.BytesIO(
        json.dumps({"choices": [{"message": {"content":
            "男 | the kanji for man, read otoko\n女 | the kanji for woman, read onna\n"
            "子 | the kanji for child, read ko"}}]}).encode()))
    assert glyphs.pick("http://x", "q", "Show me 3 characters in Japanese: Man, Woman, "
                       "Child") == ("男 女 子", "the kanji for man, read otoko; the kanji "
                                    "for woman, read onna; the kanji for child, read ko", "")
    assert glyphs.one_line("水 | the kanji for water, read mizu") == \
        "水 | the kanji for water, read mizu"


@pytest.mark.parametrize("said", [
    "Show me random JLPT 2 level kanji and ask me the meaning to see if I get it right",
    "No, I said show me random JLPT 2 level kanji and ask me the meaning to see if I get "
    "it right",
    "Quiz me on hiragana",
    "Pokaż mi losowy znak kanji i sprawdź mnie",
])
def test_a_task_is_the_llms_not_the_rule(said):
    assert glyphs.asks(said, recent=True) is False


def test_a_quiz_request_does_not_redraw_the_screen(monkeypatch):
    """オーバータイム was on the screen; asked for a random kanji quiz, the rule drew it
    again and the LLM said so — twice."""
    import time

    monkeypatch.setattr(glyphs, "SHOWN_AT", [time.monotonic()])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["オーバータイム"])
    monkeypatch.setattr(glyphs, "pick", lambda *a, **k: pytest.fail("the rule picked"))
    said = STAMP + "Show me random JLPT 2 level kanji and ask me the meaning"
    context = LLMContext(messages=[{"role": "user", "content": said}])
    writer = glyphs.Writer(lambda t, px, rgb=None: None, llm={"base_url": "x", "model": "q"})
    asyncio.run(run_test(glyphs.GlyphInjector(writer),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert context.get_messages()[-1]["content"] == said


def test_a_quiz_keeps_the_answer_back():
    shown = []
    run = glyphs.tool(glyphs.Writer(lambda t, px, rgb=None: shown.append(t))).run
    said = run("森", "the kanji for forest, read mori", quiz=True)
    if UNIFONT:
        assert shown == ["森"] and "It is a quiz" in said and "never say its meaning" in said
    assert "It is a quiz" not in run("林", "the kanji for grove, read hayashi")


def test_a_reading_in_brackets_is_not_part_of_the_writing(monkeypatch):
    """the picker answered "冬 (fuyu) | the kanji for winter, read fuyu" and
    the whole first part was drawn — one small line, no kana in turn."""
    import io
    import json

    answers = []

    def reply(request, timeout):
        return io.BytesIO(json.dumps({"choices": [{"message": {
            "content": answers.pop(0)}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    answers.append("冬 (fuyu) | the kanji for winter, read fuyu")
    assert glyphs.pick("http://x", "q", "and for winter?") == \
        ("冬", "the kanji for winter, read fuyu", "")
    answers.append("冬 (fuyu) | the kanji for winter")
    assert glyphs.pick("http://x", "q", "and for winter?") == \
        ("冬", "the kanji for winter, read fuyu", "")
    answers.append("冬 | the kanji for winter, read fuyu")
    assert glyphs.pick("http://x", "q", "and for winter?") == \
        ("冬", "the kanji for winter, read fuyu", "")
    answers.append("π (pi) | the Greek letter pi")        # brackets in plain writing stay
    assert glyphs.pick("http://x", "q", "pi")[0] == "π"
    answers.append("A (a) | the letter A")
    assert glyphs.pick("http://x", "q", "the letter A")[0] == "A (a)"


def test_scrolling_moves_one_pixel_a_frame_despite_jitter():
    """At 20 px/s and 20 frames a second each frame is one pixel on, even when a frame
    is drawn a few ms late or early (int() made those skip or repeat a pixel)."""
    import itertools
    import random
    strip = glyphs.Scrolling([[0]], 20.0, 1, 0)            # one pixel crossing the screen
    rng = random.Random(7)
    xs = []
    for k in range(4, 60):
        t = k * 0.05 + rng.uniform(-0.012, 0.012)
        xs.append(next(x for x, _ in strip.at(t)))
    assert all(a - b == 1 for a, b in itertools.pairwise(xs))


def test_show_the_time_writes_it_and_a_no_with_a_new_request_is_no_rejection(monkeypatch):
    """after the Polish flag: "No, no, show me the time on the screen." was
    taken for "wrong flag" — "I don't know how to draw the Polish flag", three times."""
    import time as time_
    now = time_.strptime("2026-10-26 17:50", "%Y-%m-%d %H:%M")
    assert glyphs.time_shown("Show the time on the screen.", now) == \
        ("17:50", "the time now, 17:50")
    assert glyphs.time_shown("Can you put the date on the display?", now)[0] == "26 Oct"
    assert glyphs.time_shown("Show me the time in Tokyo on the screen.", now) is None
    assert glyphs.time_shown("What time is it?", now) is None
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["🇵🇱"])
    monkeypatch.setattr(glyphs, "LAST_ABOUT", ["the Polish flag"])
    monkeypatch.setattr(glyphs, "SHOWN_AT", [time_.monotonic()])
    assert glyphs.rejects("No, no, show me the time on the screen.") is None
    assert glyphs.rejects("No, I said the current time.") is None
    assert glyphs.rejects("Wrong one.") == "Polish flag"                      # still a no
    assert glyphs.rejects("No, that's not Poland.") == "Poland"


def test_a_request_split_in_two_is_read_joined():
    """"Now an icon of..." / "Trousers.": the rule had read "Trousers." alone, and the LLM
    said there was no emoji for trousers."""
    assert not glyphs.asks("Trousers.")
    assert glyphs.asks("Now an icon of... Trousers.")
