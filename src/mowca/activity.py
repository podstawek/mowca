"""The status strip: which parts of Mowca a turn used (docs/DISPLAY.md).

The matrix's bottom two rows (30-31) always show it; everything else gets the
64x30 above. Eight bars, 8 px each (7 lit + a 1 px gap), left to right:

    VAD | STT | small LLM | rules / tools | DGX | outside LAN | TTS | done

- when a turn starts every bar turns grey; while a stage works its bar flashes
  (4 Hz), and once it has worked in this turn it stays lit; when the turn ends
  "done" lights green, the unused stages are still grey, and 3 s later the strip
  clears;
- the tools bar is two halves: rules (the notes Mowca adds before the LLM:
  calculations, machine readings, jobs, news…) and the LLM's own tool calls;
- DGX (the Spark: deep answers, investigations) and outside-LAN (Wikipedia…)
  are live indicators: they flash whenever that work runs, turn or no turn —
  a light that shows the box reaching the Internet;
- a VAD blip with no transcription after 2.5 s (noise, the TV) clears quietly;
  speech while a turn is still running (barge-in) starts a new one.

Everything reports to one StageBoard (BOARD): pipeline frames through
StageObserver, Mowca's own work by begin()/end() — the injectors, the tool
handlers, the Spark desks, the external client. Thread-safe (external requests
run in worker threads).

Background work also says what it is (begin(stage, what="…")): the Spark thinking
about a question, a DuckDuckGo search and its words, a page being read, the news
feeds refreshing. The board keeps that ledger — what runs now and what finished in
the last RECENT_S — so "what are you thinking about?", "what are you checking the
Internet for?", "why is the red light flashing?" are answered from it (mowca/busy.py),
not guessed.
"""

from __future__ import annotations

import math
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field

STAGES = ("vad", "stt", "llm", "rules", "tools", "dgx", "outside", "tts", "done")
LIVE = frozenset({"dgx", "outside"})          # shown whenever active, turn or not
PIPELINE = frozenset({"vad", "stt", "llm", "rules", "tools", "tts"})  # keep a turn open

# Colours (tuned for LEDs: navy and brown read as dim blue / dim orange there)
COLOURS = {
    "vad": (150, 0, 255),       # violet
    "stt": (0, 70, 255),        # blue
    "llm": (0, 190, 170),       # teal — Qwen on the 4090
    "rules": (255, 90, 0),      # orange — rules (left half)
    "tools": (255, 90, 0),      # orange — LLM tool calls (right half)
    "dgx": (255, 210, 0),       # yellow — the Spark
    "outside": (255, 0, 0),     # red — beyond the LAN
    "tts": (220, 220, 220),     # white
    "done": (0, 255, 40),       # green
}
GREY = (28, 28, 28)             # a stage this turn did not use
# What each bar is, in words — for "what does the red bar mean?" (legend.py):
# the colour as people name it, then what lights it. Kept here, beside COLOURS
# and SLOTS, so a change to the strip changes its explanation too.
LEGEND = {
    "vad": ("violet", "hearing: someone has started speaking (voice activity detection, "
            "Silero on the Pi)"),
    "stt": ("blue", "transcribing: the speech turned into text by Whisper on gpubox"),
    "llm": ("teal", "thinking: the main language model (Qwen on gpubox's graphics card) "
            "writing the answer"),
    "rules": ("orange", "rules, the left half of the orange bar: notes Mowca adds before "
              "the language model — sums, timers, music, machine readings, weather, news"),
    "tools": ("orange", "tools, the right half of the orange bar: the language model's own "
              "tool calls — a calculation, a lookup, a conversion"),
    "dgx": ("yellow", "the Spark: the DGX Spark thinking something through, researching, "
            "investigating the machines or summing up the journal"),
    "outside": ("red", "the Internet: anything fetched from beyond the house — Wikipedia, "
                "the weather, news feeds, a web search"),
    "tts": ("white", "speaking: the voice made by Chatterbox on macbox and played"),
    "done": ("green", "done: the turn is finished"),
}
# x ranges per stage on the 64-px row (each bar 7 px + a 1 px gap)
SLOTS = {"vad": range(0, 7), "stt": range(8, 15), "llm": range(16, 23),
         "rules": range(24, 27), "tools": range(28, 31), "dgx": range(32, 39),
         "outside": range(40, 47), "tts": range(48, 55), "done": range(56, 63)}

