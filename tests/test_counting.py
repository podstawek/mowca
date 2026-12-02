"""Counting out loud (mowca/counting.py): exact, in pieces, stoppable — never the LLM's
"One, two, three, four, five…"."""

from __future__ import annotations

import asyncio

import pytest
from pipecat.frames.frames import LLMContextFrame, TTSSpeakFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import counting

STAMP = "[Friday 2 October 2026, 16:46 IST (UTC+01:00)] "


@pytest.mark.parametrize("text,expected", [
    ("Can you count to a thousand?", (1, 1000, 1)),
    ("Okay, I said count to a thousand.", (1, 1000, 1)),
    ("count to 1,000", (1, 1000, 1)),
    ("count from 50 to 80", (50, 80, 1)),
    ("count down from 10", (10, 1, 1)),
    ("count backwards from twenty to ten", (20, 10, 1)),
    ("count to 100 in fives", (5, 100, 5)),
    ("count to a hundred by tens", (10, 100, 10)),
    ("policz do stu", (1, 100, 1)),
    ("odliczaj od dziesięciu", (10, 1, 1)),
    ("policz od dwudziestu pięciu do trzydziestu", (25, 30, 1)),
])
def test_requests(text, expected):
    c = counting.parse(text)
    assert (c.start, c.end, c.step) == expected


@pytest.mark.parametrize("text", ["count the days", "what is the count of apples",
                                  "I can't count on him", "Tell me a joke"])
def test_not_requests(text):
    assert counting.parse(text) is None


def test_pieces_and_how_long():
    c = counting.parse("count to 45")
    assert [len(p) for p in counting.chunks(c)] == [20, 20, 5]
    assert counting.chunks(c, after=40) == [[41, 42, 43, 44, 45]]
    assert counting.minutes(counting.parse("count to a thousand").seconds()) == \
        "about 21 minutes"


class Talk:
    """A Counter in text mode (unpaced), fed one message at a time — a fresh processor
    for each run (a Pipecat processor hangs if reused across run_test), the count's
    state carried over, as if the person had talked over it in between."""

    def __init__(self, paced=False):
        self.shown: list[str] = []
        self.paced = paced
        self.state = {"count": None, "said": None, "pending": None}
        self.context = LLMContext(messages=[])

    @property
    def counter(self):
        return type("State", (), self.state)

    def say(self, text):
        """(spoken pieces, reached the LLM?)"""
        c = counting.Counter(self.shown.append, paced=self.paced, log=lambda m: None)
        c.count, c.said, c.pending = (self.state[k] for k in ("count", "said", "pending"))
        self.context.add_message({"role": "user", "content": STAMP + text})
        down, _ = asyncio.run(run_test(c, frames_to_send=[
            LLMContextFrame(context=self.context), SleepFrame(0.2)]))
        self.state = {"count": c.count, "said": c.said, "pending": c.pending}
        spoken = [f.text for f in down if isinstance(f, TTSSpeakFrame)]
        return spoken, any(isinstance(f, LLMContextFrame) for f in down)


def test_a_short_count_is_said_in_full_and_never_reaches_the_llm():
    t = Talk()
    spoken, llm = t.say("Count to 30")
    assert not llm
    assert spoken == [", ".join(map(str, range(1, 31))) + "."]   # text mode: one reply
    assert t.shown[-1] == "30" and t.counter.count is None          # done
    assert t.context.get_messages()[-1] == {"role": "assistant",
                                            "content": "(Counting from 1 to 30.)"}
    spoken, llm = t.say("What time is it?")
    assert llm and spoken == []


def test_a_long_count_asks_first_then_stop_and_where(monkeypatch):
    monkeypatch.setattr(counting, "STOP_WAIT_S", 0.02)     # no voice: each piece "spoken"
    t = Talk(paced=True)                                   # one piece at a time, as in voice
    spoken, llm = t.say("Can you count to a thousand?")
    assert not llm and "1000 numbers, about 21 minutes" in spoken[0]
    assert "Shall I start?" in spoken[0]
    spoken, llm = t.say("Yes, please.")
    assert not llm and spoken[0] == "Okay." and spoken[1].startswith("1, 2, 3")
    reached = t.counter.said                               # talked over after 0.2 s
    assert reached and reached % 20 == 0 and reached < 1000
    spoken, llm = t.say("Where were you?")
    assert not llm and spoken[0].startswith(f"I'd got to {reached},")
    spoken, llm = t.say("Carry on")
    assert spoken[0] == "Carrying on." and spoken[1].startswith(f"{reached + 1}, ")
    spoken, llm = t.say("Stop")
    assert not llm and spoken[0].startswith("Okay, I've stopped at ")
    assert t.counter.count is None


def test_no_to_the_question_goes_on_as_normal():
    t = Talk()
    t.say("Count to a thousand")
    spoken, llm = t.say("No, tell me a joke instead")
    assert llm and spoken == [] and t.counter.pending is None


def test_too_long_is_refused():
    spoken, llm = Talk().say("Count to a million")
    assert not llm and "too long" in spoken[0]


def test_count_backwards_without_a_number():
    """"Count to five" then "count backwards": 5 to 1 — the LLM had said "(Counting
    backwards from 5 to 1.)" aloud."""
    five = counting.Count(1, 5, 1)
    assert counting.parse("Can you? count backwards", five) == counting.Count(5, 1, 1)
    assert counting.parse("count backwards") == counting.Count(10, 1, 1)
    assert counting.parse("I'm counting down the days to Christmas") is None
    c = counting.Counter(paced=False)
    c._answer("Can you count to five?")
    c.count = None
    assert c._answer("count backwards") == ("", "start") and c.count == counting.Count(5, 1, 1)
