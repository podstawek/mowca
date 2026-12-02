# Client setup (edge node)

Setting up the Raspberry Pi 5 that runs Mowca. Host names and addresses below are
the example setup's (gpubox 192.168.1.10, the Spark 192.168.1.30); substitute your own.

## Platform
Raspberry Pi 5 (8GB), aarch64, Debian 13 trixie, Python 3.13 (>=3.12 required).

## Install
```bash
sudo apt install portaudio19-dev
python3 -m venv venv && source venv/bin/activate
pip install -e ".[dev]"
```

lgpio (needed by the presence sensor's XSHUT reset and self-test) is not pip-
installable; symlink the Debian system package into the venv:
```bash
ln -s /usr/lib/python3/dist-packages/lgpio.py venv/lib/python3.13/site-packages/
ln -s /usr/lib/python3/dist-packages/_lgpio.cpython-313-aarch64-linux-gnu.so venv/lib/python3.13/site-packages/
```

## I2C (charge gauge, presence sensor)
Enable the arm I2C interface (`raspi-config` → Interface Options, or
`dtparam=i2c_arm=on` in `/boot/firmware/config.txt`), then verify the LTC2944
charge gauge answers at 0x64:
```bash
sudo raspi-config nonint do_i2c 0 && sudo reboot   # or dtparam=i2c_arm=on
sudo apt install i2c-tools
sudo i2cdetect -y 1   # 0x29 = VL53L1X (presence); 0x64 = LTC2944 (gauge, when wired)
```

Presence sensor (VL53L1X): `pip install -e ".[presence]"` (the `vl53l1x`
driver + smbus2) plus the lgpio symlink above, then `python -m mowca.presence
check`. Enable it with `[presence] backend = "vl53l1x"` or `--presence vl53l1x`.

### Places for the weather

`src/mowca/data/ie-places.tsv` (21k places in Ireland from GeoNames, CC BY 4.0) ships
with Mowca; `python -m mowca.places build` rebuilds it from geonames.org, and
`python -m mowca.places find Mizen --county Cork` looks one up.

### Speaker recognition (who is speaking)

```bash
pip install -e ".[voices]"                     # sherpa-onnx (aarch64 wheel)
mkdir -p ~/.mowca/models && curl -L -o ~/.mowca/models/nemo_en_titanet_small.onnx \
  https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/nemo_en_titanet_small.onnx
python -m mowca.voices enroll Alex             # voice loop stopped: reads 3 passages aloud
python -m mowca.voices enroll Alex --language pl --add   # each language spoken
python -m mowca.voices list | test | forget Alex
```

then `[voices] enabled = true` (or `--voices on`; it stays off until someone is
enrolled, and voiceprints are read at startup). Voiceprints only, in
`~/.mowca/voices/` (mode 600); no audio is kept. The startup log names who is
enrolled; each turn logs `voices: <name> (<scores>)`, which is what to look at before
changing `threshold`.

**Or by talking** (`[voices] learn`, `ask_new`), once someone is enrolled:
- a new voice's turns said to Mowca (not overheard) are kept as voiceprints for the
  session — not turns under 1 s, nor ones much like someone enrolled (0.35 or more);
- once one voice has said ~20 s over 4 turns or more, "learn my voice" / "enrol my
  voice" (with "I'm Kasia", or Mowca asks the name) reads it back — "I'll remember your
  voice as Kasia — right?" — and saves it on yes; known from the next turn;
- with `ask_new`, Mowca asks a new voice its name itself, once a session: ~1.5 s after
  its answer to that voice has been heard, and only if nobody speaks in that pause, with
  a reason ("You know what — I don't think we've met. I don't recognise your voice, so
  you must be new here. Can I ask your name?"); then offers to remember it; the question stays open for 90 s
  (a "why do you ask?" first does not close it);
- a new voice saying "my name is Ula" unasked, once ~20 s of it are heard, is offered
  the same — unless it said no this session;
- "forget my voice", by that voice. A name already enrolled to a different voice is
  refused and another asked for.

### LAN jobs (house MQTT broker)

In the example setup, scheduled jobs on gpubox report to a mosquitto broker there: a
small wrapper around each job publishes retained JSON to `home/jobs/<source>/<job>/status`
and `…/report` (the format: `src/mowca/lan_jobs.py`). Mowca reads them with a read-only
`mowca` account on the broker (create it with `mosquitto_passwd`, read access to
`home/jobs/#`), its password in a file of mode 600:

```bash
pip install -e ".[lan-jobs]"                   # paho-mqtt
mkdir -p ~/.config/mowca && chmod 700 ~/.config/mowca
nano ~/.config/mowca/mqtt.password             # the broker password for user mowca
chmod 600 ~/.config/mowca/mqtt.password
```

then `[lan_jobs] backend = "mqtt"`, `broker = "192.168.1.10"` (your broker's address) (or `--lan-jobs mqtt
--lan-jobs-broker 192.168.1.10`). The startup log says `jobs: connected to …`.
Ask "did the backup work?" / "any news?"; failures and overdue runs are also
reported unprompted (timers: TIME_COUNTERS.md).

### Presence: what happens when, and every timer

Sessions (start on arrival; end only when the person is out of view for
`leave_s` AND the conversation has been quiet for `quiet_s`), every timer and
threshold, the hysteresis and the log lines: **TIME_COUNTERS.md**.
Battery daemon (it owns the gauge; the voice loop only reads its estimate in
`~/.mowca/battery-state.json`), as a systemd user service that starts at boot:

```bash
mkdir -p ~/.config/systemd/user
ln -sf "$PWD/deploy/mowca-battery.service" ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now mowca-battery
loginctl enable-linger                 # start at boot, not at login
journalctl --user -u mowca-battery -f  # its log; `python -m mowca.battery status` for a sentence
```

The voice loop likewise, once it runs well by hand. Everything it needs is in `config.toml`:
the unit passes no flags.

```bash
ln -sf "$PWD/deploy/mowca.service" ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now mowca
journalctl --user -u mowca -f     # or ~/.mowca/logs/voice.log
systemctl --user stop mowca       # before running one by hand
```

"Mowca, please shut down now" and "Mowca, please reboot now" run `[control]`'s commands, each
needing a sudoers rule (`sudo visudo -f /etc/sudoers.d/mowca-poweroff`):

```
pi ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff
pi ALL=(root) NOPASSWD: /usr/bin/systemctl reboot
```

(`pi` is the user Mowca runs as.)

A brand-new estimate is a guess from the resting voltage ("about 50 percent —
only a guess…"; LiFePO4's voltage is flat through the middle); the first full
charge calibrates it — the charger tapering to ≤ 0.8 A at ≥ 14.2 V and then
switching off (the example charger: 0.54 A at 14.3 V, then off), or a sustained
≤ 0.4 A taper for 15 min on chargers that trickle. If the pack was known full or empty, `python -m
mowca.battery calibrate top|bottom` anchors it by hand. The voice loop's
`[power]` settings turn battery answers/warnings on and off; thresholds and the
display mode are `[battery]` (timers: TIME_COUNTERS.md).

Gauge wiring: an **Ohmite 13FPR005E** (0.005Ω 3W 4-terminal Kelvin) in the
battery+ lead, with the **CJMCU-294 LTC2944 module's onboard 0.05Ω R050
desoldered** so no pack current crosses the board. **S+ on the load/charger
side of the shunt, S− on the battery terminal** (charging into the pack reads
positive). The module's `VCC` pad is the I2C pull-up reference — tie it to
**3.3V, not 5V**; add no discrete pull-ups, since the module has its own and
the Pi already has 1.8kΩ on BCM 2/3. Fuse (6.3A slow-blow) at battery+.
Full hook-up: docs/WIRING.md. Bench it with `python -m mowca.battery selftest`
(compare with a multimeter).

`smbus2` **is** pip-installable — it is pure Python, and `pip install -e
".[battery]"` pulls it in. Do not use `apt install python3-smbus`: that
provides `smbus`, a different module the driver does not import. Only `lgpio`
needs the system package and the symlink above.

### House facts (local + SSH)

`[house] enabled = true` (or `--house on`). The allow-list is `tools.toml` in
the repo: each `[hosts.<name>]` names an SSH alias, each `[[facts]]` one
command and the parser that turns its output into a spoken line — Mowca runs
nothing else, and the LLM never composes a command. For each SSH host:

```bash
ssh <alias> true        # once, interactively: accept the host key (never bypassed)
```

then the Pi's key must be authorised there (`ssh-copy-id <alias>`). Mowca uses
`BatchMode=yes` and kept-open connections (`ControlPath=~/.ssh/cm-%C`,
`ControlPersist=600`); a host it cannot reach is logged once (`house: spark not
reachable (Host key verification failed.)`) and answered as "not reachable".
Ask "how full is bigpool?", "is gpubox up?", "what's the GPU doing?", "how
are the machines?" (timers: TIME_COUNTERS.md).

### Deep answers (the DGX Spark)

`[deep] enabled = true`, `base_url = "http://192.168.1.30:8001/v1"` (your server), `model =
"Qwen3.8-Flash-Next"` (or `--deep on --deep-url … --deep-model …`): llama.cpp's
OpenAI-compatible API on the Spark; nothing to install on the Pi. Say "think it
through: …" / "ask the Spark …" / "zastanów się …", or "yes" when the LLM
offers to think something through; the answer comes at the next pause. The
Spark going down is announced by house facts (`watch_down`). Timers:
TIME_COUNTERS.md.

### External sources (Wikipedia news, the news feeds)

`[external] enabled = true` allows the curated sources in `external.toml` —
the only traffic that leaves the house network (https, listed hosts, fixed URL
templates). Set `[external] wikipedia_contact` to an email or URL: Wikimedia's
API policy asks every client to identify itself, and it is sent **only** in
requests to Wikipedia (no other source gets it; Mowca logs a reminder while it
is empty). Keep it in your private config.toml, not the sample.
Ask "What's in Wikipedia news?" — then "yes" for more, or "more detail about
the <x> news". Check it against live Wikipedia and the LLM with
`python bench/llm/newscheck.py`.

### The weather

`[weather] enabled = true` (needs `[external]`, with `[sources.weather]` on in
`external.toml`); `county` (four days), `region` (the forecast in words, e.g. Munster) and
`station` (the hourly observation, e.g. Cork_Airport; others: Roches_Point, Moore_Park,
SherkinIsland). Ireland only. Met Éireann's data through weather.apis.ie, a GraphQL service: Mowca
sends only the three fixed queries it builds from those checked names. Ask "what's the
weather?", "will it rain tomorrow?", "do I need an umbrella on Monday?".

### The news archive

`[news] enabled = true` (needs `[external]`). Every source with `kind = "news"`
in `external.toml` is read into `~/.mowca/news.db`, which is kept for good — back
it up with the rest of `~/.mowca`. New items are indexed by `[news] index_with`
(`deep` = the Spark; falls back to the voice LLM when `[deep]` is off).

**Adding a source** is configuration: a `[sources.<id>]` table with `kind =
"news"`, its feeds (RSS 2.0 or Atom) as endpoints listed in `feeds`, `spoken`
(how people name it), `region` (cork, ireland, europe, world) and, where feeds
or link sections differ, `feed_regions` / `path_regions`; `feed_names` when people
name a feed ("special reports"); `read_articles = true` (or `"on_request"`: read only when the person asks
for details, never ahead)
only for a free site with an `article` endpoint (the text is taken from the
page's JSON-LD, never from behind a paywall); `min_interval_s` from its
robots.txt. Where robots.txt blocks AI agents that read pages for a person
(`ChatGPT-User`, as RTÉ's does), reading is your choice: RTÉ is `"on_request"`. Check what a feed
looks like first (`curl -s URL | head -c 1500`).

Ask "What's the Cork news?", "any world news?", "anything new on RTÉ?",
"any Munster news?", "what's on this weekend?", "any traffic news?", "was there anything
about bus accidents in Cork in the past few days?", "tell me more about the second
one". Look inside with `sqlite3 ~/.mowca/news.db "select datetime(published,
'unixepoch'), source, scope, importance, title from items order by published desc
limit 20"`.

### Exploring the machines

`[explore] enabled = true` (needs `[house]` and `[tools]`; the investigator also
`[deep]`). Each machine gets Mowca's own read-only account and key first, set up
from the Pi with `deploy/hosts/install.sh HOST` (deploy/hosts/README.md: the
layers, the policy, removal). Ask "how big is the books folder on bigpool?",
"what's in there?", "what's eating nasbox's CPU?", "which machine has the
longest pings?", or something open ("why is gpubox slow?") for the Spark
investigator, which answers at the next pause.

### The LED matrix

`[display] backend = "hub75"` (or `--display hub75`); layout and the status strip:
docs/DISPLAY.md, wiring: docs/WIRING.md. The driver is not on PyPI; build it
into the venv once:

```bash
git clone https://github.com/hzeller/rpi-rgb-led-matrix ~/code/vendor/rpi-rgb-led-matrix
cd ~/code/vendor/rpi-rgb-led-matrix && pip install .     # with the venv active
python bench/matrix/matrixtest.py corners                # then: halves, bars, rows, text, battery
```

Writing on the screen (kanji, Greek, symbols: `glyphs.py`) uses system fonts:
DejaVu (installed) for Latin, Greek and Cyrillic, and GNU Unifont for Japanese,
Chinese and Korean — `sudo apt install fonts-unifont`, which also brings Unifont Upper:
every emoji, drawn in a colour ("show me a dog"). Flags are pictures kept in the repo
(`src/mowca/data/flags`, from flag-icons, MIT); to rebuild them, once:
`pip install -e ".[flags-build]" && python -m mowca.flags build`. In `--text` the same screen is
drawn at the top of the terminal (`[display] text_panel`; it needs 66x24 and 24-bit
colour — in tmux, `set -ga terminal-overrides ",*:Tc"`).

It runs without root (hardware pulsing is then off). This panel needs
`rgb_order = "RBG"`; raise `slowdown` (2–4) on flicker. The fonts come from the
same checkout (`fonts/`).

### Exact calculations and LLM tools

`[calc]` (on by default; `pint` is a regular dependency) computes sums, unit
conversions, world times and dates and hands the LLM the exact result.
`[tools] enabled = true` lets the LLM call those calculations and the house's
live facts itself — it needs a tool-capable LLM (Qwen3-30B-A3B: yes, served
with `--reasoning off`; Dolphin 8B: no). Check the whole path against the live
server with `python bench/llm/toolcheck.py` (which tools were called, the
replies, the timing).

## ALSA prerequisite (`~/.asoundrc`)
The **reSpeaker XVF3800 4-Mic Array** (USB, ALSA card name `Array`) offers a
single format in both directions: **48 kHz, S16_LE, 2 channels** with the
`v2.1.1_48k2ch` firmware (the stock 2.0.6 is
16 kHz only — see *XVF3800 firmware* below). Check with `cat
/proc/asound/Array/stream0`. Pipecat opens mono at 16 kHz (capture) and Kokoro
produces 24 kHz, so both directions go through ALSA plug layers, which convert
whatever rate the board offers — the same file works with either firmware:
```
pcm.!default {
    type asym
    playback.pcm "plughw:CARD=Array,DEV=0"
    capture.pcm "mowca_mic"
}
pcm.mowca_mic {
    type plug
    slave {
        pcm "hw:CARD=Array,DEV=0"
        channels 2
    }
    ttable.0.0 1
}
ctl.!default {
    type hw
    card Array
}
```
- **Capture takes channel 0 only** (`ttable.0.0 1`). Measured on this board,
  channel 0 is the gained, echo-cancelled output — room speech ~12× (≈22 dB)
  louder than on channel 1 — while channel 1 carries Mowca's own voice back:
  with the speaker playing, channel 1 peaked at ~9700 RMS against ~580 on
  channel 0 (one 0.5 s spike as the AEC converges, then 10–25). A plain
  `plughw` 2→1 downmix would mix that echo back in.
- **What channel 0 carries is set by Mowca at every start** (`src/mowca/board.py`,
  `[audio] board_output`, `board_dtsensitive`): the **ASR beam**
  (echo cancelled and beamformed, without the room suppression), not the board's
  default processed output, which cut a voice talking over Mowca from ~2,000 to ~15
  RMS, so barge-in failed. On the ASR beam a voice keeps ~700–3,000 while Mowca's echo
  peaks ~300–900; `interrupt_rms_threshold` 1000 sits between them (600 let Mowca
  interrupt itself). Double-talk 13 (a near-end speech detector) lowered the ASR
  beam's echo further. Needs the udev rule (`sudo bash bench/xvf3800/usb-access.sh`,
  then replug); the board forgets the settings at power-off, so Mowca sets them each
  start and logs `board: Mowca hears the ASR beam, double-talk 13`. Voice enrolment
  (`python -m mowca.voices`) sets them too, to record what the voice loop hears.
- **Playback must stay on the XVF3800**: what it plays is also its AEC
  reference, which is what makes barge-in work.
- **Output buffer:** PortAudio's default for the board is 8 ms, which ALSA makes a
  475-frame (9.9 ms) buffer. Pipecat writes 40 ms at a time, so the event loop had
  ~10 ms to come back with the next chunk, and when it was late the speaker ran dry
  mid-word. Mowca opens it with 20 ms periods
  (`OUT_PERIOD_S`; a 40 ms buffer), which rides out 20–40 ms of lateness (38 ms in a
  silent test; an 8 ms buffer failed at 12–18 ms), for ~30 ms more before speech starts. A dry speaker in speech is
  logged: `audio out: the speaker ran dry N time(s) in speech`.
- **The voice's resampler is never cleared for a pause** (`music.RateUnifier`):
  Pipecat's stream resampler drops what its filter holds after 0.2 s without audio, and
  Chatterbox streams a sentence in pieces ~0.27 s apart — 16–26 ms cut out of a word at
  each and spliced, heard as pops and cracks (Kokoro sends whole sentences, so is
  unaffected). The held tail goes out at `TTSStoppedFrame` and is dropped on an interruption.
  The whole hunt: `deploy/chatterbox/README.md`, *The pops that were left*.
- **What the speaker was given** (`mowca/playback.py`): with music configured the
  speaker never runs dry — Pipecat writes the mixer's chunk over silence when no speech
  is queued — so every chunk written is watched instead. Each speech run ends with one
  line, `audio out: 8.3 s played, clean`, or a warning naming each **cut** (silence
  right after sound) and **jump** (a step between chunks) with its time into the run.
  `--record-out DIR` keeps each run as a WAV, exactly as played.
- **Output level:** the XVF3800 has its own playback attenuators (`PCM`,0
  and `PCM`,1, default −20…−23 dB), ahead of the amp. Set both to 0 dB so the
  amp knob is the one volume control, then persist it across reboots:
  ```bash
  amixer -c Array sset 'PCM',0 60 && amixer -c Array sset 'PCM',1 60
  sudo alsactl store
  ```
- **Keep PipeWire off the XVF3800.** On Raspberry Pi OS the user session runs
  PipeWire + WirePlumber, and WirePlumber applies its default sink volume
  (0.40 cubic ≈ −23 dB) to `PCM`,0 at every login — silently undoing the
  stored 0 dB and making Mowca quiet (`PCM`,1 is left alone, which makes it
  easy to miss). Mowca uses the card directly through ALSA, so disable it in
  WirePlumber with `~/.config/wireplumber/wireplumber.conf.d/51-mowca-xvf3800.conf`:
  ```
  monitor.alsa.rules = [
    {
      matches = [ { api.alsa.card.name = "reSpeaker XVF3800 4-Mic Array" } ]
      actions = { update-props = { device.disabled = true } }
    }
  ]
  ```
  then `systemctl --user restart wireplumber`. Check: `wpctl status` no longer
  lists the reSpeaker, and `amixer -c Array` shows both `PCM` controls at
  0 dB after a restart. This also stops PipeWire from ever holding the device
  open while Mowca needs it.
- Use the card **name** (`Array`), not the number — ALSA card numbers are not
  stable across reboots.
- Check: `arecord -D default -c 1 -r 16000 -f S16_LE -d 3 t.wav && aplay t.wav`.
- **XVF3800 firmware.** Installed: `v2.1.1_48k2ch` (48 kHz, 2 ch; USB
  bcdDevice `0211`), for full-band playback (music) — the
  stock 2.0.6 plays 16 kHz only, nothing above 8 kHz. Seeed's issue #39
  reports clicks in this build's processed capture; **on the tested board there were
  none** (quiet, music, speech, speech over music), echo
  cancellation is as good or better, and Whisper transcribes exactly. The
  test scripts, results, firmware images (kept in
  `~/.local/share/mowca/xvf3800-firmware/`), flashing and rollback
  (`sudo dfu-util -R -e -a 1 -D <image>`) are in **bench/xvf3800/README.md** —
  re-run `bench/xvf3800/xvftest.py` after any firmware change.
  PortAudio prints a screen of `ALSA lib … Unknown PCM` and JACK lines when it
  probes devices at startup; they are harmless.

## config.toml
Copy `config.sample.toml` → `config.toml` (gitignored; `$MOWCA_CONFIG` can
point elsewhere).

**Stacking config files.** `--config` is repeatable; later files override
earlier ones key by key (tables merge, values replace). So an alternative
backend is a small overlay rather than a second full copy — e.g. a gitignored
`config.macbox.toml` holding only `[stt] base_url` and `[tts] base_url`:

```bash
python -m mowca                                                     # config.toml as is
python -m mowca --config config.toml --config config.macbox.toml # speaches moved
```

`config.*.toml` is gitignored (except the sample). The startup log line
`stages: stt … | llm … | tts …` shows which servers a run actually uses. Point each model stage at its server: `[stt]`, `[llm]` and
`[tts]` each take their own `base_url`. Language handling (`[stt]
auto_language`, off = one fixed `[stt] language`, English by default) and TTS engine/voice choice
(`[tts] engine`, `[tts.<engine>]`) are covered in docs/VOICES.md.
**Leave `input_device_index` unset and set no output device**: both must stay
on the ALSA default above, or the channel selection and format conversion are
bypassed. `interrupt_rms_threshold` is 1000 on the ASR beam (see *What channel 0
carries*, above). For reference, on the board's default processed output: quiet room
~80–150 RMS, nearby conversation 700–6000, Mowca's own voice through the speaker ≤ ~580
(only while the AEC converges, then 10–25).

## Pipecat specifics

The orchestrator is pinned to `pipecat-ai==1.11.*` in `pyproject.toml`, so
bench numbers are not moved by an incidental `pip install`. All of the below
was re-checked against 1.11.
- **Context:** `OpenAILLMContext` was removed upstream; use `LLMContext` +
  `LLMContextAggregatorPair` (`llm_response_universal`).
- **VAD placement (critical):** `vad_analyzer` goes in
  `LLMUserAggregatorParams(vad_analyzer=...)`, **not** on the transport —
  transport placement silently breaks turn detection.
- **Settings, not constructor args:** services take
  `settings=<Service>.Settings(model=..., voice=..., language=...)`; the old
  `model=`/`voice=` arguments are deprecated in 1.11 and go away in 2.0.
- **STT language default:** `OpenAISTTService` sends `language` on every
  request and defaults to English — it cannot auto-detect. Mowca's
  `AutoLanguageSTTService` (`speech.py`) omits it when `auto_language` is on.
- **TTS voice validation bypass:** `OpenAITTSService` rejects non-OpenAI voice
  names; every configured voice is registered at import in `pipeline.py`
  (`VALID_VOICES[...] = ...`).
- **No idle timeout:** `PipelineTask` by default cancels the pipeline — and
  exits the program — after 300 s with no speech, transcription or bot-speaking
  frames (`Idle pipeline detected, cancelling pipeline worker...`). That suits
  per-call bots, not an appliance in an often empty room, so Mowca passes
  `idle_timeout_secs=None` and runs until stopped.
- **Echo filtering:** `MicGateProcessor` passes human barge-in above
  `interrupt_rms_threshold`, or a steady voice (`barge_in_steady_frames` frames over
  `barge_in_steady_rms` within 0.3 s), while the bot speaks, and drops quieter residual echo
  that survived the ReSpeaker hardware AEC. To disable barge-in entirely:
  `allow_interruptions=False` + remove the gate.
- **Flags = config keys.** Every voice-loop setting in `config.toml` also
  has a flag that overrides it for one run — e.g. `--interrupt-rms 1200`,
  `--vad-stop-secs 0.4`, `--volume 7`, `--personality FILE`, `--display
  console`, `--language pl`, `--tts MODEL`, `--voice pl=darkman` — plus
  `--config FILE`, `--list-models [installed|all]` and `--install-model` /
  `--remove-model MODEL` (speaches downloads). `python -m mowca -h`
  lists each flag with the config key it overrides and its current value
  ("Now: …", from the config in use, `--config` included); the startup log prints the
  audio/VAD/speech values in effect. Parity is enforced by
  `tests/test_options.py`.

## Warm-up notes
- First TTS call after speaches start is slow (~2 s model load); warm it at
  startup for snappiness.
- AEC works notably better after a few exchanges — first turns may self-
  interrupt more; re-check `interrupt_rms_threshold` (loud rooms may want it higher).
- VAD params were tuned indoors; any placement change needs re-tuning.
