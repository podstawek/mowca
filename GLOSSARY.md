# Glossary

## Voice pipeline

- **STT — Speech-To-Text.** Converts spoken audio into text. Here: faster-whisper large-v3 tier served by speaches on the 4090. Told `language: "en"` by default; with `[stt] auto_language = true` Whisper detects the language per utterance, restricted to the `[stt] languages` allow-list (docs/VOICES.md).
- **TTS — Text-To-Speech.** Converts the LLM's text reply into spoken audio. Here: Kokoro (82M, voice `bm_george`) via speaches on gpubox, the sample config's default; Chatterbox Turbo (voice `emma`) on macbox :8004, the example setup's choice; Piper voices (22.05 kHz, incl. Polish) also via speaches; Magpie-TTS 357M evaluated on its own server. Each engine is a `[tts.<engine>]` config table on an OpenAI-compatible speech endpoint, selected by `[tts] engine`.
- **LLM — Large Language Model.** Generates the assistant's replies. Here: Qwen3-30B-A3B-Instruct-2507 (MoE, ~3B active of 30B; tool calling) via llama-server; deep questions go to the DGX Spark (Qwen3.8-Flash-Next). Timings: bench/llm/RESULTS.md.
- **VAD — Voice Activity Detection.** Decides whether incoming audio contains human speech at all (vs. silence/noise). Here: Silero VAD, running locally on the Pi.
- **Smart Turn — Semantic end-of-turn model** (Pipecat, "Smart Turn v3.2"). Unlike VAD it decides when an *utterance is finished*, tolerating mid-sentence pauses. Runs locally on the Pi, asked at each VAD pause; Mowca's default end-of-turn detector (`[turn] detector`, alternative: `silence`).
- **Voiceprint (speaker embedding).** A short vector (192 numbers, NeMo TitaNet-small) that sounds-alike voices share. Mowca makes one from each turn on the Pi and compares it (cosine similarity, `[voices] threshold`) with the enrolled ones in `~/.mowca/voices/` to put `voice: <name>` in the time stamp — a guess, never proof of identity (mowca/voices.py).
- **AEC — Acoustic Echo Cancellation.** Removes the box's own voice from what the microphone picks up so the bot doesn't respond to itself. Done in hardware by the ReSpeaker mic array; this is what makes barge-in possible with the mic next to the speaker.
- **Barge-in.** A human interrupting the bot while it's speaking. Requires AEC plus the volume gate in `MicGateProcessor`.
- **RMS — Root Mean Square.** Average audio loudness over a chunk of samples; the gate compares each mic frame's RMS against `interrupt_rms_threshold` (16-bit PCM scale, 0–32767).
- **TTFB — Time To First Byte.** Latency until the *first* chunk of a streamed response (the key responsiveness metric per stage); measured figures per stage in docs/LATENCY.md.
- **PCM — Pulse-Code Modulation.** Raw uncompressed audio; 16-bit PCM = integers −32768…32767.
- **MoE — Mixture of Experts.** LLM architecture where only a few "expert" sub-networks fire per token: Qwen3-30B-A3B ≈ 3B active params → 30B quality at small-model speed.
- **Quantization (GGUF Q4_K_XL, q8_0 cache).** Weights stored in ~4 bits (Unsloth's UD-Q4_K_XL mix for Qwen3-30B-A3B and Qwen3.8-Flash-Next's UD-IQ4_XS), the KV cache in 8: the 30B model and its 32k window fit in ~19 GB of the 4090.

