# Bielik on macbox: Mowca's English said in Polish

**Optional and experimental; off by default.** Needed only for `--language pl`. The
example host is macbox (an Apple-silicon Mac, 192.168.1.20); use your own Mac and
point `[translate]` at it.

Under `python -m mowca --language pl` (and only then) the fast LLM answers in English, as
it does best, with all its rules and tools, and each sentence is translated into Polish
by **Bielik 11B v3** just before the voice says it (`src/mowca/translate.py`,
`[translate]`). English runs are untouched. `--translate off` gives the LLM's own Polish instead.

[Bielik](https://huggingface.co/speakleash/Bielik-11B-v3.0-Instruct) is SpeakLeash's
Polish model (Apache 2.0). It runs here as `speakleash/Bielik-11B-v3.0-Instruct-MLX-4bit`,
SpeakLeash's own MLX build, behind `mlx_lm.server` (OpenAI-style) on port **8006**.

## Why

The fast LLM (Qwen3-30B-A3B) writes good English and poor Polish: "Która godzina?",
with the exact time in its note, can come back as "Czterdzieści siedem. Dzisiaj, w
południe.".

## Measured (from the Pi, ten typical Mowca sentences)

| | First word | Whole sentence (median) | Polish |
|---|---|---|---|
| **Bielik 11B v3, 4-bit (used)** | 0.13 s | **0.63 s** | natural; with the prompt's examples, no slips left |
| Bielik 4.5B v3, 8-bit | 0.10 s | 0.45 s | "About time" → "Właśnie w porę" (wrong), "Muzyka na", its own stage directions, quotes |
| Bielik 11B, in-process, no prompt cache | — | ~1.0 s | — |

- Speculative decoding with the 1.5B as drafter is not possible: its tokenizer differs
  (32,000 against 32,128 tokens).
- The prompt is fixed, so `mlx_lm.server` keeps it cached: ~0.3 s a sentence saved. Its
  examples mend the slips seen without them: "Music on" as an order ("Włącz muzykę"), "w Cork"
  undeclined, ranges as "10-12", quotes, "the Spark" as "Iskra", and the Irish rule's
  lead-in "In Irish, thank you is:" answered in made-up Irish — the code also cuts
  whatever follows a lead-in's colon.
- In Mowca: the first sentence of a reply waits for its translation; the next one is
  translated while the first is heard. Text mode (`--text --language pl`) prints the
  Polish under each English reply.

## Install (on the Mac)

```sh
mkdir -p ~/mlx-llm && cd ~/mlx-llm
uv venv --python 3.11 .venv && uv pip install --python .venv/bin/python mlx-lm   # 0.32.2
.venv/bin/python -c "from huggingface_hub import snapshot_download as s; \
  s('speakleash/Bielik-11B-v3.0-Instruct-MLX-4bit')"                        # ~6 GB, not gated
cp <mowca>/deploy/bielik/com.user.bielik.plist ~/Library/LaunchAgents/   # replace "you" in its paths
launchctl load ~/Library/LaunchAgents/com.user.bielik.plist
curl localhost:8006/v1/models
```

- Its own venv (`~/mlx-llm`), apart from the voices' (`~/mlx-tts`); offline at start
  (`HF_HUB_OFFLINE=1`). Logs: `~/Library/Logs/bielik.{out,err}.log`.
- For a comparison, the 4.5B (8-bit) and 1.5B (8-bit) MLX builds download the same way.
- Restart: `launchctl kickstart -k gui/$(id -u)/com.user.bielik`.
- Try it from the Pi: `python -m mowca.translate "Still no coffee, though."`.
