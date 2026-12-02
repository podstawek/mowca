"""Presence: is someone standing in front of Mowca?

A VL53L1X time-of-flight sensor on I2C (0x29, BCM 2/3; XSHUT on BCM 5) reports
the distance to whatever is in its ~27° cone. PresenceTracker turns that into
arrive / leave events:

- *present* = something nearer than `distance_m` (3 m by default) AND nearer
  than the learned background by `margin_m`, held for `enter_s`. The
  background (wall, furniture) is learned in the first second after start,
  then jumps outward at once and creeps inward only slowly, and only while
  nobody is present — so a sofa at 2.5 m is not a person, and a person
  standing still does not become furniture. (Someone already in front of the
  box at startup counts as background until they step away; a wall that
  looked like a person forever would be the worse mistake.)
- *gone* = not present for `leave_s`.

A Session sits on top: arrival starts one (gate open, AI-written greeting),
and it ends only when the person is gone AND nobody — the person or Mowca —
has spoken for `quiet_s`. So talking to Mowca from just outside the sensor's
~27° cone keeps the conversation going; walking off silently ends it. Ending
closes the gate (PresenceGate drops mic audio while nobody is there) and
clears the conversation. Coming back mid-session continues it, no new greeting.
With [address] on, the gate stays open to the name: someone out of the sensor's view
(behind it, across the room) is heard when they say "Mowca", and nothing else they say
gets an answer (address.py) — asked for after "are you still thinking?"
from behind its back went unheard.

A sensor that fails fails OPEN: Mowca listens as if someone were present, and
says so in the log — a broken sensor must not make the box deaf.

Bench tool: `python -m mowca.presence check|watch` (docs/WIRING.md).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import math
import queue
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import ClassVar

VL53L1X_ID = (0xEA, 0xCC)  # model ID, module type (registers 0x010F, 0x0110)
LONG_RANGE = 3  # driver's distance mode for up to ~4 m
TIMING_BUDGET_US = 50_000  # per measurement
PERIOD_MS = 60  # ~16 readings/s
VALID_STATUSES = {0, 3, 6, 11}  # RANGE_VALID and its "valid, but…" variants
GPIO1_GPIO = 6  # data-ready line (physical pin 31): wired and checked, unused by the driver


class SensorError(RuntimeError):
    pass


# ------------------------------------------------------------------ sensors ----


class PresenceSensor(ABC):
    """Anything that answers "how far is the nearest thing in front of me?"."""

    name = "sensor"

    @abstractmethod
    def start(self) -> None: ...

    @abstractmethod
    def read(self) -> float | None:
        """Block until the next reading: metres, or None when nothing usable is in range."""

    @abstractmethod
    def close(self) -> None: ...


class VL53L1XSensor(PresenceSensor):
    """The VL53L1X through Pimoroni's `vl53l1x` driver (ST's API, polled over I2C).

    The driver waits for each reading over I2C, so the wired GPIO1 (BCM 6,
    data-ready) is not used yet. XSHUT resets a wedged sensor at start().
    """

    name = "vl53l1x"

    def __init__(self, i2c_bus: int = 1, address: int = 0x29, xshut_gpio: int | None = 5):
        self.i2c_bus, self.address = i2c_bus, address
        self.xshut_gpio = None if xshut_gpio is None or xshut_gpio < 0 else xshut_gpio
        self._tof = None
        self._lock = threading.Lock()  # read() and close() must never overlap in the C driver

    def start(self) -> None:
        try:
            import VL53L1X
        except ModuleNotFoundError as exc:
            raise SensorError('driver missing: pip install -e ".[presence]"') from exc
        if self.xshut_gpio is not None:
            self.reset()
        found = self.identify()
        if found != VL53L1X_ID:
            raise SensorError(f"0x{self.address:02X} on bus {self.i2c_bus} is not a VL53L1X "
                              f"(model/module id {found[0]:#04x}/{found[1]:#04x})")
        try:
            self._tof = VL53L1X.VL53L1X(i2c_bus=self.i2c_bus, i2c_address=self.address)
            self._tof.open()
            self._tof.set_timing(TIMING_BUDGET_US, PERIOD_MS)
            self._tof.start_ranging(LONG_RANGE)
        except OSError as exc:
            raise SensorError(f"VL53L1X did not start ranging: {exc}") from exc

    def identify(self) -> tuple[int, int]:
        """Model ID + module type via a 16-bit register read (0xEA, 0xCC = VL53L1X)."""
        try:
            from smbus2 import SMBus, i2c_msg
            with SMBus(self.i2c_bus) as bus:
                write = i2c_msg.write(self.address, [0x01, 0x0F])
                read = i2c_msg.read(self.address, 2)
                bus.i2c_rdwr(write, read)
                return tuple(read)
        except (OSError, ModuleNotFoundError) as exc:
            raise SensorError(f"no sensor answering at 0x{self.address:02X} on I2C bus "
                              f"{self.i2c_bus} ({exc}) — wiring, or dtparam=i2c_arm=on?") from exc

    def reset(self) -> None:
        """Pulse XSHUT low. The line must then go back to an INPUT (the board's
        pull-up wakes the sensor): lgpio's gpio_free() leaves it driving low."""
        try:
            import lgpio
        except ModuleNotFoundError:
            print("[presence] lgpio missing — XSHUT reset skipped (docs/CLIENT.md)",
                  file=sys.stderr)
            return
        chip = lgpio.gpiochip_open(0)
        try:
            lgpio.gpio_claim_output(chip, self.xshut_gpio, 0)
            time.sleep(0.01)
            lgpio.gpio_claim_input(chip, self.xshut_gpio, lgpio.SET_PULL_UP)
            time.sleep(0.01)  # boot: ~1.2 ms per ST
        finally:
            lgpio.gpiochip_close(chip)

    def read(self) -> float | None:
        """Call from a SensorThread only: the C driver waits for data with no
        timeout and calls back into Python for each I2C transfer."""
        with self._lock:
            if self._tof is None:
                raise SensorError("read() before start(), or after close()")
            try:
                mm = self._tof.get_distance()
                status = self._tof.get_range_status()
            except OSError as exc:
                raise SensorError(f"VL53L1X read failed: {exc}") from exc
        return mm / 1000.0 if mm > 0 and status in VALID_STATUSES else None

    def close(self) -> None:
        # Waits for an in-flight read; a read stuck in the driver would hold the
        # lock forever, so give up after a second (the process is exiting anyway).
        if not self._lock.acquire(timeout=1.0):
            print("[presence] sensor busy (stuck read) — not closed", file=sys.stderr)
            return
        try:
            if self._tof is not None:
                with contextlib.suppress(Exception):
                    self._tof.stop_ranging()
                    self._tof.close()
                self._tof = None
        finally:
            self._lock.release()


