"""What Mowca's LLM turns cost — the voice loop's real requests, timed.

  python bench/llm/turnbench.py <label> [--url URL] [--reps N]

Uses the exact system prompt the voice loop builds (persona + time-stamp rules +
the deep-answer offer line + reply language), stamped user messages and context
notes, streamed like Pipecat does. Scenarios:

  warm      a short question on a warm cache (system prompt already processed)
  growing   a 12-turn conversation, each turn reusing the previous prefix
  cold3k    a ~3000-token conversation sent in one go (nothing cached)
  notes     questions carrying a context note (house readings, battery)
  replies   a few Mowca-typical questions, answers printed for reading

Reports TTFT (first spoken token), first sentence (when TTS can start), full
reply, decode tok/s and prompt tok/s (llama-server timings), and whether the
model "thought" first (hidden reasoning = silent delay; must be 0 for voice).
Results also go to bench/llm/results/<label>.json for comparing runs.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
import tomllib
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from mowca import deep  # noqa: E402
from mowca.speech import reply_instruction  # noqa: E402

STAMP = "[Wednesday 30 September 2026, 10:15 IST] "
SENTENCE_END = re.compile(r"[.!?](\s|$)")

SHORT = ["Hi Mowca, how are you today?", "Can you tell me a joke?",
         "What should I cook for dinner tonight?", "What's the capital of Australia?"]

CONVERSATION = [  # (person, a plausible Mowca reply) — replies fixed, so runs compare
    ("Good morning Mowca!", "Good morning! It's a fresh Wednesday — how can I help?"),
    ("What's a good breakfast before a long walk?",
     "Porridge with fruit and a spoon of nut butter keeps you going for hours."),
    ("How long should I cook porridge?", "About five minutes on a medium heat, stirring."),
    ("Can I use almond milk?", "Yes, it works well — it just makes it a little thinner."),
    ("What about adding honey?", "Honey's lovely — add it at the end so it keeps its flavour."),
    ("Where could we walk near Dublin?",
     "Howth cliff path is a classic — about two hours with great sea views."),
    ("Is it suitable for children?",
     "The shorter loop is; keep them away from the cliff edge on the upper path."),
    ("What should we bring?", "Water, a snack, rain jackets and good shoes — it can be muddy."),
    ("Will it rain today?", "I can't check the forecast from here — try Met Éireann's app."),
    ("Okay, remind me what the walk was called?", "The Howth cliff path."),
    ("And how long did you say it takes?", "About two hours for the full loop."),
    ("Great, thanks Mowca.", "Enjoy the walk!"),
]

NOTES = [
    ("How full is bigpool?",
     "\n[House machines, latest readings (for answering; mention only what was asked): "
     "gpubox: pool bigpool healthy, 61% full]"),
    ("How's your battery?",
     "\n[Your own battery — the battery in the box you, Mowca, live in, not the person's; "
     "speak of it as 'my battery': 100 percent, fully charged, 13.8 V]"),
    ("Is gpubox busy?",
     "\n[House machines, latest readings (for answering; mention only what was asked): "
     "gpubox: up 12 days, load 0.1; disk 28% used, 1.2 TB free; RTX 4090 GPU 0% busy, "
     "14.2 of 24.0 GB memory used, 41 degrees; pool bigpool healthy, 61% full]"),
]

REPLIES = [
    "How many hours until 10 PM?",
    "Did last night's backup work?\n[Scheduled jobs, latest runs (for answering; mention only "
    "what was asked): backup: PARTIAL yesterday 17:04 — Backup PARTIAL - run #412; 6 sources "
    "ok, 0 skipped, 1 issues]",
    "Should I get a heat pump for an old stone house in Ireland?",
    "Czy możesz mi opowiedzieć krótki dowcip?",
]


def system_prompt() -> str:
    persona = (REPO / "personas" / "mowca.txt").read_text().strip()
    return reply_instruction(persona + "\n\n" + deep.OFFER_INSTRUCTION, "en")


def ask(url: str, model: str, messages: list[dict], max_tokens: int = 200) -> dict:
    """One streamed request, as Pipecat's OpenAILLMService sends it."""
    body = {"model": model, "messages": messages, "stream": True, "max_tokens": max_tokens,
            "stream_options": {"include_usage": True}}
    req = urllib.request.Request(url.rstrip("/") + "/chat/completions",
                                 json.dumps(body).encode(), {"Content-Type": "application/json"})
    t0 = time.perf_counter()
    ttft = first_sentence = None
    text, thinking, timings = "", 0, {}
    with urllib.request.urlopen(req, timeout=300) as resp:
        for raw in resp:
            line = raw.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            chunk = json.loads(line[5:])
            timings = chunk.get("timings") or timings
            for choice in chunk.get("choices", []):
                delta = choice.get("delta", {})
                if delta.get("reasoning_content"):
                    thinking += len(delta["reasoning_content"])
                piece = delta.get("content") or ""
                if piece:
                    now = time.perf_counter() - t0
                    if ttft is None and piece.strip():
                        ttft = now
                    text += piece
                    if first_sentence is None and SENTENCE_END.search(text):
                        first_sentence = now
    total = time.perf_counter() - t0
    return {"ttft": ttft or total, "first_sentence": first_sentence or total, "total": total,
            "text": text.strip(), "thinking_chars": thinking,
            "prompt_n": timings.get("prompt_n"), "prompt_tps": timings.get("prompt_per_second"),
            "decode_tps": timings.get("predicted_per_second"),
            "gen_tokens": timings.get("predicted_n")}


