"""What the speaker was given: each chunk the voice loop writes to it, watched for the two
ways clean speech turns into a pop on the way out (Chatterbox's voice
popping a few times a reply while its audio, fetched again, was clean):

- **a cut** — a chunk of exact silence right after sound. With music configured,
  Pipecat's output loop never lets the speaker run dry: when no speech is queued it
  writes the mixer's chunk over silence instead, so a late chunk is not a dry speaker
  (pipeline._RoomyOutput's warning) but 40 ms cut out of a word;
- **a jump** — a chunk that does not start where the one before ended: a step far
  steeper than the sound around it.

Speech cut off by a barge-in is no glitch: after `interrupted()`, a cut within CUT_GRACE_S
counts as the interruption (two replies talked over, each a "cut" warning).

A speech run is from the first chunk with sound to RUN_END_S of silence; at its end the
log gets one line, at warning level when anything was found, with the times into the
run. `record` (a folder: --record-out) keeps each run as a WAV, exactly as played.
"""

from __future__ import annotations

import time
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np

RUN_END_S = 0.5             # this much silence ends a speech run
CUT_LEVEL = 300             # a chunk ending louder than this, then silence: a cut
JUMP_MIN = 1500             # a step between chunks counts from this …
JUMP_RATIO = 6.0            # … and this many times the steepest step just before it
CUT_GRACE_S = 1.0           # a cut this soon after an interruption is the interruption


class Watch:
    def __init__(self, rate: int, channels: int = 1, record: str | Path | None = None,
                 log: Callable[[str], None] = print, warn: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time) -> None:
        self.rate, self.channels = rate, channels
        self._record = Path(record).expanduser() if record else None
        self._log, self._warn, self._clock = log, warn, clock
        self._interrupted_at = -1e18
        self._reset()

    def interrupted(self) -> None:
        """Mowca was talked over: the speech stops short, on purpose."""
        self._interrupted_at = self._clock()

    def _reset(self) -> None:
        self.running = False
        self.at = 0                       # samples into the run
        self.silent = 0                   # samples of silence since the last sound
        self.events: list[tuple[str, float, int]] = []
        self.cut_off = False              # stopped by an interruption
        self._last: np.ndarray | None = None
        self._kept: list[bytes] = []
        self._started = 0.0

    def feed(self, audio: bytes) -> None:
        """One chunk, as written to the speaker."""
        x = np.frombuffer(audio, np.int16, len(audio) // 2)[::self.channels]
        if not len(x):
            return
        sound = bool(np.any(x))
        if not self.running:
            if not sound:
                return
            self.running, self._started = True, self._clock()
        last = self._last
        if last is not None and len(last) >= 2:
            if not sound and abs(int(last[-1])) > CUT_LEVEL:
                if self._clock() - self._interrupted_at <= CUT_GRACE_S:
                    self.cut_off = True
                else:
                    self.events.append(("cut", self.at / self.rate, abs(int(last[-1]))))
            elif sound and np.any(last):                    # after a cut: the same glitch
                step = abs(int(x[0]) - int(last[-1]))
                before = np.abs(np.diff(last[-max(2, self.rate // 500):].astype(np.int32)))
                if step > JUMP_MIN and step > JUMP_RATIO * max(1, int(before.max())):
                    self.events.append(("jump", self.at / self.rate, step))
        if self._record:
            self._kept.append(audio)
        self._last = x
        self.at += len(x)
        self.silent = 0 if sound else self.silent + len(x)
        if self.silent >= RUN_END_S * self.rate:
            self.end()

    def end(self) -> None:
        """The run is over: its line in the log, its WAV if kept."""
        if not self.running:
            return
        spoken = (self.at - self.silent) / self.rate
        where = ", ".join(f"{kind} at {t:.2f} s ({size})" for kind, t, size in self.events[:12])
        saved = self._save()
        line = (f"audio out: {spoken:.1f} s played, "
                + (f"{len(self.events)} glitch(es): {where}" if self.events else "clean")
                + (", cut off by an interruption" if self.cut_off else "")
                + (f" — {saved}" if saved else ""))
        (self._warn if self.events else self._log)(line)
        self._reset()

    def _save(self) -> str:
        if not self._record or not self._kept:
            return ""
        self._record.mkdir(parents=True, exist_ok=True)
        path = self._record / time.strftime("out-%Y%m%d-%H%M%S.wav",
                                            time.localtime(self._started))
        with wave.open(str(path), "wb") as w:
            w.setnchannels(self.channels)
            w.setsampwidth(2)
            w.setframerate(self.rate)
            w.writeframes(b"".join(self._kept))
        return str(path)