FLASH_HZ = 4.0
PULSE_S = 0.35          # a stage that worked too briefly to see still flashes this long
FINISH_IDLE_S = 0.4     # all pipeline stages idle this long after the LLM ran: done
HOLD_S = 3.0            # the finished strip stays this long
FALSE_START_S = 2.5     # VAD stopped, nothing transcribed by then: noise, cleared
ORPHAN_S = 5.0          # transcribed, then dropped with no LLM and nothing idle this long:
                        # done — such a turn held the music down for good
RECENT_S = 90.0         # finished work still told of ("what were you checking?")
# Showing a bar while it is explained (legend.py): the strip's own work is
# set aside and only the bar(s) described fade in and out, slowly, until SHOW_AFTER_S
# after Mowca has finished speaking — or SHOW_WAIT_S if it never starts, SHOW_MAX_S at most
SHOW_PERIOD_S = 2.0     # one fade in and out
SHOW_FLOOR = 0.08       # the dimmest point of the fade (0 = dark)
SHOW_AFTER_S = 2.0
SHOW_WAIT_S = 15.0
SHOW_MAX_S = 90.0


@dataclass
class Work:
    """One piece of background work with a description: live, or finished lately."""
    stage: str
    what: str
    started: float
    ended: float | None = None


@dataclass
class Show:
    """Bars being explained: shown alone, fading (StageBoard.show)."""
    stages: frozenset[str]                       # may be empty: shown, nothing lit yet
    started: float
    colour: tuple[int, int, int] | None = None   # one colour for all (grey), else theirs
    phase: float = 0.0                           # when the bar now shown came: fades from dim
    spoke: bool = False
    quiet_at: float | None = None


@dataclass
class Turn:
    started: float
    used: set[str] = field(default_factory=set)
    llm_ran: bool = False
    vad_stopped_at: float | None = None
    transcribed: bool = False
    idle_since: float | None = None
    finished_at: float | None = None


