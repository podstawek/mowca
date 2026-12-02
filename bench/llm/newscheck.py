"""Wikipedia news end to end: live Wikipedia (external.toml) + the live LLM.

  python bench/llm/newscheck.py

Plays the conversation through the voice loop's own stages (time stamp,
HeadlinesInjector, OpenAILLMService with the full system prompt, the assistant
aggregator), minus audio: headlines -> "yes please" -> "more detail about the
<x> news" (x taken from a headline actually told). Prints each reply and when
its first words came.
"""

from __future__ import annotations

import asyncio
import sys
import time
import tomllib
import warnings
from pathlib import Path

from loguru import logger

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).parent))

from pipecat.frames.frames import LLMContextFrame  # noqa: E402
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.runner import PipelineRunner  # noqa: E402
from pipecat.pipeline.task import PipelineTask  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import (  # noqa: E402
    LLMContextAggregatorPair,
)
from pipecat.services.openai.llm import OpenAILLMService  # noqa: E402
from toolcheck import FirstText  # noqa: E402

from mowca import calc, clock, deep, external, headlines, tools  # noqa: E402
from mowca.speech import reply_instruction  # noqa: E402


async def main() -> None:
    warnings.simplefilter("ignore", DeprecationWarning)
    logger.remove()
    cfg = tomllib.loads((REPO / "config.toml").read_text())
    ext = external.open_external({**cfg["external"], "enabled": True}, log=print)
    desk = headlines.HeadlineDesk(headlines.wikipedia_source(ext), log=print)
    started = time.perf_counter()
    await desk.refresh()
    print(f"(background refresh took {time.perf_counter() - started:.2f} s)\n")
    persona = (REPO / "personas" / "mowca.txt").read_text().strip()
    persona += "\n\n" + deep.OFFER_INSTRUCTION + "\n\n" + calc.INSTRUCTION + "\n\n" + \
        tools.INSTRUCTION
    llm = OpenAILLMService(base_url=cfg["llm"]["base_url"], api_key="x",
                           settings=OpenAILLMService.Settings(
                               model=cfg["llm"]["model"],
                               system_instruction=reply_instruction(persona, "en")))
    context = LLMContext()
    pair = LLMContextAggregatorPair(context)
    first = FirstText()
    task = PipelineTask(Pipeline([clock.TimeStamper(), headlines.HeadlinesInjector(desk),
                                  llm, first, pair.assistant()]), idle_timeout_secs=None)
    runner = asyncio.create_task(PipelineRunner(handle_sigint=False).run(task))

    async def say(text: str) -> str:
        context.add_message({"role": "user", "content": text})
        first.first, first.text, first.t0 = None, "", time.perf_counter()
        n = len(context.get_messages())
        await task.queue_frames([LLMContextFrame(context=context)])
        while True:
            msgs = context.get_messages()
            if len(msgs) > n and msgs[-1].get("role") == "assistant" and msgs[-1]["content"]:
                break
            await asyncio.sleep(0.05)
        note = msgs[n - 1]["content"].split("\n", 1)
        print(f"YOU: {text}\n  note: {note[1][:150] + '…' if len(note) > 1 else '(none)'}\n"
              f"  MOWCA (first words {first.first * 1000:.0f} ms): {msgs[-1]['content']}\n")
        return msgs[-1]["content"]

    await say("What's in Wikipedia news?")
    await say("Yes please")
    told = desk.told[1] if len(desk.told) > 1 else desk.told[0]
    word = max((w for w in told.text.split() if w[:1].isupper() and len(w) > 4),
               key=len, default=told.text.split()[0]).strip(",.")
    await say(f"Give me more detail about the {word} news")
    await task.cancel()
    await runner


if __name__ == "__main__":
    asyncio.run(main())
