"""Keeping the conversation inside the LLM's window, and the LLM usable.

llama-server gives each conversation a fixed window ([llm] context_tokens, or the
server's own n_ctx per slot from /props): 8192 tokens, of which
the system prompt and the tool list took ~2,400 before a word was said. Nothing
used to shorten the conversation — only the presence session's end cleared it —
so a busy 8-minute session (108 messages, TV speech included) hit the limit;
llama-server refused every request after that, and Pipecat marked the LLM
service unusable: Mowca went silent until restarted.

HistoryKeeper, just before the LLM:

- **trims** when the history's estimate passes its budget (window − fixed part −
  a reserve for the reply): notes and Mowca's own prompts are removed from all
  but the most recent turns (the bulk: Wikipedia, readings, deliveries), then the
  oldest exchanges are dropped — down to about half the budget, in one go, so
  llama.cpp's prompt cache is lost once every many turns, not every turn;
- **recovers**: an LLM error (the window after all, the server restarting)
  would leave the service unusable; the keeper makes it usable again, and after a
  window error trims harder and asks again, once. Other errors are said aloud
  ("I can't reach my thinking server right now"), at most once a minute.

Estimates: 2.7 characters per token (measured: English conversation 3.05, the
tool list 3.6, Polish 2.7 — so this errs towards trimming early).
"""

from __future__ import annotations

import asyncio
import json
import time
import urllib.request
from collections.abc import Callable

from mowca.clock import dated, last_date, said_by_person, unstamp

CHARS_PER_TOKEN = 2.7
MESSAGE_OVERHEAD = 6         # tokens of chat template per message
RESERVE = 1200               # the reply, this turn's notes, a tool round
TRIM_KEEP = 6000             # kept after a trim: re-read once at ~7,800 tokens/s, ~0.8 s
SIDE = 2048                  # left for Mowca's side requests (screen text, picks): llama-server's
                             # slots share one cache, the conversation must not fill it
KEEP_NOTES = 3               # the latest person messages keep their notes
KEEP_MESSAGES = 6            # never trimmed below this many messages
WINDOW_ERROR = ("exceeds the available context", "context size", "context length",
                "maximum context")
SAY_ERROR = "Sorry, I can't reach my thinking server right now."
EARLIER = "(given earlier)"
OWN_PROMPT = "[Earlier: one of Mowca's own prompts — news, a greeting or an answer to tell.]"


def tokens(messages: list[dict]) -> int:
    chars = 0
    for m in messages:
        content = m.get("content")
        chars += len(content) if isinstance(content, str) else len(json.dumps(content or ""))
        if m.get("tool_calls"):
            chars += len(json.dumps(m["tool_calls"]))
    return int(chars / CHARS_PER_TOKEN) + MESSAGE_OVERHEAD * len(messages)


def _stamp(content: str) -> str:
    return content[:len(content) - len(unstamp(content))]


def trim(messages: list[dict], target: int, keep_notes: int = KEEP_NOTES
         ) -> tuple[list[dict], int, int]:
    """(new messages, messages dropped, messages shortened). Pure: the input is
    not changed."""
    out = [dict(m) for m in messages]
    person = [i for i, m in enumerate(out) if m.get("role") == "user"
              and isinstance(m.get("content"), str) and said_by_person(m["content"])]
    recent = set(person[-keep_notes:])
    last_user = max((i for i, m in enumerate(out) if m.get("role") == "user"), default=-1)
    shortened = 0
    for i, m in enumerate(out):
        content = m.get("content")
        if i in recent or i >= last_user or not isinstance(content, str):
            continue
        if m.get("role") == "user" and said_by_person(content) and "\n[" in content:
            m["content"] = content.split("\n[", 1)[0]          # the person's words only
            shortened += 1
        elif m.get("role") == "user" and not said_by_person(content) and len(content) > 200:
            m["content"] = _stamp(content) + OWN_PROMPT
            shortened += 1
        elif m.get("role") == "tool" and len(content) > 60:
            m["content"] = json.dumps({"result": EARLIER})
            shortened += 1
    cut = 0
    while tokens(out[cut:]) > target and len(out) - cut > KEEP_MESSAGES:
        cut += 1
        # start at a user message: never at an answer, a tool result or a tool call
        while cut < len(out) - KEEP_MESSAGES and out[cut].get("role") != "user":
            cut += 1
    kept = out[cut:]
    # the message that carried the day's date may be gone: the first one left gets it
    # back (its stamp is short — "[18:17]"), or the LLM no longer knows the date
    if cut and last_date(kept) is None and (before := last_full(out[:cut])):
        first = next((m for m in kept if m.get("role") == "user"
                      and isinstance(m.get("content"), str)), None)
        if first is not None:
            first["content"] = dated(first["content"], before)
    return kept, cut, shortened