class StageBoard:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._active: Counter[str] = Counter()
        self._pulse: dict[str, float] = {}
        self._speaking = False
        self.turn: Turn | None = None
        self._live: list[Work] = []                  # described work running now
        self._recent: deque[Work] = deque(maxlen=24)  # described work lately finished
        self._show: Show | None = None                # bars being explained

    # -- events ------------------------------------------------------------
    def begin(self, stage: str, mark: bool = True, what: str | None = None) -> None:
        """A stage starts working; `what` (a few words) is kept for "what are you
        doing?" until the matching end()."""
        with self._lock:
            now = self._clock()
            if stage not in LIVE:
                self._open_turn(now)
            self._active[stage] += 1
            if mark:
                self._mark(stage)
            if what:
                self._live.append(Work(stage, what, now))

    def end(self, stage: str, used: bool = True, what: str | None = None) -> None:
        with self._lock:
            now = self._clock()
            self._active[stage] = max(0, self._active[stage] - 1)
            self._pulse[stage] = now
            if used:
                self._mark(stage)
            if what:
                for i, w in enumerate(self._live):
                    if w.stage == stage and w.what == what:
                        w.ended = now
                        self._recent.append(self._live.pop(i))
                        break

    def heard_since(self, since: float) -> bool:
        """Has a person spoken (VAD, a transcription) in a turn that opened at or after
        `since` (monotonic)? Mowca's own speech opens a turn too, so that is not enough."""
        with self._lock:
            t = self.turn
            return (t is not None and t.started >= since
                    and bool(t.used & {"vad", "stt"}))

    def doing(self) -> tuple[list[tuple[str, str, float]], list[tuple[str, str, float]]]:
        """(running, finished): described work running now as (stage, what, seconds so
        far), oldest first; and work finished within RECENT_S as (stage, what, seconds
        ago), newest first."""
        with self._lock:
            now = self._clock()
            running = [(w.stage, w.what, now - w.started) for w in self._live]
            finished = [(w.stage, w.what, now - w.ended) for w in reversed(self._recent)
                        if w.ended is not None and now - w.ended <= RECENT_S]
            return running, finished

    def vad_start(self) -> None:
        with self._lock:
            now = self._clock()
            t = self.turn
            if t is None or t.finished_at is not None or self._speaking:
                self.turn = Turn(now, used={s for s in LIVE if self._active[s] > 0})
                for stage in PIPELINE:
                    self._active[stage] = 0
                self._speaking = False
            self._active["vad"] += 1
            self._mark("vad")

    def vad_stop(self) -> None:
        with self._lock:
            self._active["vad"] = 0
            if self.turn and not self.turn.transcribed:
                self.turn.vad_stopped_at = self._clock()
                self._active["stt"] = 1
                self._mark("stt")

    def transcribed(self) -> None:
        with self._lock:
            self._active["stt"] = 0
            self._pulse["stt"] = self._clock()
            if self.turn:
                self.turn.transcribed = True
                self._mark("stt")

    def llm_start(self) -> None:
        with self._lock:
            self._open_turn(self._clock())
            self._active["llm"] += 1
            self._mark("llm")
            if self.turn:
                self.turn.llm_ran = True

    def llm_end(self) -> None:
        self.end("llm")

    def answered(self) -> None:
        """A turn answered without the LLM (counting.py): it may finish like one that
        had it, once everything is idle."""
        with self._lock:
            if self.turn is not None:
                self.turn.llm_ran = True

    def show(self, stages, colour: tuple[int, int, int] | None = None) -> None:
        """While these bars are explained, the strip shows only them, fading in and out
        (`colour`: one colour for all of them — the grey bar). Ends SHOW_AFTER_S after
        the explanation has been spoken."""
        with self._lock:
            now = self._clock()
            self._show = Show(frozenset(stages), now, colour, phase=now)

    def retarget(self, stages, colour: tuple[int, int, int] | None = None) -> bool:
        """The explanation moved on to other bars ("…the yellow bar is the Spark"): show
        those instead, fading in from dim; the show's timing is kept. False when no show
        is on."""
        with self._lock:
            now = self._clock()
            if self._showing(now) is None:
                return False
            stages = frozenset(stages)
            if stages != self._show.stages or colour != self._show.colour:
                self._show.stages, self._show.colour, self._show.phase = stages, colour, now
            return True

    def showing(self) -> frozenset[str]:
        """The bars shown now; empty when none — or no show at all (show_on())."""
        with self._lock:
            return self._showing(self._clock()) or frozenset()

    def show_on(self) -> bool:
        with self._lock:
            return self._showing(self._clock()) is not None

    def _showing(self, now: float) -> frozenset[str] | None:
        sh = self._show
        if sh is None:
            return None
        over = (now - sh.started >= SHOW_MAX_S
                or (not sh.spoke and now - sh.started >= SHOW_WAIT_S)
                or (sh.quiet_at is not None and now - sh.quiet_at >= SHOW_AFTER_S))
        if over:
            self._show = None
            return None
        return sh.stages

    def speaking(self, on: bool) -> None:
        with self._lock:
            if self._show is not None:            # the explanation being spoken, and after
                if on:
                    self._show.spoke, self._show.quiet_at = True, None
                elif self._show.spoke:            # not a reply from before the question
                    self._show.quiet_at = self._clock()
            if on and not self._speaking:
                self._open_turn(self._clock())
                self._mark("tts")
            if not on and self._speaking:
                self._pulse["tts"] = self._clock()
            self._speaking = on

    # -- time ---------------------------------------------------------------
    def tick(self) -> None:
        """Advance the turn: false starts cleared, finished turns marked, held, cleared."""
        with self._lock:
            now, t = self._clock(), self.turn
            if t is None:
                return
            if t.finished_at is not None:
                if now - t.finished_at >= HOLD_S:
                    self.turn = None
                return
            if (t.vad_stopped_at is not None and not t.transcribed and not t.llm_ran
                    and now - t.vad_stopped_at >= FALSE_START_S):
                self.turn = None                         # noise: no greys, no green
                self._active["stt"] = 0
                return
            busy = self._speaking or any(self._active[s] for s in PIPELINE)
            if busy or not (t.llm_ran or t.transcribed):
                t.idle_since = None
            elif t.idle_since is None:
                t.idle_since = now
            elif now - t.idle_since >= (FINISH_IDLE_S if t.llm_ran else ORPHAN_S):
                t.finished_at = now                  # answered — or dropped on the way
                t.used.add("done")

    def lit(self) -> tuple[set[str], set[str]]:
        """What the strip shows now: the stages working (flashing), and those this turn
        used (steady)."""
        with self._lock:
            now, t = self._clock(), self.turn
            working = {s for s in STAGES
                       if self._active[s] > 0 or (s == "tts" and self._speaking)
                       or now - self._pulse.get(s, -1e9) < PULSE_S}
            working = {s for s in working if s in LIVE or t is not None}
            return working, (set(t.used) - working if t is not None else set())

    # -- drawing --------------------------------------------------------------
    def strip(self) -> list[tuple[int, int, int] | None]:
        """The 64 pixel colours of the strip row now (None = dark)."""
        with self._lock:
            now, t = self._clock(), self.turn
            row: list[tuple[int, int, int] | None] = [None] * 64
            shown = self._showing(now)
            if shown is not None:                     # a bar being explained, alone
                level = SHOW_FLOOR + (1 - SHOW_FLOOR) * (
                    0.5 - 0.5 * math.cos(2 * math.pi * (now - self._show.phase)
                                         / SHOW_PERIOD_S))
                for stage in shown:
                    r, g, b = self._show.colour or COLOURS[stage]
                    colour = (round(r * level), round(g * level), round(b * level))
                    for x in SLOTS[stage]:
                        row[x] = colour
                return row
            flash_on = int(now * FLASH_HZ * 2) % 2 == 0
            for stage in STAGES:
                working = (self._active[stage] > 0 or (stage == "tts" and self._speaking)
                           or now - self._pulse.get(stage, -1e9) < PULSE_S)
                if working and (stage in LIVE or t is not None):
                    colour = COLOURS[stage] if flash_on else None
                elif t is not None and stage in t.used:
                    colour = COLOURS[stage]
                elif t is not None:
                    colour = GREY       # the whole strip turns grey when a turn starts
                else:
                    colour = None
                for x in SLOTS[stage]:
                    row[x] = colour
            return row

    # -- inside ----------------------------------------------------------------
    def _open_turn(self, now: float) -> None:
        if self.turn is None or self.turn.finished_at is not None:
            # live work already running (a Spark job) belongs to this turn too
            self.turn = Turn(now, used={s for s in LIVE if self._active[s] > 0})

    def _mark(self, stage: str) -> None:
        if self.turn is not None and self.turn.finished_at is None:
            self.turn.used.add(stage)


