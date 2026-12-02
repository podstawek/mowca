"""Text mode: the voice loop without the voice — `python -m mowca --text`.

Everything between the ears and the mouth is the same run() — config, the
system prompt, time stamps, context notes, tool calls, deep answers on the
Spark, external sources, the battery and the announcer — only the microphone,
STT, TTS, the VAD and the presence sensor are left out:

    typed line -> user aggregator (as LLMMessagesAppendFrame, like an
        announcement) -> TimeStamper -> injectors -> LLM -> ReplyPrinter
        -> assistant aggregator

Replies stream to the terminal; unprompted news prints when it comes. What
Mowca does on the way (notes, tool calls, external requests: its own INFO log
lines) prints in grey unless --quiet; the full debug log is in
~/.mowca/logs/text.log. Commands stand in for the presence sensor:
/arrive, /leave, /quit (also Ctrl-D).
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import sys
import threading
from collections.abc import Awaitable, Callable
from typing import TextIO

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    FunctionCallsStartedFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from mowca.announce import MOWCA_DIR

with contextlib.suppress(ImportError):
    import readline  # noqa: F401 — input() gets line editing and history

PROMPT = "you> "
REPLY = "mowca> "
GREY, RESET = "\033[90m", "\033[0m"
LOG_FILE = MOWCA_DIR / "logs" / "text.log"
HELP = """\
Type to Mowca as you would speak to it. Commands:
  /arrive   someone arrives: the greeting, with any news held for them
  /leave    they leave: the conversation is cleared, news is held again
  /quit     stop (also Ctrl-D, Ctrl-C)"""


def _typed_so_far() -> str:
    try:
        import readline
        return readline.get_line_buffer()
    except (ImportError, AttributeError):
        return ""


class Console:
    """The terminal: one line typed at a time, replies and grey notes printed
    around the prompt without mangling it."""

    def __init__(self, out: TextIO = sys.stdout, color: bool | None = None) -> None:
        self._out = out
        self._color = out.isatty() if color is None else color
        self._at_prompt = False   # input() is waiting: printing must redraw the prompt
        self._midline = False     # a reply is streaming on the current line
        self._held: list[str] = []  # notes that came mid-reply: printed after it
        self._prompt_line = False   # piped: "you> " printed, its line not yet ended
        self.done = asyncio.Event()  # the reply to the last typed line is complete

    def _write(self, text: str) -> None:
        self._out.write(text)
        self._out.flush()

    def _clear_prompt(self) -> None:
        if self._at_prompt and self._color:
            self._write("\r\033[K")
        elif self._at_prompt and self._prompt_line:  # piped: end the prompt's line once
            self._write("\n")
            self._prompt_line = False

    def _restore_prompt(self) -> None:
        if self._at_prompt and self._color:  # piped in: no prompt to redraw
            # with what was typed so far: a note arriving mid-line used to wipe it
            # from the screen (it still went to Mowca on Enter)
            self._write(PROMPT + _typed_so_far())

    def begin_reply(self) -> None:
        self._clear_prompt()
        self._write(REPLY)
        self._midline = True

    def reply_text(self, text: str) -> None:
        if not self._midline:
            self.begin_reply()
        self._write(text)

    def end_reply(self) -> None:
        if self._midline:
            self._write("\n")
            self._midline = False
            held, self._held = self._held, []
            for line in held:
                self._note_line(line)
            self._restore_prompt()

    def note(self, line: str) -> None:
        """A grey line: what Mowca did on the way (a loguru sink). One that comes
        while a reply streams waits for its end, so the reply stays whole."""
        line = line.rstrip("\n")
        if self._midline:
            self._held.append(line)
            return
        self._clear_prompt()
        self._note_line(line)
        self._restore_prompt()

    def _note_line(self, line: str) -> None:
        self._write(f"{GREY}{line}{RESET}\n" if self._color else f"  | {line}\n")

    def say(self, text: str) -> None:
        self._write(text + "\n")

    def read(self) -> asyncio.Future[str | None]:
        """The next typed line (None at end of input). input() runs in a daemon
        thread, so quitting never waits for Enter; readline keeps its history."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()

        def settle(line: str | None) -> None:
            if not future.done():
                future.set_result(line)

        def worker() -> None:
            self._at_prompt = self._prompt_line = True
            try:
                line: str | None = input(PROMPT)
            except (EOFError, OSError):
                line = None
            if line is not None and not sys.stdin.isatty():
                self._write(line + "\n" if self._prompt_line else f"{PROMPT}{line}\n")
                self._prompt_line = False        # piped in: keep the transcript readable
            self._at_prompt = False
            with contextlib.suppress(RuntimeError):  # the loop is gone: we are quitting
                loop.call_soon_threadsafe(settle, line)

        threading.Thread(target=worker, name="mowca-text-input", daemon=True).start()
        return future


