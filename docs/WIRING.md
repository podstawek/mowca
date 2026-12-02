# Mowca hardware wiring — full system

> Styled HTML version of this page: `docs/wiring.html` — this file is the
> canonical text; regenerate the HTML whenever the hook-up changes.

Complete hook-up reference for the build: 12V distribution and metering,
plus the LED matrix, presence sensor and the audio path. Software
side lives in `src/mowca/battery.py` (module + standalone CLI
`python -m mowca.battery`); I2C/smbus2 setup is in docs/CLIENT.md; rail
budgets are in BOM.md.

## Why the LTC2944 (and not an INA219)

An INA219 reports V/I only — software has to integrate, which is impossible
while the Pi is off. The LTC2944 is a true fuel gauge: it integrates charge
(Ah) in silicon into its **ACR register** (~0.85 mAh/LSB at the chosen
1024 prescaler) and keeps running from battery current alone. So when Mowca
was off and the pack was charging or discharging, the daemon wakes up, reads
the chip's Ah delta over the gap, and **fills the blind window from
hardware** instead of flagging the estimate stale (see *Gap fill* below).

## What you are actually wiring

Two parts, not one:

- **CJMCU-294 LTC2944 module** — a breakout carrying the chip, the I2C
  pads and an onboard `R050` (0.05 Ω) sense resistor. Power pads are
  silkscreened **S−/GND "Li-Ion"** on one side and **S+/GND "Charger"** on
  the other; the signal row is **ALC, SDA, SCL, GND, VCC**.
- **Ohmite 13FPR005E** — 0.005 Ω, 1%, 3 W, 100 ppm/°C, axial-lead
  **4-terminal Kelvin** shunt (Mouser `588-13FPR005E`). Two heavy current
  leads, two thin sense leads.

**Desolder the module's R050 before wiring anything.** It is ten times the
design value, which clips the current reading at ±1.28 A against a system
that peaks near 4 A (full scale is 64 mV / R), and it shrinks the ACR span to
±2.79 Ah — less than the pack. Leaving it fitted while adding the external
shunt is worse still: the two sit in parallel and give you a third resistance
nobody calculated. With R050 gone the module's pads become pure sense taps,
so the board carries only the chip's ~150 µA and none of the pack current —
which its vias and 2.54 mm headers were never laid out for.

The module's silkscreen already matches this design's sign convention:
S− on the Li-Ion side, S+ on the Charger side. No inversion is needed.

### Which ToF chip is on the board — settled

**It is a VL53L1X**, confirmed by caliper: the package measures 1.56 mm tall
against the VL53L0X's 1.0 mm. So 16-bit register addressing, and the 4 m
specification rather than the L0X's 1.2 m.

The silkscreen reads `VL53L0/1X` because ST made the VL53L1X **pin-to-pin
compatible** with the VL53L0X — same LGA-12 pinout, same 0x29 address, same
2.8V supply — so one PCB design is populated with either die. It is a board
part number, not a chip part number. Keep the electrical check below for any
replacement board: per ST the L0X uses 8-bit register addresses with a page
register while the L1X (and the L3/L4 family) use 16-bit, so whichever mode
answers is the chip:

```bash
i2cget -y 1 0x29 0xC0                      # 8-bit: a VL53L0X answers (expect ~0xEE)
i2ctransfer -y 1 w2@0x29 0x01 0x0F r1      # 16-bit: a VL53L1X answers (expect ~0xEA)
```

The model-ID values are a cross-check; the addressing mode that responds at all
is the reliable signal. Mowca supports the VL53L1X only: `mowca/presence.py`
checks model ID `0xEA` / module type `0xCC` at start and refuses anything else.

## Pin-by-pin hook-up

Pi-side numbers are given as both **BCM** (what the software calls them) and
**physical header pin** (what you count with your finger). The HUB75 mapping is
hzeller's `regular` layout, from the library's own `wiring.md` — what
`rpi-rgb-led-matrix` drives by default with no adapter board.

### CJMCU-294 · LTC2944 gauge