BOARD = StageBoard()   # the one board everything reports to


try:
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        TranscriptionFrame,
        TTSStartedFrame,
        VADUserStartedSpeakingFrame,
        VADUserStoppedSpeakingFrame,
    )
    from pipecat.observers.base_observer import BaseObserver, FramePushed

    class StageObserver(BaseObserver):
        """Watches every frame pushed in the pipeline (no processor of its own) and
        tells the board about VAD, transcription, LLM rounds and speech. Each frame
        is pushed once per hop: counted once, by id."""

        def __init__(self, board: StageBoard = BOARD) -> None:
            super().__init__()
            self._board = board
            self._seen: deque[int] = deque(maxlen=512)
            self._seen_set: set[int] = set()
            self._handlers = {        # built once: every frame at every hop is looked up
                VADUserStartedSpeakingFrame: board.vad_start,
                VADUserStoppedSpeakingFrame: board.vad_stop,
                TranscriptionFrame: board.transcribed,
                LLMFullResponseStartFrame: board.llm_start,
                LLMFullResponseEndFrame: board.llm_end,
                TTSStartedFrame: lambda: board.speaking(True),
                BotStartedSpeakingFrame: lambda: board.speaking(True),
                BotStoppedSpeakingFrame: lambda: board.speaking(False),
            }

        async def on_push_frame(self, data: FramePushed) -> None:
            frame = data.frame
            handler = self._handlers.get(type(frame))
            if handler is None or frame.id in self._seen_set:
                return
            if len(self._seen) == self._seen.maxlen:
                self._seen_set.discard(self._seen[0])
            self._seen.append(frame.id)
            self._seen_set.add(frame.id)
            handler()