class SimSensor(PresenceSensor):
    """No hardware: a wall at 3.5 m, and someone who walks up, stays, and leaves."""

    name = "sim"
    SCRIPT = ((15.0, 3.5), (3.0, None), (40.0, 1.1), (5.0, 2.4), (60.0, 3.5))  # (secs, metres)

    def __init__(self, period_s: float = PERIOD_MS / 1000,
                 clock: Callable[[], float] = time.monotonic):
        self._period, self._clock, self._t0 = period_s, clock, 0.0

    def start(self) -> None:
        self._t0 = self._clock()

    def read(self) -> float | None:
        if self._period:
            time.sleep(self._period)
        t = (self._clock() - self._t0) % sum(secs for secs, _ in self.SCRIPT)
        for secs, metres in self.SCRIPT:
            if t < secs:
                return metres
            t -= secs
        return None

    def close(self) -> None:
        pass


def open_sensor(cfg: dict) -> PresenceSensor | None:
    """[presence] backend -> a started sensor, or None for "null" (always present)."""
    backend = cfg.get("backend", "null")
    if backend == "null":
        return None
    sensor: PresenceSensor
    if backend == "vl53l1x":
        sensor = VL53L1XSensor(cfg.get("i2c_bus", 1), cfg.get("i2c_address", 0x29),
                               cfg.get("xshut_gpio", 5))
    elif backend == "sim":
        sensor = SimSensor()
    else:
        raise SensorError(f"unknown [presence] backend {backend!r} (null, vl53l1x, sim)")
    sensor.start()
    return sensor