def med(rows: list[dict], key: str) -> float | None:
    vals = [r[key] for r in rows if r.get(key) is not None]
    return statistics.median(vals) if vals else None


def fmt(rows: list[dict]) -> str:
    def ms(key):
        v = med(rows, key)
        return f"{v * 1000:6.0f}" if v is not None else "     -"
    ptps, dtps = med(rows, "prompt_tps"), med(rows, "decode_tps")
    return (f"TTFT {ms('ttft')} ms | 1st sentence {ms('first_sentence')} ms | "
            f"full {ms('total')} ms | prompt {ptps or 0:7.0f} tok/s | "
            f"decode {dtps or 0:5.1f} tok/s | thought first "
            f"{sum(1 for r in rows if r['thinking_chars'])}/{len(rows)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--url")
    ap.add_argument("--reps", type=int, default=3)
    args = ap.parse_args()
    cfg = tomllib.loads((REPO / "config.toml").read_text())
    url = args.url or cfg["llm"]["base_url"]
    model = json.load(urllib.request.urlopen(url.rstrip("/") + "/models"))["data"][0]["id"]
    system = {"role": "system", "content": system_prompt()}
    results: dict = {"label": args.label, "url": url, "model": model, "scenarios": {}}
    print(f"== {args.label}: {model} at {url}")

    ask(url, model, [system, {"role": "user", "content": STAMP + "Hello."}])  # warm-up

    rows = []
    for _ in range(args.reps):
        for q in SHORT:
            rows.append(ask(url, model, [system, {"role": "user", "content": STAMP + q}]))
    results["scenarios"]["warm"] = rows
    print(f"warm      {fmt(rows)}")

    grow_rows = []
    for _ in range(args.reps):
        history = [system]
        for i, (person, reply) in enumerate(CONVERSATION):
            history.append({"role": "user", "content": STAMP + person})
            r = ask(url, model, history)
            r["turn"] = i + 1
            grow_rows.append(r)
            history.append({"role": "assistant", "content": reply})
    results["scenarios"]["growing"] = grow_rows
    last = [r for r in grow_rows if r["turn"] >= 10]
    print(f"growing   {fmt(grow_rows)}   (turns 10-12: TTFT "
          f"{med(last, 'ttft') * 1000:.0f} ms)")

    cold = []
    for rep in range(args.reps):
        history = [system]
        for k in range(10):  # ~3000 tokens of varied history; a unique opener defeats the cache
            for person, reply in CONVERSATION:
                history += [{"role": "user", "content": f"{STAMP}({rep}.{k}) {person}"},
                            {"role": "assistant", "content": reply}]
                if len(json.dumps(history)) > 12000:
                    break
        history.append({"role": "user", "content": STAMP + f"Run {time.time()}: summarise."})
        cold.append(ask(url, model, history))
    results["scenarios"]["cold3k"] = cold
    print(f"cold3k    {fmt(cold)}   (prompt {med(cold, 'prompt_n'):.0f} tokens)")

    note_rows = []
    for _ in range(args.reps):
        for q, note in NOTES:
            note_rows.append(ask(url, model, [system, {"role": "user",
                                                        "content": STAMP + q + note}]))
    results["scenarios"]["notes"] = note_rows
    print(f"notes     {fmt(note_rows)}")

    print("\n-- replies (for reading) --")
    reps = []
    for q in REPLIES:
        r = ask(url, model, [system, {"role": "user", "content": STAMP + q}])
        reps.append(r)
        print(f"Q: {q.splitlines()[0]}\nA ({r['ttft'] * 1000:.0f} ms): {r['text']}\n")
    results["scenarios"]["replies"] = reps

    out = Path(__file__).parent / "results" / f"{args.label}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, indent=1, ensure_ascii=False))
    print(f"saved {out.relative_to(REPO)}")


if __name__ == "__main__":
    main()
