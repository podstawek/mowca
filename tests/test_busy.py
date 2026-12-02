"""What Mowca is doing in the background (mowca/busy.py): the question, the ledger, the note."""

from __future__ import annotations

import asyncio

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import activity, busy


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.mark.parametrize("said", [
    "What are you thinking about now?",
    "What are you checking the Internet for?",
    "what are you doing?",
    "What are you looking up?",
    "What's the Spark doing?",
    "Why is the red light flashing?",
    "why is the yellow light on",
    "What are those lights for?",
    "Are you online?",
    "are you still searching?",
    "What were you checking?",
    "Is anything running in the background?",
    "Co teraz robisz?",
    "Nad czym myślisz?",
    "Are you thinking anything through?",       # the LLM said it wasn't
    "Are you working on something?",
    "Are you thinking it through?",
    "Is there anything pending?",
    "Myślisz nad czymś?",
])
def test_asks_doing(said):
    assert busy.asks_doing(said)


@pytest.mark.parametrize("said", [
    "What's on your screen?",
    "what are you doing with the colour?",
    "Are you still thinking?",                  # the deep rule's: status, or the answer
    "Are you still thinking this through?",
    "Are you thinking what I'm thinking?",
    "What do you think about cats?",
    "Tell me a joke",
    "turn the lights on in the kitchen",
    "make the screen brighter",
])
def test_not_asking_doing(said):
    assert not busy.asks_doing(said)


def test_board_keeps_a_ledger_of_described_work():
    clock = Clock()
    b = activity.StageBoard(clock)
    b.begin("dgx", what='the Spark thinking about "why is the sky blue?"')
    clock.t += 12
    b.begin("outside", what='a DuckDuckGo search for "sky blue rayleigh"')
    clock.t += 1
    running, finished = b.doing()
    assert [(s, w) for s, w, _ in running] == [
        ("dgx", 'the Spark thinking about "why is the sky blue?"'),
        ("outside", 'a DuckDuckGo search for "sky blue rayleigh"')]
    assert [round(t) for _, _, t in running] == [13, 1]
    b.end("outside", what='a DuckDuckGo search for "sky blue rayleigh"')
    clock.t += 5
    running, finished = b.doing()
    assert len(running) == 1 and finished[0][1].startswith("a DuckDuckGo") \
        and round(finished[0][2]) == 5
    clock.t += activity.RECENT_S                       # too long ago: gone
    assert b.doing()[1] == []
    b.end("dgx", what='the Spark thinking about "why is the sky blue?"')
    running, finished = b.doing()
    assert running == [] and [w for _, w, _ in finished] == [
        'the Spark thinking about "why is the sky blue?"']      # just finished: told of
    clock.t += activity.RECENT_S + 1
    # work without a description is the strip's alone: nothing for the ledger
    b.begin("outside")
    b.end("outside")
    assert b.doing() == ([], [])


def test_describe_running_finished_and_nothing():
    assert busy.describe([], []) == busy.NOTHING
    note = busy.describe([("dgx", 'the Spark thinking about "how far is the Moon?"', 40.0),
                          ("outside", 'a DuckDuckGo search for "moon distance km"', 0.8)],
                         [("outside", "English Wikipedia (article lead)", 30.0)])
    assert note.startswith("[What Mowca is doing in the background")
    assert 'thinking about "how far is the Moon?" (for 40 s)' in note
    assert 'DuckDuckGo search for "moon distance km" (for 1 s)' in note
    assert "just finished: English Wikipedia (article lead) (30 s ago)" in note
    assert "yellow light is the Spark" in note
    # a finished entry the same as a running one is not repeated; many are folded
    note = busy.describe([("outside", "RTÉ News (feed)", 1.0)],
                         [("outside", "RTÉ News (feed)", 2.0)]
                         + [("outside", f"CorkBeo (feed {i})", float(i)) for i in range(8)])
    assert note.count("RTÉ News (feed)") == 1 and "and 4 more" in note
    assert "2 min 5 s" in busy.describe([("dgx", "x", 125.0)], [])


def test_injector_answers_from_the_board_or_leaves_a_ready_answer_to_deep():
    clock = Clock()
    b = activity.StageBoard(clock)
    stamp = "[Monday 12 October 2026, 13:40 IST (UTC+01:00)] "

    def ask(text, ready=False):
        context = LLMContext(messages=[{"role": "user", "content": stamp + text}])
        asyncio.run(run_test(busy.BusyInjector(board=b, ready=lambda: ready),
                             frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[0]["content"][len(stamp + text):].strip()

    assert ask("What are you thinking about?") == busy.NOTHING
    b.begin("dgx", what='the Spark thinking about "how long is a flight to Reykjavik?"')
    b.begin("outside", what='a DuckDuckGo search for "Cork Reykjavik flight"')
    note = ask("What are you checking the Internet for?")
    assert "Cork Reykjavik flight" in note and "Reykjavik?" in note
    assert ask("Tell me a joke") == ""
    assert ask("What are you doing?", ready=True) == ""     # the deep rule delivers instead
    b.end("outside", what='a DuckDuckGo search for "Cork Reykjavik flight"')
    clock.t += 20
    note = ask("Why was the red light flashing?")
    assert "just finished" in note and "20 s ago" in note


def test_deep_desk_describes_its_jobs_for_the_board():
    from types import SimpleNamespace

    from mowca import deep
    desk = deep.DeepDesk.__new__(deep.DeepDesk)
    desk.private = False
    job = SimpleNamespace(by="the Spark", question="why is the sky blue?")
    assert desk._what(job, "thinking about") == 'the Spark thinking about "why is the sky blue?"'
    job.by = deep.RESEARCH
    assert desk._what(job, "thinking about").startswith("the Spark checking Mowca's own answer")
    desk.private = True
    job.by = "the records desk"
    assert desk._what(job, "thinking about") == \
        "the records desk thinking about a personal question"