- **Context note.** A bracketed line appended to the person's message before it reaches the LLM — the time stamp, the job digest, the machines' readings, the battery line, a deep-answer acknowledgement (`mowca/inject.py`). Appended, never rewritten, so the prefix cache holds; never added to Mowca's own prompts.
- **External source.** A curated source outside the house network, listed in `external.toml` (hosts, fixed URL templates); the only traffic that leaves the LAN (`mowca/external.py`). First: English Wikipedia (news headlines and article leads).
- **Prefix cache.** llama.cpp reuses its work for everything up to the first changed token of a request; identical history costs ~0 ms, each 100 new tokens ~14 ms. Why volatile facts go at the end of the newest message, never into the system prompt.
- **Rule (context injector).** Code that recognises a clear question before the LLM runs and adds the exact answer as a context note (`inject.ContextInjector`): calculations, readings, jobs, news, exploring, corrections. Rules first; LLM tools for what they miss.
- **Tool call.** The LLM asking for one of Mowca's fixed functions (`tools.py`) with arguments, and answering from the result — never a shell or a command it composes.
- **mowca-exec.** The checker on each machine that Mowca's own SSH key is forced through: one allowed, read-only program per request, paths inside the policy (deploy/hosts/README.md).
- **Investigator.** Qwen on the DGX Spark answering an open question about the machines by running checked commands through mowca-exec — and, with `[deep] web`, searching the web for what the machines can't tell; the answer comes at the next pause.
- **Recorded moment (time mark).** "Record this moment": the exact time kept for a week in `~/.mowca/time-marks.json`, for "how long since…".
- **News archive.** `~/.mowca/news.db`: every item ever read from the news sources in `external.toml` (in the example config CorkBeo, RTÉ, …), kept for good with full-text search; detail fades with age (summary 7 days, gist 30 days) but headline, places, topics, dates and link stay. Each item knows when it was *reported* and when the thing itself *happened or happens* (the event date).
- **Region (news).** Where a story belongs: cork, ireland, europe or world — from its feed (`feed_regions`) or the section of its link (`path_regions`, CorkBeo). "Cork news" also takes items naming Cork among their places.
- **Topics (news).** Everyday words the indexer adds to an item ("road accident, crash" for "bus hits pedestrian"), so a question in other words still finds it.
- **abair.ie.** Trinity College Dublin's Irish speech synthesis: Mowca's only voice for Irish (Neasa, Munster), asked over the curated external list; the Irish text in, audio out (`irish.py`).
- **VOICEVOX.** A free Japanese speech engine (open source, voices by many studios, pitch accent from OpenJTalk's dictionary), run on macbox on the LAN: Mowca's voice for Japanese (`voicevox.py`; deploy/voicevox/README.md). Each voice asks for a credit: "VOICEVOX:冥鳴ひまり".
- **OpenJTalk.** The Japanese text analyser inside VOICEVOX: kanji to readings and pitch accent. Its reading of a word in JMdict is checked against the dictionary's (生: sei → nama).
- **Gazetteer.** `data/ie-places.tsv`: 21k places in Ireland from GeoNames with their other names — coordinates for the weather anywhere by name, and each place's Irish name on record (`places.py`).
- **Key words (news).** The two or three words in `[[…]]` the LLM puts before each headline when it reads a list: shown on the matrix while that line is said, never read out (`pacer.py`).
- **Cut-off reply.** A reply talked over or cut by a noise: Pipecat keeps only what it had logged as spoken, often nothing; Mowca puts what was heard back into the conversation, so the question doesn't look unanswered (`replies.py`).
- **Remembered fact.** Something a person asked Mowca to remember ("Sam is Alex's son"), asked back before it is kept, owned by its teller (by voice); pinned facts are in the system prompt, the rest come up with their subject (`memory.py`, `~/.mowca/memory.db`).
- **Web research (deep answers).** The Spark's own `search_web` (DuckDuckGo) and `fetch_url` tools inside a deep answer, used when it judges a question may have changed since it was trained; pages from the public Internet only, never the LAN (`web.py`).
- **Announcer.** The voice loop's task (`announce.py`) that tells things unprompted — LAN job and house problems, battery warnings, deep answers — at the next pause (3 s of silence) or with the arrival greeting; one item per pause.

## Presence / display / power

- **ToF — Time of Flight.** Distance by timing light's round trip. The presence sensor is a **VL53L1X** (I2C 0x29, 16-bit registers) — boards are often silkscreened `VL53L0/1X` because ST made the L0X and L1X pin-to-pin compatible, so one PCB takes either die. Specified to 4 m, but that is a dark-room, high-reflectance figure; against clothing in a lit room expect ~2–2.5 m through a narrow cone.
- **mmWave — millimetre-wave radar** (HLK-LD2410C, 24 GHz): detects presence/motion through a box wall over a wider area than ToF; an optional addition behind the same `PresenceSensor` interface.
- **HUB75 —** parallel interface standard for large LED matrices (the 64×32 RGB panel); on the Pi driven by `rpi-rgb-led-matrix` using timed PWM.
- **Status strip —** the matrix's bottom two rows: one bar per stage of a turn (VAD, STT, LLM, rules/tool calls, DGX, outside LAN, TTS, done), flashing while it works (docs/DISPLAY.md).
- **Live indicator —** a strip bar (DGX, outside LAN) that flashes whenever that work runs, with or without a turn.
- **Short answer (key point) —** what the matrix shows after each answer: the key point of what is being talked about — a number only when one was asked for, else the thing itself ("LiFePO4 battery", "Good run"); drawn as pixels when the fonts lack it (kanji) (`screen.py`).
- **Flag pictures —** 271 flags at 40×30 in their own colours, kept in the repo (`data/flags`, from flag-icons) — no font draws a flag (`flags.py`).
- **Terminal panel —** the matrix's 64×32 screen drawn at the top of the terminal in `--text`, two pixels per character, the chat scrolling below (`display.TerminalDisplay`; the picture is painted once in `panel.py`).
- **End of turn → first sound —** the delay a person feels: from Mowca deciding the person has finished to its first sound; `python -m mowca.latency report` (median 387 ms measured; docs/LATENCY.md).
- **BMS — Battery Management System.** Protects the battery (over-charge / over-discharge / short / temperature). Here: the *built-in, protection-only* BMS of the Eco-Worthy pack — **8A continuous**, no telemetry; measurement is external.
- **LiFePO4 — Lithium Iron Phosphate.** Deep-cycle-safe battery chemistry; 4S = nominal 12.8V, charged CC/CV at 14.6V, compatible with the 12V amp rail. The ~11.9V floor is the discharge knee, not an amplifier limit.
- **SoC — State of Charge.** Battery percentage. Not readable from voltage on LiFePO4 (flat curve) — computed by coulomb counting, re-anchored at known-full and known-empty points (see *anchor*).
- **Coulomb counting —** tracking net charge flow: integral of current over time against a capacity estimate. Drifts; needs periodic **anchors** to a known state. The LTC2944 does the integration in silicon (ACR register), so blind windows can be filled from hardware.
- **Charge gauge (coulomb counter) —** the LTC2944 gas gauge on a CJMCU-294 module (I2C, fixed 0x64 — shared with the LTC2941/42/43, so `i2cdetect` does not identify the chip) with an external 0.005Ω 4-terminal Kelvin shunt (the module's onboard 0.05Ω is removed); its hardware integrator keeps counting Ah while the Pi is off, feeding `mowca/battery.py`.
- **Top anchor —** automatic SoC resync to 100% when the charger's CC-CV **taper** is observed: either the current tapers to ≤ C/10 = 0.8A at ≥ 14.2V and the charger then **switches off** within 3 min (terminating chargers, like this one), or a sustained taper < C/20 = 0.4A for ~15 min (trickling chargers) — the moment a real charger stops demanding current from a full pack.
- **Bottom anchor —** resync to ~0% when the pack sags to the cutoff threshold (~11.9V) under load.
- **OCV — Open-Circuit Voltage.** Battery voltage at rest (no current). On LiFePO4 only useful near the extremes (rest > ~13.4V ⇒ near-full, < ~12.0V ⇒ near-empty), used as a stale-estimate sanity check between anchors.

## Audio / OS / hardware

- **ALSA — Advanced Linux Sound Architecture.** Linux's audio subsystem; `~/.asoundrc` routes the default device through `plug` layers so the XVF3800's single format (48 kHz stereo with the installed firmware; 16 kHz on stock) is converted and only its processed channel 0 is captured (docs/CLIENT.md).
- **S16_LE.** Signed 16-bit little-endian PCM — the only sample format the reSpeaker XVF3800 offers (48 kHz, 2 channels with firmware `v2.1.1_48k2ch`; 16 kHz on the stock firmware).
- **UAC — USB Audio Class.** The reSpeaker XVF3800 is a USB audio class device (ALSA card name `Array`).
- **GPIO — General-Purpose Input/Output.** The Pi's programmable pins: HUB75 data/address lines, I2C (BCM 2/3) for the LTC2944 charge gauge and the ToF sensor.
- **BCM — Broadcom pin numbering** (vs physical header numbers).
- **I2C — Inter-Integrated Circuit.** Two-wire sensor bus (LTC2944 gauge at 0x64, VL53L1X ToF at 0x29 — no address clash on the shared bus).
- **UART — serial UART** — link for an optional mmWave module; the battery BMS is protection-only and adds no link.

## Backend / GPU

The machine names are the example setup's; substitute your own hosts and addresses in `config.toml`.

- **GPU server (gpubox in the examples).** An RTX 4090 machine (192.168.1.10): speaches STT/TTS (:8000), llama-server (:8091), the MQTT broker, kiwix-serve (:8181), the nightly jobs.
- **Mac (macbox in the examples).** An M3 Max (192.168.1.20): Chatterbox Turbo (:8004), the VOICEVOX Engine (:50021), the optional Bielik translator (:8006), each a launchd agent (SETUP.md).
- **Deep-answer LLM server (the Spark in the examples).** An NVIDIA DGX Spark (192.168.1.30, :8001): the slower, stronger LLM, Qwen3.8-Flash-Next, 131k context; answers "think it through" questions in the background (`mowca/deep.py`).
- **MQTT.** Lightweight publish/subscribe messaging; mosquitto on gpubox carries the jobs' retained status/report topics (`home/jobs/…`) that Mowca reads (`mowca/lan_jobs.py`).

- **CUDA —** NVIDIA's GPU compute platform: STT, the voice LLM and Kokoro/Piper run on the 4090 through it. The rest run elsewhere: the Spark's LLM (its own GPU), Chatterbox, VOICEVOX and Bielik on the Mac (MLX), and Silero VAD, Smart Turn and the voiceprints on the Pi's CPU.
- **VRAM — Video RAM.** 24.5 GB on the 4090, shared: llama-server 19.0 (Qwen3-30B-A3B with the 32k q8_0 cache), Whisper 2.2, Kokoro 0.9, each Piper voice in use ~0.5, the desktop ~0.4 — about 2.4 GB spare with one voice (SETUP.md). When it fills, STT answers HTTP 500.
- **GGUF —** llama.cpp's model file format (`.gguf`).
- **NeMo / GGUF (Magpie)** — Magpie-TTS ships as an NeMo model; community GGUF builds run it via magpie.cpp.
- **fp16 / float16 —** half-precision floats: ~half the memory, big GPU speedup vs fp32.
- **OpenAI-compatible API.** speaches and llama-server expose OpenAI's HTTP endpoints (`/v1/audio/transcriptions`, `/v1/chat/completions`, `/v1/audio/speech`), so standard OpenAI client code (pipecat's OpenAI services) works against them.
- **speaches —** open-source OpenAI-compatible STT/TTS server (Docker) running the whisper models and the Kokoro and Piper TTS families (not Magpie).
- **llama-server —** llama.cpp's HTTP server, exposing the GGUF LLM.
- **Stage placement —** where each model stage runs, set by its own `base_url` in `config.toml` (`[stt]`, `[llm]`, `[tts]`). Every stage is an OpenAI-compatible endpoint, so a URL is all that decides it: the GPU server, another host, or `localhost` on the Pi.