| Module pad | Goes to | Pi BCM | Pi pin | Notes |
|---|---|---|---|---|
| `S+` (Charger side) | shunt sense lead, node-A end | — | — | Also the chip's supply tap |
| `S−` (Li-Ion side) | shunt sense lead, battery end | — | — | Thin wire, no load current |
| `GND` | star ground | — | 6, 9, 14, 20, 25, 30, 34, 39 | Any ground pin; star with battery− |
| `SDA` | Pi I2C data | BCM 2 | **3** | Shared with the ToF |
| `SCL` | Pi I2C clock | BCM 3 | **5** | Shared with the ToF |
| `VCC` | Pi 3.3V | 3V3 | **1** | Pull-up reference, **not** a supply. 3.3V, never 5V |
| `ALC` | nothing | — | — | Open-drain alert; the driver polls STATUS |

### VL53L1X · ToF presence

| Board pin | Goes to | Pi BCM | Pi pin | Notes |
|---|---|---|---|---|
| `VIN` | Pi 3.3V | 3V3 | **17** | Onboard 2.8V regulator + level shifting; 3–5V tolerant, use 3.3V |
| `GND` | ground | — | **20** | Or any ground pin |
| `SDA` | Pi I2C data | BCM 2 | **3** | Same two wires as the gauge — 0x29 vs 0x64 |
| `SCL` | Pi I2C clock | BCM 3 | **5** | Same two wires as the gauge |
| `XSHUT` | Pi GPIO (wired) | BCM 5 | 29 | Active-low shutdown; Mowca resets the sensor with it at every start (`xshut_gpio = 5`). Also the way to re-address a *second* ToF, since both boot at 0x29 |
| `GPIO1` | optional | BCM 6 | 31 | Interrupt output — wait on a reading instead of polling |

**Check the silkscreen, don't count positions.** Pin *order* on these 6-pin
breakouts varies between manufacturers even when the pin *set* is identical.

