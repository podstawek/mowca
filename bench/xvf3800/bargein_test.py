"""Can a person talk over Mowca? — the XVF3800's double-talk setting, measured.

While Mowca speaks, the XVF3800 cut a voice from ~2,500 RMS to ~20 (4 Oct 2026, the
`barge-in:` log line): its echo suppression takes the room with the echo, so no
threshold in Mowca can let it through. `PP_DTSENSITIVE` is the board's trade-off
"between echo suppression and doubletalk performance" (0..5; 10..15 add a near-end
speech detector). This plays a news reading through the speaker as Mowca would, records
what Mowca would hear (the ALSA default: channel 0, 16 kHz), and reports, per setting,
the echo alone (the first seconds, nobody talking) and the voice over it.

Stop the voice loop first (the sound device is not shared). Needs the udev rule:
    sudo bash bench/xvf3800/usb-access.sh
Then:
    python bench/xvf3800/bargein_test.py                    # the board's value, 13, 15
    python bench/xvf3800/bargein_test.py --values 4 12 15   # others
    python bench/xvf3800/bargein_test.py --keep 15          # leave 15 set (until power-off)
The board's own value is put back at the end unless --keep is given.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import re
import struct
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
import wave
from pathlib import Path

import usb.core
import usb.util

REPO = Path(__file__).resolve().parents[2]
VENDOR = Path.home() / "code/vendor/reSpeaker_XVF3800_USB_4MIC_ARRAY/python_control/xvf_host.py"
VID, PID = 0x2886, 0x001A
RATE = 16000
QUIET_S = 8.0            # nobody talks: the echo canceller settles; the echo alone
DEVICE = "hw:CARD=Array,DEV=0"   # both channels, native: 0 = what Mowca hears now (the
NATIVE = 48000                   # processed output), 1 = the ASR beam (no suppression)
TEXT = ("Here is the news. Japan's prime minister has protested to the United States after a "
        "marine was arrested in Okinawa. Iran's foreign minister said there is no military "
        "solution to the conflict with the United States. In Cork, gardaí are appealing for "
        "witnesses after a woman died in a rickshaw crash following a concert. Flooding in "
        "Bangkok and across Thailand has left at least twenty three people dead. And Morocco "
        "has its first woman prime minister after her party won the general election.")
FMT = {"int32": "i", "float": "f", "uint8": "B", "uint32": "I", "uint16": "H"}


def table() -> dict:
    src = VENDOR.read_text()
    return {m.group(1): (int(m.group(2)), int(m.group(3)), int(m.group(4)), FMT[m.group(5)])
            for m in re.finditer(r'"([A-Z0-9_]+)":\s*\((\d+),\s*(\d+),\s*(\d+),\s*"r[ow]?w?",'
                                 r'\s*"(int32|float|uint8|uint32|uint16)"', src)}


class Board:
    def __init__(self) -> None:
        self.dev = usb.core.find(idVendor=VID, idProduct=PID)
        if self.dev is None:
            raise SystemExit("reSpeaker XVF3800 (2886:001a) not found on USB")
        self.params = table()

    def read(self, name: str) -> tuple:
        resid, cmdid, count, fmt = self.params[name]
        length = count * struct.calcsize(fmt) + 1
        for _ in range(50):
            try:
                reply = self.dev.ctrl_transfer(
                    usb.util.CTRL_IN | usb.util.CTRL_TYPE_VENDOR | usb.util.CTRL_RECIPIENT_DEVICE,
                    0, 0x80 | cmdid, resid, length, 1000)
            except usb.core.USBError as exc:
                if exc.errno == 13:
                    raise SystemExit("no permission for the USB device: "
                                     "sudo bash bench/xvf3800/usb-access.sh, then replug") from None
                raise
            if reply[0] == 0:
                return struct.unpack("<" + fmt * count, bytes(reply[1:length]))
            time.sleep(0.005)
        raise RuntimeError(f"{name}: the board stayed busy")

    def write(self, name: str, *values) -> None:
        resid, cmdid, count, fmt = self.params[name]
        payload = struct.pack("<" + fmt * count, *values)
        self.dev.ctrl_transfer(
            usb.util.CTRL_OUT | usb.util.CTRL_TYPE_VENDOR | usb.util.CTRL_RECIPIENT_DEVICE,
            0, cmdid, resid, payload, 1000)
        time.sleep(0.05)


def speech(volume: int) -> bytes:
    """The reading as Mowca would say it: Kokoro from speaches, scaled by --volume."""
    cfg = tomllib.loads((REPO / "config.toml").read_text())
    base = cfg["tts"]["base_url"].rstrip("/")
    body = json.dumps({"model": "speaches-ai/Kokoro-82M-v1.0-ONNX-fp16", "voice": "bm_george",
                       "input": TEXT, "response_format": "wav"}).encode()
    req = urllib.request.Request(base + "/audio/speech", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    with wave.open(io.BytesIO(data)) as w:
        rate, frames = w.getframerate(), w.readframes(w.getnframes())
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    gain = volume / 10
    scaled = struct.pack(f"<{len(samples)}h", *(int(s * gain) for s in samples))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(scaled)
    return out.getvalue()


def levels(path: str) -> tuple[list[float], list[float]]:
    """Per 20 ms (as Mowca's gate sees it), for channel 0 and channel 1."""
    with wave.open(path) as w:
        frames, rate, chans = w.readframes(w.getnframes()), w.getframerate(), w.getnchannels()
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    n = rate // 50
    out = []
    for c in range(chans):
        ch = samples[c::chans]
        out.append([math.sqrt(sum(x * x for x in ch[i:i + n]) / n)
                    for i in range(0, len(ch) - n, n)])
    return out[0], out[1] if chans > 1 else out[0]


def pct(v: list[float], p: float) -> int:
    v = sorted(v)
    return round(v[min(len(v) - 1, int(len(v) * p))]) if v else 0


def record(seconds: float, play: bytes | None = None) -> tuple[list[float], list[float]]:
    with tempfile.TemporaryDirectory() as tmp:
        rec, wav = Path(tmp) / "rec.wav", Path(tmp) / "play.wav"
        arecord = subprocess.Popen(["arecord", "-q", "-D", DEVICE, "-f", "S16_LE", "-r",
                                    str(NATIVE), "-c", "2", "-d", str(math.ceil(seconds)),
                                    str(rec)])
        player = None
        if play is not None:
            wav.write_bytes(play)
            time.sleep(0.2)
            player = subprocess.Popen(["aplay", "-q", "-D", "default", str(wav)])
        start = time.monotonic()
        told = False
        while arecord.poll() is None:
            if play is not None and not told and time.monotonic() - start >= QUIET_S:
                print("    >>> TALK NOW — keep talking over it until it stops <<<", flush=True)
                told = True
            time.sleep(0.05)
        if player:
            player.wait()
        return levels(str(rec))


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--values", type=int, nargs="+", help="PP_DTSENSITIVE values to try")
    p.add_argument("--volume", type=int, default=5, help="Mowca's --volume (0-10)")
    p.add_argument("--keep", type=int, help="leave this value set at the end")
    args = p.parse_args()
    board = Board()
    original = board.read("PP_DTSENSITIVE")[0]
    others = {n: board.read(n) for n in ("PP_ECHOONOFF", "PP_GAMMA_E", "PP_GAMMA_ENL",
                                         "PP_NLATTENONOFF", "PP_MGSCALE", "PP_AGCONOFF")}
    print(f"board now: PP_DTSENSITIVE {original}; " +
          ", ".join(f"{k} {tuple(round(x, 3) for x in v)}" for k, v in others.items()))
    values = args.values or list(dict.fromkeys([original, 13]))
    print("fetching the reading from speaches …")
    play = speech(args.volume)
    with wave.open(io.BytesIO(play)) as w:
        length = w.getnframes() / w.getframerate()

    input("\n1) Baseline: press Enter, then talk normally for 6 s (nothing plays).")
    base0, base1 = record(6)
    voice = {0: [x for x in base0 if x > 150], 1: [x for x in base1 if x > 60]}
    print(f"    your voice, nothing playing — ch0 p50 {pct(voice[0], .5)}, p90 "
          f"{pct(voice[0], .9)} | ch1 (ASR) p50 {pct(voice[1], .5)}, p90 {pct(voice[1], .9)}")
    results = []
    try:
        for value in values:
            board.write("PP_DTSENSITIVE", value)
            got = board.read("PP_DTSENSITIVE")[0]
            input(f"\n2) PP_DTSENSITIVE = {got}: press Enter; stay QUIET for {QUIET_S:.0f} s, "
                  f"then talk over Mowca until it ends ({length:.0f} s in all).")
            chans = record(length + 1, play)
            for c, lv in enumerate(chans):
                echo = lv[(5 * 50):int(QUIET_S * 50) - 10]          # settled: 5 s on
                talk = lv[int(QUIET_S * 50) + 25:int(length * 50)]
                floor = max(3 * pct(echo, .99), 60)
                row = (got, c, pct(echo, .5), pct(echo, .99), pct(echo, 1.0), pct(talk, .5),
                       pct(talk, .9), pct(talk, .99),
                       sum(x >= floor for x in talk) / max(1, len(talk)), floor)
                results.append(row)
                print(f"    ch{c}{' (ASR)' if c else '      '}: echo p50 {row[2]}, p99 {row[3]}, "
                      f"max {row[4]} | while you talked p50 {row[5]}, p90 {row[6]}, p99 "
                      f"{row[7]}; frames over 3x the echo ({floor}): {row[8]:.0%}")
    finally:
        final = args.keep if args.keep is not None else original
        board.write("PP_DTSENSITIVE", final)
        print(f"\nPP_DTSENSITIVE set back to {board.read('PP_DTSENSITIVE')[0]}"
              + (" (kept until the board loses power)" if args.keep is not None else ""))
    print("\nDTS ch  | echo p50/p99/max   | voice over it p50/p90/p99 | frames > 3x echo")
    for r in results:
        print(f"{r[0]:3} {r[1]}{' A' if r[1] else '  '} | {r[2]:5}/{r[3]:5}/{r[4]:5} | "
              f"{r[5]:6}/{r[6]:6}/{r[7]:6} | {r[8]:.0%} (> {r[9]})")
    print(f"(voice, nothing playing: ch0 p90 {pct(voice[0], .9)}, ch1 p90 {pct(voice[1], .9)})")


if __name__ == "__main__":
    sys.exit(main())
