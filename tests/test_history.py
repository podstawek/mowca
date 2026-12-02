"""Keeping the conversation inside the LLM's window (mowca/history.py)."""

from __future__ import annotations

import asyncio

from pipecat.frames.frames import ErrorFrame, LLMContextFrame, TTSSpeakFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.tests.utils import SleepFrame, run_test

from mowca import history

STAMP = "[Wednesday 30 September 2026, 19:40 IST (UTC+01:00)] "
NOTE = "\n[Wikipedia news — headlines …" + "x" * 900 + "]"


def conversation(turns: int) -> list[dict]:
    messages = []
    for i in range(turns):
        messages.append({"role": "user", "content": f"{STAMP}question {i}{NOTE}"})
        messages.append({"role": "assistant", "content": f"answer {i} " + "y" * 100})
    return messages


def test_notes_go_first_then_the_oldest_exchanges():
    messages = conversation(12)
    size = history.tokens(messages)
    trimmed, _dropped, _shortened = history.trim(messages, size // 2)
    assert history.tokens(trimmed) <= size // 2
    assert trimmed[0]["role"] == "user"                          # starts with a question
    assert trimmed[-1] == messages[-1]                           # the latest turn untouched
    notes = [m for m in trimmed if "\n[" in m["content"]]
    assert len(notes) <= history.KEEP_NOTES                      # older notes removed
    assert messages[0]["content"].endswith("]")                  # the input is not changed
    small, dropped, _ = history.trim(messages, size)             # notes alone were enough
    assert dropped == 0 and history.tokens(small) < size


def test_own_prompts_and_tool_results_shrink_and_pairs_stay():
    messages = [
        {"role": "user", "content": STAMP + "[Not from the person: the Spark has finished "
                                            "with … " + "z" * 800 + "]"},
        {"role": "assistant", "content": "About the heat pump: …"},
        {"role": "user", "content": STAMP + "what's in Wikipedia news?"},
        {"role": "assistant", "tool_calls": [{"id": "1", "function": {
            "name": "wikipedia_headlines", "arguments": "{}"}, "type": "function"}]},
        {"role": "tool", "tool_call_id": "1", "content": '{"result": "' + "h" * 900 + '"}'},
        {"role": "assistant", "content": "Floods in Bangkok …"},
        *conversation(4),
    ]
    trimmed, _, shortened = history.trim(messages, 10_000)
    assert trimmed[0]["content"].endswith(history.OWN_PROMPT) and shortened >= 2
    assert trimmed[4]["content"] == '{"result": "(given earlier)"}'
    cut, dropped, _ = history.trim(messages, 400)
    assert cut[0]["role"] == "user" and dropped                  # never an orphaned tool result


class FakeLLM(FrameProcessor):
    """Refuses the first request as llama-server did; answers the retry."""

    def __init__(self):
        super().__init__()
        self.usable_again = self.seen = 0

    async def set_usable(self, usable):
        self.usable_again += usable

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame):
            self.seen += 1
            if self.seen == 1:
                await self.push_frame(ErrorFrame(
                    error="Error during completion: request (8241 tokens) exceeds the "
                          "available context size (8192 tokens)", processor=self),
                    FrameDirection.UPSTREAM)
                return
        await self.push_frame(frame, direction)


def keeper_run(messages, llm, **kw):
    from pipecat.pipeline.pipeline import Pipeline

    logs = []
    keeper = history.HistoryKeeper(llm, 8192, 2600, log=logs.append, **kw)
    context = LLMContext(messages=messages)
    received, _ = asyncio.run(run_test(Pipeline([keeper, llm]), frames_to_send=[
        LLMContextFrame(context=context), SleepFrame(0.5)]))       # time to recover
    return keeper, context, received, logs


def test_over_budget_is_trimmed_before_the_llm():
    llm = FakeLLM()
    llm.seen = 1                                   # no refusal: just the budget
    keeper, context, _, logs = keeper_run(conversation(20), llm)
    assert history.tokens(context.get_messages()) <= keeper.budget // 2
    assert logs and logs[0].startswith("history: over budget")


def test_a_refused_window_is_trimmed_and_asked_again():
    llm = FakeLLM()
    _keeper, _context, received, logs = keeper_run(conversation(3), llm)
    assert llm.seen == 2 and llm.usable_again                     # asked again, usable
    assert any("trimming and asking again" in line for line in logs)
    assert sum(isinstance(f, LLMContextFrame) for f in received) >= 1


def test_other_errors_are_said_once_and_the_llm_stays_usable():
    class Down(FakeLLM):
        async def process_frame(self, frame, direction):
            await FrameProcessor.process_frame(self, frame, direction)
            if isinstance(frame, LLMContextFrame):
                await self.push_frame(ErrorFrame(error="Connection refused", processor=self),
                                      FrameDirection.UPSTREAM)
                return
            await self.push_frame(frame, direction)

    llm = Down()
    _, _, received, _logs = keeper_run(conversation(1), llm)
    assert llm.usable_again
    spoken = [f for f in received if isinstance(f, TTSSpeakFrame)]
    assert [f.text for f in spoken] == [history.SAY_ERROR]


def test_the_window_leaves_room_for_side_requests(monkeypatch):
    """llama-server's slots share one cache: in a big window the conversation leaves
    SIDE tokens for the screen text and the picks; a small one is used whole."""
    import io
    import json as _json

    from mowca import history

    def props(n_ctx, slots):
        body = _json.dumps({"default_generation_settings": {"n_ctx": n_ctx},
                            "total_slots": slots}).encode()
        return lambda url, timeout=3.0: io.BytesIO(body)

    monkeypatch.setattr(history.urllib.request, "urlopen", props(32768, 4))
    assert history.server_window("http://llm/v1") == 32768 - history.SIDE
    monkeypatch.setattr(history.urllib.request, "urlopen", props(8192, 4))
    assert history.server_window("http://llm/v1") == 8192
    monkeypatch.setattr(history.urllib.request, "urlopen", props(32768, 1))
    assert history.server_window("http://llm/v1") == 32768
