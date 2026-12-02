# reSpeaker XVF3800 firmware test (16 kHz → 48 kHz)

Why: the XVF3800 is Mowca's only audio path (its playback is the AEC reference),
and its stock firmware plays 16 kHz only — phone-call music. Seeed ships a
48 kHz build, but [issue #39](https://github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY/issues/39)
reports clicks every 512 frames (10.7 ms) in its *processed*
capture — the channel Mowca listens to. These scripts check it on your board.

**Result: use `v2.1.1_48k2ch`.** No clicks on the tested unit, AEC as
good or better, Mowca's audio path unchanged, full-band playback audible.

## The scripts

Stop the voice loop first (it holds the device); the battery daemon can stay.
Files go to `$XVF_TEST_DIR` (default `~/.local/share/mowca/xvf3800-tests`).

```bash
python bench/xvf3800/xvftest.py <label>            # 10 s quiet + 10 s music-through-the-speaker
python bench/xvf3800/xvftest.py reanalyse <wav>…   # re-run the analysis on saved recordings
python bench/xvf3800/humantest.py                  # needs a person: listen A/B, then speak
python bench/xvf3800/humantest.py report           # levels, clicks, Whisper transcripts
```

- **xvftest** records `hw:CARD=Array` at the native rate (from
  `/proc/asound/Array/stream0`), both channels: channel 0 is the processed,
  echo-cancelled mic Mowca uses; channel 1 carries the unprocessed echo.
  - *Clicks:* isolated jumps in the 2nd difference, 8× above their ±2 ms local
    median (tones and speech raise the median with them; a click does not).
  - *Periodic clicks:* `|1st difference|` folded at every period 2–50 ms; peak ÷
    median stands out at 5–50× for a periodic click, clean audio stays 1.1–1.6.
  - *Echo:* a music-like signal (chords + sweep, −14 dBFS) through the speaker;
    channel 0 vs channel 1 level, per second.
- **humantest** — `listen`: the same synthetic music (21 % of its energy above
  8 kHz: hi-hats, crashes) as **A** cut at 8 kHz (what 16 kHz can carry) then
  **B** full band, twice. `speak`: four sentences read in silence, then over
  music, recorded through Mowca's own ALSA path (`default`, 16 kHz mono).
  `report`: per-second levels, clicks, periods, Whisper (`[stt]` server).

**Detector validation** (synthetic clicks every 512 frames injected into real
recordings): the spike detector finds sharp steps ≥ 150 (≈ 2× the room noise)
with the exact 512 spacing and gives ≤ 1 false hit on clean audio, but misses
clicks smeared over ~9 samples at 48 kHz (as a 16→48 kHz filter would smear
them); the periodic fold catches those (quiet room: 1.17 → 3–7 for smeared, →
5–26 for sharp steps of 30–150), so trust the fold for 48 kHz.

## Results (Pi 5, board `2886:001a`, same room, amp and levels)

| | 2.0.6 (stock, 16 kHz) | **2.1.1_48k2ch (48 kHz)** |
|---|---|---|
| `stream0` / bcdDevice | 16000 Hz / 0206 | **48000 Hz / 0211** |
| Quiet 10 s, ch0: clicks · fold | 1 · 1.16 | **1 · 1.17** (no period 2–50 ms stands out) |
| Music through the speaker, ch0: clicks · fold | 1 · — | **1 · 1.29** |
| ch0 during steady music (RMS, per second) | 35–36 | **19–20** (AEC at least as good) |
| Mowca's path (`default`: 16 kHz mono in, 24 kHz TTS out) | works | **works, no `.asoundrc` change** |
| Speech in silence → Whisper | — | **exact** |
| Speech over music → Whisper | — | exact once the AEC had settled; the first ~5 s, when music and voice started together, were attenuated to 440–1460 RMS (vs 1400–4300) and not transcribed |
| Listening A/B | — | **B clearly brighter, no crackle** (Alex) |

The ~5 s settling is the AEC adapting to a *new* echo (music and speech started
at the same instant); with music already playing, speech passed normally. Not
compared on the 16 kHz firmware. Mowca's music (`src/mowca/music.py`) fades on the
VAD, so pausing it does not depend on the first words being transcribed.

## A second board, with Mowca's settings

A new board ships with 2.0.6 (bcdDevice 0206, 16 kHz). Flashed to `2.1.1_48k2ch` with the
command below it shows bcdDevice 0211, 48000 Hz both ways, both `PCM` at 0 dB, and
board.py sets the ASR beam and double-talk 13 over USB at every start. With the ASR beam
routed to the left channel, both USB channels come back sample-identical; Mowca reads
channel 0 only, so nothing changes for it.

`xvftest.py` with the HW-576 and the two speakers wired: quiet 10 s ch0 RMS 213–374 per second (peaks 740–1720: a lived-in room); the 8 s
test signal at −14 dBFS through the speakers left RMS 245–418 (peaks 960–2820) on the ASR
beam — the residual the AEC lets through on that beam, under the barge-in gate's 1000
RMS per frame. The script's "suppression" column reads 0 dB only because both channels
carry the same beam now; it compared ch0 with ch1. 1 click in each, as always.

## Firmware images and rollback

Download them to the Pi, e.g. into `~/.local/share/mowca/xvf3800-firmware/`, from
[reSpeaker_XVF3800_USB_4MIC_ARRAY](https://github.com/respeaker/reSpeaker_XVF3800_USB_4MIC_ARRAY)
`xmos_firmwares/usb/`:

| Image | Rate | sha256 |
|---|---|---|
| `respeaker_xvf3800_usb_dfu_firmware_v2.1.1_48k2ch.bin` | 48 kHz, 2 ch — **used** | `b031de3b…d5f8b4` |
| `respeaker_xvf3800_usb_dfu_firmware_v2.1.1.bin` | 16 kHz | `85e9a89d…4c5057` |
| `respeaker_xvf3800_usb_dfu_firmware_v2.0.6.bin` (old_firmwares/) | 16 kHz — as shipped | `c95fd3de…40ef09` |
| `respeaker_xvf3800_usb_dfu_firmware_v2.0.9_48k.bin` (old_firmwares/) | 48 kHz, older build | `8ef2284b…0a160` |

Flash (board on the Pi through its XMOS USB-C port — the one it is already on;
don't unplug during the ~1 min flash; `-R` restarts it):

```bash
sudo apt install dfu-util
sudo dfu-util -l                     # expect [2886:001a], "DFU Upgrade" + "DFU Factory"
sudo dfu-util -R -e -a 1 -D ~/.local/share/mowca/xvf3800-firmware/<image>.bin
cat /proc/asound/Array/stream0       # Rates: 48000 (or 16000 after a rollback)
```

After flashing, check `amixer -c Array` (both `PCM` at 0 dB) and re-run
`xvftest.py`. Rolling back needs no config change either: the `.asoundrc` plug
layers convert whatever rate the board offers.

## Direction of arrival (DoA), read live

`doa.py` asks the board where the voice comes from (USB vendor control requests,
separate from the audio — works while Mowca listens): `DOA_VALUE` (0–359°, speech
0/1), `AUDIO_MGR_SELECTED_AZIMUTHS` (processed DoA, NaN without speech) and
`AEC_SPENERGY_VALUES` (speech energy per beam). Command table from Seeed's
`python_control/xvf_host.py`.

Control requests need write access to the USB device, which is root-only by
default. One udev rule gives it to the `plugdev` group (add your user to it):

```bash
sudo bash bench/xvf3800/usb-access.sh
```

Then:

```bash
python bench/xvf3800/doa.py            # prints the angle while someone speaks
python bench/xvf3800/doa.py --matrix   # and points at the voice on the LED matrix
```

Angle 0 is the board's reference direction (see its silkscreen); walk around the
box once to learn which way it faces.

## Talking over Mowca (barge-in)

Mowca's `barge-in:` log lines showed the XVF3800 cutting a voice from ~2,500 RMS
(between replies) to ~20 while Mowca spoke (max 491 over 13.8 s): its echo suppression
takes the room along with the echo, so no threshold in Mowca lets a voice through.
`bargein_test.py` measures the board's double-talk setting `PP_DTSENSITIVE` (0..5,
10..15 with a near-end speech detector): a news reading through the speaker, quiet for
4 s (the echo alone), then a person talking over it; per value, what reaches channel 0.

```bash
sudo bash bench/xvf3800/usb-access.sh        # once (then replug, or it is triggered)
python bench/xvf3800/bargein_test.py         # the voice loop stopped; needs a person
```

**Result (a 100 W speaker, amp volume 7, a person talking over a 25 s reading):**

| PP_DTSENSITIVE | channel | echo p50/p99/max | voice over it p50/p90/p99 |
|---|---|---|---|
| 0 (default) | 0, processed | 7 / 9 / 9 | **13 / 35** / 1,845 |
| 0 | 1, ASR beam | 230 / 522 / 542 | 891 / 2,207 / 3,740 |
| 13 | 0, processed | 15 / 20 / 22 | **15 / 57** / 2,662 |
| 13 | 1, ASR beam | 97 / 282 / **293** | **740 / 1,962** / 3,037 |

(Voice with nothing playing: ch0 p50 1,966, ch1 p50 626.) The processed output
suppresses a voice ~100× while the speaker plays, whatever the double-talk setting;
the ASR beam keeps it. So Mowca hears the ASR beam with double-talk 13, set at every
start (`src/mowca/board.py`); live, `interrupt_rms_threshold` 1000 (600 let it
interrupt itself).
