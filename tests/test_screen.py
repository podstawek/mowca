"""The answer on the matrix, very short (mowca/screen.py)."""

from __future__ import annotations

import asyncio
import json

from pipecat.frames.frames import (
    FunctionCallFromLLM,
    FunctionCallsStartedFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import screen

STAMP = "[Friday 2 October 2026, 12:00 IST (UTC+01:00)] "


def test_the_largest_font_that_fits_no_scrolling():
    assert screen.layout("20:55") == ("10x20", ["20:55"])
    assert screen.layout("86 days") == ("7x13B", ["86 days"])
    assert screen.layout("1.88m 82.6kg") == ("7x13B", ["1.88m", "82.6kg"])
    assert screen.layout("2 tasks 7% busy") == ("7x13B", ["2 tasks", "7% busy"])
    assert screen.layout("a" * 13) is None                          # one word too long


def test_clean_keeps_it_short_and_bare():
    assert screen.clean('"20:55."') == "20:55"
    assert screen.clean("<think>x</think>  Floods \n") == "Floods"
    assert screen.clean("Tax on millionaires") == "Tax on millionaires"   # never cut
    assert screen.clean("Man hit by bus —") == "Man hit by bus"           # no dangling dash
    assert screen.clean("   ") is None


def test_fits_decides_not_a_cut():
    assert screen.fits("Tax on millionaires")                 # 5x7: 4 lines of 12
    assert not screen.fits("Flooding in Bangkok and the chess olympiad and more")
    assert not screen.fits("Counterrevolutionaries")         # one word over 12 letters
    assert not screen.fits(None)
    assert not screen.fits("Man dies in Cork bus hit RTÉ Pub funding 202" + screen.CUT)


def test_the_final_answer_is_summarized_not_a_tool_round(monkeypatch):
    seen, shown = [], []

    def fake(base_url, model, question, answer, timeout=5.0, facts="", again="", why=""):
        seen.append((question, answer, facts))
        return "1.88m 82.6kg"

    monkeypatch.setattr(screen, "summarize", fake)
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "What's that in "
                                    "metric?\n[Calculated exactly …]"}])
    writer = screen.ScreenWriter(context, shown.append, "http://llm", "q")
    call = FunctionCallFromLLM(function_name="convert_units", tool_call_id="1",
                               arguments={}, context=None)
    asyncio.run(run_test(writer, frames_to_send=[
        LLMFullResponseStartFrame(), FunctionCallsStartedFrame(function_calls=[call]),
        LLMFullResponseEndFrame(),                                 # a tool round: no text
        LLMFullResponseStartFrame(), LLMTextFrame("You're about 1.88 metres"),
        LLMTextFrame(" and 82.6 kilograms."), LLMFullResponseEndFrame(), SleepFrame(0.2)]))
    assert seen == [("What's that in metric?", "You're about 1.88 metres and 82.6 kilograms.",
                     "[Calculated exactly …]")]
    assert shown == ["1.88m 82.6kg"]


def _write(monkeypatch, replies):
    """The writer with summarize() answering from `replies`, in order."""
    asked, shown = [], []

    def fake(base_url, model, question, answer, timeout=5.0, facts="", again="", why=""):
        asked.append(again)
        return replies[len(asked) - 1]

    monkeypatch.setattr(screen, "summarize", fake)
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "News?"}])
    writer = screen.ScreenWriter(context, shown.append, "http://llm", "q")
    asyncio.run(run_test(writer, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame(" ".join(str(r) for r in replies) + "."),
        LLMFullResponseEndFrame(), SleepFrame(0.2)]))
    return asked, shown


def test_too_long_is_asked_again_shorter_never_cut(monkeypatch):
    long = "Flooding in Bangkok and the chess olympiad and more"
    asked, shown = _write(monkeypatch, [long, "Floods"])
    assert asked == ["", long] and shown == ["Floods"]
    asked, shown = _write(monkeypatch, [long, long])
    assert shown == []                                        # nothing rather than a fragment


def test_a_reply_cut_by_the_token_limit_is_never_shown(monkeypatch):
    import io

    def reply(finish):
        body = {"choices": [{"message": {"content": "Man dies in Cork bus hit RTÉ 202"},
                             "finish_reason": finish}]}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(screen.urllib.request, "urlopen", lambda r, timeout: reply("length"))
    assert not screen.fits(screen.summarize("http://x", "m", "q", "a"))
    monkeypatch.setattr(screen.urllib.request, "urlopen", lambda r, timeout: reply("stop"))
    assert screen.summarize("http://x", "m", "q", "a") == "Man dies in Cork bus hit RTÉ 202"