# ------------------------------------------------------------------ tracker ----


@dataclass(frozen=True)
class TrackerParams:
    distance_m: float = 3.0  # presence range
    margin_m: float = 0.3  # must be this much nearer than the background
    enter_s: float = 0.4  # held this long before "arrived"
    leave_s: float = 30.0  # absent this long before "left"
    adapt_s: float = 120.0  # background creeps inward on this time constant
    startup_s: float = 1.0  # learn the background first; nobody counts as present
    clear_s: float = 5.0  # this long with nothing in range (while absent) = open room


class PresenceTracker:
    """Distance readings -> "arrived" / "left" events. Pure logic, no I/O."""

    def __init__(self, params: TrackerParams | None = None):
        self.p = params or TrackerParams()
        self.present = False
        self.background: float | None = None  # learned from valid readings only
        self.distance: float | None = None
        self._near_since: float | None = None
        self._away_since: float | None = None
        self._last_ts: float | None = None
        self._started: float | None = None
        self._empty_since: float | None = None
        self._startup: list[float] = []

    def near(self, distance: float | None) -> bool:
        if distance is None or distance > self.p.distance_m:
            return False
        return self.background is None or distance <= self.background - self.p.margin_m

    def update(self, ts: float, distance: float | None) -> str | None:
        dt = 0.0 if self._last_ts is None else max(0.0, ts - self._last_ts)
        self._last_ts, self.distance = ts, distance
        self._started = ts if self._started is None else self._started
        if ts - self._started < self.p.startup_s:  # whatever is there now is the room
            if distance is not None:
                self._startup.append(distance)
                self.background = sorted(self._startup)[len(self._startup) // 2]
            return None
        near = self.near(distance)
        if distance is None and not self.present:  # brief dropouts: keep the background;
            self._empty_since = ts if self._empty_since is None else self._empty_since
            if ts - self._empty_since >= self.p.clear_s:  # sustained: the room is open
                self.background = None
        else:
            self._empty_since = None
        if distance is not None and not self.present:
            if self.background is None or distance >= self.background:
                if not near:  # a first reading of a person must not become the background
                    self.background = distance
            elif not near:
                self.background += (distance - self.background) * min(1.0, dt / self.p.adapt_s)

        if near:
            self._away_since = None
            self._near_since = ts if self._near_since is None else self._near_since
            if not self.present and ts - self._near_since >= self.p.enter_s:
                self.present = True
                return "arrived"
            return None
        self._near_since = None
        if self.present:
            self._away_since = ts if self._away_since is None else self._away_since
            if ts - self._away_since >= self.p.leave_s:
                self.present, self._away_since = False, None
                return "left"
        return None


def tracker_params(cfg: dict) -> TrackerParams:
    return TrackerParams(
        distance_m=float(cfg.get("distance_m", 3.0)),
        margin_m=float(cfg.get("margin_m", 0.3)),
        enter_s=float(cfg.get("enter_s", 0.4)),
        leave_s=float(cfg.get("leave_s", 30.0)),
    )


# ------------------------------------------------------------------ session ----


class Session:
    """Presence events + conversation quiet -> "start" / "end". Pure logic.

    Starts on arrival. Ends when absence has been confirmed (the tracker's
    "left", i.e. `leave_s` out of range) AND the conversation has been quiet for
    `quiet_s` — whichever comes later. A return before that just continues it.
    """

    def __init__(self, quiet_s: float = 60.0):
        self.quiet_s = quiet_s
        self.active = False
        self.leaving = False  # absent long enough; waiting for the conversation to go quiet

    def step(self, event: str | None, quiet_for: float) -> str | None:
        if event == "arrived":
            self.leaving = False
            if not self.active:
                self.active = True
                return "start"
            return None
        if event == "left" and self.active:
            self.leaving = True
        if self.active and self.leaving and quiet_for >= self.quiet_s:
            self.active = self.leaving = False
            return "end"
        return None


# ------------------------------------------------------------------ monitor ----


class SensorThread:
    """Reads a sensor continuously in a daemon thread; each result (metres,
    None, or a SensorError) goes to `deliver`.

    Why not the main thread, or asyncio.to_thread: the VL53L1X driver's C code
    waits for each reading with no timeout and calls back into Python for every
    I2C transfer. A Ctrl-C landing in such a callback cannot propagate through
    C and leaves the driver waiting forever; and a sensor that stops answering
    would hold an ordinary worker thread — and with it interpreter exit —
    forever. Signals never reach this thread, and as a daemon it never blocks
    exit.
    """

    retry_s = 0.5  # pause after an error, so a dead bus is not hammered

    def __init__(self, sensor: PresenceSensor,
                 deliver: Callable[[float | SensorError | None], None]):
        self.sensor, self.deliver = sensor, deliver
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="presence-sensor", daemon=True)

    def start(self) -> SensorThread:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                item: float | SensorError | None = self.sensor.read()
            except SensorError as exc:
                item = exc
            if self._stop.is_set():
                return
            try:
                self.deliver(item)
            except RuntimeError:  # the event loop it reports to has closed
                return
            if isinstance(item, SensorError) and self.retry_s:
                self._stop.wait(self.retry_s)


