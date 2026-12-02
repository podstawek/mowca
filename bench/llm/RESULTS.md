# LLM timing results

Mowca's real LLM turns timed from the Pi (`bench/llm/turnbench.py`, method in
[README.md](README.md)); each run writes its raw numbers to `results/<label>.json`.
Newest first. The latency contract (docs/LATENCY.md): LLM TTFB ≤ 850 ms; *first sentence* is when TTS
starts speaking — the number people hear.

## 30 Sep 2026 — Gemma 4 26B-A4B-it vs Qwen3-30B-A3B-2507

Gemma 4 26B-A4B: a newer model that fits, keeps thinking off unless asked, calls
tools and speaks Polish. File
`gemma-4-26B-A4B-it-UD-Q4_K_XL.gguf` (unsloth, sha256 `ef728c8e…0636e30c`),
served with `--swa-full --reasoning off --reasoning-format deepseek` (plus the
usual flags). **`--reasoning off` is required:** without it llama-server turns
Gemma's thinking on from the template — every reply spent its 200 tokens
reasoning and came back empty after ~1.3 s.

| | **Qwen3-30B-A3B-2507** | Gemma 4 26B-A4B-it |
|---|---|---|
| GPU memory (llama-server) | 18.0 GB | 18.6 GB (with `--swa-full`) |
| TTFT, warm | 25 ms | 23 ms |
| First sentence, warm | **64 ms** | 84 ms |
| TTFT / first sentence, 12-turn conversation | **35 / 96 ms** | 39 / 112 ms |
| TTFT / first sentence, cold ~3k tokens | **486 / 584 ms** | 702 / 818 ms (close to the 850 ms contract) |
| With context notes: TTFT / first sentence | 34 / 98 ms | 32 / 93 ms |
| Decode | **233 tok/s** | 150 tok/s |
| llm_bench (TTFT / first sentence / decode) | **24 / 76 ms / 234** | 22 / 105 ms / 157 |
| "Hours until 10 PM?" (10:15) | ✔ "11 hours and 45 minutes" | ✔ "eleven hours and forty-five minutes" (numbers as words — kind to TTS) |
| Offers (`offertest.py`): unwanted / where they fit | **0/24** / 7/12 | 3/24 (dinner ideas) / **12/12** |
| Tool calling | ✔ parallel, streamed (50 ms), round trip; can read "IST" as India without the UTC offset | ✔ parallel, streamed (69 ms), round trip, consistent over 3 runs |
| Polish question, config says reply in English | English (follows the instruction) | Polish (ignores it — wrong voice for fixed-language TTS) |

**Verdict: Qwen3-30B-A3B-2507 stays the default.** Faster everywhere that
matters (first sentence, cold context, decode), follows the reply-language
instruction (the TTS voice depends on it), fewer stray offers. Gemma 4 is a close
second and a sound fallback — equal warm latency, better offer recall, spoken
numbers — worth trying with `[stt] auto_language`, where answering in the person's
language is what is wanted.

## 30 Sep 2026 — Qwen3-30B-A3B-Instruct-2507 (MoE)

Same GPU, same llama.cpp build, same benchmark as below; served with
`-ngl 99 -c 8192 --flash-attn on --cont-batching --reasoning off
--reasoning-format deepseek` (file `Qwen3-30B-A3B-Instruct-2507-UD-Q4_K_XL.gguf`
from `unsloth/Qwen3-30B-A3B-Instruct-2507-GGUF`, sha256 `535f831b…25fb4383`).

| | Dolphin 3.0 8B Q5_K_M | Qwen3.8-27B UD-Q4_K_XL | **Qwen3-30B-A3B-2507 UD-Q4_K_XL** |
|---|---|---|---|
| GPU memory (llama-server) | 6.7 GB | 17.4 GB | 18.0 GB (+ speaches 2.2 GB = 20.4 of 24 GB) |
| Load | seconds | 3 min 21 s (HDD) | ~13 s |
| TTFT, warm | 17 ms | 223 ms | **25 ms** |
| First sentence, warm | 67 ms | 373 ms | **64 ms** |
| TTFT, 12-turn conversation | 19 ms | 322 ms | **35 ms** (turns 10–12: 36 ms) |
| First sentence, 12-turn conversation | 88 ms | 558 ms | **96 ms** |
| TTFT, cold ~3k tokens | 451 ms | 1945 ms | **486 ms** |
| With context notes: TTFT / first sentence | 21 / 71 ms | 238 / 433 ms | **34 / 98 ms** |
| Decode | 140 tok/s | 47 tok/s | **233 tok/s** |
| llm_bench (TTFT / first sentence / decode) | 17 / 99 ms / 141 | 223 / 433 ms / 47 | **24 / 76 ms / 234** |
| Thinks before answering | 0 | 0 | 0 |
| "How many hours until 10 PM?" (10:15) | "10 hours" ✗ | "ten and a half hours" ✗ | **"11 hours and 45 minutes"** ✔ |
| Backup PARTIAL (6 ok, 1 issue) | vague | exact | correct ("partial and had one issue") |
| Polish question, config says English | English | Polish | English (as configured) |

