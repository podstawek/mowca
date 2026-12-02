"""When does the fast LLM call a tool, and when does it answer from nothing?

  python bench/llm/whytools.py [N]        # N tries per condition (default 5)

Found 30 Sep 2026: asked "how big is the books folder on bigpool?", Qwen3-30B-A3B
called folder_size 5/5 times on its own — and 0/5 with gpubox's readings note
attached, inventing "870 GB" / "8.7 TB" (the real size: 29 GB), because the tool
instruction said "When a note already answers, call nothing". Since then the
rules answer these questions first (explore.ExploreInjector), the readings are
left off a message they answered, and the line was reworded. This plays the
questions straight to the LLM server with the live system prompt and tool list,
and varies one thing at a time:

  A  as live: all tools, the readings note attached (what happens when the rules
     miss a question and the house rule still attaches readings)
  B  no readings note
  C  like A, but with the old "When a note already answers, call nothing"
  D  the morning of 30 Sep: readings without the hint, and the old line
  F  readings without the hint, the new line (the rewording alone)
  E  like A, with only the exploring tools

Measured 30 Sep 2026, books question, N=15: without the readings hint 5/15
(old line and new line alike: D, F); with it 14/15 (old line, C) and 15/15
(new line, A). The hint is the fix; the rewording alone changes nothing.
"Which files … are the biggest?" (N=15): 3/15 called investigate, 12/15 said
"I'll look into it" and called nothing — now caught by a rule ("which files /
folders …") and, for other wordings, by explore.PromiseKeeper, which starts the
investigation a reply promised.

Questions 1-2 are the ones that failed live (the rules catch them now); 3-4 are
ones the rules do not catch, so only the LLM's own tool choice answers them.
"""

from __future__ import annotations

import json
import sys
import tomllib
import urllib.request
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from mowca import calc, deep, explore, house, tools  # noqa: E402
from mowca.speech import reply_instruction  # noqa: E402

OLD_LINE = " When a note already answers, call nothing."
NEW_START = " Call nothing only when a note holds the exact answer"

QUESTIONS = [
    ("How big is the books folder on bigpool?", "gpubox"),
    ("What's the busiest process on nasbox right now?", "nasbox"),
    ("How much memory is llama-server using on gpubox?", "gpubox"),
    ("Which files in the books folder on bigpool are the biggest?", "gpubox"),
]


def readings(host: str, hint: bool = True) -> str:
    digest = {
        "gpubox": "gpubox: up 14 days, load 0.3; system disk 28% used, 1.2 TB free; "
                    "archivedisk 24% used, 10 TB free; bigpool 62% used, 11 TB free; "
                    "bigdisk 29% used, 2.4 TB free; smalldisk 1% used, 433 GB free",
        "nasbox": "nasbox: up 13 min, load 0.0; disk 23% used, 174 GB free",
    }[host]
    return ("\n[House machines, latest readings (for answering; mention only what was asked — "
            "but asked about a machine's disks or space, give each disk listed, not just the "
            "first, in plain spoken sentences, no list): " + digest
            + (" — " + explore.READINGS_HINT if hint else "") + "]")


def toolsets() -> tuple[list, list]:
    hosts, facts = house.load_registry(REPO / "tools.toml")
    store = house.HouseStore(hosts, facts, None)
    ex = explore.Explorer(store, log=lambda m: None)
    exploring = [*ex.quick_tools(), ex.investigate_tool(lambda q: "")]
    desk = SimpleNamespace(source=SimpleNamespace(name="Wikipedia"))
    everything = [*tools.calc_tools(), tools.house_tool(store, None, 90, 0.08),
                  tools.job_tool(None, True), tools.battery_tool(None),
                  *tools.headline_tools(desk), *exploring]
    return everything, exploring


def system(persona: str, old_line: bool) -> str:
    instruction = tools.INSTRUCTION
    if old_line:
        start = instruction.index(NEW_START)
        end = instruction.index(" Never mention the tools")
        instruction = instruction[:start] + OLD_LINE + instruction[end:]
    return reply_instruction("\n\n".join([persona, deep.OFFER_INSTRUCTION, calc.INSTRUCTION,
                                          instruction, explore.EXPLORE_INSTRUCTION]), "en")


def ask(cfg: dict, system_prompt: str, user: str, toolset: list) -> tuple[list[str], str]:
    body = {"model": cfg["model"], "max_tokens": 120, "tools": tools.openai_specs(toolset),
            "messages": [{"role": "system", "content": system_prompt},
                         {"role": "user", "content": user}]}
    request = urllib.request.Request(cfg["base_url"].rstrip("/") + "/chat/completions",
                                     json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        message = json.load(response)["choices"][0]["message"]
    return ([c["function"]["name"] for c in message.get("tool_calls") or []],
            (message.get("content") or "").strip())


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    cfg = tomllib.loads((REPO / "config.toml").read_text())["llm"]
    persona = (REPO / "personas" / "mowca.txt").read_text().strip()
    everything, exploring = toolsets()
    stamp = "[Wednesday 30 September 2026, 19:05 IST (UTC+01:00)] "
    conditions = [("A  as live: all tools, readings attached", True, False, True, everything),
                  ("B  no readings", False, False, True, everything),
                  ("C  readings + the old 'when a note answers' line", True, True, True,
                   everything),
                  ("D  as on 30 Sep morning: no hint, old line", True, True, False, everything),
                  ("F  no hint, new line", True, False, False, everything),
                  ("E  readings, exploring tools only", True, False, True, exploring)]
    for question, host in QUESTIONS:
        print(f"\n### {question}")
        for name, with_readings, old_line, hint, toolset in conditions:
            user = stamp + question + (readings(host, hint) if with_readings else "")
            results = [ask(cfg, system(persona, old_line), user, toolset) for _ in range(n)]
            called = [c for c, _ in results if c]
            which = sorted({name for c in called for name in c})
            guess = next((text for c, text in results if not c), "")
            print(f"{name:52} tool {len(called)}/{n} {which or ''}"
                  + (f'   e.g. "{guess[:60]}"' if guess else ""))


if __name__ == "__main__":
    main()
