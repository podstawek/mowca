"""Barge-in: talking over Mowca while it speaks (pipeline.MicGateProcessor).

While Mowca speaks, the XVF3800's echo cancellation leaves a little of Mowca's own
voice in the mic, so mic frames quieter than `[audio] interrupt_rms_threshold` are
dropped before the VAD hears them — or Mowca would interrupt itself. But speech is not
evenly loud: the gaps between syllables fall under the threshold too, the VAD needs 0.1 s
of speech without a break, and the XVF3800 turns the room down while it plays. Saying
"enough, enough, enough" over a 25-second reply got through only on the third.
So:

- **the hold:** a frame over the threshold opens the gate for `barge_in_hold_ms`
  (300 ms): the rest of the word goes through with it, quiet parts and all;
- **the steady voice:** a voice over Mowca is mostly 1,100-2,600 on the ASR beam and
  only a raised one crosses the threshold, while the echo crosses lower levels only
  in lone frames: Alex spoke over two replies at volume 8 (p90 1,933 and 1,146, the
  echo alone p90 110-380) and got through neither — one frame of 4,381 opened the gate
  for 300 ms, too little for the VAD. So `steady_frames` frames over
  `steady_rms` within STEADY_WINDOW_S open it too, and the frames dropped in that
  window go on with it (the processor's pre-roll), so the VAD hears the word's start;
- **the measurement:** one log line per reply — how loud the mic was while Mowca
  spoke (median, 90th, 99th percentile, max), how many frames passed, were held, were
  dropped, and when it was interrupted, how long after the first loud frame. Echo alone
  shows in replies nobody interrupted; a voice in the ones that were. The threshold is
  then set between them.
"""

from __future__ import annotations

import math
import time
from collections import deque
from collections.abc import Callable

import numpy as np


def rms(audio: bytes) -> float:
    count = len(audio) // 2
    if not count:
        return 0.0
    samples = np.frombuffer(audio, np.int16, count).astype(np.float64)
    return math.sqrt(float(np.dot(samples, samples)) / count)


ECHO_WARN = 0.85       # an uninterrupted reply whose loudest frame came this close to the
                       # threshold is flagged: Mowca nearly interrupted itself
STEADY_WINDOW_S = 0.3  # a steady voice: steady_frames frames over steady_rms in this long
PREROLL_FRAMES = 15    # 300 ms of 20 ms frames: what the gate gives the VAD on opening
VOICE_FLOOR = 150      # between replies, frames over this are taken for a voice (the
                       # room and the echo stay under ~30; Mowca's own echo peaked at 235)


def _pct(values: list[float], p: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(len(ordered) * p))])


class Gate:
    """Decides, frame by frame, what reaches the VAD while Mowca speaks — and keeps
    the numbers for the log line."""

    def __init__(self, threshold: int, hold_s: float = 0.3,
                 clock: Callable[[], float] = time.monotonic,
                 steady_rms: int = 0, steady_frames: int = 5) -> None:
        self.threshold, self.hold_s, self._clock = threshold, hold_s, clock
        self.steady_rms, self.steady_frames = steady_rms, steady_frames   # 0: peaks only
        self.speaking = False
        self._open_until = -1e9
        self.voice: deque[float] = deque(maxlen=500)   # someone talking between replies
        self._reset()

    def _reset(self) -> None:
        self.levels: list[float] = []
        self.loud = self.held = self.dropped = self.steady = 0
        self._recent: deque[float] = deque()      # frames over steady_rms, STEADY_WINDOW_S
        self.densest = 0                          # the most of them in any window
        self.opened = False                       # this frame opened a closed gate
        self.started = self._clock()
        self.first_loud: float | None = None      # the start of the latest loud burst
        self._last_loud = -1e9
        self.interrupted_after: float | None = None
        self.voice_before: list[float] = []

    def start(self) -> None:
        self.speaking = True
        self._reset()
        self.voice_before = list(self.voice)  # the last ~10 s of talking before it
        self.voice.clear()

    def admit(self, level: float) -> bool:
        """True: the frame goes on to the VAD."""
        if not self.speaking:
            if level >= VOICE_FLOOR:
                self.voice.append(level)
            return True
        now = self._clock()
        self.levels.append(level)
        recent = self._recent
        if self.steady_rms and level >= self.steady_rms:
            recent.append(now)
        while recent and now - recent[0] > STEADY_WINDOW_S:
            recent.popleft()
        self.densest = max(self.densest, len(recent))
        steady = bool(self.steady_rms) and len(recent) >= self.steady_frames
        self.opened = (level >= self.threshold or steady) and now >= self._open_until
        if level >= self.threshold or steady:
            if level >= self.threshold:
                self.loud += 1
            else:
                self.steady += 1
            if now - self._last_loud > self.hold_s:
                self.first_loud = now               # a new burst: a word begins
            self._last_loud = now
            self._open_until = now + self.hold_s
            return True
        if now < self._open_until:
            self.held += 1
            return True
        self.dropped += 1
        return False

    def interrupted(self) -> None:
        """Pipecat interrupted Mowca: how long after the voice first got through."""
        if self.speaking and self.first_loud is not None and self.interrupted_after is None:
            self.interrupted_after = self._clock() - self.first_loud

    def stop(self) -> str | None:
        """Mowca stopped speaking: the reply's line for the log (None for a blip)."""
        if not self.speaking:
            return None
        self.speaking = False
        spoke = self._clock() - self.started
        frames = self.loud + self.steady + self.held + self.dropped
        if frames < 10:
            return None
        lv = self.levels
        how = (f"interrupted {self.interrupted_after:.2f} s after the first loud frame"
               if self.interrupted_after is not None else "not interrupted")
        if self.interrupted_after is None and lv and max(lv) >= ECHO_WARN * self.threshold:
            # Mowca's own echo nearly over it — or a voice that did not quite get through
            how += (f" — the loudest frame reached {max(lv) / self.threshold:.0%} of the "
                    f"threshold (if nobody spoke, that was the echo: raise "
                    f"interrupt_rms_threshold should Mowca interrupt itself)")
        steady = (f"; densest {STEADY_WINDOW_S * 1000:.0f} ms: {self.densest} frame(s) over "
                  f"{self.steady_rms} (opens at {self.steady_frames})" if self.steady_rms else "")
        before = self.voice_before
        voice = (f"; a voice before it: p50 {_pct(before, 0.5)}, p90 {_pct(before, 0.9)}"
                 if len(before) >= 25 else "")
        return (f"barge-in: {spoke:.1f} s spoken, {how} — mic RMS p50 {_pct(lv, 0.5)}, "
                f"p90 {_pct(lv, 0.9)}, p99 {_pct(lv, 0.99)}, max {_pct(lv, 1.0)} "
                f"(threshold {self.threshold}); {frames} frames: {self.loud} loud, "
                f"{self.steady} steady, {self.held} held, {self.dropped} dropped{steady}{voice}")
