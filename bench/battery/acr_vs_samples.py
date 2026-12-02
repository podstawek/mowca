"""The LTC2944's own charge register (ACR, a continuous hardware integrator) against the
daemon's 10-s current samples, over a window — which one counts the charge right.

    python bench/battery/acr_vs_samples.py --minutes 60

Reads the daemon's state file twice (it holds the last ACR reading) and integrates the
history samples in between; the daemon keeps running. Best on a steady load (on battery,
the voice loop running): charger switching edges cost the 10-s samples up to ~11 mAh
each. 5 Oct 2026, 20 min across a top-up: samples +15.0 mAh, ACR +5.1 mAh (30 mA apart,
inconclusive because of the edges). Note: neither side's offset is applied here; since
11 Oct 2026 the daemon integrates the ACR (with acr_offset_a) and the samples carry
current_offset_a — docs/BATTERY_ACCURACY.md has the eight-point meter check.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

STATE = Path("~/.mowca/battery-state.json").expanduser()
HISTORY = Path("~/.mowca/battery-history.jsonl").expanduser()
SHUNT_OHMS, PRESCALER = 0.005, 1024
LSB_AH = 0.340e-3 * (0.05 / SHUNT_OHMS) * (PRESCALER / 4096)   # 0.85 mAh


def snap() -> tuple[int, float]:
    s = json.loads(STATE.read_text())
    return s["acr_raw"], s["acr_ts"]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--minutes", type=float, default=60.0)
    args = p.parse_args()
    a0, t0 = snap()
    print(f"started; reading again in {args.minutes:g} min", flush=True)
    time.sleep(args.minutes * 60)
    a1, t1 = snap()
    d = a1 - a0
    d = d - 65536 if d > 32767 else d + 65536 if d < -32768 else d
    acr_ah = d * LSB_AH
    ah, prev, n = 0.0, t0, 0
    for line in HISTORY.read_text().splitlines():
        try:
            h = json.loads(line)
        except ValueError:
            continue
        if t0 < h["ts"] <= t1 + 0.5:
            ah += h["a"] * (h["ts"] - prev) / 3600
            prev, n = h["ts"], n + 1
    hours = (t1 - t0) / 3600
    print(f"window {hours * 60:.1f} min, {n} samples")
    print(f"ACR (hardware):              {acr_ah * 1000:+8.1f} mAh  "
          f"({acr_ah / hours * 1000:+5.0f} mA)")
    print(f"samples (offset-corrected):  {ah * 1000:+8.1f} mAh  ({ah / hours * 1000:+5.0f} mA)")
    print(f"samples - ACR:               {(ah - acr_ah) * 1000:+8.1f} mAh  "
          f"({(ah - acr_ah) / hours * 1000:+5.0f} mA)")


if __name__ == "__main__":
    main()