class PresenceMonitor:
    """Watches the sensor (via a SensorThread) and calls back when a Session
    starts (on_arrive) or ends (on_leave). `quiet_for()` says how long the
    conversation has been silent (ConversationActivity in the voice loop).

    Fail-open: if the sensor keeps failing, or a reading stalls for `stall_s`
    (the driver will not recover from that), the session is started, so the voice
    loop listens instead of going deaf. With `reopen` (a fresh, started sensor: XSHUT
    reset, the bus freed if stuck) it is tried again after `recover_s`, then less often
    (up to `max_recover_s`); once it reads, presence works again — it stalled 12 times
    over three weeks, mostly just after a boot, and stayed off until a restart.
    """

    MAX_FAILURES = 5
    retry_s = 0.5
    stall_s = 2.0  # a reading normally takes 60 ms
    recover_s = 30.0
    max_recover_s = 600.0
    open_timeout_s = 10.0  # a start() that hangs in the driver is given up

    def __init__(self, sensor: PresenceSensor, tracker: PresenceTracker,
                 on_arrive: Callable[[], Awaitable[None]], on_leave: Callable[[], Awaitable[None]],
                 session: Session | None = None,
                 quiet_for: Callable[[], float] = lambda: math.inf,
                 log: Callable[[str], None] = print, note: Callable[[str], None] | None = None,
                 reopen: Callable[[], PresenceSensor] | None = None):
        self.sensor, self.tracker, self.reopen = sensor, tracker, reopen
        self.on_arrive, self.on_leave = on_arrive, on_leave
        self.session, self.quiet_for = session or Session(), quiet_for
        self.log, self.note = log, note or log
        self.failed = False

    async def run(self) -> None:
        while True:
            why = await self._watch(self.sensor)
            await self.fail_open(why)
            if self.reopen is None:
                return
            failed_at, delay, tries = time.monotonic(), self.recover_s, 0
            while True:
                await asyncio.sleep(delay)
                tries += 1
                try:
                    self.sensor = await self._in_thread(self.reopen, self.open_timeout_s)
                except Exception as exc:  # SensorError, a hang, anything: try later
                    if tries == 1 or tries % 5 == 0:
                        self.log(f"presence: sensor still not answering ({exc}) — trying again "
                                 f"in {min(delay * 2, self.max_recover_s):.0f} s")
                    delay = min(delay * 2, self.max_recover_s)
                    continue
                self.failed = False
                self.note(f"presence: sensor back after {time.monotonic() - failed_at:.0f} s "
                          f"({tries} tr{'y' if tries == 1 else 'ies'}) — the session goes on "
                          f"as the sensor sees it")
                break

    @staticmethod
    async def _in_thread(fn: Callable[[], PresenceSensor], timeout: float) -> PresenceSensor:
        """fn() in a daemon thread: a driver that hangs must not hold an executor thread,
        nor the interpreter's exit."""
        loop = asyncio.get_running_loop()
        done: asyncio.Future = loop.create_future()

        def settle(ok: bool, value) -> None:
            if not done.done():
                (done.set_result if ok else done.set_exception)(value)

        def work() -> None:
            try:
                value = fn()
            except BaseException as exc:  # handed to the waiting task
                loop.call_soon_threadsafe(settle, False, exc)
            else:
                loop.call_soon_threadsafe(settle, True, value)

        threading.Thread(target=work, name="presence-reopen", daemon=True).start()
        try:
            return await asyncio.wait_for(done, timeout)
        except TimeoutError:
            raise SensorError(f"opening the sensor hung for {timeout:g} s") from None

    async def _watch(self, sensor: PresenceSensor) -> str:
        """Readings to the tracker and the session, until the sensor fails: why."""
        loop = asyncio.get_running_loop()
        readings: asyncio.Queue = asyncio.Queue()
        reader = SensorThread(sensor, lambda item: loop.call_soon_threadsafe(
            readings.put_nowait, item))
        reader.retry_s = self.retry_s
        reader.start()
        failures = 0
        try:
            while True:
                try:
                    item = await asyncio.wait_for(readings.get(), self.stall_s)
                except TimeoutError:
                    return f"no reading for {self.stall_s:g} s — the sensor stalled"
                if isinstance(item, SensorError):
                    failures += 1
                    self.log(f"presence sensor error ({failures}/{self.MAX_FAILURES}): {item}")
                    if failures >= self.MAX_FAILURES:
                        return "sensor keeps failing"
                    continue
                failures = 0
                event = self.tracker.update(time.monotonic(), item)
                action = self.session.step(event, self.quiet_for())
                if action == "start":
                    await self.on_arrive()
                elif action == "end":
                    await self.on_leave()
                elif event == "arrived":
                    self.note("presence: back in view — the conversation continues")
                elif event == "left" and self.session.active:
                    self.note(f"presence: out of view — ending once the conversation has been "
                              f"quiet for {self.session.quiet_s:g} s")
        finally:
            reader.stop()

    async def fail_open(self, why: str) -> None:
        self.failed = True
        self.log(f"PRESENCE FAILED OPEN ({why}): listening as if someone were present")
        self.tracker.present = True
        self.session.leaving = False
        if not self.session.active:
            self.session.active = True
            await self.on_arrive()


