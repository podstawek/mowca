# Setting up and running Mowca

Mowca is a client on a Raspberry Pi 5 that talks to model servers on the LAN. Every
model stage is an OpenAI-compatible HTTP endpoint, so *where* each one runs is only a
`base_url` in `config.toml`.

**The minimum:** the Pi (with a microphone array and a speaker), plus one machine with
a GPU running **speaches** (Whisper speech-to-text and Kokoro/Piper speech) and
**llama-server** (the LLM). Everything else is optional and off by default.

Pi hardware, wiring and OS setup (ALSA, the LED matrix, sensors, sudoers): docs/CLIENT.md,
docs/WIRING.md, BOM.md.

## The example setup

The docs and `config.sample.toml` use these names and addresses. Replace them with yours.

| Machine (example name, address) | Part | Port | Needed? |
|---|---|---|---|
| **gpubox** — a Linux PC with an RTX 4090, 192.168.1.10 | llama-server — the voice LLM, Qwen3-30B-A3B-Instruct-2507 | 8091 | yes |
| | speaches (Docker) — Whisper STT, Kokoro/Piper TTS | 8000 | yes |
| | mosquitto — an MQTT broker for scheduled jobs' reports (`[lan_jobs]`) | 1883 | optional |
| | kiwix-serve (Docker) — a local copy of Wikipedia (`[encyclopedia]`) | 8181 | optional |
| | the music folder, decoded over SSH with ffmpeg (`[music]`) | — | optional |
| **the Spark** — an NVIDIA DGX Spark, 192.168.1.30 | llama-server — a bigger LLM for deep answers, investigations, news indexing | 8001 | optional (`[deep]`) |
| **macbox** — an Apple Silicon Mac, 192.168.1.20 | Chatterbox Turbo (MLX) — a voice that laughs and sighs (`--tts chatterbox`) | 8004 | optional |
| | VOICEVOX Engine — Japanese in a Japanese voice (`[voicevox]`) | 50021 | optional |
| | Chatterbox Multilingual, Bielik 11B (translator), MLX speech-to-text — Polish (`--language pl`) | 8005–8007 | optional, experimental |
| | speaches on the CPU — a stand-in when the GPU server is off | 8000 | optional |
| **the Pi** | the voice loop, `python -m mowca` | — | yes |
| | the battery daemon (`mowca-battery`) | — | with the battery hardware |

**Order:** the LLM and speaches first (Mowca needs both to hear and to speak), the other
servers when their features are on, then the voice loop. It checks each backend at
startup and says in its log what it found.

---

## The GPU server

### llama-server (the voice LLM)

```bash
cd ~/repos/llama.cpp/build/bin
./llama-server -m ~/models/Qwen3-30B-A3B-Instruct-2507-UD-Q4_K_XL.gguf -ngl 99 \
  -c 32768 -ctk q8_0 -ctv q8_0 \
  --host 0.0.0.0 --port 8091 --flash-attn on --cont-batching \
  --reasoning off --reasoning-format deepseek
```

- `-c 32768 -ctk q8_0 -ctv q8_0`: a 32k-token window with an 8-bit cache, ~1.6 GB of
  cache and 18.9 GB in all. Its 4 slots share that cache. Mowca keeps 2,048 tokens free
  for its side requests and uses 30,720 (`history: a 30720-token window …` in its
  startup log).
- `--reasoning off`: no thinking. The first word matters more than depth here; deep
  questions go to the Spark.
- Check: `curl -s http://192.168.1.10:8091/props | jq '.default_generation_settings.n_ctx, .total_slots'`
  → 32768, 4.

Any OpenAI-compatible chat server with tool calling works; the model is
`[llm] model` / `--llm-model`. Model benchmarks: bench/llm/.

### speaches (Whisper, Kokoro, Piper)

```bash
docker run -d --name speaches --gpus all -p 8000:8000 \
  -v hf-cache:/home/ubuntu/.cache/huggingface \
  -e WHISPER__TTL=-1 -e WHISPER__INFERENCE_DEVICE=cuda \
  -e LD_LIBRARY_PATH=/usr/lib/x86_64-linux-gnu:/usr/local/nvidia/lib:/usr/local/nvidia/lib64 \
  ghcr.io/speaches-ai/speaches:latest-cuda
sh deploy/speaches/fix-provider-order.sh      # on the GPU server, once per new container
```

- `LD_LIBRARY_PATH` puts the host driver's directories first; without it Whisper can
  fall back to the CPU silently (docs/LATENCY.md).
