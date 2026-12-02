"""The status strip explained (mowca/legend.py, activity.LEGEND)."""

from __future__ import annotations

import colorsys

import pytest

from mowca import activity, legend


@pytest.fixture(autouse=True)
def _forget_the_last_bar():
    yield
    legend.LAST.update(position=None, at=-1e18)   # a follow-up must not leak into others


def test_every_bar_has_words_and_the_colour_word_fits_its_rgb():
    hues = {"violet": (260, 300), "blue": (200, 250), "teal": (160, 200), "orange": (15, 40),
            "yellow": (45, 65), "red": (0, 10), "green": (100, 150)}
    for stage in activity.STAGES:
        word, meaning = activity.LEGEND[stage]
        assert meaning, stage
        r, g, b = (c / 255 for c in activity.COLOURS[stage])
        h, s, _ = colorsys.rgb_to_hsv(r, g, b)
        if word == "white":
            assert s < 0.1, stage
        else:
            low, high = hues[word]
            assert low <= h * 360 <= high, (stage, word, h * 360)


@pytest.mark.parametrize(("said", "colour"), [
    ("What does the red bar on your screen mean?", "red"),
    ("What's the yellow light for?", "yellow"),
    ("Why is the orange one flashing?", "orange"),
    ("What's the purple bar?", "violet"),
    ("What is the grey bar?", "grey"),
    ("What do the bars at the bottom of your screen mean?", ""),
    ("Explain your status bar.", ""),
    ("What are those little lights?", ""),
    ("Tell me about the status strip", ""),
    ("What's the green line on your screen?", "green"),
])
def test_questions_about_the_strip(said, colour):
    assert legend.asks(said) == colour


@pytest.mark.parametrize("said", [
    "Turn the lights off.", "Show me a red colour.", "What does red mean in Irish?",
    "Can you show the red flag?", "the red one", "Show me the red one", "Give me the blue one",
    "Which red wine is best?", "What's the red light on a car for?",
    "Why is the green line late?", "What colour is the sky?"])
def test_other_talk_of_colours_and_lights_is_not(said):
    assert legend.asks(said) is None


def test_the_bar_asked_about_first_then_all_and_what_is_lit_now():
    note = legend.note("red", working={"outside"}, used={"vad", "stt"})
    assert note.startswith(legend.MARKS[0])
    asked = note.index("Asked about the red bar: it is the 6th from the left — the Internet")
    assert asked < note.index("All the bars: 1st, violet — hearing")
    assert "a live light" in note
    assert "Flashing right now (working): red (the Internet)" in note
    assert "Lit steady (used in this turn): violet (hearing), blue (transcribing)" in note
    orange = legend.note("orange")
    assert "it is the 4th from the left — rules" in orange and "4th from the left — tools" in orange
    assert "8th, green — done" in legend.note("")
    assert "There is no pink bar" not in legend.note("violet")
    assert "a part of Mowca this turn did not use" in legend.note("grey")
    assert "the strip is dark" in legend.note("", set(), set())


def test_the_board_says_what_is_flashing_and_what_is_lit():
    t = [100.0]
    board = activity.StageBoard(clock=lambda: t[0])
    board.begin("stt")
    board.end("stt")
    board.begin("outside")
    t[0] += 1.0
    working, used = board.lit()
    assert working == {"outside"} and used == {"stt"}


def _board():
    t = [100.0]
    return activity.StageBoard(clock=lambda: t[0]), t


def test_the_bar_explained_is_shown_alone_fading_until_two_seconds_after():
    board, t = _board()
    board.begin("dgx")                                  # the Spark busy: normally flashing
    board.show({"outside"})
    row = board.strip()
    assert all(row[x] is None for x in activity.SLOTS["dgx"])   # its usual work set aside
    levels = []
    for _ in range(20):                                  # one slow fade, in and out
        t[0] += activity.SHOW_PERIOD_S / 20
        levels.append(board.strip()[activity.SLOTS["outside"][0]][0])
    assert max(levels) == 255 and min(levels) <= 255 * activity.SHOW_FLOOR + 1
    assert all(board.strip()[x] is None for x in range(64) if x not in activity.SLOTS["outside"])
    board.speaking(True)                                 # the explanation, spoken
    t[0] += 30.0                                         # however long it takes
    assert board.showing() == {"outside"}
    board.speaking(False)
    t[0] += activity.SHOW_AFTER_S - 0.1
    assert board.showing() == {"outside"}
    t[0] += 0.2
    assert board.showing() == frozenset()
    lit = set()                                          # back to normal: the Spark flashing
    for _ in range(2):
        lit.add(board.strip()[activity.SLOTS["dgx"][0]])
        t[0] += 1 / (activity.FLASH_HZ * 2)
    assert activity.COLOURS["dgx"] in lit


def test_a_show_with_no_explanation_spoken_ends_by_itself():
    board, t = _board()
    board.show({"tts"})
    board.speaking(False)                                # a reply from before the question
    t[0] += activity.SHOW_AFTER_S + 1
    assert board.showing() == {"tts"}                    # did not end the show
    t[0] += activity.SHOW_WAIT_S
    assert board.showing() == frozenset()