def greeting_prompt(now: time.struct_time | None = None) -> str:
    """The instruction behind an AI-written arrival greeting (not a canned line)."""
    now = now or time.localtime()
    when = time.strftime("%A %H:%M", now)
    return (f"[Someone has just walked up to you. It is {when}. Greet them in one short, "
            "natural spoken sentence that fits the time of day. Vary it — never a stock "
            "phrase, and don't always ask how you can help. Do not mention this note.]")


# What the arrival greeting had become: the weather, every time — "Evening [sigh], and
# it's raining again", ten evenings out of ten. The opener notices
# that someone turned up and starts a conversation instead — briefly: two or three
# sentences, a riddle and a dare, were too long. Each opener starts an empty
# conversation, so the LLM can't see the last one: left to itself 19 of 24 began
# "Someone's near", and shown the last ones it copied them. So the code picks, each
# time, how it notices them and what it asks — neither the same as the time before —
# and whether the weather comes into it at all.
NOTICING = (                 # how it begins: the first words differ with it
    "begin with a sound you just heard — say which, and not footsteps every time",
    "begin with your sensor going off",
    "begin with mock surprise that anyone would come near you at all",
    "begin with a grudging welcome",
    "begin by speaking straight to them, as if they'd been gone for ages",
    "begin as if they had just woken you up",
)
WEATHER_EVERY = 4            # the weather offered to one opener in about this many: given
OPENERS = (
    "wonder aloud who it is",
    "wonder whether they've finally brought you coffee",
    "ask what they're after, as if you'd caught them at something",
    "wonder whether they're as fed up with the world as you are",
    "tease them about turning up at this time of day",
    "dare them to something tiny",
    "ask how their day is going, as fits the time of day",
)
OPENER_WORDS = 12            # asked: they come out 5-20; 16 gave up to 25
_last = {"noticing": -1, "asking": -1}


