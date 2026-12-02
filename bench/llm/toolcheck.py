"""The voice loop's LLM stage with tools, end to end against the live server.

  python bench/llm/toolcheck.py

Builds what pipeline.run() builds — OpenAILLMService with the full system prompt
(persona + time + calc + tools instructions), the tool set registered, the
assistant aggregator that stores tool results and re-runs the LLM, the time
stamp and the calc injector — minus audio. For each question: which tools were
called, the final reply, and when the first words came.
"""

from __future__ import annotations

import asyncio
import sys
import time
import tomllib
from pathlib import Path

from loguru import logger

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from pipecat.frames.frames import LLMContextFrame, LLMTextFrame  # noqa: E402
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import (  # noqa: E402
    LLMContextAggregatorPair,
)
from pipecat.processors.frame_processor import FrameProcessor  # noqa: E402
from pipecat.services.openai.llm import OpenAILLMService  # noqa: E402

from mowca import calc, clock, deep, tools  # noqa: E402
from mowca.speech import reply_instruction  # noqa: E402

QUESTIONS = [
    ("rules", "How many hours until 10 PM?"),
    ("rules", "What's 17 times 23?"),
    ("tool", "How much is a pint in litres?"),
    ("tool", "Roughly how many seconds are there in a week?"),
    ("tool", "What's the time difference between Dublin and Tokyo right now?"),
    ("tool", "If my flight lands in New York at 6 pm their time, what time is that for my "
             "wife back home?"),
    ("tool", "Which day of the week does New Year's Eve fall on this year?"),
    ("tool", "Is the backup job okay?"),          # no job reports in this harness: must not invent
    ("none", "Tell me a joke."),
    # 12 Oct 2026: answered in Qwen's head (375 g; 0.003003 t; 19.9 kg) with the tools
    # offered and never called — now a note names the tool, or the rule has it
    ("nudged", "My recipe needs 3 cups of flour, how many grams is that roughly?"),
    ("nudged", "I'm 6 foot 2 and weigh 13 stone. What's that in metric?"),
    ("rules", "If I leave at ten past eight and the drive takes an hour and forty, when do "
              "I get there?"),
    ("rules", "How much is 3 stones and 7 ounces in kilograms?"),
    ("rules", "How much is 3 litres and 3 kilograms in metric tons?"),
    ("rules", "What's 255 in hex?"),
    ("nudged", "Could you write 255 as a hexadecimal number for me?"),
]


class FirstText(FrameProcessor):
    def __init__(self):
        super().__init__()
        self.t0 = self.first = None
        self.text = ""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMTextFrame):
            if self.first is None:
                self.first = time.perf_counter() - self.t0
            self.text += frame.text
        await self.push_frame(frame, direction)


async def one(llm_cfg: dict, system: str, toolset, question: str) -> dict:
    """One question through a real PipelineTask; stops once the final reply is in."""
    from pipecat.pipeline.runner import PipelineRunner
    from pipecat.pipeline.task import PipelineTask

    calls: list[str] = []
    llm = OpenAILLMService(base_url=llm_cfg["base_url"], api_key="x",
                           function_call_timeout_secs=5.0,
                           settings=OpenAILLMService.Settings(model=llm_cfg["model"],
                                                              system_instruction=system))
    tools.register(llm, toolset, log=calls.append)
    context = LLMContext(messages=[{"role": "user", "content": question}],
                         tools=tools.schemas(toolset))
    pair = LLMContextAggregatorPair(context)
    first = FirstText()
    task = PipelineTask(Pipeline([clock.TimeStamper(), calc.CalcInjector(), llm, first,
                                  pair.assistant()]), idle_timeout_secs=None)
    runner = asyncio.create_task(PipelineRunner(handle_sigint=False).run(task))
    first.t0 = time.perf_counter()
    await task.queue_frames([LLMContextFrame(context=context)])
    deadline = time.perf_counter() + 30
    while time.perf_counter() < deadline:
        msgs = context.get_messages()
        if msgs[-1].get("role") == "assistant" and msgs[-1].get("content"):
            break
        await asyncio.sleep(0.05)
    total = time.perf_counter() - first.t0
    await task.cancel()
    await runner
    first_msg = context.get_messages()[0]["content"]
    note = "[Calculated exactly" in first_msg or "[This asks for an exact calculation" in first_msg
    nudged = "[This asks for an exact figure" in first_msg
    used = [c.split(" -> ")[0].removeprefix("tools: ") for c in calls]
    how = "calc note" if note else ("; ".join(used) if used else "no tool, no note")
    if nudged:
        how = f"nudged -> {how}"
    words = f"{first.first * 1000:.0f} ms" if first.first else "-"
    print(f"Q: {question}\n   {how}\n   first words {words}, done {total * 1000:.0f} ms: "
          f"{first.text.strip()!r}\n")
    return {"question": question, "how": how, "first_ms": first.first and first.first * 1000,
            "text": first.text.strip()}


async def main() -> None:
    logger.remove()
    cfg = tomllib.loads((REPO / "config.toml").read_text())
    persona = (REPO / "personas" / "mowca.txt").read_text().strip()
    persona += "\n\n" + deep.OFFER_INSTRUCTION + "\n\n" + calc.INSTRUCTION + "\n\n" + \
        tools.INSTRUCTION
    system = reply_instruction(persona, "en")
    calc.warm_up()
    toolset = tools.calc_tools()
    from mowca import lan_jobs
    toolset.append(tools.job_tool(lan_jobs.JobStore(None), True))
    for round_ in (1, 2):
        print(f"===== round {round_} =====")
        for _, q in QUESTIONS:
            await one(cfg["llm"], system, toolset, q)


if __name__ == "__main__":
    asyncio.run(main())
