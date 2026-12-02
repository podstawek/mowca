# Battery state of charge — how it is counted, and how accurate

How the battery daemon turns the LTC2944's readings into a state of charge, how it was
calibrated against a multimeter, and the failure modes it guards against. Figures are
from the example build (a 12 V LiFePO4 pack, ~8 Ah); repeat the checks on your own.

## How it works

The LTC2944 gauge measures the current through a 5 mΩ shunt (battery+ to the system
rail); the daemon (`mowca-battery`, `src/mowca/battery.py`) reads it every 10 s. Two
anchors reset the estimate:

- **top** — the charger finishes (tail ≤ C/10 at ≥ 14.2 V, then it stops): 100 %.
- **bottom** — 11.9 V under load: 2 %.

Between them:

- **The chip's charge register (ACR) is the integrator** (`[battery] integrator =
  "chip"`, the default): each 10-s tick the engine integrates the Ah the register moved,
  with the chip's own offset `acr_offset_a = 0.030`. Where the count cannot be trusted (a
  chip reset, a latched UVLO/overflow, the first sample after a restart) that tick falls
  back to current × time. Gaps while the daemon was off are filled from the same
  register. `"samples"` counts instantaneous current × 10 s instead.
- **The samples** (instantaneous readings) keep the displayed current, the charger's
  taper detection and the voltage checks, with `current_offset_a = 0.055`. `sense_scale`
  stays 1.0: the gauge was right within the meter's own 1.2 %.
- **A voltage floor near empty** (`v_floor`): below 12.9 V under 0.2–2 A of discharge
  the count may not say less than the voltage does — `battery.V_FLOOR`, read off full
  discharges and kept on their low side (12.6 V → 8 %, 12.4 → 5 %, 12.2 → 3 %). It only
  raises, and logs a `v-floor` event with before/after.
- **The capacity** is relearned from the chip's count over each clean full cycle
  (~8.0 Ah on the example pack; `charge_eff = 0.98`).

Run `python bench/battery/cycles.py --curve` for every interval between anchors (the
ACR beside the samples; `<-- drift` marks a bad one) and `python -m mowca.battery status`
for the current estimate.

## Why the ACR, not the samples

With the samples alone (one instantaneous reading × 10 s) the count was right just after
a full charge (within ~2 %) but drifted after a day or more off the charger: at the top
anchor it said **70 %** and **71 %** — 2.3–2.5 Ah of counted discharge that did not
happen, and one full discharge counted 9.74 Ah out against 7.88 Ah back in. Always
**low**: safe (the 11.9 V cutoff protects the pack whatever the estimate says), but
low-battery warnings came early. The voltage agreed with the anchor, not the count —
voltage at each Ah taken out:

| Ah out | full #1 | full #2 | partial A | partial B |
|---|---|---|---|---|
| 6 | 12.90 | 12.90 | 13.00 | 13.00 |
| 7 | 12.70 | 12.73 | 12.91 | 12.96 (at 0.6 A!) |
| 8 | — (11.93 at 7.98) | 12.15 | 12.73 | — |
| end | 11.93 | 11.91 | 12.65 at 8.47 | 12.92 at 7.58 |

## The multimeter check

A DMM in series with the battery lead (or a clamp meter on it), against
`python bench/battery/meter_check.py "<condition>"` (the gauge's current from the samples
and from the chip, with averages; `watch` gives no amps), a few minutes each:

| Condition | Expect | Write down |
|---|---|---|
| On battery, voice loop running, quiet | about −0.36 to −0.6 A | meter A, gauge A, several readings |
| On battery, Mowca speaking (e.g. reading the news) | bursts | meter A (average if it has one), gauge A |
| Charging, CC phase | about +4 to +4.8 A | meter A, gauge A |
| Charger plugged, finished (idle) | about −0.4 A | meter A, gauge A |

A difference that is the same at every current is an offset; one that grows with the
current is a scale (`sense_scale` = meter / gauge). Both go in `[battery]` in
config.toml; then `systemctl --user restart mowca-battery`.

**Results** (Kaiweets KM601, 9.999 A range, ±(1.2 % + 3 counts), in the battery+ lead;
"raw" is the gauge before any offset):

| Condition | Meter | Samples (raw) | Chip (raw) |
|---|---|---|---|
| idle | −0.262 | −0.309 | −0.291 |
| white disc on screen | −0.403 | −0.467 | −0.445 |
| cpu ×4 | −0.695 | −0.786 | −0.764 |
| cpu ×4 + white screen | −0.581 | −0.665 | −0.611 |
| charger idle | −0.250 | −0.306 | −0.273 |
| charge taper | 0.707 | — | 0.692 |
| charge taper | 2.694 | 2.646 | 2.684 |
| CC plateau | 4.894 | 4.867 | ~4.82 |

**Lesson: low-current points alone cannot tell an offset from a scale.** The three
discharge points fit 1.09 × meter − 0.03 just as well as 1.00 × meter − 0.055; only the
charge points break the tie. Fitted over all eight:

- **chip:** raw = 0.997 × meter − 0.034 — an **offset and nothing else**, about −35 mA
  at every current in both directions (every residual within the chip's 0.3 A-per-10-s
  quantum);
- **samples:** raw = 1.008 × meter − 0.065 — the same kind of offset (~−50 mA) **plus a
  load-dependent bias**, ~35 mA more on heavy discharge. The 10-s sample is taken when the
  daemon wakes, which is also when the Pi is busy; the chip integrates through.

Over a full cycle the chip closes with +0.025 A of offset, the meter fit says +0.035;
`acr_offset_a = 0.030` sits between. A charger's own display reads ~0.4 A more than
either — it shows the charger's whole output, of which the Pi takes ~0.4 A before the
battery lead.

**What good looks like:** a top anchor after a day off the charger reads ≥ 95 % just
before; `cycles.py` nets ≤ ±3 % between anchors; the ACR and the samples agree within
~10 mA averaged over an hour of normal use.

## Safeguards

**A runaway chip count.** The LTC2944's count has been seen to run away — on the charger
(+0.5 to +7.7 Ah an hour against a true net of ~0, until a reboot) and off it (+0.03 to
+0.43 Ah per 10 min while the samples and the voltage showed discharge; 99 % shown at
about 51 %), with the CONTROL register reading back as written; cause unknown. So the
daemon checks the count against the samples' current × time over every 10 minutes
(`ACR_CHECK_S`): more than 0.04 Ah apart (`ACR_DISAGREE_AH`; normally ~0.015), the window
is counted again from the samples (a `recount` event) and the samples count until the
chip agrees again for a whole window (`acr-trusted`). A wrong state is put right with
the daemon stopped: `python -m mowca.battery recount --since HH:MM` (the trail's SoC
then, plus the samples since — not an anchor, so the capacity's cycle is kept).

**The clock's jump after a cold boot.** The Pi's clock has no battery: after a cold boot
it starts near the last time it saved, and NTP moves it on later by however long the Pi
was off. Read by the wall clock, the one tick across that jump looks like a blind window
as long as the time off, and a gap fill would add `acr_offset_a` × that time as charge
(0.42 Ah over a 14-h jump). The daemon measures the time between its own samples with
the monotonic clock: wall and monotonic more than 30 s apart (`CLOCK_STEP_S`) is a
`clock-step` event, and the tick is counted for the time that really passed. A real gap
(the daemon restarted) is filled as before.

**The offset over a gap with nothing drawn.** With the Pi off nothing is drawn and the
chip counts (almost) nothing — 2 counts (1.7 mAh) in 34 h — yet a fill that adds the
offset for the whole gap adds charge that was never there (up to +1.03 Ah, 66.6 → 79.1 %).
The offset (~35 mA) is the chip's under load; at zero current it adds nothing. So
(`with_offset`) a gap of more than 10 min gets the offset only when the chip counted at
least as much as the offset would add; a 10-s tick always does (one count is 0.85 mAh,
so a tick under load often counts none).

## Not covered here

- A low-voltage disconnect on the 12 V side (the amp and the converters drain the
  pack after the Pi shuts down).