def _pick(rng, what: str, n: int) -> int:
    _last[what] = i = rng.choice([i for i in range(n) if i != _last[what]])
    return i


def opener_prompt(now: time.struct_time | None = None, rng=None) -> str:
    """The instruction behind an arrival opener: notice that someone came in and start
    a conversation, in one short sentence (NOTICING, OPENERS: neither the same as last
    time) — not report the weather or news."""
    import random

    now, rng = now or time.localtime(), rng or random
    noticing = NOTICING[_pick(rng, "noticing", len(NOTICING))]
    asking = OPENERS[_pick(rng, "asking", len(OPENERS))]
    h = now.tm_hour
    part = ("late at night" if h < 5 or h >= 23 else "early morning" if h < 8 else
            "morning" if h < 12 else "afternoon" if h < 17 else "evening")
    when = f"{time.strftime('%A', now)}, {part}"      # "7:40" was read out, not a time of day
    return (f"[Your sensor has just noticed someone near you after a quiet spell. It is "
            f"{when}. In your own snarky voice, acknowledge out loud that someone has turned "
            f"up nearby, and {asking}; {noticing}. Improvise it — never a stock line. One "
            f"short sentence or two very short ones, {OPENER_WORDS} words at most, ending "
            "with a question. No \"soul\", no \"splendid\", no poetry; coffee only if that "
            "is the question; you hear them, you can't see them. The time of day and the "
            "light below are only background — don't say the clock time, don't report the "
            "weather or any news, don't ask how you can help. Do not mention this note. Your "
            "first word is not \"Ah\", \"Oh\" or \"Ugh\".]")


def opener_weather(rng=None) -> bool:
    """Whether this opener is offered the weather: each time, it was in 13 of 24."""
    import random

    return (rng or random).randrange(WEATHER_EVERY) == 0


# -------------------------------------------------------------- pipeline gate ----

