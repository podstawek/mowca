# Latency baselines & contract

Measured on a Pi 5 (WiFi) with the models on an RTX 4090 server over wired LAN (the
example setup: gpubox, macbox, the Spark — substitute your own). The gates are in
README §Latency contract; *Measuring it*, below, is how to check them.

## Reference figures (Pi 5 + 4090, Ethernet backend)

| Stage | Figure | Breakdown |
|---|---|---|
| STT TTFB | ~280 ms | speaches inference ~141 ms + WiFi upload ~139 ms |
| LLM TTFB | ~0.85 s | Dolphin3.0-Llama3.1-8B-Q5_K_M (an earlier 8B model; Qwen3-30B-A3B now, below) |
| TTS first-audio | fast | Kokoro on GPU via speaches (~6 s on the Pi's CPU) |

## Pitfalls (do not regress)
- **Double WiFi hop:** backend behind a WiFi-to-Ethernet bridge gave ~400 ms
  LAN ping and ~2.7 s STT. Direct Ethernet to the 4090 → ~1 ms ping → ~7× STT
  improvement. Mowca backend must sit on wired LAN.
- **Cold models:** speaches `WHISPER__TTL=-1` keeps STT resident; first TTS
  call pays ~2 s model load until warmed. Warm both at startup.
- **Silent GPU fallback (speaches):** if the container's bundled forward-compat
  `libcuda` wins the linker search over the host driver, whisper silently runs
  CPU. Keep `LD_LIBRARY_PATH` (host driver dir first) + `WHISPER__INFERENCE_DEVICE=cuda`
  so regression fails loudly; verify via `nvidia-smi` (~2.1 GB Compute process)
  and absence of `float16→float32` fallback logs. Real fix eventually: ≥560
  host driver branch, then drop the LD_LIBRARY_PATH hack.

- **Kokoro on the CPU by chance:** speaches 0.1.0 hands onnxruntime its
  providers as `list(set(...))`; a set's order changes with every process, and
  onnxruntime uses the first — so each start of speaches put Kokoro on CUDA (~0.2 s a
  sentence) or on the CPU (~0.8 s, growing ~12 ms per character), with no error anywhere.
  Patched in the container (CUDA first, `deploy/speaches/fix-provider-order.sh`):
  kept across `docker start/restart` and reboots, lost when the container is re-created
  or the image updated — re-run the script then. Check: the time for 6 / 63 / 246
  characters stays roughly flat on the GPU (94 / 187 / 473 ms).

- **Piper voices filling the GPU:** with Piper put on the GPU too, every
  voice ever tried stayed loaded (speaches gives TTS Whisper's "never unload"), ~0.5 GB
  each; with the 32k LLM cache, Whisper runs out of memory and every transcription
  fails with HTTP 500 — Mowca is deaf. Piper voices therefore unload after 30 min unused
  (`deploy/speaches/fix-provider-order.sh`); the voice in use stays.

- **Barge-in fails on the XVF3800's processed output:** while Mowca
  speaks, the board's own suppression cuts a voice talking over it from ~2,000 RMS to
  ~15 — no threshold in Mowca can let it through; only loud bursts (several people,
  close) get past its double-talk detector. A small, distorting speaker makes it worse
  (~1 interruption in 6 tries vs ~4 in 8 with a better one). Fixed by
  hearing the ASR beam instead and double-talk 13, set at every start
  (`src/mowca/board.py`; measured with `bench/xvf3800/bargein_test.py`): a voice keeps
  its level, interrupting in ~0.09 s, gate 1000 over echo peaks of ~300–900.

## Alternative speaches host: macbox (Apple M3 Max)

speaches 0.8.3, native (uv venv, launchd agent `com.user.speaches`), same
models as the 4090 box. Measured from the Pi, warm, 3 s clip:

| | macbox (M3 Max CPU) | 4090 box |
|---|---|---|
| STT whisper-turbo | 1.8–3.5 s (best tuned: ~1.7 s) | ~0.34 s |
| TTS Kokoro | ~1.0 s | 0.15–0.23 s |
| TTS Piper | ~0.08 s | ~0.08 s |

Why, and what does not fix it:
- **Whisper cannot use the M3 GPU here**: faster-whisper's CTranslate2 has no
  Metal backend, so STT is CPU-only. Tuning helps a little — float32 on the 12
  performance cores (`WHISPER__CPU_THREADS=12`) 1.69 s vs 2.07 s at the default
  4 threads; int8 is *slower* on Apple Silicon (2.3–4.6 s). A Metal-capable
  engine (MLX / whisper.cpp) would be needed, which speaches does not offer.
- **Kokoro/Piper run on CPU on purpose**: ONNX Runtime's CoreML provider split
  Kokoro into 196 partitions with many unsupported ops, so it is excluded in
  the launchd agent (`UNSTABLE_ORT_OPTS`).

Fine for Piper-only TTS experiments; outside the latency contract for STT and
Kokoro. Switch with the overlay described in docs/CLIENT.md.

## Chatterbox Turbo on macbox (MLX)

An optional voice (`--tts chatterbox`, deploy/chatterbox/README.md); it keeps TTS off the
4090, which has little memory to spare.

| From the Pi, silent (fetched, never played) | Chatterbox Turbo (MLX 4-bit, macbox) | Kokoro (4090) |
|---|---|---|
| raw stream, first byte | 173 ms median | 193 ms |
| through Pipecat's OpenAI TTS (the voice loop's path) | 198 ms median, max 301 ms | 182 ms |
| `latency bench --no-llm --tts <engine>`: TTS / STT first byte | 197 / 213 ms | 179 / 206 ms |

What it took:
- **MLX, not PyTorch:** PyTorch's Mac backend ran at 1.1–1.7× real time, 1.2–3.6 s a sentence.
- **The voice encoded once:** +0.4 s a sentence otherwise.
- **Chunks of 0.7 s:** Pipecat holds audio until it has 0.5 s, and a 0.5 s chunk comes out
  as 0.36 s, which cost 324 ms.

The TTS bench asks for raw PCM, as the voice loop does: a streaming server's first
byte is then its first sound. Asked for a WAV, it is one whole sentence.

## Measuring it — after every change that could touch the voice path

The fluid conversation comes first: no feature may slow speech recognition, the fast
LLM or speech. After any major change — a rule before the LLM, the pipeline, the
display, a background task, the system prompt or the tool list — measure and report:

- `python -m mowca.latency report [--since "YYYY-MM-DD HH:MM"]` — real conversations
  from `~/.mowca/logs/voice.log`: **end of the person's turn → Mowca's first sound**
  (what a person feels) and its parts: the rules before the LLM, the LLM's first token,
  TTS first byte and audio; STT's first byte. Before/after a change: `--since/--until`.
- `python -m mowca.latency bench [--save]` — needs nobody to talk: every rule timed on 40
  typical sentences in one event loop (as the voice loop runs them), TTS and STT against
  speaches (a warm-up request first), the LLM through the real text-mode pipeline (all
  rules, the history, the whole tool list), and the fixed prompt's size; compared with
  the saved baseline (`~/.mowca/latency-baseline.json`), 20 % slower flagged; the three
  slowest rule calls named with their sentence.
- `tests/test_rules_budget.py` — in the normal test run: all rules together under 10 ms
  for 19 sentences in 20, never over 50 ms. Each rule's time is in the log too
  (`rules: <Rule> 1.2 ms`, at INFO when over 50 ms).

**Measured** (example setup; a baseline to compare against):

| | real conversations (voice log, 466 turns) | bench |
|---|---|---|
| end of turn → first sound | **median 387 ms**, p90 546 ms | — |
| rules before the LLM | median 8 ms (with the turn's aggregation) | median 1 ms, p90 4 ms |
| LLM first token | median 127 ms, p90 192 ms | median 164 ms |
| TTS first byte / first audio | 150 / 162 ms | 226 ms (a whole WAV file) |
| STT first byte | **394 ms — over the 280 ms gate**; mostly overlapped by Smart Turn's decision | 230 ms (a short clip) |
| fixed prompt (system + tools) | — | 3908 tokens |

**Speaker recognition:** not in the bench (it needs a voice); measured
with recorded speech fed in real time. Embedding beside Smart Turn slowed Smart Turn
from 128 to 173 ms (one thread) or 219 ms (two) — so the chunks run while the person
talks and the last one waits 150 ms for Smart Turn's verdict: Smart Turn median
135–147 ms with the listener on or off, the stamp's wait 0 ms. The voice instruction
added 164 tokens to the fixed prompt (3908 → 4072; prefix-cached, ~14 ms once per
conversation). The listener's time per turn is in the log (`voices: … waited N ms`).

**Honesty about local things:** the persona's no-invention rule covering events, venues and places, and asking about unfamiliar words (mishearings), costs 4072 → 4220 tokens of fixed prompt (prefix-cached, ~20 ms once per conversation); bench unchanged.

Costs by design, only on the turns that need them: an article read for "tell me more"
(~0.2–0.4 s); a fast-LLM pick for a colour described or a character asked for
(~0.15–0.3 s). The unit registry (~0.23 s) and the Wikipedia headlines are loaded at
startup, never mid-turn.

## Other comparisons
- **LLM:** Qwen3-30B-A3B-2507 UD-Q4_K_XL (MoE, ~3B active) against Dolphin-Llama-8B:
  first sentence 64 vs 67 ms, TTFT 25 vs 17 ms, 233 vs 140 tok/s — it matches the 8B
  model's speed at much better quality (bench/llm/RESULTS.md).
- **Turn detection:** Smart Turn v3.2 runs by default (`--turn-detector silence`
  switches to the fixed timeout). Compare the turn-completion verdict — pause
  endurance, snappiness after finished sentences — and Pi CPU headroom.
- **Language auto-detect** (`[stt] auto_language`): off by default, so STT is told
  `"en"` and pays no detection cost. Measure the on/off difference and the rate of
  fallback re-transcriptions (docs/VOICES.md) before turning it on.
