# LLM backend comparisons (`turnbench.py`)

`turnbench.py` times what the voice loop really sends to the LLM — the exact
system prompt (persona + time-stamp rules + deep-answer offer + reply
language), stamped messages, context notes — from the Pi, streamed like Pipecat.
`llm_bench.py` (BENCHMARK.md) is the older, simpler persona-only set.

```bash
python bench/llm/turnbench.py <label>        # writes bench/llm/results/<label>.json
python bench/llm/llm_bench.py --rounds 2
```

Scenarios: **warm** (short question, cache warm), **growing** (12-turn
conversation, prefix reused), **cold3k** (~3k tokens, nothing cached — e.g.
after a restart), **notes** (context notes appended), **replies** (answers
printed for reading). Watch *first sentence* — that is when TTS starts speaking.

`offertest.py` counts "think it through" offers where they are noise (jokes,
facts, status) vs where they fit (decisions with trade-offs) — re-run it when
the LLM or `deep.OFFER_INSTRUCTION` changes.

`toolcheck.py` runs the voice loop's LLM stage with tools end to end (a real
PipelineTask: time stamp, calc injector, OpenAILLMService with the tool set,
the assistant aggregator that re-runs the LLM on tool results) and prints per
question whether a calc note or which tools answered, the reply and the time to
the first words.

## Results

Model by model, with the verdicts: **[RESULTS.md](RESULTS.md)**. Your own runs' raw numbers are written to `results/<label>.json`.
