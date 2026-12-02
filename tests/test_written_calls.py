"""A tool call the LLM wrote out as words (mowca/tools.py WrittenCalls): run, not said
— '[show_text] {"text": "🔥", …}' was read aloud and nothing drawn."""

from __future__ import annotations

import asyncio

from pipecat.frames.frames import (
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMMessagesAppendFrame,
    LLMTextFrame,
)
from pipecat.tests.utils import run_test

from mowca import tools

NAMES = {"show_text", "show_colour", "calculate"}
LOGGED = '[show_text] {"text": "🔥", "about": "fire emoji", "colour": "red"}'


def test_what_is_a_call_written_out():
    assert tools.written_call(LOGGED, NAMES) is True
    for start in ("[", "[show", "[show_text", "[show_text]", "[show_text] ", "<tool", "{",
                  '{"na', '{"name": "show'):
        assert tools.written_call(start, NAMES) is None, start     # held, not yet known
    assert tools.written_call('<tool_call>{"name": "show_text"', NAMES) is True
    assert tools.written_call('{"name": "calculate", "arguments": {}}', NAMES) is True
    for said in ("[laugh] Fine.", "[clear throat] Here it is.", "Here it is — 🔥.",
                 "[sigh]", '[weather] {"x": 1}', "{curly} braces", "<b>bold</b>"):
        assert tools.written_call(said, NAMES) is False, said       # said as it is


def test_its_name_and_arguments():
    assert tools.parse_call(LOGGED, NAMES) == ("show_text", {"text": "🔥", "about":
                                                             "fire emoji", "colour": "red"})
    assert tools.parse_call('<tool_call>{"name": "calculate", "arguments": '
                            '{"expression": "2+2"}}</tool_call>', NAMES) == \
        ("calculate", {"expression": "2+2"})
    assert tools.parse_call('[show_text] {"text": ', NAMES) is None


def run(reply_chunks, following=False):
    shown, queued, lines = [], [], []
    tool = tools.Tool("show_text", "", {"text": {"type": "string"}}, ["text"],
                      lambda text, about="", colour="": shown.append(text) or
                      f"[Showing on the screen now: {text}]")

    async def queue(frames):
        queued.extend(frames)

    proc = tools.WrittenCalls([tool], queue, log=lines.append)
    proc._following = following
    frames = [LLMFullResponseStartFrame(), *[LLMTextFrame(c) for c in reply_chunks],
              LLMFullResponseEndFrame()]
    down = asyncio.run(run_test(proc, frames_to_send=frames, expected_down_frames=None))[0]
    return "".join(f.text for f in down if isinstance(f, LLMTextFrame)), shown, queued, lines


def test_the_call_is_run_and_the_llm_says_it():
    said, shown, queued, lines = run(['[show', '_text] {"text": "🔥", ', '"about": "fire',
                                      ' emoji", "colour": "red"}'])
    assert said == "" and shown == ["🔥"]                     # drawn, nothing read aloud
    (append,) = queued
    assert isinstance(append, LLMMessagesAppendFrame) and append.run_llm
    note = append.messages[0]["content"]
    assert note.startswith("[The tool show_text was run") and "Showing on the screen" in note
    assert "written out by the LLM — run, not said" in lines[0]


def test_a_second_one_in_a_row_ends_it():
    said, shown, queued, _ = run([LOGGED], following=True)
    assert said == "There you go." and shown == ["🔥"] and queued == []


def test_ordinary_replies_pass_untouched():
    for chunks in (["[laugh] ", "Fine, here."], ["Here it is", " — a rocket."], ["[", "sigh] Ok."]):
        said, shown, queued, _ = run(chunks)
        assert said == "".join(chunks) and shown == [] and queued == []
