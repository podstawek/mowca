"""How well the battery gauge counts: every interval between anchors, from the daemon's
history (~/.mowca/battery-history.jsonl) and anchor events (~/.mowca/battery-state.json).

    python bench/battery/cycles.py            # anchors, charge in/out between them
    python bench/battery/cycles.py --curve    # + voltage at each Ah out, per discharge

Top to top on the charger should net ~0 Ah; a "top" whose soc_before is far below 1.0
means the count drifted (5 Oct 2026: 0.70 and 0.71 after a day off the charger). All
currents on today's scale: readings before current_offset_a was applied (3 Oct 2026,
07:01) get it added here.

Since 9 Oct 2026 each line also has the LTC2944's own count (acr_dah: the Ah its
hardware integrator moved since the sample before — with the samples' offset until
11 Oct 2026 ~13:00, with its own acr_offset_a after). Where an interval has it, "acr" is
that net beside the samples' net, and "cover" how much of the interval had it: the two
integrators side by side (docs/BATTERY_ACCURACY.md). Since 11 Oct the SoC itself counts
the acr, so "acr" is what it believed and "out"/"in" (the samples) the comparison.
"""

from __future__ import annotations

import argparse
import datetime as dt
import itertools
import json
from pathlib import Path

STATE = Path("~/.mowca/battery-state.json").expanduser()
HISTORY = Path("~/.mowca/battery-history.jsonl").expanduser()
OFFSET_A = 0.048


def load() -> tuple[list[dict], dict, float]:
    rows = []
    for line in HISTORY.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:                      # a line cut by a power loss
            continue
    state = json.loads(STATE.read_text())
    offset_from = next((e["ts"] for e in state["events"] if e["kind"] == "capacity"
                        and "current_offset" in e.get("reason", "")), 0.0)
    return rows, state, offset_from


def when(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d %b %H:%M")


def segment(rows, a, b, offset_from):
    out = inn = hours = acr_net = acr_hours = 0.0
    vmin = 99.0
    for prev, h in itertools.pairwise(rows):
        if not (a <= h["ts"] <= b):
            continue
        d = h["ts"] - prev["ts"]
        if d > 60:                              # the daemon was off: not counted here
            continue
        cur = h["a"] + (OFFSET_A if h["ts"] < offset_from else 0.0)
        if cur < 0:
            out += -cur * d / 3600
        else:
            inn += cur * d / 3600
        hours += d / 3600
        vmin = min(vmin, h["v"])
        # the chip's count, same interval — not a reset's jump (9 Oct 2026: -7.13 Ah in
        # 10 s, the chip's supply dipped when the fuse was swapped for a meter)
        if h.get("acr_dah") is not None and abs(h["acr_dah"]) <= 15.0 * d / 3600:
            acr_net += h["acr_dah"]
            acr_hours += d / 3600
    return out, inn, hours, vmin, (acr_net, acr_hours)


def curve(rows, a, b, offset_from) -> str:
    out, marks = 0.0, {}
    for prev, h in itertools.pairwise(rows):
        if not (a <= h["ts"] <= b) or h["ts"] - prev["ts"] > 60:
            continue
        cur = h["a"] + (OFFSET_A if h["ts"] < offset_from else 0.0)
        out += -cur * (h["ts"] - prev["ts"]) / 3600
        for m in range(1, 12):
            if m not in marks and out >= m and -cur > 0.2:
                marks[m] = h["v"]
    return " ".join(f"{m}Ah:{v:.2f}V" for m, v in marks.items())


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--curve", action="store_true", help="voltage at each Ah out")
    args = p.parse_args()
    rows, state, offset_from = load()
    print(f"history {when(rows[0]['ts'])} -> {when(rows[-1]['ts'])}, {len(rows)} samples; "
          f"capacity {state['capacity_ah']} Ah")
    anchors = [e for e in state["events"] if e["kind"] in ("top", "bottom")]
    print(f"{'from':13} {'to':13} {'h':>5} {'out':>6} {'in':>6} {'net':>6} {'minV':>6}  "
          f"end: soc_before")
    for x, y in itertools.pairwise(anchors):
        out, inn, hours, vmin, (acr_net, acr_hours) = segment(rows, x["ts"], y["ts"],
                                                              offset_from)
        if hours < 0.5:
            continue
        flag = "  <-- drift" if y["kind"] == "top" and (y.get("soc_before") or 1) < 0.95 \
            and x["kind"] == "top" else ""
        acr = (f"  acr {acr_net:+.2f} (cover {acr_hours / hours:.0%})" if acr_hours else "")
        print(f"{when(x['ts']):13} {when(y['ts']):13} {hours:5.1f} {out:6.2f} {inn:6.2f} "
              f"{inn - out:+6.2f} {vmin:6.2f}  {y['kind']} {y.get('soc_before')}{flag}{acr}")
        if args.curve and out > 3:
            print(f"{'':28}{curve(rows, x['ts'], y['ts'], offset_from)}")


if __name__ == "__main__":
    main()