def test_busy_text_is_asked_again_but_kept_whole_if_that_fails(monkeypatch):
    busy = "Man dies in Cork bus hit 2 Oct RTÉ"                  # fits 5x7, but 34 chars
    asked, shown = _write(monkeypatch, [busy, "Bus death"])
    assert asked == ["", busy] and shown == ["Bus death"]
    asked, shown = _write(monkeypatch, [busy, "Counterrevolutionaries everywhere"])
    assert shown == [busy]                                    # whole, never a fragment
    asked, shown = _write(monkeypatch, [busy, "Flooding in Bangkok and the chess olympiad"])
    assert shown == [busy]                                    # both fit: the shorter


def test_the_weather_shows_figures_never_the_word():
    """'Weather?' on the screen said nothing: the figures, with the degree
    sign every font has."""
    assert "Weather?" not in screen.PROMPT and "10-14°C" in screen.PROMPT
    for text in ("10-14°C Sunny", "10°C Fair N 9 km/h", "Rain 0.5 mm"):
        assert screen.fits(text)



def test_the_screen_says_what_the_answer_says():
    """"Floods" for a strike in Gaza, after "Yes." — the prompt's own example."""
    a = ("The strike hit a residential building in Gaza City during the night between "
         "Friday and Saturday.")
    assert not screen.grounded("Floods", "Yes.", a)
    assert screen.grounded("Gaza strike", "Yes.", a)
    assert not screen.grounded("16210", "Ile jest 17 razy 953?", "...",
                               "[Calculated exactly: 17 * 953 = 16201]")
    assert screen.grounded("16201", "Ile jest 17 razy 953?", "...", "[17 * 953 = 16201]")
    assert screen.grounded("Do what?", "do that", "Do what?")       # the answer's own words
    assert screen.grounded("Ko", "How do you pronounce it?", 'It\'s pronounced "ko".')
    assert not screen.grounded("Backup OK", "Thank you.", "You're very welcome.")
    assert "Floods" not in screen.PROMPT and "Backup OK" not in screen.PROMPT


def test_an_unfounded_text_is_asked_again_then_dropped(monkeypatch):
    asked, shown, why = [], [], []

    def fake(base_url, model, question, answer, timeout=5.0, facts="", again="", reason=""):
        asked.append(question)
        why.append(reason)
        return ["Floods", "Gaza strike"][len(asked) - 1]

    monkeypatch.setattr(screen, "summarize", fake)
    context = LLMContext(messages=[
        {"role": "user", "content": STAMP + "Can you tell me about the five people that "
                                            "were killed?"},
        {"role": "assistant", "content": "Five were killed. Want more details?"},
        {"role": "user", "content": STAMP + "Yes."}])
    writer = screen.ScreenWriter(context, shown.append, "http://llm", "q")
    asyncio.run(run_test(writer, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame("The strike hit a building in Gaza City."),
        LLMFullResponseEndFrame(), SleepFrame(0.2)]))
    assert shown == ["Gaza strike"] and "is not in the answer" in why[1]
    assert asked[0] == ("Can you tell me about the five people that were killed? "
                        "(then: Yes.)")


def test_kanji_are_drawn_not_typeset():
    """"川" was the screen's answer and the matrix stayed blank: the text
    fonts have no kanji, so it is drawn (glyphs.render) instead."""
    import asyncio

    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import SleepFrame, run_test

    assert not screen.drawable("川") and screen.drawable("Łódź 15°C")
    shown, drawn = [], []
    context = LLMContext(messages=[{"role": "user",
                                    "content": "[11:16] What's the kanji character for river?"}])
    w = screen.ScreenWriter(context, shown.append, "http://x", "m",
                            draw=lambda t, p: drawn.append(t))
    screen.summarize, real = (lambda *a, **k: "川"), screen.summarize
    try:
        asyncio.run(run_test(w, frames_to_send=[
            LLMFullResponseStartFrame(), LLMTextFrame("The kanji for river is 川, read kawa."),
            LLMFullResponseEndFrame(), SleepFrame(0.3)]))
    finally:
        screen.summarize = real
    assert drawn == ["川"] and shown == []


def test_the_screen_log_tells_the_next_stamp_what_was_shown():
    """Mowca denied the "€ symbol" its screen had just shown."""
    log = screen.ScreenLog()
    assert log.since() is None
    log.shown("€ symbol")
    log.shown("Pi 5, mic [array]")                       # commas, brackets: cleaned
    assert log.since() == "€ symbol / Pi 5 mic array"
    assert log.since() is None                            # told once
    for k in "abcde":
        log.shown(k)
    assert log.since() == "c / d / e"                     # the last few