try:  # the voice loop's processors; the bench CLI works without Pipecat
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        Frame,
        InputAudioRawFrame,
        UserStartedSpeakingFrame,
        UserStoppedSpeakingFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class PresenceGate(FrameProcessor):
        """Drops microphone audio while nobody is present, so Mowca neither
        transcribes nor answers conversations across the room — unless `also()` says
        to listen anyway: while music plays (mowca/music.py), people talk to Mowca from
        wherever they are, and a run with nobody ever in the sensor's view was deaf to
        "stop the music". With `names` (the address gate on) nothing is
        dropped: the address gate lets through only what names Mowca while nobody is
        here, so the name works from behind its back."""

        def __init__(self, open_: bool = False, also: Callable[[], bool] | None = None,
                     log: Callable[[str], None] | None = None, names: bool = False) -> None:
            super().__init__()
            self.open = open_
            self.names = names
            self._also = also
            self._log = log or (lambda m: None)
            self._also_open = False            # passing audio for `also` alone, right now

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if not self.open and not self.names and isinstance(frame, InputAudioRawFrame):
                also = bool(self._also and self._also())
                if also != self._also_open:
                    self._also_open = also
                    self._log("presence: the mic is open for the music, nobody in view"
                              if also else "presence: the music is off — the mic follows the "
                                           "sensor again")
                if not also:
                    return
            await self.push_frame(frame, direction)

    class ConversationActivity(FrameProcessor):
        """When did the person or Mowca last speak? Feeds Session's quiet timer and
        the announcer's pause (announce.py): anyone speaking right now counts as 0 s quiet.
        A "started" whose "stopped" never came is dropped after STUCK_S, so one
        lost frame cannot make Mowca think the conversation never pauses."""

        STUCK_S = 60.0

        def __init__(self, clock: Callable[[], float] = time.monotonic,
                     log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._clock, self._log = clock, log
            self._last = -math.inf
            self._speaking: dict[str, float] = {}  # who -> since when

        def quiet_for(self) -> float:
            now = self._clock()
            for who, since in list(self._speaking.items()):
                if now - since > self.STUCK_S:
                    del self._speaking[who]
                    self._last = now
                    if self._log:
                        self._log(f"activity: '{who}' counted as speaking for "
                                  f"{now - since:.0f} s with no stop — reset")
            return 0.0 if self._speaking else now - self._last

        def speaking(self) -> str:
            """Who is counted as speaking right now (for the log)."""
            return ", ".join(sorted(self._speaking))

        _WHO: ClassVar[dict[type, tuple[str, bool]]] = {
                UserStartedSpeakingFrame: ("user", True),
                UserStoppedSpeakingFrame: ("user", False),
                BotStartedSpeakingFrame: ("bot", True),
                BotStoppedSpeakingFrame: ("bot", False)}

        def observe(self, frame: Frame) -> None:
            who = self._WHO.get(type(frame))
            if who:
                self._last = self._clock()
                if who[1]:
                    self._speaking.setdefault(who[0], self._last)
                else:
                    self._speaking.pop(who[0], None)

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            self.observe(frame)
            await self.push_frame(frame, direction)
except ModuleNotFoundError:  # pragma: no cover
    PresenceGate = ConversationActivity = None  # type: ignore[assignment,misc]


# --------------------------------------------------------------------- CLI ----


def _check(cfg: dict) -> int:
    """Hardware self-test: identity, XSHUT, ranging, GPIO1. Exit 0 = all good."""
    sensor = VL53L1XSensor(cfg.get("i2c_bus", 1), cfg.get("i2c_address", 0x29),
                           cfg.get("xshut_gpio", 5))
    ok = True

    def report(name: str, good: bool, detail: str) -> None:
        nonlocal ok
        ok &= good
        print(f"  {'ok  ' if good else 'FAIL'} {name:<10} {detail}")

    print(f"VL53L1X self-test — I2C bus {sensor.i2c_bus}, address 0x{sensor.address:02X}")
    try:
        found = sensor.identify()
        report("identity", found == VL53L1X_ID, f"model/module id {found[0]:#04x}/{found[1]:#04x}"
               + ("" if found == VL53L1X_ID else " — expected 0xea/0xcc"))
    except SensorError as exc:
        report("identity", False, str(exc))
        return 1
    if sensor.xshut_gpio is not None:
        report("xshut", *_check_xshut(sensor))
    try:
        sensor.start()
    except SensorError as exc:
        report("ranging", False, str(exc))
        return 1
    edges = _count_gpio1_edges(GPIO1_GPIO)
    results: queue.Queue = queue.Queue()
    reader = SensorThread(sensor, results.put).start()
    try:
        started, readings, errors = time.monotonic(), [], []
        with contextlib.suppress(queue.Empty):
            while len(readings) + len(errors) < 20:
                item = results.get(timeout=2.0)
                (errors if isinstance(item, SensorError) else readings).append(item)
        took = time.monotonic() - started
    finally:
        reader.stop()
        sensor.close()
    # Wiring is fine when 20 readings arrive without errors; whether anything is
    # in range depends on the room, so it is reported, not judged.
    valid = [r for r in readings if r is not None]
    detail = f"{len(readings)}/20 readings in {took:.1f} s, {len(valid)} with a target in range"
    if valid:
        detail += (f" (median {sorted(valid)[len(valid) // 2]:.3f} m, "
                   f"spread {100 * (max(valid) - min(valid)):.1f} cm)")
    else:
        detail += " — hold something within ~2 m to see distances"
    if errors:
        detail += f"; {len(errors)} errors, e.g. {errors[0]}"
    report("ranging", len(readings) == 20 and not errors, detail)
    if edges is not None:
        count = edges()
        report("gpio1", count >= 10, f"{count} data-ready pulses (wired; not used by the driver)")
    return 0 if ok else 1


def _check_xshut(sensor: VL53L1XSensor) -> tuple[bool, str]:
    try:
        import lgpio
    except ModuleNotFoundError:
        return False, "lgpio missing (docs/CLIENT.md: link the system package into the venv)"
    chip = lgpio.gpiochip_open(0)
    try:
        lgpio.gpio_claim_output(chip, sensor.xshut_gpio, 0)
        time.sleep(0.01)
        try:
            sensor.identify()
            off = False
        except SensorError:
            off = True
        lgpio.gpio_claim_input(chip, sensor.xshut_gpio, lgpio.SET_PULL_UP)
        time.sleep(0.01)
    finally:
        lgpio.gpiochip_close(chip)
    try:
        back = sensor.identify() == VL53L1X_ID
    except SensorError:
        back = False
    return off and back, (f"BCM {sensor.xshut_gpio}: low -> {'off' if off else 'STILL ON'}, "
                          f"released -> {'back' if back else 'MISSING'}")


def _count_gpio1_edges(gpio: int) -> Callable[[], int] | None:
    try:
        import lgpio
    except ModuleNotFoundError:
        return None
    chip = lgpio.gpiochip_open(0)
    lgpio.gpio_claim_alert(chip, gpio, lgpio.FALLING_EDGE, lgpio.SET_PULL_UP)
    edges: list[int] = []
    callback = lgpio.callback(chip, gpio, lgpio.FALLING_EDGE, lambda *_: edges.append(1))

    def stop() -> int:
        callback.cancel()
        lgpio.gpio_free(chip, gpio)
        lgpio.gpiochip_close(chip)
        return len(edges)

    return stop


def _watch(cfg: dict) -> int:
    sensor = open_sensor({**cfg, "backend": cfg.get("backend", "vl53l1x")
                          if cfg.get("backend", "null") != "null" else "vl53l1x"})
    tracker = PresenceTracker(tracker_params(cfg))
    print(f"watching ({sensor.name}); present within {tracker.p.distance_m} m — Ctrl-C to stop")
    readings: queue.Queue = queue.Queue()
    reader = SensorThread(sensor, readings.put).start()
    try:
        while True:
            try:
                distance = readings.get(timeout=2.0)
            except queue.Empty:
                raise SensorError("no reading for 2 s — the sensor stalled") from None
            if isinstance(distance, SensorError):
                raise distance
            event = tracker.update(time.monotonic(), distance)
            shown = "  —  " if distance is None else f"{distance:5.2f}"
            background = "—" if tracker.background is None else f"{tracker.background:.2f}"
            line = (f"\r\x1b[2K{shown} m | background {background} m | "
                    f"{'PRESENT' if tracker.present else 'absent '}")
            print(line + (f"   <- {event}" if event else ""), end="\n" if event else "", flush=True)
    except KeyboardInterrupt:
        print()
        return 0
    finally:
        reader.stop()
        sensor.close()


def main(argv: list[str] | None = None) -> int:
    import tomllib
    from pathlib import Path

    parser = argparse.ArgumentParser(prog="mowca-presence",
                                     description="VL53L1X presence sensor bench tool")
    parser.add_argument("-c", "--config", default=None,
                        help="config.toml path (else $MOWCA_CONFIG, ./config.toml); "
                             "reads [presence]")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="hardware self-test: identity, XSHUT, ranging, GPIO1")
    sub.add_parser("watch", help="live distance, learned background and presence state")
    args = parser.parse_args(argv)
    import os
    path = Path(args.config or os.environ.get("MOWCA_CONFIG", "config.toml"))
    cfg = {}
    if path.exists():
        with path.open("rb") as f:
            cfg = tomllib.load(f).get("presence", {})
    try:
        return _check(cfg) if args.cmd == "check" else _watch(cfg)
    except SensorError as exc:
        print(f"presence: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
