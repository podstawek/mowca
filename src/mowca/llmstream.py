"""Chat requests to the Spark that can be stopped politely.

A request in a worker thread (urllib) cannot be interrupted: cancelling the asyncio
task left the thread waiting, and llama-server writing out up to 4096 tokens for an
answer nobody wanted — its slot busy all the while. So the request
streams (`stream: true`), the thread checks a stop flag at every chunk, and when it
is set, closes the connection: llama-server sees the client gone, cancels the task
and frees the slot. Nothing is cut mid-write on Mowca's side — the thread ends
itself, and the task's cancellation waits briefly for it.

A reply that is not a stream (a server that ignores `stream`, the tests' fakes) is
read whole, as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import urllib.request

STOP_WAIT_S = 5.0          # how long a cancelled request may take to close itself


class Stopped(Exception):
    """The request was stopped on purpose: the connection is closed."""


def post_chat(url: str, body: dict, timeout: float, stop: threading.Event | None = None,
              headers: dict | None = None) -> dict:
    """The reply's message ({"content": …, "tool_calls": […]}), streamed when the
    server streams; Stopped when `stop` is set before it is complete."""
    request = urllib.request.Request(url, json.dumps({**body, "stream": True}).encode(),
                                     {"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        kind = getattr(response, "headers", None)
        kind = kind.get("Content-Type", "") if kind is not None else ""
        if "event-stream" not in kind:
            return json.load(response)["choices"][0]["message"]
        return _read_stream(response, stop)


def _read_stream(lines, stop: threading.Event | None) -> dict:
    """The message put together from server-sent chunks: content, and tool calls
    whose names and arguments come in pieces."""
    content: list[str] = []
    calls: dict[int, dict] = {}
    for raw in lines:
        if stop is not None and stop.is_set():
            raise Stopped
        line = raw.decode("utf-8", "replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        chunk = json.loads(data)
        if "error" in chunk:
            raise RuntimeError(f"the server stopped with an error: {chunk['error']}")
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                content.append(delta["content"])
            for call in delta.get("tool_calls") or []:
                slot = calls.setdefault(call.get("index", len(calls)), {
                    "id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                if call.get("id"):
                    slot["id"] = call["id"]
                fn = call.get("function") or {}
                slot["function"]["name"] += fn.get("name") or ""
                slot["function"]["arguments"] += fn.get("arguments") or ""
    if stop is not None and stop.is_set():
        raise Stopped
    message: dict = {"role": "assistant", "content": "".join(content)}
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    return message


async def chat(url: str, body: dict, timeout: float, headers: dict | None = None) -> dict:
    """post_chat in a thread; when the task is cancelled (the person said "stop thinking
    it through", or a deadline passed), the request is stopped and closed before the
    cancellation goes on."""
    stop = threading.Event()
    work = asyncio.ensure_future(asyncio.to_thread(post_chat, url, body, timeout, stop,
                                                   headers))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        stop.set()
        with contextlib.suppress(Exception):
            await asyncio.wait({work}, timeout=STOP_WAIT_S)
        if work.done() and not work.cancelled():
            work.exception()                # retrieved: Stopped is the expected end
        raise
