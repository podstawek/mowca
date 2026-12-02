# Chatterbox Turbo on macbox: a voice that laughs

An optional TTS engine for Mowca. It is [Chatterbox Turbo](https://huggingface.co/ResembleAI/chatterbox-turbo):
- by Resemble AI, MIT licence, 350M parameters, English only;
- run with MLX on macbox's M3 Max (the example Mac, 192.168.1.20 — use your own);
- behind a small OpenAI-style server.

It makes the sounds the text asks for: `[laugh]`, `[chuckle]`, `[sigh]`, `[clear throat]`,
`[cough]`, `[gasp]`. Kokoro on the 4090 stays the default.

```sh
python -m mowca --tts chatterbox                       # this voice, with its sounds
python -m mowca --tts chatterbox --tts-sounds none     # the voice, no sounds
python -m mowca                                        # Kokoro, the default
```

**What Mowca does with it** (`[tts.chatterbox]` in config.toml):
- **When it is the main voice**, the system prompt lists its `sounds` and asks for at most
  one in a reply, where a person would make it (`speech.sounds_instruction`).
- **Every other voice** (Kokoro, Piper) gets the text with the tags taken out
  (`speech.sound_filter`), so it never reads "chuckle" aloud.
- **The screen's summary** never sees them.
- **How often** is `sounds_rate`, held by `sounds.Governor` (docs/VOICES.md).

## Why macbox

The 4090 has ~2.6 GB free (Qwen3-30B 19 GB, speaches 2.7 GB). A second model
there would compete with the LLM and Whisper. On macbox it costs nothing on the
voice path but its own speech: 1.9 GB of the Mac's 64 GB.

## Measured

All silent: audio fetched and timed, never played.

| | First audio | Whole sentence |
|---|---|---|
| PyTorch on the Mac GPU (MPS, `chatterbox-tts` 0.1.7) | — | 1.1–1.7× real time: 1.2–3.6 s a sentence. **Too slow** |
| MLX, `mlx-community/chatterbox-turbo-4bit`, voice encoded per call | 0.58 s | 3–4.6× real time |
| MLX, voice encoded once (this server) | **0.17 s** on the Mac | 6–7× real time: 0.2–0.8 s a sentence |
| From the Pi, through Pipecat (as the voice loop), `--stream-s 0.7` | **198 ms** median, max 301 ms | streamed at ≥ 2.8× real time |
| Kokoro on the 4090, same path | 182 ms median | — |
| `python -m mowca.latency bench --no-llm --tts chatterbox` | TTS 197 ms (Kokoro 179 ms); STT 213 ms | |

**Intelligibility:** Whisper heard every word of six test sentences, and none of the tags
as words. "[sigh]" came out as "Mmm", "[laugh]" as "Ha!". Whether the sounds feel natural
is for the ear.

## Install (on the Mac)

```sh
mkdir -p ~/mlx-tts && cd ~/mlx-tts
uv venv --python 3.11 .venv
uv pip install --python .venv/bin/python "mlx-audio==0.5.8" soundfile fastapi uvicorn
mkdir voices    # voices/<name>.wav: over 5 s of the voice; the file name is the voice
cp <mowca>/deploy/chatterbox/server.py .
cp <mowca>/deploy/chatterbox/com.user.chatterbox.plist ~/Library/LaunchAgents/   # replace "you" in its paths
launchctl load ~/Library/LaunchAgents/com.user.chatterbox.plist
curl localhost:8004/health
```

- **The voice.** For example `voices/george.wav`: 10.9 s of Kokoro's `bm_george` (Apache 2.0),
  made by speaches on the 4090. It is a synthetic voice, so no one's real voice is used. Any
  clip over 5 s of a voice you may use works: add the file, then restart the agent
  (`launchctl kickstart -k gui/$(id -u)/com.user.chatterbox`), and pick it with
  `--voice NAME` or the table's `voices`.
  - Others made the same way, ~10–12 s each: `emma` (Kokoro `bf_emma`), `michael`
    (`am_michael`), `heart` (`af_heart`), `cori` (Piper `en_GB-cori-high`). Speaches
    streams Piper's WAV with a header that says 0.9 s, so rewrite such a clip with
    the right length. All five: first audio from the Pi 197–205 ms, every word heard by
    Whisper.
  - ~11 s each of LibriVox readings (public domain), taken from archive.org's copies, a
    minute or more in, past the disclaimer:
    - `hynes`: Tadhg Hynes, an Irish voice (Joyce, *Dubliners*);
    - `golding`: Ruth Golding, a British woman (*The Adventures of Sherlock Holmes*);
    - `clarke`: David Clarke, a British man (*The Count of Monte Cristo*);
    - `neufeld`: Bob Neufeld, an American man (*The Hound of the Baskervilles*).

    From the Pi, three sentences each, first audio 260–264 ms median, `george` 265 ms in
    the same run. Whisper heard nearly every word: one slip each for Golding and Clarke,
    and Neufeld's "the backup … partly" came out "back-up … partway".
- **The agent.** `com.user.chatterbox` starts at login and restarts if it stops.
  - Logs: `~/Library/Logs/chatterbox.{out,err}.log`, one line per sentence (seconds of
    audio, time taken, first chunk).
  - It runs offline (`HF_HUB_OFFLINE=1`): the model is in the Hugging Face cache, and
    nothing is fetched at start.
  - Stop it: `launchctl unload ~/Library/LaunchAgents/com.user.chatterbox.plist`.
- **Streaming.** `--stream-s` sets the nominal seconds of audio per chunk.
  - A chunk comes out shorter than that: 0.5 gave 0.36 s.
  - Pipecat holds audio until it has 0.5 s (24,000 bytes), so 0.5 waited for a second
    chunk: 324 ms.
  - 0.7 gives 199 ms, 0.9 gives 224 ms, 1.2 gives 260 ms.
- **The same noise for every decode.** Each chunk decodes the whole sentence again and
  keeps what is new. mlx-audio draws fresh noise for each decode: the mel's, the
  vocoder's harmonic phases and its noise source. So a chunk's start doesn't follow the
  last one's end, and a join can thump: 4–25 ms, up to 0.99 of full scale, 99% below
  500 Hz.
  - Measured: 10 thumps in 853 s of streamed speech, about one every 85 s,
    against none decoding whole.
  - The server (`fixed_noise`) takes every draw as a slice of one fixed buffer, as
    CosyVoice does, so a longer decode starts as the shorter one did. The speech tokens
    are still sampled.
  - After the fix: no thumps in 857 s of speech, and none in 1,301 s from the live
    server. First audio from the Pi is unchanged (197–200 ms).
- **Each join cross-faded.** Even with the same noise, each decode is a slightly
  different waveform throughout, not only near its end: the next decode differs from
  the one before by 0.034 RMS at any distance back, the speech being 0.037. Cut from one
  to the next, a join steps: 5× a normal sample-to-sample step, over 10× at 38 of 128
  joins, heard as pops and crackles.
  - The server (`keep_decodes`, `crossfaded`) holds back the last 10 ms of each
    chunk and cross-fades it into the next decode's take on it.
  - Measured on 40 sentences from the live server, clicks (a
    1 ms impulse at over 4× the 20 ms around it): 13.0 and 20.0 a minute before, the
    strongest 17–21, all at joins; 6.7–10.1 after, the strongest 8–9. Decoding whole
    gives 5.5, Kokoro 2.9. First audio from the Pi is unchanged (220 → 222 ms median
    for the first 0.5 s); the first chunk is 13,140 samples, above the 12,000 Pipecat
    waits for.
  - The 8-bit and fp16 models are no cleaner (6–8 and 9–11 a minute; fp16 is 40 ms
    slower to first audio): the clicks left are the model's own.
- **Each chunk de-clicked.** The clicks the cross-fade left are the model's own.
  - Measured on the Mac with the joins known: decoded whole, with no
    joins at all, `golding` gave 13–30 clicks a minute in one process and 8–10 in the
    next, and `george` the same. Of 19 clicks in a streamed run, 0–2 were at a join.
  - The rate is set by the process, not by the voice. Within one server process the output
    is the same to the sample; after a restart it can be 4.6 or 21 a minute. A cleaner
    reference clip for `golding`, with 1 click against 33, doesn't help, nor does a lower
    temperature.
  - So the server (`declick`) mends each chunk as it goes out. A 1 ms burst of the second
    difference over 4× the 20 ms around it is faded into a smoothed copy of itself over
    4 ms (a straight line across it would leave a corner at each end, a new click).
  - Streamed `golding` on the Mac went from 11.1 clicks a minute to 2.4, the strongest
    from 11× to 7×, with 0.077% of the samples changed and 0.7 ms of work per second of
    audio. Whisper heard the same words before and after.
  - From the Pi, live: `golding` 3.0 a minute and `george` 4.9, the strongest 5×; Kokoro
    gives 2.9. First audio is unchanged (264 ms median, `george` 265 ms).
- **One sentence at a time.** The server runs one generation, and the next request waits
  for it. Generation runs in its own thread, which holds the lock, and stops at its next
  chunk when the client goes: Pipecat drops the stream on an interruption.
  - The lock is never held across the stream's `yield`: Starlette does not close a
    dropped stream, so every later sentence would wait for ever. Each sentence streams at over twice the speed it plays, so the voice loop keeps
  ahead.
- **Pops on the Pi's side, not the server's** (`src/mowca/music.py`, `RateUnifier`).
  Without this fix the voice pops and cracks a few times a reply ("Cork Harbour", "World War Two"), while the
  same sentence fetched again was clean. The server's output is the same to the sample
  within one process, so what the speaker was given (`--record-out`) could be lined up
  against it: equal sample for sample (correlation 1.000) in stretches, and between
  them audio missing — 748, 1004, 1260 and 1260 samples at 48 kHz (16–26 ms) at 1.40,
  2.40, 2.90 and 3.40 s, the last on "two". Each splice was a pop.
  - The voice goes from 24 kHz to the output's 48 kHz (the music's rate) through
    Pipecat's stream resampler, which clears its filter after 0.2 s without input
    (`clear_after_secs`) — throwing away the audio it was still holding. This server
    streams a sentence in pieces ~0.27 s apart, so it cleared mid-word, several times a
    sentence. Kokoro sent whole sentences at once: never a pause, never a pop.
  - The resampler is not cleared for a pause (`clear_after_secs=None`); what it
    holds goes out when the speech stops (`TTSStoppedFrame`) and is dropped on an
    interruption. No buffering added: first audio unchanged. A test with four pieces
    0.3 s apart: 5,552 samples (115 ms) lost before, none after, no splice. Heard live:
    no pops over several minutes of conversation.
  - What was ruled out on the way: the network and generation speed (the stream stays
    ≥ 367 ms ahead of playback, 13 s sentences included), the speaker's buffer (a real but
    smaller fault), the content (no sub-bass, no DC;
    `golding` is ~8 dB quieter than Kokoro with peaks ~4 dB further above its level, so
    clipping was tested too — the pops stayed at `--volume 5`).
  - How to look again: `python -m mowca … --record-out ~/.mowca/out` keeps each reply
    as played; fetch the sentence from this server and line the two up (a cut shows as
    a jump in the lag). `audio out:` lines in the log flag silence cut into speech and
    steps between chunks (`src/mowca/playback.py`), not splices like these.