except ModuleNotFoundError:  # pragma: no cover
    StageObserver = None  # type: ignore[assignment,misc]


# ------------------------------------------------------------------ demo ----


def demo(board: StageBoard, sleep: Callable[[float], None] = time.sleep) -> None:
    """A scripted turn with every stage, then a short one, on the real board."""
    board.vad_start(); sleep(1.2)                                       # noqa: E702
    board.vad_stop(); sleep(0.6)                                        # noqa: E702
    board.transcribed()
    board.begin("rules", mark=False); sleep(0.3); board.end("rules")    # noqa: E702
    board.llm_start(); sleep(0.5)                                       # noqa: E702
    board.begin("tools"); sleep(0.6); board.end("tools")                # noqa: E702
    board.begin("dgx"); board.begin("outside"); sleep(0.8)              # noqa: E702
    board.end("outside")
    board.speaking(True); sleep(1.5); board.llm_end(); sleep(0.8)       # noqa: E702
    board.speaking(False); sleep(4.0)                                   # noqa: E702
    board.end("dgx")                         # the Spark finished after the turn
    sleep(1.0)
    board.vad_start(); sleep(0.8); board.vad_stop(); sleep(0.4)         # noqa: E702
    board.transcribed(); board.llm_start(); sleep(0.4)                  # noqa: E702
    board.speaking(True); board.llm_end(); sleep(1.2)                   # noqa: E702
    board.speaking(False); sleep(3.0)                                   # noqa: E702


def _matrix(board: StageBoard, brightness: int):
    """The matrix as config.toml's [display] sets it up (colour order…)."""
    import tomllib
    from pathlib import Path

    from mowca.display import build_display
    try:
        cfg = tomllib.loads(Path("config.toml").read_text()).get("display", {})
    except (OSError, tomllib.TOMLDecodeError):
        cfg = {}
    return build_display("hub75", {**cfg, "brightness": brightness}, board)


def _palette(brightness: int, seconds: float) -> None:
    """Each stage's colour as a tall bar where its strip slot is, and the strip rows
    in the grey of an unused stage — to judge the colours on the real panel."""
    import asyncio

    d = _matrix(StageBoard(), brightness)

    async def show() -> None:
        await d.start()
        d._task.cancel()                       # draw by hand, not the strip loop
        c = d._canvas
        c.Clear()
        for stage in STAGES:
            for x in SLOTS[stage]:
                for y in range(0, 29):
                    c.SetPixel(x, y, *COLOURS[stage])
                for y in (30, 31):
                    c.SetPixel(x, y, *GREY)
        d._canvas = d._matrix.SwapOnVSync(c)
        await asyncio.sleep(seconds)
        await d.stop()

    asyncio.run(show())


def _demo(brightness: int) -> None:
    import asyncio

    async def run() -> None:
        board = StageBoard()
        d = _matrix(board, brightness)
        await d.start()
        await asyncio.to_thread(demo, board)
        await d.stop()

    asyncio.run(run())


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(prog="python -m mowca.activity",
                                description="The status strip on the LED matrix.")
    p.add_argument("what", choices=["demo", "palette"],
                   help="demo: a scripted turn on the strip; palette: the colours, large")
    p.add_argument("--brightness", type=int, default=40)
    p.add_argument("--seconds", type=float, default=15.0, help="palette: how long")
    args = p.parse_args()
    if args.what == "palette":
        _palette(args.brightness, args.seconds)
    else:
        _demo(args.brightness)