class ReplyPrinter(FrameProcessor):
    """After the LLM: streams each reply to the console, tells the activity
    timer that Mowca is 'speaking' (so the announcer still waits for a pause),
    and marks the turn done — not after a response that only called tools,
    whose answer is a second response."""

    def __init__(self, console: Console, activity: Callable[[Frame], None] | None = None,
                 translate: Callable[[str], Awaitable[str]] | None = None) -> None:
        super().__init__()
        self._console, self._activity = console, activity or (lambda frame: None)
        self._text = self._calls = False
        self._translate = translate          # --language pl: the Polish under the English
        self._reply: list[str] = []

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM:
            match frame:
                case LLMFullResponseStartFrame():
                    self._text = False
                    self._reply = []
                    self._activity(BotStartedSpeakingFrame())
                case LLMTextFrame():
                    if frame.text:
                        self._console.reply_text(frame.text if self._text
                                                 else frame.text.lstrip())
                        self._text = True
                        self._reply.append(frame.text)
                case TTSSpeakFrame():              # Mowca's own words (an error said aloud)
                    self._console.reply_text(frame.text)
                    self._console.end_reply()
                    self._console.done.set()
                case FunctionCallsStartedFrame():  # a system frame: may overtake Start
                    self._calls = True
                case LLMFullResponseEndFrame():
                    if self._translate is not None and "".join(self._reply).strip():
                        said = [await self._translate(x) for x in
                                re.split(r"(?<=[.!?])\s+", "".join(self._reply).strip())]
                        self._console.reply_text("\n→ " + " ".join(said))
                    self._console.end_reply()
                    self._activity(BotStoppedSpeakingFrame())
                    if self._text or not self._calls:
                        self._console.done.set()
                        self._calls = False
        await self.push_frame(frame, direction)


def setup_logging(console: Console, quiet: bool) -> None:
    """Mowca's own INFO lines to the console in grey (warnings from anything),
    only warnings with --quiet; everything at DEBUG to ~/.mowca/logs/text.log."""
    logger.remove()
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        logger.add(LOG_FILE, level="DEBUG", rotation="10 MB", retention=3)
    except OSError as exc:
        console.say(f"(no log file: {exc})")
    logger.add(
        console.note, level="INFO", colorize=False, format="{message}",
        filter=lambda r: r["level"].no >= 30 or (
            not quiet and r["name"] is not None and r["name"].startswith("mowca")))


async def chat(console: Console, send: Callable[[str], Awaitable[None]],
               arrive: Callable[[], Awaitable[bool]], leave: Callable[[], Awaitable[None]],
               activity: Callable[[Frame], None], reply_timeout_s: float = 120.0) -> None:
    """Read lines until /quit or end of input. send(text) queues a typed line;
    arrive() returns whether it made Mowca speak (the greeting)."""
    console.say(HELP)
    while True:
        line = await console.read()
        if line is None:
            console.say("")
            return
        text = line.strip()
        if not text:
            continue
        command = text.lower()
        console.done.clear()
        if command in ("/quit", "/exit"):
            return
        if command in ("/help", "/?"):
            console.say(HELP)
            continue
        if command == "/leave":
            await leave()
            continue
        if command == "/arrive":
            if not await arrive():
                continue
        elif command.startswith("/"):
            console.say(f"unknown command {text.split()[0]} — /help lists them")
            continue
        else:
            activity(UserStartedSpeakingFrame())
            activity(UserStoppedSpeakingFrame())
            await send(text)
        try:
            await asyncio.wait_for(console.done.wait(), reply_timeout_s)
        except TimeoutError:
            console.say(f"(no reply within {reply_timeout_s:g} s — see {LOG_FILE})")