- **Not used:** mlx-audio's own server: it re-encodes the voice on every request (+0.4 s).

## Chatterbox Multilingual: Polish in Mowca's voice

**Optional and experimental; off by default.** For `--language pl` only, where Mowca's
English is said in Polish by Bielik (`deploy/bielik/`). Polish's default voice is Piper's
gosia; this one is `--tts chatterbox_multilingual`.

[Chatterbox Multilingual](https://huggingface.co/ResembleAI/chatterbox) speaks 23
languages, Polish among them, in a voice cloned from a clip — Mowca's own `george`.
It runs **beside Turbo, never instead of it**: its own server (`server_multilingual.py`),
port **8005**, launch agent (`com.user.chatterbox-multilingual`), voices folder
(`~/mlx-tts/voices_multilingual/`) and logs (`~/Library/Logs/chatterbox-multilingual.*`).
Turbo on :8004 stays Mowca's English voice and the default.

```sh
python -m mowca --tts chatterbox_multilingual --language pl    # Polish, in george's voice
python -m mowca --tts chatterbox_multilingual --language pl --voice pl:gosia
```

The voice names the language: `pl:george` is `voices_multilingual/george.wav` speaking
Polish (`george` alone: the server's `--language`, `pl`). No sounds: `[laugh]` and the
rest are Turbo's, so the LLM isn't offered them and they are taken out of the text.

**Measured** (silent: fetched and timed, never played; six Polish sentences of 2-6 s;
`bench_multilingual.py`):

| | Made on the Mac | Whisper (pl) got wrong |
|---|---|---|
| `mlx-community/chatterbox-4bit` (v2), `george` — **the server's** | 1.1-1.4 s a sentence, ~3x real time | nothing |
| the same, `gosia` | 0.9-1.6 s | 3 words ("Jessa", "wietrznia", "przyrotnymi") |
| `mlx-community/chatterbox-multilingual-v3` (fp), `george` | 1.2-2.6 s, ~1.8x | 1 ("wiecznie" for "wietrznie") |
| the same, `gosia` | 1.4-3.0 s | 2 |
| 4-bit, `george`, `cfg_weight` 0 (advised when the clip's language differs) | no faster; speech 10-25% slower | 3 |

(Whisper writing "21" for "dwudziestego pierwszego" is not counted.)

**First audio from the Pi, the server's model, median of six sentences:**

| | First audio |
|---|---|
| whole sentences (the default) | **1.29 s** (0.98-1.58) |
| `--clauses`: made a clause at a time | 1.01 s (0.91-1.31), the speech 10-15% longer, a pause at each clause |
| Turbo, English, the same run | 0.20 s |

mlx-audio's Chatterbox makes a sentence whole (no streaming), with a fixed cost of
~0.8 s a call: even "Jest za piętnaście czwarta." (2.2 s) takes ~1 s. So the wait before
Mowca begins a Polish reply is ~1.3 s, against ~0.2 s in English; after that the next
sentence is made while one is heard (~3x real time), so no gaps. `--clauses` saves
~0.3 s and costs the sentence's flow, so it is off.

**Install** (in Turbo's venv, `mlx-audio` 0.5.8, nothing upgraded):

```sh
cd ~/mlx-tts
.venv/bin/python -c "from huggingface_hub import snapshot_download as s; \
  [s(r) for r in ('mlx-community/chatterbox-4bit', 'mlx-community/S3TokenizerV2', \
                  'mlx-community/chatterbox-multilingual-v3')]"     # ~7 GB, v3 for comparing
mkdir -p voices_multilingual && cp voices/george.wav voices_multilingual/
cp <mowca>/deploy/chatterbox/{server_multilingual.py,bench_multilingual.py} .
cp <mowca>/deploy/chatterbox/com.user.chatterbox-multilingual.plist ~/Library/LaunchAgents/   # replace "you"
launchctl load ~/Library/LaunchAgents/com.user.chatterbox-multilingual.plist
curl localhost:8005/health
```

- **Voices:** `george` (Kokoro's `bm_george`, as Turbo's) and `gosia`, 11.4 s of Piper's
  Polish `pl_PL-gosia-medium` (speaches on the 4090), a synthetic voice: no one's real
  voice is used. Add a clip and restart the agent:
  `launchctl kickstart -k gui/$(id -u)/com.user.chatterbox-multilingual`.
- **One thread for MLX:** the server loads the model and makes every sentence on one
  worker thread — arrays made on one thread and used on another fail ("There is no
  Stream(gpu, 0) in current thread"). Sentences wait their turn; a request whose client
  has gone is skipped.
- **De-clicked** as Turbo's are (`server.declick`, imported).
- **Memory:** ~1.2 GB on disk for the 4-bit model, a few GB while loaded, beside Turbo's
  1.9 GB, of the Mac's 64 GB.
- **Stop it:** `launchctl unload ~/Library/LaunchAgents/com.user.chatterbox-multilingual.plist`.
