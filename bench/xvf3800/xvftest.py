"""XVF3800 firmware A/B test: clicks in processed capture, echo cancellation.

  python bench/xvf3800/xvftest.py <label>              record + report (quiet, echo)
  python bench/xvf3800/xvftest.py reanalyse <wav>...   click report for saved files

Records hw:CARD=Array directly at the board's native rate (read from stream0),
into $XVF_TEST_DIR (default ~/.local/share/mowca/xvf3800-tests). Stop the voice
loop first: it holds the device. Results and method: bench/xvf3800/README.md.
"""

import os
import re
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

OUT = Path(os.environ.get("XVF_TEST_DIR",
                          os.path.expanduser("~/.local/share/mowca/xvf3800-tests")))
DEV = "hw:CARD=Array,DEV=0"


def native_rate() -> int:
    text = Path("/proc/asound/Array/stream0").read_text()
    return int(re.search(r"Capture:.*?Rates: (\d+)", text, re.S).group(1))


def record(path: Path, secs: float, rate: int) -> subprocess.Popen:
    return subprocess.Popen(["arecord", "-q", "-D", DEV, "-c", "2", "-r", str(rate), "-f",
                             "S16_LE", "-d", str(int(secs)), str(path)])


def load(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        return data.reshape(-1, w.getnchannels()).astype(np.float64)


def rate_of(path: Path) -> int:
    with wave.open(str(path)) as w:
        return w.getframerate()


def periodic(ch: np.ndarray, rate: int, lo_ms: float = 2, hi_ms: float = 50) -> list:
    """Strongest repeat periods of |1st difference| (peak/median of the folded
    profile). A periodic click stands out (5-50x); clean audio stays ~1.1-1.6.
    The bug report's signature is 512 frames at 48 kHz (10.7 ms)."""
    d = np.abs(np.diff(ch, 1))
    best = []
    for p in range(int(lo_ms / 1000 * rate), int(hi_ms / 1000 * rate)):
        n = len(d) // p * p
        fold = d[:n].reshape(-1, p).mean(0)
        best.append((round(float(fold.max() / np.median(fold)), 2), p, round(1000 * p / rate, 2)))
    return sorted(best, reverse=True)[:3]


def test_signal(path: Path, rate: int, secs: float = 8.0) -> None:
    """Music-like: chords with harmonics + a slow sweep, -14 dBFS, stereo."""
    t = np.arange(int(rate * secs)) / rate
    x = np.zeros_like(t)
    for i, f in enumerate((220, 277.2, 329.6, 440, 554.4, 659.3)):
        env = 0.5 + 0.5 * np.sin(2 * np.pi * (0.5 + 0.1 * i) * t)
        for h in (1, 2, 3):
            x += env * np.sin(2 * np.pi * f * h * t) / h
    top = min(7000, rate / 2 - 500)
    sweep_f = 200 * (top / 200) ** (t / secs)
    x += 0.5 * np.sin(2 * np.pi * np.cumsum(sweep_f) / rate)
    x = x / np.max(np.abs(x)) * 32767 * 10 ** (-14 / 20)
    stereo = np.stack([x, x], axis=1).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(stereo.tobytes())


def clicks(ch: np.ndarray, rate: int) -> dict:
    """Isolated jumps: 2nd difference far above its local (+/-2 ms) median.
    Tones and speech raise the local median with them; a click does not."""
    d2 = np.abs(np.diff(ch, 2))
    win = max(16, int(rate * 0.002))
    pad = np.pad(d2, win, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(pad, 2 * win + 1)[:len(d2)]
    local = np.median(windows, axis=1)
    hits = np.flatnonzero(d2 > 8 * local + 60)
    if len(hits):  # one click = one event, not every sample of it
        hits = hits[np.insert(np.diff(hits) > 8, 0, True)]
    period = None
    if len(hits) > 4:
        gaps = np.diff(hits)
        period = int(np.median(gaps))
    return {"clicks": len(hits), "per_s": round(len(hits) / (len(ch) / rate), 1),
            "median_gap_frames": period}


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(x ** 2)))


def main(label: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    rate = native_rate()
    print(f"== {label}: native rate {rate} Hz")
    quiet = OUT / f"{label}-quiet.wav"
    record(quiet, 10, rate).wait()
    q = load(quiet)
    print(f"quiet 10 s   ch0 rms {rms(q[:, 0]):7.1f}  ch1 rms {rms(q[:, 1]):7.1f}  "
          f"clicks ch0 {clicks(q[:, 0], rate)}")

    sig = OUT / f"{label}-signal.wav"
    test_signal(sig, rate)
    rec = OUT / f"{label}-echo.wav"
    r = record(rec, 10, rate)
    subprocess.run(["sleep", "1"])
    subprocess.run(["aplay", "-q", "-D", DEV, str(sig)], check=True)
    r.wait()
    e = load(rec)
    body = e[int(2 * rate):int(8 * rate)]          # skip the AEC's first second
    ch0, ch1 = rms(body[:, 0]), rms(body[:, 1])
    print(f"echo test    ch0 rms {ch0:7.1f}  ch1 rms {ch1:7.1f}  "
          f"suppression {20 * np.log10(ch1 / max(ch0, 1)):5.1f} dB  "
          f"clicks ch0 {clicks(e[:, 0], rate)}")


if __name__ == "__main__":
    if sys.argv[1] == "reanalyse":
        for f in sys.argv[2:]:
            x, rate = load(Path(f)), rate_of(Path(f))
            print(f, f"{rate} Hz ch0", clicks(x[:, 0], rate),
                  "top periods (x, frames, ms)", periodic(x[:, 0], rate))
    else:
        main(sys.argv[1])