**Bring-up.** Enable I2C
(`sudo raspi-config nonint do_i2c 0`, reboot), then `python -m mowca.presence
check`: identity `0xea/0xcc`, XSHUT off/on, 20 readings, GPIO1 pulses — the same
checks as `tests/test_presence.py`'s hardware test. `python -m mowca.presence
watch` shows the live distance, the learned background and presence state, for
aiming the sensor and choosing `distance_m`.

- **XSHUT (BCM 5)** resets the sensor at start. Releasing it means switching the
  pin back to an *input* (the board's pull-up wakes the sensor): lgpio's
  `gpio_free()` leaves the line driving low, and the sensor stays asleep.
- **GPIO1 (BCM 6)** is wired and pulses once per reading, but the driver
  (Pimoroni `vl53l1x`) polls data-ready over I2C and does not use it.
- **The driver's waits have no timeout** and call back into Python for every I2C
  transfer, so Mowca reads it from a daemon thread: a Ctrl-C on the main thread
  would otherwise wedge it, and a dead sensor would block exit. A stalled read
  makes Mowca fail open (listen without presence) — and try
  again: after 30 s, then less often (up to every 10 min), it pulls XSHUT low to reset
  the sensor and opens a fresh driver, freeing the bus first if SDA is stuck (below).
  The log says "presence: sensor back after …" when it reads again.

**The IR cover window.** A separate dark window that ships with some boards is
the enclosure aperture, not a lens. Bench without it; in the finished box fit it
flush and parallel to the sensor (gasket between emitter and receiver if there
is one) and leave it on. Any window reflects some emitter light back
("crosstalk"), read as a near target, and costs roughly 10–20 % of range. The
`vl53l1x` driver exposes no crosstalk/offset calibration, so there is none to
run: check with `watch` that the empty room reads as the room, not as something
a few centimetres away, and re-check whenever the window is moved. A thin film
stuck on the sensor itself is shipping protection — peel it off.

Three sets of I2C pull-ups end up in parallel — the Pi's 1.8kΩ on BCM 2/3 plus
~10kΩ on each board — giving ≈1.3kΩ and ~2.5mA at 3.3V. That is inside I2C's
3mA sink budget, so leave them and add nothing. It only becomes a problem if you
keep stacking boards.

### Waveshare RGB-Matrix-P2.5-64x32 · HUB75

| Signal | HUB75 pin | Pi BCM | Pi pin | Notes |
|---|---|---|---|---|
| `R1` | 1 | BCM 11 | **23** | Upper-half red |
| `G1` | 2 | BCM 27 | **13** | |
| `B1` | 3 | BCM 7 | **26** | |
| `GND` | 4 | — | 6, 9, 14… | Run several grounds, not one |
| `R2` | 5 | BCM 8 | **24** | Lower-half red |
| `G2` | 6 | BCM 9 | **21** | |
| `B2` | 7 | BCM 10 | **19** | |
| `GND` / `E` | 8 | (BCM 15) | (10) | **Unused here** — 1/16 scan, so A–D address all 32 rows |
| `A` | 9 | BCM 22 | **15** | Row address |
| `B` | 10 | BCM 23 | **16** | |
| `C` | 11 | BCM 24 | **18** | |
| `D` | 12 | BCM 25 | **22** | |
| `CLK` | 13 | BCM 17 | **11** | |
| `LAT` / `STB` | 14 | BCM 4 | **7** | |
| `OE` | 15 | BCM 18 | **12** | Active low |
| `GND` | 16 | — | 6, 9, 14… | |

- **The panel's 5V does not come from the Pi.** It takes its own VH4 power header
  straight from the matrix buck — Waveshare rate it 5V / 2.5A, ≤12W. Only the 16
  signal lines and ground go to the Pi.
- **Pi-side numbers are canonical; HUB75-side are the standard 2x8 IDC layout.**
  The Pi column is from hzeller's own table. Panels label their connector — check
  the silkscreen before crimping, because a swapped pair gives wrong colours or a
  dead half.
- 3.3V logic into a 5V panel usually works on a short ribbon; a 74AHCT245 buffer
  or hzeller's active-3 adapter is the fix if it glitches.

**First light:** the driver is hzeller's `rpi-rgb-led-matrix` (Pi 5
support via the RP1: RIO by default, PIO with `rp1_pio`), built from
`~/code/vendor/rpi-rgb-led-matrix` into the venv with `pip install .` (docs/CLIENT.md).
The pins above are its `regular` mapping. Check all 13 are free (`pinctrl` shows no
function; SPI0 off), and that `snd_bcm2835` is not loaded, which the library would refuse.
Test patterns, each checking one part of the wiring:
`python bench/matrix/matrixtest.py [corners|halves|bars|rows|text|battery]` —
all right, no flicker, without root.

**Colour order: the example panel's colour lines are R, B, G**, not R, G, B (violet showed
as yellow, blue as green). The ribbon is right: the order is set in software,
`[display] rgb_order = "RBG"` (docs/DISPLAY.md), so nothing is re-crimped.

### What is left on the header

After the gauge, the ToF and the matrix these BCM pins are still free: **12, 13,
14, 15, 16, 19, 20, 21, 26** (physical 32, 33, 8, 10, 36, 35, 38, 40, 37). BCM 0/1
on physical 27/28 are the HAT ID EEPROM — leave them alone.

That includes **BCM 14/15, the UART on physical pins 8 and 10**, because this
panel's 1/16 scan leaves the HUB75 `E` line unused. So an HLK-LD2410C mmWave sensor
could have its serial port — confirm the matrix library is not reserving BCM 15 before
committing that pin.

## Topology rule of thumb

`current_a > 0` means **charging (current into the battery)** — the sign
convention `mowca/battery.py` is built on. On the LTC2944, current flowing
from **SENSE+ toward SENSE-** counts as positive charge into whatever hangs
off SENSE-. Therefore:

- **SENSE+ = system side of the shunt** (charger input + all loads).
- **SENSE- = battery terminal** of the shunt.

Plug in the charger, current flows system → battery, gauge reads positive.

> The pad says "Charger", but **every load hangs off that node too** — both
> bucks and the amp. Anything wired to the Li-Ion side would leave the gauge
> measuring charger current instead of net battery current, and the whole
> SoC model assumes net.

## Power path (+ lead; GND is a straight star)

```
battery+ ──10A-rated wire── [F1 fuse 6.3A slow-blow, at the battery]
        ──┬── Ohmite 13FPR005E heavy lead (battery side)
          │        └─ thin sense lead ──► module S−  (Li-Ion pad)
        [ R_shunt  0.005Ω  3W  1%  4-terminal Kelvin ]
          │        ┌─ thin sense lead ──► module S+  (Charger pad)
        ──┴── heavy lead ─── system rail (node A)
                          ├── buck #1 → USB-C breakout → Pi 5 USB-C in  (+ReSpeaker; ~2.6A)
                          ├── buck #2 → 5V matrix rail  (panel only; 2.5A rated)
                          ├── HW-576 mono amp ──► 2 × 4Ω 10W speakers in series (8Ω)
                          └── charger DC input (14.6V LiFePO4 CC/CV)