**Follow-ups:**
- *Offers* (`bench/llm/offertest.py`: 8 questions where an offer is noise, 4 where
  it fits): first wording 8/16 unwanted, 8/8 fitting; reworded
  `deep.OFFER_INSTRUCTION` (rare, the don'ts named, the phrase not quoted)
  **0/24 unwanted**, 7/12 fitting. That is the default wording.
- *Tool calling* through llama-server: works — two tools called in parallel with
  correct arguments (`house_fact(gpubox, pool)`, `time_until(22:00)`), the
  results turned into a spoken answer; streamed, the first tool-call chunk after
  50 ms, done in 289 ms. It can read "IST" in the time stamp as India (+05:30), so the
  stamp carries the UTC offset.
- **The default model.**

**Verdict:** meets the latency contract with Dolphin-class timing — first words
as fast (±10–30 ms), decoding 1.7× faster — and answers better, including the
time arithmetic. With the first offer wording it offered "Want me to think it
through?" far too readily (even after a joke) — fixed by the rewording above; it also puts "two spaces + newline" line breaks in
replies (harmless for TTS, worth watching).

## 30 Sep 2026 — Dolphin 3.0 8B vs Qwen3.8-27B (RTX 4090, llama.cpp 427291b5b)

| | Dolphin3.0-Llama3.1-8B Q5_K_M | Qwen3.8-27B UD-Q4_K_XL |
|---|---|---|
| GPU memory (llama-server) | 6.7 GB | 17.4 GB (fits beside speaches only after a restart freed it to 2.2 GB) |
| Load time | seconds | 3 min 21 s from the HDD (`~/models` → `archivedisk`) |
| TTFT, warm | **17 ms** | 223 ms |
| First sentence, warm | **67 ms** | 373 ms (llm_bench: 99 vs 433 ms) |
| TTFT, 12-turn conversation | **19 ms** | 322 ms |
| TTFT, cold ~3k tokens | **451 ms** | 1945 ms — over the 850 ms contract |
| Decode | **140 tok/s** | 47 tok/s |
| Thinks before answering | 0 | 0 (`--reasoning off`) |
| Answers | wrong time sums, over-eager "think it through?" offers | clearly better: exact backup summary, sensible advice, offers only when fitting; still wrong on "hours until 10 PM"; replied in Polish to Polish despite "Reply in English" |

**Why Qwen3.8-27B is slow here, beyond its size.** Decode speed (47 tok/s) is
what a dense 27B model does on a 4090 — a hard limit. On top, every request pays
~110–200 ms of prompt processing *regardless of how few tokens are new* (4 new
tokens: ~120 ms; 40: ~210 ms). It is the hybrid architecture (`qwen35`: full
attention in 1 layer of 4, recurrent layers elsewhere): llama.cpp cannot rewind
recurrent state to a prefix, so it restores a context checkpoint and recomputes.
Not the host prompt cache (`--cache-ram 0` changed nothing). A newer llama.cpp
may improve it.

**Verdict:** better answers, but ~5× later first words and a cold-context case
far over the latency contract — not a default. Qwen3-30B-A3B (MoE, ~3B active
parameters, above) gives Dolphin-class speed.

Serving notes for any Qwen3.x on llama-server: `--reasoning off` (the voice loop
does not ask for thinking to be off, so the server must default to it — the old
`--chat-template-kwargs '{"enable_thinking":false}'` is deprecated),
`--reasoning-format deepseek`; port 8091 is what the sample config expects, and
`-c 32768` is recommended (TIME_COUNTERS.md). speaches had grown to 11 GB of GPU memory over 13 days; a
restart brought it to 2.2 GB — a large model beside it depends on that.
