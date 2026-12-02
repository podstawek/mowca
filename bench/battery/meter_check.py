"""The gauge's current, live, to set beside a multimeter (docs/BATTERY_ACCURACY.md, step 2).

    python bench/battery/meter_check.py "quiet"        # one condition; Ctrl-C ends it

Reads the daemon's history (it owns the I2C bus): each 10-s line shows the sample's
current, the current the LTC2944's own counter implies over those 10 s (acr_dah), and
the averages since the start. Ctrl-C prints the condition's summary, also appended to
~/.mowca/meter-check.txt with the time, for the readings to be compared later.

Negative is discharge. Write the meter's reading down next to the averages; the sign
depends on how the meter is put in, so keep it the same way round for every condition.
Both columns carry their configured offsets (samples: current_offset_a; chip:
acr_offset_a — the same 0.048 for both before 11 Oct 2026 ~13:00): subtract them for raw.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

HISTORY = Path("~/.mowca/battery-history.jsonl").expanduser()
LOG = Path("~/.mowca/meter-check.txt").expanduser()


def follow(path: Path):
    with path.open() as fh:
        fh.seek(0, 2)                            # only what comes from now on
        while True:
            line = fh.readline()
            if not line:
                time.sleep(1)
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


def main() -> None:
    label = " ".join(sys.argv[1:]) or "unnamed"
    samples, acr, volts, prev = [], [], [], None
    print(f"{label}: waiting for the daemon's next sample (every 10 s)…")
    print(f"{'time':8} {'V':>6} {'sample A':>9} {'chip A':>8}   {'avg sample':>10} "
          f"{'avg chip':>8}  n")
    try:
        for row in follow(HISTORY):
            dt = row["ts"] - prev["ts"] if prev else None
            prev = row
            samples.append(row["a"])
            volts.append(row["v"])
            chip = row["acr_dah"] * 3600 / dt if dt and row.get("acr_dah") is not None \
                and dt < 60 else None
            if chip is not None and abs(chip) > 15.0:        # a chip reset, not a current
                chip = None
            if chip is not None:
                acr.append(chip)
            print(f"{time.strftime('%H:%M:%S', time.localtime(row['ts']))} "
                  f"{row['v']:6.2f} {row['a']:+9.3f} "
                  f"{chip if chip is not None else float('nan'):+8.3f}   "
                  f"{sum(samples) / len(samples):+10.3f} "
                  f"{(sum(acr) / len(acr)) if acr else float('nan'):+8.3f}  {len(samples)}")
    except KeyboardInterrupt:
        pass
    if not samples:
        print("\nno samples — is mowca-battery running?")
        return
    summary = (f"{time.strftime('%d %b %H:%M')}  {label}: {len(samples)} samples, "
               f"{sum(volts) / len(volts):.2f} V, gauge {sum(samples) / len(samples):+.3f} A "
               f"(samples), " + (f"{sum(acr) / len(acr):+.3f} A (chip)" if acr
                                 else "no chip count") + ", meter: ____ A")
    print("\n" + summary)
    with LOG.open("a") as fh:
        fh.write(summary + "\n")


if __name__ == "__main__":
    main()