battery− ──────────────── system GND = gauge GND = Pi GND (star)
```

- **Fuse first** (6.3 A slow-blow, holder at battery+; BMS caps 8 A but the
  wiring gets its own protection). Worst case 8 A × 0.005 Ω = 0.32 W in the
  shunt — against a 3 W part that is negligible self-heating, which is the
  point: the rating buys thermal *stability*, not survival.
- **Everything hangs off node A** (charger and loads downstream of the
  shunt) so the gauge sees *net* battery current and the chip is powered
  whenever the battery is connected — including "system off" windows: the
  chip (~150 µA through the shunt) powers itself, and that draw is itself
  counted as discharge. Nothing else may live between the battery and the
  shunt's battery-side lead.
- **Kelvin sensing is built into the part.** The two thin leads measure
  across the element itself, so lead and solder-joint resistance drop out.
  Do not carry current in them.

## Component guide

Every block in the diagram, what it does, and the thing that bites if you get
it wrong.

**Eco-Worthy 12V 8Ah LiFePO4** — ~102 Wh with a *protection-only* BMS (over-charge,
over-discharge, short, temperature; 8A continuous) and **no telemetry at all**. That
absence is why the rest of this page exists. The flat LiFePO4 discharge curve also
means voltage cannot tell you state of charge — only coulomb counting can.

**F1, 6.3A slow-blow** — at the battery terminal, ahead of everything. The BMS already
caps at 8A, so this is single-failure discipline: it protects the *harness*, not the
pack. Slow-blow because the bucks and the amp's bulk caps draw a large inrush spike at
switch-on that a fast fuse would clear.

**Ohmite 13FPR005E shunt** — 0.005Ω, 1%, 3W, 100 ppm/°C, 4-terminal Kelvin, in the
battery+ lead. Two heavy leads carry pack current; two thin leads sense across the
element, so lead and solder-joint resistance drop out. Worst case 8A² × 0.005Ω =
**0.32W** against a 3W rating — the headroom buys thermal *stability*, not survival,
because a shunt that heats up changes value and corrupts the Ah count.

**CJMCU-294 LTC2944 module** — carries the gauge, its I2C pads and, from the factory,
an onboard 0.05Ω `R050` that must be desoldered (see above). The chip integrates charge
in silicon into its ACR register and self-powers from S+ at ~150 µA, which is what lets
it keep counting while Mowca is off. There is **no VDD pin**; the LTC2944 is an 8-lead
part (SENSE+, 3× GND, SCL, SDA, ALCC, SENSE−).

**S− and S+, the Kelvin leads** — S− to the battery side, S+ to the node-A side, which
matches the module's own Li-Ion / Charger silkscreen. Get this right and charging reads
positive, matching `Sample.current_a > 0 == charging`. These carry sense current only.

**Node A, the system rail** — the single junction downstream of the shunt where the
charger *and every load* connect. That is what makes the gauge see **net** battery
current, which the whole SoC model assumes.

**Two separate 5V bucks** — one for the Pi, one for the matrix, deliberately not shared.
Two independent reasons, and only the first is about amps:

1. **Total current.** Pi rail worst case ~2.6A, panel rail up to 2.5A (4A all-white):
   ~5–6.6A combined, past any single cheap module. Per-rail numbers in BOM.md.
2. **Transients, which no rating fixes.** HUB75 at 1/16 scan with PWM greyscale
   switches the whole row current at kHz rates — the load is a square wave, not a
   resistor. The Pi 5 wants 4.75–5.25V and throttles or resets on sag, so a shared
   rail couples that ripple straight into the Pi and browns it out mid-sentence.
   An 8A buck feeding both would still do this.

Two bucks also means two fuses, and one failure that does not take down the whole box.

**Starting with cheap 3–4A modules** (what is on hand). The panel rail is comfortable
there — 2.5A rated, 0.3–1A in practice. The Pi rail fits only because there is no USB
WiFi adapter any more, and it is the tight one: cheap-module ratings are optimistic, a
non-synchronous XL4015 "5A" board realistically delivering ~3A while running hot.
Upgrade to a synchronous 5V/5A module (e.g. Pololu D36V50F5) if the Pi logs
undervoltage or resets — check that before blaming software.

**USB-C breakout — how the 5V enters the Pi.** Through a breakout board into the Pi's own
**USB-C power port** — buck #1 output
to the breakout's VBUS/GND pads, breakout into the Pi. Deliberately *not* 5V injected on
GPIO pins 2/4: that route backfeeds the rail past the Pi's input protection, and any
mistake there lands directly on the board.

What the breakout costs you is PD. There is no PD source behind a plain buck, so the
firmware never sees a 5V/5A profile, assumes a basic supply, prints the low-power warning,
and caps **total USB peripheral current at 600 mA**. Fix it in
`/boot/firmware/config.txt`:

```
usb_max_current_enable=1
```

That lifts the budget to 1.6A. The ReSpeaker alone (~0.3A, ~0.4A peak) does fit under
600 mA — so this is no longer the hard blocker it was with the USB WiFi adapter fitted
— but set it anyway: inrush is not in that figure, and the next device plugged in is
straight through it.

**CC resistors are not a substitute.** Type-C resistor advertisement tops out at 3A
(Rp 10kΩ to 3.3V, or 4.7kΩ to 5V) and the full USB budget is gated on a *negotiated* 5A
profile, so resistors cannot unlock it. Plain VBUS + GND boots the Pi fine; CC only
matters for negotiation. Prefer a breakout with solder pads or a captive plug over a
receptacle plus a C-to-C cable — fewer contacts in a 2.6A path — and note that many
cheap breakouts are *sink* boards carrying 5.1kΩ Rd pulldowns on CC, which are harmless
here. **Use every VBUS and GND pad the board offers, in parallel**: a single 2.54mm pad
and trace at 2.6A is marginal.

**Setting the rails and wiring them** — adjust each trimpot to **~5.15V measured at the
load, under load**, not at the buck output unloaded, and stay under 5.25V. The Pi rail has
more series resistance than it looks: buck output, wire, the breakout's pads and traces,
and the USB-C contacts themselves, all at up to 2.6A. Use 20AWG to the breakout (3A down
a metre of 24AWG costs ~0.25V, most of the tolerance budget) and keep the run short. The
Pi 5 flags undervoltage below ~4.7V, so measure at the connector, not at the buck, and
sanity-check with `vcgencmd get_throttled` under load.

Put **470–1000 µF low-ESR bulk** at each load — at the panel's VH4 header, and on the Pi
side as close to the breakout as you can get — so transients are absorbed locally rather
than over the harness.

**Inrush is a real failure mode here.** The Pi 5's bulk capacitance and PMIC pull a large
spike at switch-on, and a cheap buck in hiccup current-limit can simply fail to start into
it. The symptom is specific and easy to misread: *boots from a wall PSU, will not boot
from the buck.* That is the converter folding back, not a sick Pi — the same reason F1 is
slow-blow.

**HW-576 mono amp + two 4Ω 10W speakers** — straight off the 12V rail, so it is on node A like everything else
and its draw is counted. The knob is the primary volume; `--volume` is a software trim.

- *Output:* the two speakers **in series** — amp+ → speaker 1 +, speaker 1 − →
  speaker 2 +, speaker 2 − → amp−. That is 8Ω, both in phase, ~4 W each at 12.8 V
  (~8–9 W total before clipping; the board's "60 W" is a 24 V, 4Ω figure). **Not in
  parallel:** 2Ω draws ~6 A peaks, saturates the board's output inductors and trips its
  overcurrent protection. If either speaker fails open, both go silent — that is the
  series trade-off. Two speakers are no louder than one; they widen the coverage, so
  point them in different directions (two faces of the box, or splayed 60–90°).
- *Input:* the ReSpeaker line-out is stereo and the amp has one input. **Sum L and R
  through a 10kΩ resistor each** (brown-black-orange-gold; anything 4.7–22kΩ, both
  the same), joined at IN, grounds together — never tie L and R bare, which shorts
  the two DAC outputs into each other. A board with L/GND/R pads already sums on-board:
  wire both channels straight in. Fallback: L alone to IN, R open (TTS is identical on
  both channels; only stereo music would lose its right side).

**The chip is a TPA3116D2** (from its marking), run in parallel-bridged PBTL
mode; "HW-576" is only the seller's board number. The chip itself is rated for 2Ω in
PBTL, so the series rule above is about the board — its small output inductors and
heatsink — not the silicon. Note `cutoff_v = 11.9V` is set by the LiFePO4 discharge
knee, *not* by the amplifier — the TPA3116D2 runs from 4.5V.

**reSpeaker XVF3800 4-Mic Array** — four mics with hardware AEC, on USB. The
load-bearing detail is the return path: TTS plays out of the array's own **audio out**
into the amp, which gives its AEC a reference signal and is the only reason barge-in works
with the mic beside the speaker. One format only — 48 kHz S16_LE stereo with the
`v2.1.1_48k2ch` firmware (stock: 16 kHz; bench/xvf3800/README.md) —
hence the ALSA `plug` layers in `~/.asoundrc` (docs/CLIENT.md). Its USB current is still quoted from the older v3.0
board — re-measure. Its ~0.3A USB draw is the only thing on the Pi's 600 mA cap now that
the USB WiFi adapter is gone — it fits, but see the buck note above on setting
`usb_max_current_enable=1` regardless.

**Waveshare RGB-Matrix-P2.5-64x32** — HUB75 status display on its **own** 5V buck, not
shared with the Pi (see *Two separate 5V bucks* above for both reasons).
Driven by `rpi-rgb-led-matrix`, which now supports the Pi 5's RP1 via a RIO or PIO
backend. Cap brightness in software: Waveshare rate it 5V / 2.5A (≤12W), realistic status
patterns 0.3–1A. The 16-pin ribbon is **not included** with the panel, and 3.3V logic into
a 5V panel may want a 74AHCT245 buffer if it glitches. Single-chain `regular` mapping uses
BCM 4, 7–11, 17, 18, 22–25 and 27 — clear of BCM 2/3, so I2C is unaffected, and because
this panel is 1/16 scan the `E` line (BCM 15) is unused, leaving the UART free for the
LD2410C. Full pin table above.

**VL53L1X ToF** — walk-up presence on the same I2C bus at 0x29, clash-free against the
gauge's 0x64. Confirmed VL53L1X by caliper (1.56mm package vs the L0X's 1.0mm), so 16-bit
register addressing and the 4m specification. Treat 4m as the dark-room, high-reflectance
figure: against clothing in a lit room expect ~2–2.5m through a narrow cone, which makes
a 1–3m presence range plausible but still worth benching. Needs a genuinely
IR-transparent window — plain acrylic scatters enough to wreck the ranging.

**SDA / SCL** — the gauge is at 0x64, no straps; the ToF sensor is 0x29, so the bus
stays clash-free. Add **no pull-up resistors**. Note 0x64 is shared across the
LTC2941/2942/2943/2944, so `i2cdetect` finding it does not identify the chip.

**A stuck bus frees itself** (`mowca/i2cbus.py`). A chip cut off
mid-transfer can hold SDA low for good, and then nothing on the bus answers (the gauge
and the ToF both give `[Errno 5]`, the kernel logs "SDA stuck at low"; the LTC2944 runs
from the battery, so a reboot does not reset it). Mowca and the battery daemon do the I2C bus clear themselves: when the gauge or the ToF will not open and
SDA reads low three times, `pinctrl` takes BCM 2/3 from the controller, clocks SCL up
to nine times until SDA lets go, sends a STOP and hands the pins back (`a3`). Pins are
only pulled low or released to their pull-ups, never driven high, and a bus with SDA
high is never touched. No root needed — the user is in the `gpio` group.

**VCC** — the easiest pad to get wrong. It does *not* power the gauge (S+ does); it is
the common pull-up rail for SDA, SCL and ALC, so it goes to the Pi's **3.3V**. Tie it to
5V and you put 5V logic onto the Pi's GPIO.

**Star ground** — battery−, module GND and Pi GND meet at one physical point rather than
daisy-chaining. With a 5 mΩ shunt, a few milliohms of shared return is a measurable error
and a noise route into the I2C bus. Do not return load current through the module's
ground pad.

## Charger

A **4S LiFePO4 CC/CV charger at 14.6 V**. This is not interchangeable with a
lead-acid charger, and the voltage matters to the software: `full_v = 14.2`
is the bus threshold that opens a top-anchor window, so a 14.2 V charger sits
*exactly* on the line and any harness IR drop stops the anchor from ever
firing. 14.6 V leaves 400 mV of margin.

**The example charger terminates:** it tapers to
0.0–0.46 A at ~14.38 V and switches off, which the top anchor's "tapered, then
stopped" rule catches. Left connected, it starts again about once an hour after
the pack has drifted ~0.5 % down, and each restart is another top anchor — harmless.

## Module pad hook-up

The LTC2944 has no VDD pin — it self-powers from SENSE+ (3.6–60 V operating
range). The module's `VCC` pad is **not** a supply; it is the common pull-up
rail for the three open-drain signals.

| Pad | Connect to | Notes |
|---|---|---|
| `S+` (Charger side) | shunt sense lead, node-A end | Also the chip's supply tap |
| `S−` (Li-Ion side) | shunt sense lead, battery end | Thin wire; never carries load current |
| `GND` (power side) | system GND | Star point with battery− and Pi GND |
| `SDA` | Pi GPIO2 (BCM2) | No added pull-up (see below) |
| `SCL` | Pi GPIO3 (BCM3) | No added pull-up (see below) |
| `VCC` | Pi **3.3 V** | Pull-up reference for SDA/SCL/ALC — **not 5 V** |
| `ALC` | leave unconnected | Open-drain SMBus alert; the driver polls STATUS |

- **No discrete pull-up resistors.** The module carries its own, referenced
  to `VCC`, and the Pi already has 1.8 kΩ pull-ups on BCM 2/3. Adding 10 kΩ
  on top is redundant; a third set on the ToF breakout starts
  to over-load the bus.
- Fixed I2C address **0x64** — no straps; the ToF sensor is 0x29, so the
  shared bus stays clash-free. Note that 0x64 is shared across the
  LTC2941/2942/2943/2944, so `i2cdetect` finding it does **not** prove which
  chip you have; the voltage plausibility check in `selftest` does.
- ALCC auto-charge cutoff is not used; nothing in software depends on it.

## Register map used by the driver

| Addr | Register | Use |
|---|---|---|
| `0x00` | STATUS | Read clears latches; mask `0x21` (UVLO / ACR overflow) invalidates gap fill for that window |
| `0x01` | CONTROL | Written `0xEC`: ADC continuous (B[7:6]=11), prescaler M=1024 (B[5:3]=101), ALCC left in its power-on alert mode (B[2:1]=10) |
| `0x02/03` | ACR | 16-bit accumulated charge; read hi/lo/hi and retried if the high byte ticks mid-read |
| `0x08/09` | Voltage | `V = 70.8 × raw / 65535`, measured at SENSE+ — i.e. the system rail, not the pack terminal (they differ by the shunt drop, ≤40 mV) |
| `0x0E/0F` | Current | `I = (0.064 / R_shunt) × (raw − 32767) / 32767` |

Charge LSB: `qLSB = 0.340 mAh × (0.050 Ω / R_shunt) × (M / 4096)`
→ **0.85 mAh/LSB** at 0.005 Ω and M = 1024, wrap range ±27 Ah.

Vendor listings for this module quote "±50 mV sense range, 14-bit ADC" —
those are the *LTC2943's* numbers. The LTC2944 is ±64 mV, and the driver's
`0.064` constant is correct; ADI's own worked example (`0xA840` at 50 mΩ →
402.5 mA) confirms it. Do not "fix" the constant to match the listing.

## Config keys (config.toml `[battery]`)

`shunt_ohms = 0.005` (must match the part), `prescaler_m = 1024`, `sense_scale
= 1.0` (bench calibration), `acr_gap_fill = true`, `acr_gap_max_s = 172800`
(refuse fills across >48 h, past ACR rollover at ±27 Ah), `current_offset_a = 0.055`
(the samples' offset), `acr_offset_a = 0.030` (the chip count's, per hour of current
drawn), `integrator = "chip"`. Full defaults in
`mowca/battery.py::DEFAULTS`.

`backend = "ltc2944"` or `"auto"` on the box: `"auto"` falls back to the
simulator only on a machine with no `/dev/i2c-N` (a dev box). Where the bus exists
a gauge that does not answer is an error, never an invented percentage.

## Bench bring-up sequence

On the example build: −0.45 A on battery, +3.8 A charging. Calibrating with a
multimeter (step 6; docs/BATTERY_ACCURACY.md) found the scale right within 1 %, so
`sense_scale` stays 1.0, with offsets `current_offset_a = 0.055` and `acr_offset_a =
0.030`. Without a meter, the hourly top-ups on the charger give the offset: their true
net charge is ~0, so the median of many intervals is the reading's offset — left
uncorrected it inflates the learned capacity and pulls the percentage low.
**The shutdown at empty** runs `poweroff_cmd` (a sudoers rule for `systemctl
poweroff`, docs/CLIENT.md); without it the pack runs down to ~9.0 V. There is no
low-voltage disconnect on the 12 V side: the amp and bucks drain on after the Pi.

1. **Set both 5V rails before anything is plugged into them.** Power each buck from the
   12V rail with *no* load, set the trimpot to ~5.1V, then load it (a power resistor, or
   the panel for buck #2) and re-trim to **~5.15V at the load**. Only then connect the
   USB-C breakout to the Pi. A buck arriving from the factory at 12V out will kill the Pi
   on first contact, and the trimpot is the only thing standing in the way.
2. **R050 removed?** Check first — everything below is meaningless otherwise.
   Continuity-check S− to the battery-side shunt lead and S+ to the node-A
   lead, with the fuse out.
3. `i2cdetect -y 1` → expect `0x64` (gauge) and `0x29` (VL53L1X), nothing else.
4. `python -m mowca.battery selftest` — drives a read cycle, prints the
   STATUS latch + ACR. Cross-check voltage against the multimeter; a reading
   near 38 V for a 12.8 V pack means the board is an LTC2943, not a 2944.
5. **Sign check:** run the charger; `status` must show positive amps and the
   SoC trending upward. Negative means the sense leads are swapped.
6. **Calibrate `sense_scale` once:** log Ah over a known discharge (or
   compare against a DC bench supply's Ah counter at 1–2 A for ~30 min);
   set `sense_scale = measured_ah / reported_ah`.
7. **Gap-fill check:** stop the daemon, charge for 30–60 min, restart,
   confirm the `acr-gap` event / "filled blind window from LTC2944" line.
   The outage must exceed `sample_gap_warn_s` (120 s by default) or it is
   not a gap at all and nothing will be filled. Refusals print the reason
   (latch, too old, disabled).
8. Watch the next full charge for the top anchor (CC-CV taper) and let
   learned capacity settle; no charge-efficiency credit across top-off
   (existing doctrine).

## Gap fill in one paragraph

Every tick the daemon snapshots `(acr_raw, ts)`. If the age of the prior
snapshot exceeds `sample_gap_warn_s` and the STATUS latch is clean, the Ah
difference across the gap (±32k LSB, wrap-safe) is applied to the SoC
with `charge_eff` discount (charge in) / to `ah_out_since_top` (charge
out), the `unverified_gap` flag clears, and an `acr-gap` event is logged.
There is no double-counting to subtract: `update()` sets `dt = 0` across a
gap, so the engine never integrates the window itself. Gaps older than
`acr_gap_max_s` (or with a latched overflow/UVLO) stay unverified and wait
for the next anchor — honesty preserved for the cases where the chip *did*
lose sight of the battery. The chip's offset (`acr_offset_a`) is added only while current flowed: over a gap
longer than 10 minutes in which the chip counted less than the offset would add, the Pi
was off and drew nothing, and the offset is left out (otherwise each power-off adds
charge that never existed — up to ~1 Ah). A jump of the
wall clock — the Pi has no RTC, so NTP steps it forward after a cold boot — is not a
gap: the daemon measures time between its own samples on the monotonic clock.
