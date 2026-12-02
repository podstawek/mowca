# LLM benchmark (`llm_bench.py`)

A quick way to compare LLMs for Mowca. It asks the running `llama-server` a fixed set of everyday questions ("Can you tell me a joke?", "What can you help with around the house?", …) with the Mowca persona (`personas/mowca.txt`) as the system prompt, and measures how fast a *spoken* reply would start.

No extra dependencies — standard library only. Runs from the Pi (same network path as `mowca/pipeline.py`) or from any machine that can reach the backend.

## Run it

From the repo folder:

```bash
python bench/llm/llm_bench.py
```

That's it. By default it:
- reads the endpoint from `[llm] base_url` in `config.toml` (same as the live pipeline; `$MOWCA_CONFIG` overrides),
- uses `personas/mowca.txt` as the persona,
- asks the 8 questions twice (16 replies), after one uncounted warm-up request.

It uses whichever model `llama-server` currently has loaded, with the server's default sampling settings — exactly what `python -m mowca` gets.

### Options

| Flag | Default | What it does |
|---|---|---|
| `--url URL` | from `config.toml` | Point at a different server, e.g. `http://<gpu-host>:8091/v1` |
| `--personality FILE` | `personas/mowca.txt` | Benchmark a different persona |
| `--rounds N` | `2` | Ask the question set N times (more rounds = steadier medians) |
| `--no-think` | off | Send `enable_thinking=false` with each request, to compare against the server default |

## Comparing two models

1. Start `llama-server` with model A on the backend (see README, Quick start), then on the Pi run:
   ```bash
   python bench/llm/llm_bench.py | tee bench_modelA.txt
   ```
2. Restart `llama-server` with model B, run it again:
   ```bash
   python bench/llm/llm_bench.py | tee bench_modelB.txt
   ```
3. Compare the `MEDIANS` blocks at the bottom of each file — and read the actual answers above them. Speed only matters if the replies are in character.

`python -m mowca` can stay running during a benchmark (llama-server has several slots), but results are cleaner if nobody is talking to Mowca at the same time.

## Reading the output

Each reply prints one line of timings, then the answer:

```
[   42ms ttft |   195ms 1st-sent |   204ms total |  23w | 180.4 tok/s | think 0c]  Q: Can you tell me a joke?
      A: Why did the WiFi go to therapy? It had too many dropped connections ...
```

The summary at the end:

| Line | Meaning | What good looks like |
|---|---|---|
| **TTFT** | Time until the first word of the reply arrives | Under ~100 ms on the 4090 |
| **first sentence** | Time until the first full sentence exists. Pipecat's TTS starts speaking here, so this is the number that most affects snappiness | Under ~300 ms |
| **full reply** | Time until the whole reply has streamed | Not critical — TTS is already talking |
| **reply length** | Median words (and tokens, which include any hidden thinking) | ~15–30 words for ONE–TWO sentences |
| **decode speed** | Tokens per second, as reported by llama-server | 100+ tok/s is plenty for short replies |
| **replies that thought first** | How many replies spent time on hidden reasoning before speaking | **0** — see below |
| **replies over 2 sentences** | How often the model ignored the brevity rule | As low as possible |

Times are measured from the machine running the script, so they include the network hop to the backend.

## If "replies that thought first" isn't 0

Some models — Qwen3 among them, so this applies to Mowca's own LLM — have a *thinking mode*: they silently write out reasoning before answering. Mowca hears nothing during that time — it shows up as 1–4 s of dead air, and as `think NNNc` on each line. `llama-server` turns it on automatically when the model's chat template supports it.

Confirm with:

```bash
python bench/llm/llm_bench.py --no-think
```

If that run shows 0 thinking and much lower TTFT, restart `llama-server` with thinking disabled:

```bash
llama-server -m <model>.gguf ... --reasoning off
```

(`--chat-template-kwargs '{"enable_thinking":false}'` also works.) Then re-run `python bench/llm/llm_bench.py` without `--no-think` to confirm the server default is now fixed.

## Mowca's real turns

`bench/llm/turnbench.py` times what the voice loop actually sends (full system prompt, growing conversation, context notes, cold context). Model comparisons: [RESULTS.md](RESULTS.md).