def last_full(messages: list[dict]) -> str | None:
    """The last full stamp among these messages, as written."""
    for m in reversed(messages):
        content = m.get("content")
        if m.get("role") == "user" and isinstance(content, str) and last_date([m]):
            return content
    return None


def server_window(base_url: str, timeout: float = 3.0) -> int | None:
    """The window Mowca's conversation may use: llama-server's n_ctx, less SIDE when its
    slots (4 by default) share that cache with the screen text and the picks."""
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        with urllib.request.urlopen(root + "/props", timeout=timeout) as response:
            props = json.load(response)
        n_ctx = int(props["default_generation_settings"]["n_ctx"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    shared = int(props.get("total_slots") or 1) > 1
    return n_ctx - SIDE if shared and n_ctx > 4 * SIDE else n_ctx


def server_tokens(base_url: str, text: str, timeout: float = 5.0) -> int | None:
    """Exact token count by the server's own tokenizer (/tokenize)."""
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        request = urllib.request.Request(root + "/tokenize", json.dumps({"content": text})
                                         .encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return len(json.load(response)["tokens"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


try:
    from pipecat.frames.frames import ErrorFrame, Frame, LLMContextFrame, TTSSpeakFrame
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class HistoryKeeper(FrameProcessor):
        """Just before the LLM: trims the conversation to fit, and brings the LLM
        back after an error (see the module docstring)."""

        def __init__(self, llm, window: int, fixed: int, reserve: int = RESERVE,
                     log: Callable[[str], None] | None = None,
                     clock: Callable[[], float] = time.monotonic) -> None:
            super().__init__()
            self._llm, self._log, self._clock = llm, log or (lambda m: None), clock
            self.window, self.fixed = window, fixed
            self.budget = max(1000, window - fixed - reserve)
            self._context = None
            self._retried: int | None = None     # id() of the message already retried
            self._said_error_at = -1e18

        def _trim(self, context, target: int, why: str) -> None:
            before = context.get_messages()
            size = tokens(before)
            after, dropped, shortened = trim(before, target)
            if dropped or shortened:
                context.set_messages(after)
                self._log(f"history: {why} — {size} -> {tokens(after)} tokens (budget "
                          f"{self.budget} of a {self.window}-token window): {dropped} "
                          f"oldest messages dropped, {shortened} shortened")

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                self._context = frame.context
                if tokens(frame.context.get_messages()) > self.budget:
                    # down to half — or TRIM_KEEP in a big window, whose re-read is a pause
                    self._trim(frame.context, min(self.budget // 2, TRIM_KEEP), "over budget")
            elif isinstance(frame, ErrorFrame) and direction == FrameDirection.UPSTREAM \
                    and getattr(frame, "processor", None) is self._llm:
                await self.push_frame(frame, direction)
                await self._recover(str(frame.error))
                return
            await self.push_frame(frame, direction)

        async def _recover(self, error: str) -> None:
            await asyncio.sleep(0.2)
            await self._llm.set_usable(True)
            last = self._context.get_messages()[-1] if self._context and \
                self._context.get_messages() else None
            if any(e in error.lower() for e in WINDOW_ERROR) and last is not None \
                    and self._retried != id(last):
                self._retried = id(last)
                self._log(f"history: the LLM refused a full window ({error[:120]}); "
                          f"trimming and asking again")
                self._trim(self._context, self.budget // 3, "the window overflowed")
                await self.push_frame(LLMContextFrame(context=self._context))
                return
            self._log(f"history: LLM error ({error[:160]}); the LLM stays in use")
            if self._clock() - self._said_error_at > 60:
                self._said_error_at = self._clock()
                await self.push_frame(TTSSpeakFrame(SAY_ERROR))
except ModuleNotFoundError:  # pragma: no cover
    HistoryKeeper = None  # type: ignore[assignment,misc]