- **The patch** (`deploy/speaches/fix-provider-order.sh`) does two things:
  - It puts CUDA first for Kokoro and Piper. speaches 0.1.0 picks CPU or GPU at random on
    each start, because its provider list is a Python set. Piper takes ~0.15 s a sentence
    on the GPU and ~0.4 s on the CPU.
  - It unloads Piper voices after 30 minutes unused. Each takes ~0.5 GB of GPU memory, and
    enough of them leave Whisper no room. Whisper and Kokoro stay loaded.

  The patch survives `docker restart` and reboots. Re-run it after the container is
  re-created or the image updated.
- Models load on the first request, not at start: `nvidia-smi` shows speaches only after
  it has been used (Whisper ~2.2 GB, with Kokoro ~3.2 GB).
- **GPU budget (24.5 GB):** llama-server 19.0 (32k cache), desktop ~0.4, Whisper 2.2,
  Kokoro 0.9, each Piper voice in use ~0.5 — about 2.4 GB spare with one voice. When it
  fills, STT answers HTTP 500: `nvidia-smi` to see who holds it, then
  `docker restart speaches`.
- Voices and models: `python -m mowca --list-models` (on the Pi); install one with
  `python -m mowca --install-model piper-en_US-bryce-medium`.

### Optional on the same machine

- **mosquitto** for scheduled jobs (`[lan_jobs]`). Each job's wrapper publishes retained
  JSON to `home/jobs/<source>/<job>/status` (and `…/report`); the format is in
  `src/mowca/lan_jobs.py`. Mowca's broker login: docs/CLIENT.md.
- **kiwix-serve** for a local Wikipedia (`[encyclopedia]`; deploy/kiwix/README.md).
  Without it Mowca reads Wikipedia online.
- **Music** (`[music]`): a folder of MP3s on any machine Mowca can reach over SSH, with
  ffmpeg there; deploy/hotcache/ keeps a copy on a disk that does not sleep.

---

## The Spark (deep answers)

Any slower, stronger OpenAI-compatible LLM server will do; the examples use a DGX Spark:

```bash
cd ~/repos/llama.cpp/build/bin
./llama-server --model ~/models/Qwen3.8-Flash-Next-UD-IQ4_XS-00001-of-00003.gguf \
  --host 0.0.0.0 --port 8001 --ctx-size 131072 --cache-type-k q8_0 --cache-type-v q8_0 \
  -ngl 99 -fa on --temp 1.0 --top-p 1.0 --top-k 20 --min-p 0.00 \
  --alias Qwen3.8-Flash-Next --reasoning on
```

It is used by deep answers ("think it through"), investigations of the machines,
background research, summaries of what was heard and the news indexer.
Check: `curl -s http://192.168.1.30:8001/health`. Turn it on with `[deep] enabled`.

---

## The Mac (optional voices)

Each server is a launchd user agent, started at login and kept running (`KeepAlive`).
The plists are in deploy/; in them, replace `/Users/you` with your home folder. Logs go
to `~/Library/Logs/<name>.{out,err}.log`. Restart one with
`launchctl kickstart -k gui/$(id -u)/com.user.<name>`.

| Agent | Port | What | Install |
|---|---|---|---|
| `com.user.chatterbox` | 8004 | Chatterbox Turbo: the voice that laughs and sighs; first audio ~0.2 s | deploy/chatterbox/README.md |
| `com.user.voicevox` | 50021 | VOICEVOX Engine: Japanese said in a Japanese voice | deploy/voicevox/README.md |
| `com.user.speaches` | 8000 | speaches on the CPU, a stand-in: `--config config.toml --config config.mac.toml` (STT ~1.7–2 s, Kokoro ~1 s) | — |
| `com.user.chatterbox-multilingual` | 8005 | Polish (and 22 other languages) in Mowca's own voice; first audio ~1.3 s | deploy/chatterbox/README.md |
| `com.user.bielik` | 8006 | Bielik 11B: under `--language pl`, the LLM's English said in Polish | deploy/bielik/README.md |
| `com.user.mlx-stt` | 8007 | Whisper and Parakeet on MLX, to compare for Polish | deploy/stt/README.md |

```bash
curl -s http://192.168.1.20:8004/health
curl -s http://192.168.1.20:50021/version
```

Polish (`--language pl`) is experimental. Without Bielik, Mowca falls back to the LLM's
own Polish.

---

## The Pi

### Install

```bash
sudo apt install portaudio19-dev
git clone <this repo> ~/mowca && cd ~/mowca
python3 -m venv venv && source venv/bin/activate
pip install -e ".[dev]"            # extras: battery, presence, voices, lan-jobs, inventory, doa
cp config.sample.toml config.toml  # then edit: the servers' addresses, the audio device, what is on
```

`config.toml` is git-ignored. Each setting in it is also a flag for one run
(`python -m mowca --help` shows every setting, its current value and worked examples).
The other files to adapt to your house:

| File | What to change |
|---|---|
| `config.toml` | the servers' addresses; the features you want on |
| `tools.toml` | your machines and the read-only commands Mowca may run on them (`[house]`) |
| `external.toml` | the outside sources Mowca may reach: news feeds, weather, dictionaries |
| `self.toml` | what Mowca says about itself; `[machines]` names your servers |
| `personas/mowca.txt` | the character (or `--personality FILE`) |

The LED matrix driver (`rpi-rgb-led-matrix`) is built from source: docs/CLIENT.md.

### Run

```bash
cd ~/mowca && source venv/bin/activate
python -m mowca                                   # everything from config.toml
python -m mowca --tts piper-en_GB-cori-high --volume 6   # e.g. another voice, quieter
python -m mowca --text --display terminal         # typed, no audio; the matrix drawn in the terminal
```

**Text mode** (`--text`) is the same loop with the voice parts left out: no microphone,
STT, TTS, VAD or presence sensor. Typed lines go in where transcriptions would, and
everything else runs as usual. `/arrive` and `/leave` stand in for the presence sensor;
`/quit` or Ctrl-D stops it. Its log is `~/.mowca/logs/text.log`. Input can be piped for
scripted checks: `printf 'how is your battery?\n' | python -m mowca --text`.

**As a service:** `deploy/mowca.service` (installing it: docs/CLIENT.md), then
`systemctl --user start|stop|restart|status mowca`. Stop it before running one by hand:
only one can hold the microphones, the screen and the sensor. By voice: "Mowca, please
shut down now", "Mowca, please reboot now", "clear context", "voice louder".

**The battery daemon** (with the LTC2944 gauge; docs/CLIENT.md):

```bash
systemctl --user status mowca-battery
python -m mowca.battery status      # --json for everything; `simulate` needs no hardware
```

### Check the startup log

`~/.mowca/logs/voice.log` (DEBUG, rotated at 20 MB, 5 kept). Lines worth looking for:

- `stages: stt … | llm … | tts …` — which server each stage uses;
- `history: a 30720-token window, … fixed …` — llama-server's window, as above;
- `voices: … enrolled: Alex, Sam` — speaker recognition (`python -m mowca.voices enroll NAME`);
- `deep: Qwen3.8-Flash-Next at http://192.168.1.30:8001/v1` — the Spark;
- `memory: N fact(s) kept (M in the prompt) — ~/.mowca/memory.db` — remembered facts;
- `encyclopedia: the house's copy — …; Wikipedia online as fallback` — kiwix-serve
  (`not reachable` means it is not running);
- `voicevox: … at http://192.168.1.20:50021, …` — the Japanese voice;
- `music: on — N tracks indexed from …` — music while idle;
- `board: Mowca hears the ASR beam, double-talk 13` — the XVF3800 set for barge-in
  (`board: not set — …` means no USB access: `sudo bash bench/xvf3800/usb-access.sh`,
  then replug the board).

### Watch it work, turn by turn

`python -m mowca.watch` reads the log and draws each turn as it happens, in the status
strip's colours:
- the voice heard (violet HEAR) and what Whisper made of it (blue STT);
- whether it was said to Mowca (ADDR);
- what the rules added (orange RULES), and what went to the LLM with its notes (teal LLM);
- the tool calls and their results (orange TOOL);
- every sentence given to the voice (white TTS), the timings, and the end (green DONE).

The Spark's work (yellow SPARK) and every fetch beyond the LAN (red NET) come in between;
warnings and errors are always shown, in red. Overheard talk is one dim line each. It only
reads the log, so it never touches the running Mowca.

```bash
python -m mowca.watch                    # live, from now — Ctrl-C to stop
python -m mowca.watch --since 10m        # the last ten minutes, then live (also 2h, 16:00)
python -m mowca.watch --since 16:00 --no-follow | less -R   # look back, page through
python -m mowca.watch -v                 # every rule's timing, whole notes, routine work too
python -m mowca.watch -q                 # turns only: no background work between them
python -m mowca.watch --file ~/.mowca/logs/text.log      # a text-mode session
```

### Is it still fast?

```bash
python -m mowca.latency bench       # rules, LLM, TTS, STT against their gates
python -m mowca.latency report      # from real conversations in the voice log
```

Gates: rules ≤ 20 ms, LLM first token ≤ 850 ms, TTS first byte ≤ 300 ms, STT first
byte ≤ 280 ms (docs/LATENCY.md).

---

## Read-only access to your machines (optional)

For "how full is the NAS?" and open questions about the machines (`[house]`,
`[explore]`), Mowca runs only allow-listed, read-only commands through its own account on
each machine. Setting that up: deploy/hosts/README.md.
