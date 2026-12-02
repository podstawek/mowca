"""Colours on the matrix (mowca/colours.py): which names are known, what counts as a
request to show one, and what is said."""

from __future__ import annotations

import asyncio

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import colours as c

STAMP = "[Friday 2 October 2026, 21:00 IST (UTC+01:00)] "


def test_all_148_html_names():
    assert len(c.CSS) == 148
    assert c.CSS["rebeccapurple"] == "663399" and c.CSS["coral"] == "FF7F50"
    assert c.pretty("lightgoldenrodyellow") == "light goldenrod yellow"
    assert c.pretty("mediumvioletred") == "medium violet red"


@pytest.mark.parametrize("text,name,code", [
    ("Show me coral", "coral", "#FF7F50"),
    ("Can you show me light sea green?", "light sea green", "#20B2AA"),
    ("show me lightseagreen", "light sea green", "#20B2AA"),
    ("Show me light gray", "light gray", "#D3D3D3"),
    ("Show me grey", "grey", "#808080"),
    ("what does teal look like?", "teal", "#008080"),
    ("Show me burgundy", "burgundy", "#800020"),           # not HTML, but known
    ("Show me navy blue", "navy blue", "#000080"),
    ("show me the colour dark coral", "dark coral", "#994C30"),   # worked out
    ("show me bright teal", "bright teal", "#00FFFF"),
    ("Show me hex FF 88 00", "#FF8800", "#FF8800"),
    ("show me #ff7f50", "coral", "#FF7F50"),                 # a code HTML has a name for
    ("display red 255 green 100 blue 0", "#FF6400", "#FF6400"),
    ("show me a mix of red and yellow", "a mix of red and yellow", "#FF9500"),  # orange
    ("show me a mix of blue and yellow", "a mix of blue and yellow", "#00FF00"),  # paint
    ("What's the hex code for mustard?", "mustard", "#FFDB58"),
    ("pokaż kolor granatowy", "granatowy (navy)", "#000080"),
    ("pokaż czerwień", "czerwony (red)", "#FF0000"),
    ("pokaż jasnozielony", "jasnozielony (light green)", "#73B973"),
])
def test_requests(text, name, code):
    colour = c.asked(text)
    assert (colour.name, colour.code) == (name, code)


@pytest.mark.parametrize("text", [
    "show me the news", "show me the green party news", "show me the Black Friday deals",
    "can you show me how you work", "I like the colour orange",   # no "show"
    "What's the Cork news?", "Tell me about the Orange Order",
    "Give me coffee", "do me a coffee", "I want coffee",        # the drink
])
def test_not_a_colour_to_show(text):
    assert c.asked(text) is None


def test_a_things_name_is_a_colour_when_the_screen_is_meant():
    assert c.asked("show me coffee").name == "coffee"
    assert c.asked("give me the colour coffee").name == "coffee"
    assert c.asked("give me red").name == "red"                 # red is nothing but a colour


def test_paints_mix_like_paints():
    def m(a, b):
        return c.mix(c.parse(a).rgb, c.parse(b).rgb)
    r, g, b = c.Colour("x", m("red", "blue")).rgb
    assert r > g and b > g                                     # purple
    r, g, b = c.Colour("x", m("red", "yellow")).rgb
    assert r == 255 and 100 < g < 160 and b == 0               # orange
    assert m("red", "white") == "FF8080"                       # white lightens


def test_random_is_a_named_colour():
    colour = c.asked("show me a random colour")
    assert colour.how == "random" and colour.hex in c.CSS.values()


def test_what_is_said():
    note = c.note(c.parse("coral"))
    assert "#FF7F50" in note and "red 255" in note and "Do not read the code out" in note
    assert "only its outline" in c.note(c.parse("black"))


def test_the_rule_shows_it_and_adds_the_note():
    shown = []
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "Show me coral"}])
    palette = c.Palette(lambda name, rgb: shown.append((name, rgb)))
    asyncio.run(run_test(c.ColourInjector(palette),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert shown == [("coral", (255, 127, 80))]
    assert "[Showing on the screen now: coral" in context.get_messages()[-1]["content"]


def test_the_logged_requests_in_a_row():
    """requests in a row (replies cut by barge-in) were joined into one long
    sentence the rule refused; "even darker" had no colour; "show it" meant the last."""
    shown = []
    p = c.Palette(lambda name, rgb: shown.append(name))
    said = {}
    for q in ["Okay, show me green", "Show me dark green.", "Okay, show me even darker green.",
              "Even darker.", "a bit lighter", "Hey, can you show me the darkest green you can?",
              "Okay, can you do the darkest of blue you can?",
              "okay but I want you to show the color not the text", "Thank you.",
              "It's getting darker outside"]:
        colour = p.request(q)
        if colour:
            p.put(colour)
        said[q] = colour and colour.code
    assert said["Okay, show me green"] == "#008000"
    assert said["Okay, show me even darker green."] == "#004100"      # darker than shown
    assert said["Even darker."] == "#002A00"
    assert said["Okay, can you do the darkest of blue you can?"] == "#000040"
    assert said["okay but I want you to show the color not the text"] == "#000040"   # again
    assert said["Thank you."] is None and said["It's getting darker outside"] is None


def test_the_code_is_said_only_when_asked():
    assert "Do not read the code out" in c.note(c.parse("coral"))
    assert '"hash F F 7 F 5 0"' in c.note(c.parse("coral"), code_asked=True)


def test_the_newest_sentence_counts_first():
    shown = []
    p = c.Palette(lambda name, rgb: shown.append(name))
    context = LLMContext(messages=[
        {"role": "user", "content": STAMP + "Hey, can you show me the darkest green you can?"},
        {"role": "user", "content": STAMP + "oh but can you like show it with like normal"},
        {"role": "user", "content": STAMP + "Okay, show me green"}])
    asyncio.run(run_test(c.ColourInjector(p),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert shown == ["green"]
    assert "Do not read the code out" in context.get_messages()[-1]["content"]


def test_the_tool_shows_what_the_rules_missed():
    shown = []
    run = c.tool(c.Palette(lambda name, rgb: shown.append((name, rgb)))).run
    assert "Showing on the screen now: #003300" in run("#003300")
    assert "dark olive green" in run("dark olive green") and len(shown) == 2
    assert "not a colour" in run("the vibe")


def test_a_described_colour_is_picked_by_the_fast_llm(monkeypatch):
    import io
    import json

    assert c.described("Show me something like a deep forest at night") == \
        "a deep forest at night"
    assert c.described("Can you show me the colour of a ripe banana?") == "a ripe banana"
    sent = []

    def reply(request, timeout):
        sent.append(json.loads(request.data)["messages"][-1]["content"])
        body = {"choices": [{"message": {"content": "#0A1F1A midnight forest"}}]}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    shown = []
    palette = c.Palette(lambda name, rgb: shown.append(name),
                        llm={"base_url": "http://llm", "model": "q"})
    context = LLMContext(messages=[{"role": "user", "content": STAMP +
                                    "Show me something like a deep forest at night"}])
    asyncio.run(run_test(c.ColourInjector(palette),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert sent == ["a deep forest at night"] and shown == ["midnight forest"]
    assert "#0A1F1A" in context.get_messages()[-1]["content"]


def test_without_a_pick_it_says_nothing_is_shown():
    context = LLMContext(messages=[{"role": "user", "content": STAMP +
                                    "Show me a colour like a summer morning"}])
    asyncio.run(run_test(c.ColourInjector(c.Palette(lambda n, rgb: None)),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert "never say something is on the screen" in context.get_messages()[-1]["content"]