def test_the_display_writes_everything_it_shows_to_the_log():
    shown = []

    class Display:
        def show_answer(self, t):
            shown.append(("answer", t))

        def show_text(self, t, px, rgb=None):
            shown.append(("text", t))

        def show_colour(self, name, rgb):
            shown.append(("colour", name))

    log = screen.ScreenLog()
    d = screen.logging_display(Display(), log)
    d.show_answer("12°C")
    d.show_text("🐶", [(0, 0)], (165, 42, 42))
    d.show_colour("coral", (255, 127, 80))
    assert shown == [("answer", "12°C"), ("text", "🐶"), ("colour", "coral")]
    assert log.since() == "12°C / 🐶 / the colour coral"


def test_the_system_prompt_says_what_the_screen_does():
    from mowca.speech import reply_instruction

    assert screen.SCREEN_INSTRUCTION in reply_instruction("You are Mowca.", "en")


def test_asked_about_the_screen_it_shows_the_same_again():
    """A summary of "I showed 11-16°C…" put "10-14°C" up instead."""
    import asyncio

    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import SleepFrame, run_test

    assert screen.about_screen("What did you just show on your screen?")
    assert not screen.about_screen("What's the weather tomorrow?")
    shown, again = [], []
    context = LLMContext(messages=[{"role": "user", "content": "[15:10, screen showed: "
                                    "11-16°C] What did you just show on your screen?"}])
    w = screen.ScreenWriter(context, shown.append, "http://x", "m",
                            again=lambda: again.append(1))
    asyncio.run(run_test(w, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame("I showed 11 to 16 degrees."),
        LLMFullResponseEndFrame(), SleepFrame(0.2)]))
    assert again == [1] and shown == []


def test_writing_drawn_this_turn_keeps_the_screen(monkeypatch):
    """show_text drew オーバータイム, and the caption "Overtime" covered it:
    drawn during the turn, no caption; drawn in an earlier turn, the caption as usual."""
    import time

    from mowca import glyphs

    monkeypatch.setattr(screen, "summarize", lambda *a, **k: "Overtime")
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])

    def run(shown_at):
        monkeypatch.setattr(glyphs, "SHOWN_AT", [shown_at])
        shown = []
        context = LLMContext(messages=[{"role": "user", "content": STAMP + 'for "overtime"'}])
        call = FunctionCallFromLLM(function_name="show_text", tool_call_id="1",
                                   arguments={}, context=None)
        asyncio.run(run_test(screen.ScreenWriter(context, shown.append, "http://x", "m"),
                             frames_to_send=[
            LLMFullResponseStartFrame(), FunctionCallsStartedFrame(function_calls=[call]),
            LLMFullResponseEndFrame(),
            LLMFullResponseStartFrame(), LLMTextFrame("The screen shows the kana for overtime."),
            LLMFullResponseEndFrame(), SleepFrame(0.2)]))
        return shown

    assert run(time.monotonic() + 60) == []            # drawn after the turn began
    assert run(time.monotonic() - 60) == ["Overtime"]  # drawn a turn ago


def test_the_mouths_mood_is_read_from_the_answer_with_its_sounds(monkeypatch):
    from mowca import mouth

    asked, moods = [], []
    monkeypatch.setattr(screen, "summarize", lambda *a, **k: "Cat")
    monkeypatch.setattr(mouth, "mood", lambda url, model, q, a: asked.append((q, a)) or "sad")
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "My cat died."}])
    writer = screen.ScreenWriter(context, lambda t: None, "http://llm", "q", mood=moods.append)
    asyncio.run(run_test(writer, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame("[sigh] I'm so sorry."),
        LLMFullResponseEndFrame(), SleepFrame(0.2)]))
    assert asked == [("My cat died.", "[sigh] I'm so sorry.")]
    assert moods == ["sad"]


def test_asked_about_its_mouth_no_caption_covers_it(monkeypatch):
    asked, moods, shown = [], [], []
    monkeypatch.setattr(screen, "summarize", lambda *a, **k: asked.append(a) or "Sad mouth")
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "What's your mouth "
                                    f"doing?\n[About Mowca itself … {screen.MOUTH_SHOWN}: a sad "
                                    "mouth, its corners down.]"}])
    writer = screen.ScreenWriter(context, shown.append, "http://llm", "q", mood=moods.append)
    asyncio.run(run_test(writer, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame("It's sad right now."),
        LLMFullResponseEndFrame(), SleepFrame(0.2)]))
    assert asked == [] and shown == [] and moods == []
