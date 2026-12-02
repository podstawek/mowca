"""Human part of the XVF3800 firmware test (needs a person in the room).

  python bench/xvf3800/humantest.py          both parts, in order
  python bench/xvf3800/humantest.py listen   A (band-limited to 8 kHz = the 16 kHz
                                             firmware) then B (full band), twice
  python bench/xvf3800/humantest.py speak    read the sentences twice: in silence,
                                             then over music (Mowca's capture path)
  python bench/xvf3800/humantest.py report   levels, clicks and Whisper transcripts
                                             of the speak recordings

Files go to $XVF_TEST_DIR (default ~/.local/share/mowca/xvf3800-tests). Stop the
voice loop first. Results and method: bench/xvf3800/README.md.
"""

import json
import os
import subprocess
import sys
import time
import tomllib
import wave
from pathlib import Path

import numpy as np

HERE = Path(os.environ.get("XVF_TEST_DIR",
                           os.path.expanduser("~/.local/share/mowca/xvf3800-tests")))
REPO = Path(__file__).resolve().parents[2]
RATE = 48000
HW = "hw:CARD=Array,DEV=0"
SENTENCES = [
    "The quick brown fox jumps over the lazy dog.",
    "Please remind me to water the tomatoes on Thursday evening.",
    "How full is the bigpool pool, and did last night's backup work?",
    "Seven hundred and twenty three euros and fifty cents.",
]


def music(secs: float, seed: int = 1) -> np.ndarray:
    """Chords + bass + hi-hat and cymbal noise bursts (content up to ~18 kHz)."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(RATE * secs)) / RATE
    x = np.zeros_like(t)
    beat = 0.5
    for i, chord in enumerate([(220, 277.2, 329.6), (196, 246.9, 293.7), (174.6, 220, 261.6),
                               (196, 246.9, 293.7)] * 4):
        seg = (t >= i * 2 * beat) & (t < (i + 1) * 2 * beat)
        for f in chord:
            for h in (1, 2, 3, 4):
                x[seg] += np.sin(2 * np.pi * f * h * t[seg]) / h ** 1.5
        x[seg] += 1.5 * np.sin(2 * np.pi * chord[0] / 2 * t[seg])
    x *= 0.12
    hat = rng.standard_normal(len(t))
    hat = np.real(np.fft.irfft(np.fft.rfft(hat) * (np.fft.rfftfreq(len(t), 1 / RATE) > 7000),
                               len(t)))
    env = np.zeros_like(t)
    for k in range(int(secs / (beat / 2))):
        start = int(k * beat / 2 * RATE)
        n = int(0.06 * RATE) if k % 4 else int(0.35 * RATE)   # hats, a crash each bar
        env[start:start + n] = np.exp(-np.arange(min(n, len(t) - start)) / (n / 4))
    x += 0.5 * hat * env
    return x / np.max(np.abs(x)) * 0.25


def lowpass(x: np.ndarray, hz: float) -> np.ndarray:
    spec = np.fft.rfft(x)
    spec[np.fft.rfftfreq(len(x), 1 / RATE) > hz] = 0
    return np.fft.irfft(spec, len(x))


def write(path: Path, x: np.ndarray) -> None:
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.stack([pcm, pcm], 1).tobytes())


def play(path: Path) -> subprocess.Popen:
    return subprocess.Popen(["aplay", "-q", "-D", HW, str(path)])


def listen() -> None:
    clip = music(8)
    write(HERE / "clip-A-8k.wav", lowpass(clip, 8000))
    write(HERE / "clip-B-full.wav", clip)
    for name in ("A (old firmware: cut at 8 kHz)", "B (new firmware: full band)") * 2:
        print(f"playing {name} …", flush=True)
        play(HERE / ("clip-A-8k.wav" if name.startswith("A") else "clip-B-full.wav")).wait()
        time.sleep(1)


def speak() -> None:
    write(HERE / "bed.wav", music(16, seed=2))
    for label, with_music in (("silence", False), ("music", True)):
        print(f"\n=== Round {'1' if not with_music else '2'}: "
              f"{'over music' if with_music else 'in silence'} — read these aloud:")
        for s in SENTENCES:
            print("   ", s)
        for n in (3, 2, 1):
            print(f"   starting in {n}…", flush=True)
            time.sleep(1)
        print("   >>> READ NOW (15 s)", flush=True)
        bed = play(HERE / "bed.wav") if with_music else None
        subprocess.run(["arecord", "-q", "-D", "default", "-c", "1", "-r", "16000", "-f",
                        "S16_LE", "-d", "15", str(HERE / f"speech-48k-{label}.wav")])
        if bed:
            bed.terminate()
        print("   done.")
    print("\nFinished — tell Claude.")


def report() -> None:
    """Per-second levels, clicks, repeat periods and a Whisper transcript (the
    voice loop's [stt] server) for each speak recording."""
    sys.path.insert(0, str(Path(__file__).parent))
    import xvftest as t

    cfg = tomllib.loads((REPO / "config.toml").read_text())["stt"]
    for label in ("silence", "music"):
        f = HERE / f"speech-48k-{label}.wav"
        if not f.exists():
            continue
        x = t.load(f)[:, 0]
        rate = t.rate_of(f)
        secs = [round(t.rms(x[s * rate:(s + 1) * rate])) for s in range(len(x) // rate)]
        print(f"\n{label}: rms per second {secs}")
        print("  clicks", t.clicks(x, rate), " top periods", t.periodic(x, rate))
        out = subprocess.run(["curl", "-s", "-F", f"file=@{f}", "-F", f"model={cfg['model']}",
                              "-F", "language=en", f"{cfg['base_url']}/audio/transcriptions"],
                             capture_output=True, text=True).stdout
        try:
            print("  whisper:", json.loads(out)["text"].strip())
        except (ValueError, KeyError):
            print("  whisper failed:", out[:200])
    print("\nexpected:", " ".join(SENTENCES))


def both() -> None:
    print("Part 1 — listening test: A (cut at 8 kHz) then B (full band), twice.\n", flush=True)
    listen()
    input("\nPart 1 done. Note what you heard, then press Enter for part 2 (speech)… ")
    speak()


if __name__ == "__main__":
    HERE.mkdir(parents=True, exist_ok=True)
    steps = {"listen": listen, "speak": speak, "report": report}
    if len(sys.argv) > 1 and sys.argv[1] not in steps:
        sys.exit("usage: humantest.py [listen|speak|report]   (no argument = listen + speak)")
    (steps[sys.argv[1]] if len(sys.argv) > 1 else both)()
