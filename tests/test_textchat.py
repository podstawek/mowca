"""Text mode: typed in, printed out (mowca/textchat.py)."""

from __future__ import annotations

import asyncio
import io

from pipecat.frames.frames import (
    FunctionCallsStartedFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
)
from pipecat.tests.utils import run_test

from mowca import textchat


def console() -> tuple[textchat.Console, io.StringIO]:
    out = io.StringIO()
    return textchat.Console(out, color=False), out


def reply(c, *frames):
    asyncio.run(run_test(textchat.ReplyPrinter(c), frames_to_send=list(frames)))


def test_a_reply_streams_on_one_line_and_ends_the_turn():
    c, out = console()
    reply(c, LLMFullResponseStartFrame(), LLMTextFrame(" Gpubox is"), LLMTextFrame(" up."),
          LLMFullResponseEndFrame())
    assert out.getvalue() == "mowca> Gpubox is up.\n"
    assert c.done.is_set()


def test_a_response_that_only_calls_tools_is_not_the_answer():
    c, out = console()
    reply(c, LLMFullResponseStartFrame(), FunctionCallsStartedFrame(function_calls=[]),
          LLMFullResponseEndFrame())
    assert out.getvalue() == "" and not c.done.is_set()
    reply(c, LLMFullResponseStartFrame(), LLMTextFrame("28% full."), LLMFullResponseEndFrame())
    assert c.done.is_set()


def test_notes_mid_reply_wait_for_its_end():
    c, out = console()
    c.note("tools: house_facts(host='gpubox') -> … (3 ms)")
    c.reply_text("Gpubox")
    c.note("external: wikipedia.article_lead 200 in 243 ms (0 KB)")
    c.reply_text(" is up.")
    c.end_reply()
    assert out.getvalue().splitlines() == [
        "  | tools: house_facts(host='gpubox') -> … (3 ms)",
        "mowca> Gpubox is up.",
        "  | external: wikipedia.article_lead 200 in 243 ms (0 KB)",
    ]


def scripted(c, lines):
    pending = list(lines)

    async def read():
        return pending.pop(0) if pending else None

    c.read = read


def test_chat_sends_lines_and_handles_the_commands():
    c, out = console()
    sent, events, seen = [], [], []
    scripted(c, ["how's your battery?", "", "/arrive", "/leave", "/volume 3", "/help",
                 "one more", "/quit", "never read"])

    async def send(text):
        sent.append(text)
        c.done.set()                       # the reply came

    async def arrive():
        events.append("arrive")
        return False                       # greeting off: nothing to wait for

    async def leave():
        events.append("leave")

    asyncio.run(textchat.chat(c, send, arrive, leave, seen.append, reply_timeout_s=1))
    assert sent == ["how's your battery?", "one more"]
    assert events == ["arrive", "leave"]
    assert len(seen) == 4                  # typing counts as the person speaking, twice
    assert "unknown command /volume" in out.getvalue()
    assert out.getvalue().count("/arrive   someone arrives") == 2   # at start and /help


def test_end_of_input_quits_and_a_missing_reply_does_not_hang():
    c, out = console()
    scripted(c, ["hello?"])

    async def nothing(*_):
        return None

    asyncio.run(textchat.chat(c, nothing, nothing, nothing, lambda f: None,
                              reply_timeout_s=0.05))
    assert "no reply within 0.05 s" in out.getvalue()
