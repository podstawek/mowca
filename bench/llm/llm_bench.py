"""
Mowca LLM latency benchmark — measures what matters for a spoken reply.

Sends a fixed set of everyday questions to the llama-server endpoint with the
Mowca persona as the system prompt, streams each reply, and reports:
    - TTFT            time to first spoken token
    - first sentence  time to the first complete sentence (Pipecat's TTS starts here)
    - decode speed    tokens/s as reported by llama-server
    - reply length    words, and how many replies overrun the two-sentence brief
    - think           chars of hidden reasoning_content (silent delay; should be 0)

Sampling params are left at server defaults, same as pipeline.py, so results
match what Mowca actually experiences. See BENCHMARK.md for how to run it.
"""

import argparse
import json
import os
import re
import statistics
import time
import tomllib
import urllib.request
from pathlib import Path

_REPO_DIR = Path(__file__).resolve().parents[2]

QUESTIONS = [
    "Hi Mowca, what are you doing there?",
    "Can you tell me a joke?",
    "What languages can you speak?",
    "How are you feeling today?",
    "What can you help with around the house?",
    "What's the best thing about Ireland?",
    "What time do you go to sleep?",
    "Say hello to the family.",
]

_SENTENCE_END = re.compile(r"[.!?](\s|$)")


def _config_path() -> Path:
    env = os.environ.get("MOWCA_CONFIG")
    return Path(env) if env else _REPO_DIR / "config.toml"


def _persona_path(name: str) -> Path:
    for p in (Path(name), _REPO_DIR / name):
        if p.exists():
            return p
    return Path(name)


def _default_url() -> str | None:
    path = _config_path()
    if not path.exists():
        return None
    with path.open("rb") as f:
        return tomllib.load(f)["llm"]["base_url"]


def _model_id(base_url: str) -> str:
    with urllib.request.urlopen(f"{base_url}/models", timeout=5) as r:
        return json.load(r)["data"][0]["id"]


def _run(base_url: str, model: str, persona: str, question: str, no_think: bool) -> dict:
    payload = {
        "model": model,
        "stream": True,
        "messages": [
            {"role": "system", "content": persona},
            {"role": "user", "content": question},
        ],
    }
    if no_think:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
    )

    t0 = time.perf_counter()
    t_first = t_sentence = None
    text, reasoning, timings = "", "", {}
    with urllib.request.urlopen(req, timeout=120) as r:
        for raw in r:
            line = raw.decode().strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            chunk = json.loads(line[5:])
            timings = chunk.get("timings", timings)
            if not chunk.get("choices"):
                continue
            delta = chunk["choices"][0].get("delta", {})
            reasoning += delta.get("reasoning_content") or ""
            piece = delta.get("content") or ""
            if piece:
                if t_first is None and piece.strip():
                    t_first = time.perf_counter() - t0
                text += piece
                if t_sentence is None and _SENTENCE_END.search(text):
                    t_sentence = time.perf_counter() - t0
    total = time.perf_counter() - t0

    return {
        "ttft": t_first or total,
        "first_sentence": t_sentence or total,
        "total": total,
        "words": len(text.split()),
        "sentences": len(_SENTENCE_END.findall(text)),
        "tokens": timings.get("predicted_n"),
        "decode_tps": timings.get("predicted_per_second"),
        "think_chars": len(reasoning),
        "text": text.strip(),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Mowca LLM latency benchmark")
    parser.add_argument(
        "--url", default=_default_url(), metavar="URL",
        help="OpenAI-compatible base URL (default: [llm] base_url from "
             "$MOWCA_CONFIG else ./config.toml)",
    )
    parser.add_argument(
        "--personality", default="personas/mowca.txt", metavar="FILE",
        help="Path to the plain-text personality file (default: personas/mowca.txt)",
    )
    parser.add_argument(
        "--rounds", type=int, default=2, metavar="N",
        help="How many times to ask the full question set (default: 2)",
    )
    parser.add_argument(
        "--no-think", action="store_true",
        help="Send enable_thinking=false per request (to compare against server default)",
    )
    args = parser.parse_args()

    if not args.url:
        parser.error(f"No --url given and no endpoint in {_config_path()}")
    personality_path = _persona_path(args.personality)
    if not personality_path.exists():
        parser.error(f"Personality file not found: {personality_path}")
    persona = personality_path.read_text(encoding="utf-8").strip()

    try:
        model = _model_id(args.url)
    except OSError as e:
        raise SystemExit(
            f"Can't reach llama-server at {args.url} ({e}).\n"
            "Is it running and finished loading the model? (see README.md, Quick start)"
        ) from e
    print(f"model: {model}   rounds: {args.rounds}   no-think: {args.no_think}\n")
    _run(args.url, model, persona, "Hello.", args.no_think)  # warm-up, not counted

    results = []
    for _ in range(args.rounds):
        for q in QUESTIONS:
            res = _run(args.url, model, persona, q, args.no_think)
            results.append(res)
            print(
                f"[{res['ttft']*1000:5.0f}ms ttft | {res['first_sentence']*1000:5.0f}ms 1st-sent | "
                f"{res['total']*1000:5.0f}ms total | {res['words']:3d}w | "
                f"{(res['decode_tps'] or 0):5.1f} tok/s | think {res['think_chars']}c]  Q: {q}\n"
                f"      A: {res['text']}"
            )

    def med(key: str) -> float:
        vals = [r[key] for r in results if r[key] is not None]
        return statistics.median(vals) if vals else float("nan")

    thinking = sum(1 for r in results if r["think_chars"])
    overruns = sum(1 for r in results if r["sentences"] > 2)
    print("\n==== MEDIANS ====")
    print(f"TTFT            {med('ttft')*1000:7.0f} ms")
    print(f"first sentence  {med('first_sentence')*1000:7.0f} ms   <- when TTS can start")
    print(f"full reply      {med('total')*1000:7.0f} ms")
    print(f"reply length    {med('words'):7.0f} words  ({med('tokens'):.0f} tokens incl. thinking)")
    print(f"decode speed    {med('decode_tps'):7.1f} tok/s")
    print(f"replies that thought first: {thinking}/{len(results)}   <- should be 0")
    print(f"replies over 2 sentences:   {overruns}/{len(results)}")


if __name__ == "__main__":
    main()