def test_the_grey_bar_shows_every_bar_in_grey_and_orange_both_halves():
    assert legend.shown("orange") == {"rules", "tools"}
    assert legend.shown("grey") == set(activity.STAGES)
    assert legend.shown("") == frozenset()        # the whole strip: each bar as spoken of
    assert legend.shown("pink") == frozenset()
    board, t = _board()
    board.show(legend.shown("grey"), activity.GREY)
    t[0] += activity.SHOW_PERIOD_S / 2                   # the brightest point
    assert set(board.strip()) == {activity.GREY, None}   # bars grey, gaps dark


def test_the_rule_starts_the_show_and_says_so():
    import asyncio

    board, _ = _board()
    note = asyncio.run(legend.LegendInjector(board=board).note(
        "[16:50] What does the red bar on your screen mean?", []))
    assert board.showing() == {"outside"}
    assert "the strip shows only the red bar, fading slowly in and out" in note
    assert "Flashing right now" not in note
    assert "nothing to check or look into" in note


def test_the_machines_readings_stay_out_of_it():
    """ "status" is one of the house's general words: every machine's readings came with
    "Colour bars on your status bar, please." (16:56)."""
    from mowca import house
    store = house.HouseStore({"bb": house.Host("bb", "gpubox", "bb")},
                             [house.Fact("bb.up", "bb", "uptime", "uptime")])
    assert store.select("Can you explain the... Colour bars on your status bar, please.") is None
    assert store.select("What's the status of the machines?")             # still theirs


# -- bar by bar: follow-ups, and the bar being spoken of --------------------

@pytest.mark.parametrize(("said", "colour"), [
    ("What's the next bar?", "yellow"), ("And the next one?", "yellow"),
    ("What about the next?", "yellow"), ("The one after that?", "yellow"),
    ("Next one please", "yellow"), ("What's the previous one?", "teal"),
    ("The one before?", "teal"), ("The second one?", "blue"), ("What's the last bar?", "green"),
])
def test_following_on_from_the_orange_bar(said, colour):
    legend.remember(4, now=1000.0)
    assert legend.asks(said, now=1005.0) == colour


@pytest.mark.parametrize("said", ["Skip to the next track", "next", "Play the next song please",
                                  "What time is the next bus?", "What's the weather tomorrow?"])
def test_the_music_and_the_rest_keep_their_next(said):
    legend.remember(4, now=1000.0)
    assert legend.asks(said, now=1005.0) is None


def test_follow_ups_need_a_bar_just_explained_and_end_at_the_green():
    assert legend.asks("And the next one?", now=1000.0) is None
    assert legend.asks("What's the third bar?", now=1000.0) == "teal"   # names a bar itself
    legend.remember(8, now=1000.0)
    assert legend.asks("And the next one?", now=1005.0) == "end"
    assert "there is none" in legend.note("end", showing=True)
    assert legend.asks("And the next one?", now=1000.0 + legend.FOLLOW_S + 1) is None


def test_the_music_waits_while_the_bars_are_explained():
    from mowca import music
    assert music.request("Next one please", on=True) == "skip"
    legend.remember(4)
    assert music.request("Next one please", on=True) is None
    assert music.request("Skip to the next track", on=True) == "skip"


def test_the_bar_a_sentence_is_about():
    assert legend.talked_of("The yellow bar is the Spark.") == {"dgx"}
    assert legend.talked_of("Fourth, orange: rules and tools.") == {"rules", "tools"}
    assert legend.talked_of("The fifth bar is the Spark.") == {"dgx"}
    assert legend.talked_of("Grey means unused; the red bar is the Internet.") == {"outside"}
    assert legend.talked_of("That's all of them.") == frozenset()


def test_the_bar_shown_follows_the_sentence_being_heard():
    board, _ = _board()
    narrator = legend.Narrator(board)
    board.show(legend.shown(""))                        # the whole strip asked about
    assert board.show_on() and board.showing() == frozenset()
    assert set(board.strip()) == {None}                 # dark until a bar is spoken of
    for sentence in ("The violet bar means I hear you.", "Blue is transcribing.",
                     "That one is quick.", "Yellow is the Spark."):
        narrator.voiced(sentence)                       # given to the voice, ahead
    assert board.showing() == {"vad"}                   # the first one is playing
    narrator.spoken()
    assert board.showing() == {"stt"}
    narrator.spoken()
    assert board.showing() == {"stt"}                   # names no bar: the blue stays
    narrator.spoken()
    assert board.showing() == {"dgx"}
    assert legend.following() == 5                      # "and the next one?" — the red


def test_no_show_no_following_and_an_interruption_forgets():
    board, _ = _board()
    narrator = legend.Narrator(board)
    narrator.voiced("The red bar is the Internet.")     # an everyday reply: nothing shown
    assert not board.show_on()
    board.show(frozenset({"outside"}))
    narrator.voiced("Red is the Internet.")
    narrator.voiced("Yellow is the Spark.")
    narrator.interrupted()
    narrator.spoken()
    assert board.showing() == {"outside"}


def test_the_watcher_passes_on_each_sentence_played():
    import asyncio

    from pipecat.frames.frames import TTSTextFrame
    from pipecat.tests.utils import run_test

    calls = []

    class Narrator:
        def spoken(self):
            calls.append("spoken")

        def interrupted(self):
            calls.append("interrupted")

    asyncio.run(run_test(legend.SpokenWatcher(Narrator()), frames_to_send=[
        TTSTextFrame("Blue is transcribing.", aggregated_by="sentence")]))
    assert calls == ["spoken"]
