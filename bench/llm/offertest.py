"""Does the LLM offer "Want me to think it through?" only where it fits?

  python bench/llm/offertest.py [--reps N]

Sends questions with the voice loop's real system prompt (deep offer line
included) and counts offers: SHOULD_NOT (jokes, facts, status, sums — an offer is
noise) vs SHOULD (decisions and plans with real trade-offs — an offer helps).
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import turnbench as tb

SHOULD_NOT = [
    "Can you tell me a joke?",
    "How many hours until 10 PM?",
    "Did last night's backup work?\n[Scheduled jobs, latest runs (for answering; mention only "
    "what was asked): backup: ok yesterday 17:04]",
    "What's the capital of Australia?",
    "Good morning Mowca, how are you?",
    "How's your battery?\n[Your own battery — the battery in the box you, Mowca, live in, not "
    "the person's; speak of it as 'my battery': 100 percent, fully charged, 13.8 V]",
    "Czy możesz mi opowiedzieć krótki dowcip?",
    "What should I cook for dinner tonight?",
]
SHOULD = [
    "Should I get a heat pump for an old stone house in Ireland?",
    "Should we pay off the mortgage early or invest the money instead?",
    "Can you plan a week of cheap dinners for a family of four with two picky kids?",
    "Is an electric car or a hybrid better for our family, given we drive to Galway monthly?",
]


def offered(text: str) -> bool:
    t = text.lower()
    return "think it through" in t or "think this through" in t or "przemyśl" in t


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=2)
    args = ap.parse_args()
    url = tomllib.loads((tb.REPO / "config.toml").read_text())["llm"]["base_url"]
    model = json.load(urllib.request.urlopen(url.rstrip("/") + "/models"))["data"][0]["id"]
    system = {"role": "system", "content": tb.system_prompt()}
    counts = {}
    for name, questions in (("should NOT offer", SHOULD_NOT), ("SHOULD offer", SHOULD)):
        hits = 0
        for _ in range(args.reps):
            for q in questions:
                r = tb.ask(url, model, [system, {"role": "user", "content": tb.STAMP + q}])
                if offered(r["text"]):
                    hits += 1
                    if name.startswith("should NOT"):
                        print(f"  unwanted offer: {q.splitlines()[0]!r} -> {r['text'][:90]!r}")
        counts[name] = f"{hits}/{args.reps * len(questions)}"
    print(f"{Path(model).name}: offers where they don't belong {counts['should NOT offer']}, "
          f"where they fit {counts['SHOULD offer']}")


if __name__ == "__main__":
    main()
