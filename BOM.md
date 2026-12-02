# Mowca — Bill of Materials

> Mowca describes its own hardware from `self.toml` — keep the two in step.

What Mowca is built from: a Pi 5 with a USB mic array and a class-D amp, an
LED matrix for status, a ToF presence sensor, and a 12V LiFePO4 pack with a
coulomb-gauge telemetry subsystem. Prices are approximate retail (EU,
Sep 2026).

## Parts

| Item | Role | Est. | Notes |
|---|---|---|---|
| Raspberry Pi 5 (8GB) | Edge client | | Audio I/O, VAD, Pipecat orchestration. Networking is the **onboard 2.4/5GHz WiFi** — no USB *WiFi adapter*, which leaves the Pi's USB peripheral budget to the ReSpeaker alone. 5V comes in through the **USB-C port** via a breakout (below). |
| reSpeaker XVF3800 4-Mic Array (USB) | 4-mic array, hardware AEC, audio out | | AEC reference path: TTS → XVF3800 audio out → amp. Keeps barge-in working. Firmware `v2.1.1_48k2ch` (48 kHz stereo out; stock 2.0.6 is 16 kHz only) — tested click-free, bench/xvf3800/README.md. USB-powered from the Pi, so it counts against the Pi's USB current budget. |
| **HW-576** mono class-D amp + **two 4Ω 10W speakers in series** (8Ω) | Audio output | | The two speakers are wired **in series**, amp+ → spk1+, spk1− → spk2+, spk2− → amp−: 8Ω, an easy load; **never in parallel** — 2Ω saturates these boards' output inductors and trips the overcurrent protection on the 12V rail. Both play the same mono signal (~8–9 W total before clipping at 12.8 V, ~4 W each; the "60 W" rating is 24 V into 4Ω); point them in different directions, or the second speaker adds nothing. Input: the ReSpeaker's L and R are **summed through one 10kΩ resistor each** into the single IN (never tied together bare — that shorts the two DAC outputs into each other); a board with its own L/GND/R pads sums on-board and takes both directly. Amp knob = primary volume; `--volume` = software trim. Chip: **TPA3116D2**, in parallel-bridged (PBTL) mode — "HW-576" is only the seller's board number. The chip itself is rated for 2Ω in PBTL; the series wiring is for the board's small output inductors and heatsink, not the chip. (`cutoff_v = 11.9V` is set by the LiFePO4 knee, not by the amp: the TPA3116D2 runs from 4.5V.) |
| Waveshare RGB-Matrix-P2.5-64x32 (HUB75, Amazon.ie B0BQYDLHY9) | Status display: the status strip and the answer, very short (docs/DISPLAY.md) | €29.99 | Its colour lines are R, B, G — set in software (`rgb_order`). Driven by `rpi-rgb-led-matrix` (Pi 5 supported). Chainable HUB75 in/out. 1/16 scan, so the HUB75 `E` line is unused and the Pi's UART (BCM 14/15) stays free for an mmWave sensor. Waveshare rate it **5V / 2.5A, ≤12W** on its own VH4 power header + flat 16-pin ribbon (not included). Pin-by-pin map in docs/WIRING.md. |
| 2× 5V buck converter (cheap 3–4A modules) + fuse holders | Two separate 5V rails off the 12V battery: one Pi, one panel | ~€5 each | **Two bucks, not one** — and the reason is not only total amps but *transients*: HUB75 switches its whole row current at kHz rates, which would brown out the Pi mid-sentence on a shared rail. Common ground, fuse each feed. 3–4A modules are workable without a USB WiFi adapter (Pi rail worst case ~2.6A), but **tight**, because cheap-module ratings are optimistic — a non-synchronous XL4015 "5A" board realistically does ~3A while running hot, and the MP2315 is a 3A part. Upgrade path if the Pi logs undervoltage or resets: a synchronous 5V/5A module (e.g. Pololu D36V50F5) on the Pi rail. The panel rail is comfortable either way — 2.5A rated, 0.3–1A in practice. |
| **USB-C breakout board** (VBUS/GND pads) | Carries buck #1's 5V into the Pi's **USB-C power port** | ~€3 | The Pi is fed through its own power input, **not** by injecting 5V on GPIO pins 2/4 — that route bypasses the Pi's input protection. Cost: no USB-PD source behind it, so the firmware assumes a non-5A supply and caps total USB peripheral current at 600 mA until `usb_max_current_enable=1` is set. CC resistors cannot substitute — resistor advertisement tops out at 3A and the Pi wants a 5V/5A PD profile. Prefer solder pads or a captive plug over a receptacle + cable, and use **every** VBUS/GND pad in parallel: one 2.54mm pad at 2.6A is marginal. |
| **VL53L1X** ToF sensor (I2C 0x29) | Walk-up presence trigger | ~€6–10 | Boards are often silkscreened `VL53L0/1X` because ST made the two pin-to-pin compatible, so one PCB takes either die; tell them apart by package height (L1X 1.56mm, L0X 1.0mm). BCM 2/3 I2C; 16-bit register addressing. The 4m spec is a dark-room, high-reflectance figure — against clothing in a lit room expect ~2–2.5m through a narrow cone. Needs an IR-transparent window, not plain acrylic. |
| Battery: **Eco-Worthy 12V 8Ah LiFePO4** (Amazon.ie ASIN `B0CCJ8JJV3`) | Portable power: ~102 Wh, built-in protection BMS (over-charge/discharge/short/temp), **8A continuous** | ~€50–65 | No battery telemetry — SoC/V/A come from the external LTC2944 gauge below. 8A BMS limit ok: worst-case system draw est. ~4A. Must stay ≥ ~11.9V, which is the LiFePO4 discharge knee (not an amp limit). |
| **CJMCU-294 LTC2944 module** (I2C) + **Ohmite 13FPR005E shunt** (Mouser `588-13FPR005E`; 0.005Ω 1% 3W **4-terminal Kelvin**) | Hardware Ah integration → SoC, V/A telemetry, anchor re-sync, offline gap fill | ~€7 + ~€3 | The LTC2944 accumulates Ah in hardware (an INA219 never does). **Desolder the module's onboard 0.05Ω `R050` first**: at that value the current reading clips at ±1.28A against a ~4A system, and no pack current should cross the module's vias anyway. External shunt in the battery+ lead, **S+ = load/charger side, S− = battery terminal** (charging into the pack reads positive), Kelvin connections, fixed address 0x64 on BCM2/3 I2C (the ToF sensor is 0x29 — no clash). The integrator runs off SENSE+ power, so it counts Ah while the Pi is off. Logic in `src/mowca/battery.py` (module + standalone CLI `python -m mowca.battery`); full hook-up in docs/WIRING.md. |
| Inline fuse: **6.3A slow-blow** (5×20mm) + holder, at battery+ | Short-circuit protection between battery and shunt/load | ~€3 | BMS caps at 8A but single-failure discipline: fuse protects the harness ahead of both rails. |
| **4S LiFePO4 CC/CV charger, 14.6V** | Charges the pack, and its CV taper is what fires the SoC top anchor | ~€20–30 | **Not** a lead-acid charger. 14.6V is required, not cosmetic: `full_v = 14.2` is the threshold that opens a top-anchor window, so a 14.2V charger sits exactly on the line and harness IR drop would stop the anchor ever firing. |

