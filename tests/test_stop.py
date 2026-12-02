"""Stopping work sent off (deep.StopInjector, llmstream.py): "stop thinking it through",
"don't look it up", "never mind" — the request closed politely, nothing told
later, and no new job started by the very words."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import deep, llmstream

STAMP = "[Friday 9 October 2026, 18:00 IST (UTC+01:00)] "
NOW = 1_791_565_200.0


# ---------------------------------------------------------------- the words ----

@pytest.mark.parametrize("said,previous,wanted", [
    ("Stop thinking it through", None, {"spark"}),
    ("Don't think it through", None, {"spark"}),
    ("Please don't bother thinking it over", None, {"spark"}),
    ("Stop thinking about it", None, {"spark"}),
    ("Don't look it up", None, {"spark"}),
    ("Cancel the research", None, {"spark"}),
    ("Never mind the Spark", None, {"spark"}),
    ("Przestań myśleć", None, {"spark"}),
    ("Never mind", "I'll think it through and tell you when it's ready.", {"any"}),
    ("Okay, forget it", "I'm checking that and will tell you.", {"any"}),
    ("Never mind", "It's 14 degrees in Cork.", None),           # not about work sent off
    ("Don't you think it's cold?", None, None),
    ("I don't think about it much", None, None),
    ("Don't forget to buy milk", None, None),
    ("Stop", "I'll think it through.", None),                   # a barge-in, not a cancel
])
def test_what_is_a_stop(said, previous, wanted):
    assert deep.stop_wanted(said, previous) == wanted


# ------------------------------------------------------------------ the rule ----

def hanging_desk(log=None, by="the Spark"):
    """A desk whose asker never answers until cancelled; `closed` says it was."""
    closed = []

    async def ask(messages):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            closed.append(messages[-1]["content"])
            raise
        return ""

    desk = deep.DeepDesk(ask, clock=lambda: NOW, log=log or (lambda m: None))
    desk.closed = closed
    return desk


def turn(injectors, said, previous=None):
    messages = ([{"role": "assistant", "content": previous}] if previous else []) + \
        [{"role": "user", "content": STAMP + said}]
    context = LLMContext(messages=messages)
    asyncio.get_event_loop().run_until_complete(run_test(
        injectors[0] if len(injectors) == 1 else _chain(injectors),
        frames_to_send=[LLMContextFrame(context=context)]))
    return context.get_messages()[-1]["content"]


def _chain(injectors):
    from pipecat.pipeline.pipeline import Pipeline
    return Pipeline(injectors)


@pytest.fixture
def loop():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    loop.close()


def started(loop, desk, question, **kw):
    async def go():
        job = desk.start(question, [{"role": "user", "content": question}], **kw)
        await asyncio.sleep(0.01)
        return job
    return loop.run_until_complete(go())


def test_stop_thinking_closes_the_request_and_nothing_is_told(loop):
    spark = hanging_desk()
    started(loop, spark, "Which is the best month to climb mountains?")
    note = turn([deep.StopInjector([("spark", spark)])], "Stop thinking it through")
    loop.run_until_complete(asyncio.sleep(0.01))
    assert "[Mowca stopped" in note and "climb mountains" in note
    assert spark.closed == ["Which is the best month to climb mountains?"]   # asker cancelled
    assert spark.pending() == [] and spark.unannounced(NOW) == []          # never told


def test_dont_think_it_through_starts_nothing(loop):
    """"Don't think it through" has "think it through" in it: the deep rule once sent it."""
    spark = hanging_desk()
    said = turn([deep.StopInjector([("spark", spark)]), deep.DeepInjector(spark)],
                "Don't think it through, just tell me")
    assert "[Nothing to stop" in said and "answer from what you know" in said
    assert spark.jobs == []


def test_never_mind_stops_the_latest_right_after_it_was_sent(loop):
    clock = [NOW]
    spark = hanging_desk()
    spark._clock = lambda: clock[0]
    started(loop, spark, "first question")
    clock[0] += 30
    started(loop, spark, "second question")
    stop = deep.StopInjector([("spark", spark)])
    note = turn([stop], "Never mind", "I'll think it through and tell you when it's ready.")
    assert "second question" in note and "first question" not in note
    assert [j.question for j in spark.pending()] == ["first question"]
    assert turn([stop], "Never mind", "It's 14 degrees.") == STAMP + "Never mind"


def test_an_answer_not_yet_told_is_dropped_too(loop):
    async def ask(messages):
        return "SHORT: May.\n\nFULL: " + "Long. " * 40

    desk = deep.DeepDesk(ask, clock=lambda: NOW, log=lambda m: None)
    job = started(loop, desk, "best month?")
    loop.run_until_complete(job.task)
    assert desk.unannounced(NOW)
    note = turn([deep.StopInjector([("spark", desk)])], "Stop thinking about it")
    assert "best month?" in note and desk.unannounced(NOW) == []


def test_a_measurement_is_not_stopped(loop):
    desk = hanging_desk()
    started(loop, desk, "how big /srv is", ask=desk._ask, by="the measurement")
    note = turn([deep.StopInjector([("spark", desk)])], "Stop thinking it through")
    assert "[Nothing to stop" in note and len(desk.pending()) == 1


# ------------------------------------------------------------ the request itself ----

class Spark(BaseHTTPRequestHandler):
    """A llama-server that streams slowly; it notes when the client goes."""
    protocol_version = "HTTP/1.1"
    seen: ClassVar[dict] = {"gone": threading.Event(), "body": None}

    def log_message(self, *args):
        pass

    def do_POST(self):
        Spark.seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()

        def send(delta):
            self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n"
                             .encode())
            self.wfile.flush()

        try:
            if "tools" in Spark.seen["body"]:
                send({"tool_calls": [{"index": 0, "id": "c1", "function": {
                    "name": "search_", "arguments": '{"query": '}}]})
                send({"tool_calls": [{"index": 0, "function": {
                    "name": "web", "arguments": '"sunfish"}'}}]})
                send({"content": ""})
            elif Spark.seen["body"]["messages"][-1]["content"] == "quick":
                for word in ("Because ", "of ", "tides."):
                    send({"content": word})
            else:
                for _ in range(400):
                    send({"content": "and "})
                    time.sleep(0.02)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            Spark.seen["gone"].set()


@pytest.fixture
def spark_url():
    Spark.seen = {"gone": threading.Event(), "body": None}
    server = ThreadingHTTPServer(("127.0.0.1", 0), Spark)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    server.shutdown()
    server.server_close()


def test_a_streamed_reply_is_put_together(spark_url):
    message = asyncio.run(llmstream.chat(spark_url, {"messages": [
        {"role": "user", "content": "quick"}]}, 5))
    assert message["content"] == "Because of tides." and Spark.seen["body"]["stream"] is True
    message = asyncio.run(llmstream.chat(spark_url, {"tools": [], "messages": [
        {"role": "user", "content": "x"}]}, 5))
    assert message["tool_calls"] == [{"id": "c1", "type": "function", "function": {
        "name": "search_web", "arguments": '{"query": "sunfish"}'}}]


def test_a_cancelled_request_closes_the_connection(spark_url):
    """Cancelling the task closes the stream: llama-server sees the client go and stops
    generating — a thread blocked in urllib had kept it writing for nobody."""
    async def go():
        task = asyncio.create_task(llmstream.chat(spark_url, {"messages": [
            {"role": "user", "content": "slow"}]}, 30))
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    started_at = time.monotonic()
    asyncio.run(go())
    assert time.monotonic() - started_at < 2.0
    assert Spark.seen["gone"].wait(2.0)