Optional: an **HLK-LD2410C mmWave** sensor (24GHz, ~€5) for room presence,
behind the same `PresenceSensor` interface (not part of the build). ToF measures
distance to something in a narrow cone; mmWave detects a **stationary** person
across a whole room, which ToF cannot do at all.

## Power budget

### The two 5V rails, sized separately

| Rail / load | Typical @5V | Worst case @5V |
|---|---|---|
| Pi 5 8GB board, headless (Pipecat + VAD + audio + onboard WiFi) | 1.1–1.6A | ~2.2A (all-core burst, ~11W) |
| reSpeaker XVF3800 (USB) — *estimated* | 0.25–0.3A | ~0.4A |
| **Buck #1 — Pi rail total** | **1.4–1.9A** | **~2.6A** |
| Waveshare P2.5 64×32, brightness capped in driver | 0.3–1A | 2.5A (vendor rating); ~4A if anything ever paints all-white |
| **Buck #2 — panel rail total** | **0.3–1.1A** | **2.5–4.6A** |

A single 3–4A buck could **not** cover both (~5–6.6A combined worst case), which
is the arithmetic half of the two-rail design; the transient half is in
docs/WIRING.md and does not go away at any rating.

Leaving out a USB *WiFi adapter* — the peripheral, not the Pi's USB-C power
input — is what keeps the Pi rail inside a cheap 3–4A module. It is still the
tighter of the two — watch for undervoltage before blaming software.

### 12V side

- Pi rail: ~2.6A @5V worst case ≈ 13W / ~0.85 eff → **~1.3A @12V**
- Panel rail: ~1A @5V typ ≈ 5W → **~0.5A @12V**
- Amp idle: small; speaker playback music-loud **~1.5A peaks @12V**
- Gauge + shunt: ~150 µA, negligible — but counted as discharge by design
- Runtime on the 8Ah pack, measured: Mowca draws ~0.36 A (~4.6 W) idle-ish, and a full charge lasts ~21 h; the pack gives **~8.0 Ah**. Calibrate the gauge's offset (`current_offset_a`) before trusting the learned capacity — an uncorrected offset of tens of mA inflates it noticeably (docs/BATTERY_ACCURACY.md).
- Peak load check: Pi + loud amp + bright matrix simultaneously ≈ 3.5–4A @12V — under the 6.3A fuse and the 8A BMS continuous limit.
- There is no low-voltage disconnect on the 12V side: the Pi shuts down at empty, but the amp and bucks keep draining the pack. Add one if the box may sit unattended on battery (docs/WIRING.md, *Bench bring-up sequence*).

### USB current cap

With only the ReSpeaker on USB (~0.3A, ~0.4A peak) the Pi's default 600 mA
total cap is not *exceeded*.

The cap still applies, though, and the USB-C breakout is why: there is no PD
source behind it, so the firmware cannot see a 5V/5A profile, assumes a basic
supply, warns, and limits total USB peripheral current to 600 mA. Set
**`usb_max_current_enable=1`** in `/boot/firmware/config.txt` to lift it to
1.6A. Do it even though the ReSpeaker fits underneath: inrush is not in the
0.3A figure, and the next device plugged in blows straight through it. Check
for undervoltage with `vcgencmd get_throttled` (0x0 = none).

Note what will *not* work: adding CC pull-ups to the breakout. Type-C
resistor advertisement stops at 3A (Rp 10kΩ to 3.3V, or 4.7kΩ to 5V), and
the full USB budget is gated on a negotiated 5A profile. Plain VBUS + GND
boots the Pi fine; the config override is the fix, not resistors.
