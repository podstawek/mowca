"""LLM tool calling: the LLM fetches facts itself.

Qwen3-30B-A3B calls tools (verified through llama-server: parallel, streamed,
round trip). Here the voice loop offers it named, fixed functions — never a
shell, never a command it composes:

- calculations (mowca/calc.py): calculate, convert_units, world_time,
  time_until, time_since, day_of_week, date_after;
- live house facts, only when that feature is on: house_facts (tools.toml
  readings), job_status (LAN jobs over MQTT), battery_status (the battery daemon);
- Wikipedia news, with [external]: wikipedia_headlines, wikipedia_detail;
- the news archive, with [news] (mowca/newsarchive.py): news_search, news_detail;
- the weather, with [weather] (mowca/weather.py): weather;
- the matrix: show_colour (mowca/colours.py), show_text (mowca/glyphs.py);
- Mowca itself (mowca/introspect.py): about_myself — its hardware, software and
  readings now;
- exploring the machines, with [explore] (mowca/explore.py): folder_size,
  list_folders, top_processes, lan_addresses, ping_hosts, investigate (the investigator
  on the Spark has run_command, which only it gets).

The keyword injectors stay: they add the answer before the LLM runs (no extra
round trip). A tool is for what the rules missed; a tool call costs one more LLM
round (~0.1–0.3 s) before Mowca speaks. Every call is logged:
`tools: time_until(target='Halloween') -> … (2 ms)`.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from mowca import calc

# Qwen answered "is the backup okay?" from memory ("completed successfully") and did
# sums in its head when the first wording only invited tools (bench/llm/toolcheck.py).
# "When a note already answers, call nothing" made it treat a machine's readings as the
# answer to "how big is the books folder?" — 0/5 tool calls, invented sizes
# (bench/llm/whytools.py).
INSTRUCTION = (
    "You have tools for exact arithmetic, unit conversions, number bases (hex, binary), world "
    "times and dates, Japanese words and kanji, and for "
    "live facts about the house. The house's machines, its scheduled jobs (backup, downloads, "
    "mail triage and the like), your own battery, the news (Cork, Ireland, the world), the "
    "weather, exchange rates and Japanese (words, kanji, their readings and parts) are facts "
    "you do not know by heart: take them only from a "
    "bracketed note in the "
    "message or from the matching tool, never from "
    "memory — if neither gives the answer, say you don't know. Never work out a sum, "
    "conversion, time or date yourself either: use the note or a tool. Call nothing only "
    "when a note holds the exact answer asked for: a machine's readings (uptime, disks, GPU) "
    "do not answer questions about its folders, files, processes or network — call the "
    "tool. Never say something is on your screen unless a note says it was shown or you "
    "called show_colour or show_text. Never mention the tools or their names; just answer.")


@dataclass
class Tool:
    name: str
    description: str
    properties: dict[str, Any]
    required: list[str]
    run: Callable[..., Awaitable[str] | str]


def _unit_prop() -> dict:
    return {"type": "string", "enum": ["minutes", "hours", "days", "weeks"],
            "description": "Unit the person asked for, if any"}


def calc_tools() -> list[Tool]:
    return [
        Tool("calculate", "Exact arithmetic. Examples: '17*23', '15% of 80', 'sqrt(2)', "
             "'(3+4)*2', '2^10'.",
             {"expression": {"type": "string", "description": "The calculation"}},
             ["expression"], calc.calculate),
        Tool("convert_units", "Convert a quantity between units. Irish defaults: pint and "
             "gallon are imperial, a cup is 250 ml ('us cup' for 240 ml).",
             {"value": {"type": "number"},
              "from_unit": {"type": "string", "description": "e.g. miles, kg, fahrenheit"},
              "to_unit": {"type": "string", "description": "e.g. km, stone, celsius"}},
             ["value", "from_unit", "to_unit"], calc.convert_units),
        Tool("number_base", "A whole number written in another base: hex, binary, decimal, "
             "octal. Gives it in every base.",
             {"value": {"type": "string", "description": "e.g. '255', '0xFF', '1010'"},
              "to": {"type": "string", "enum": ["hex", "binary", "decimal", "octal"]},
              "from_base": {"type": "string", "enum": ["hex", "binary", "decimal", "octal"],
                            "description": "The base it is written in, if not plain"}},
             ["value", "to"], lambda value, to, from_base=None:
             calc.convert_base(str(value), to, from_base)),
        Tool("world_time", "The time now in a city or country, or a clock time converted "
             "from one place to another (from here in Ireland unless from_place is given).",
             {"place": {"type": "string", "description": "City or country, e.g. Tokyo"},
              "time": {"type": "string", "description": "Optional clock time, e.g. '3 pm'"},
              "from_place": {"type": "string", "description": "Where that time is, if not "
                                                            "here"}},
             ["place"], lambda place, time=None, from_place=None:
             calc.world_time(place, time, from_place)),
        Tool("time_until", "Exact time from now until a moment: '22:00', '10 pm', "
             "'midnight', 'Friday', '31 October', 'Christmas', 'Halloween', an ISO date.",
             {"target": {"type": "string"}, "unit": _unit_prop()}, ["target"],
             lambda target, unit=None: calc.time_until(target, unit)),
        Tool("time_since", "Exact time since a past moment ('Easter', 'Monday', "
             "'1 September', an ISO date).",
             {"target": {"type": "string"}, "unit": _unit_prop()}, ["target"],
             lambda target, unit=None: calc.time_since(target, unit)),
        Tool("day_of_week", "Which weekday a date falls on ('31 October', 'Christmas').",
             {"date": {"type": "string"}}, ["date"], lambda date: calc.day_of_week(date)),
        Tool("date_after", "The date a number of days, weeks or months from today.",
             {"amount": {"type": "integer"},
              "unit": {"type": "string", "enum": ["days", "weeks", "months"]}},
             ["amount", "unit"], lambda amount, unit="days": calc.date_after(int(amount), unit)),
    ]


def house_tool(store, collector, fresh_s: float, budget_s: float,
               later: list[str] = ()) -> Tool:
    """`later`: machines that may be taken on while running (explore.adopt) — the tool's
    list is fixed when Mowca starts."""
    topics = sorted({f.name.split(".", 1)[1] for f in store.facts} | {"up", "disk"})

    async def run(host: str | None = None, topic: str | None = None) -> str:
        facts = [f for f in store.facts
                 if (not host or f.host == host) and (not topic or f.name.endswith("." + topic))]
        if not facts:
            if host and host not in store.hosts:
                return (f"no readings from {host}: Mowca's read-only account there is not "
                        f"set up yet (deploy/hosts/install.sh)")
            return "no such reading"
        await collector.lookup(facts, fresh_s, budget_s)
        return store.digest(facts, time.time())

    return Tool("house_facts", "Latest readings of the house's machines: up/load, disk, "
                "GPU, the ZFS pool (bigpool), temperatures. Leave both empty for all.",
                {"host": {"type": "string", "enum": sorted(set(store.hosts) | set(later)),
                          "description": "Machine; 'pi' is Mowca itself"},
                 "topic": {"type": "string", "enum": topics}}, [], run)


def job_tool(store, enabled: bool) -> Tool:
    def run(job: str | None = None) -> str:
        if not enabled:
            return "LAN jobs are switched off in Mowca"
        now = time.time()
        jobs = [j for j in store.jobs() if not job or job.lower() in j.label.lower()]
        if not jobs:
            return "no such job has reported" if job else "no scheduled job has reported yet"
        lines = []
        for j in jobs:
            problem = j.problem(now)
            lines.append(problem[1] if problem else f"{j.label}: {j.state()}")
        return "; ".join(lines)

    return Tool("job_status", "How the house's scheduled jobs went (backup, Wikipedia and "
                "Gutenberg downloads, mail triage, notes, …). Leave job empty for all.",
                {"job": {"type": "string", "description": "Part of a job name, e.g. backup"}},
                [], run)


def battery_tool(watch) -> Tool:
    def run() -> str:
        watch.poll()
        watch.asked()
        return "Mowca's own battery (say 'my battery'): " + watch.digest()

    return Tool("battery_status", "Mowca's own battery: level, charging or not, power draw, "
                "time left.", {}, [], run)


def headline_tools(desk) -> list[Tool]:
    """A news source's two tools, named after it (wikipedia_headlines, …)."""
    from mowca.headlines import MORE_QUESTION

    name = desk.source.name.lower()

    async def headlines(more: bool = False) -> str:
        if not desk.headlines:
            await desk.refresh()
        batch = desk.next_batch() if desk.headlines else []
        if not desk.headlines:
            return f"{desk.source.name} can't be reached right now; say so, invent nothing"
        if not batch:
            return "no more headlines from the last three days"
        lines = " ".join(f"{i}) {h.text}" for i, h in enumerate(batch, 1))
        return (f"{lines} — summarise the gist in two or three sentences, say it is from "
                f"{desk.source.name}, then ask exactly: \"{MORE_QUESTION}\"")

    async def detail(topic: str) -> str:
        h = desk.find(topic)
        if h is None:
            return f"no {desk.source.name} headline about {topic!r}"
        lead = await desk.detail(h)
        return (f"headline: {h.text} As reported: {h.full}"
                + (f" Article \"{h.article}\": {lead}" if lead else ""))

    return [
        Tool(f"{name}_headlines", f"News headlines from {desk.source.name} (only when the "
             f"person asks for {desk.source.name} news). more=true for the next few after "
             f"ones already told.", {"more": {"type": "boolean"}}, [], headlines),
        Tool(f"{name}_detail", f"More detail on a {desk.source.name} NEWS headline already "
             f"told: the article behind it. Not for encyclopedia articles (the wikipedia tool "
             f"with section).", {"topic": {"type": "string",
                                                   "description": "words from the headline, or "
                                                                  "'the second one'"}},
             ["topic"], detail),
    ]


def schemas(tools: list[Tool]):
    from pipecat.adapters.schemas.function_schema import FunctionSchema
    from pipecat.adapters.schemas.tools_schema import ToolsSchema

    return ToolsSchema(standard_tools=[
        FunctionSchema(name=t.name, description=t.description, properties=t.properties,
                       required=t.required) for t in tools])


async def call(tool: Tool, arguments: dict) -> dict:
    """Run one tool; errors become a result the LLM can say, never an exception."""
    try:
        result = tool.run(**{k: v for k, v in arguments.items() if v not in (None, "")})
        if hasattr(result, "__await__"):
            result = await result
        return {"result": result}
    except calc.CalcError as exc:
        return {"error": f"could not work that out: {exc}. Say so; do not guess."}
    except TypeError as exc:
        return {"error": f"wrong arguments: {exc}"}


def openai_specs(tools: list[Tool]) -> list[dict]:
    """The tools as an OpenAI-style request would carry them (for the warm-up)."""
    return [{"type": "function", "function": {
        "name": t.name, "description": t.description,
        "parameters": {"type": "object", "properties": t.properties, "required": t.required}}}
        for t in tools]


def warm_up(base_url: str, model: str, system: str, tools: list[Tool]) -> float:
    """One throw-away tool call at startup: llama-server's first request with a tool
    set was measured at 13.6 s (31 tokens at 455 ms each), later ones at ~4 ms per
    token. Returns how long it took, in seconds."""
    import json
    import urllib.request

    body = {"model": model, "max_tokens": 64, "tools": openai_specs(tools),
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": "Use the calculate tool: 2 + 2."}]}
    request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions",
                                     json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    started = time.monotonic()
    with urllib.request.urlopen(request, timeout=120) as response:
        response.read()
    return time.monotonic() - started


def register(llm, tools: list[Tool], log: Callable[[str], None] = print) -> None:
    """Give the LLM service a handler per tool; each call is logged."""
    for tool in tools:
        async def handler(params, tool=tool) -> None:
            from mowca.activity import BOARD  # the strip's tools half-bar

            started = time.monotonic()
            BOARD.begin("tools")
            try:
                result = await call(tool, dict(params.arguments or {}))
            finally:
                BOARD.end("tools")
            args = ", ".join(f"{k}={v!r}" for k, v in (params.arguments or {}).items())
            log(f"tools: {tool.name}({args}) -> {str(result)[:160]} "
                f"({(time.monotonic() - started) * 1000:.0f} ms)")
            from mowca.provenance import LEDGER, describe_tool  # what the answer used
            LEDGER.used(describe_tool(tool.name, str(result.get("result", result))))
            await params.result_callback(result)

        llm.register_function(tool.name, handler)


# ------------------------------------------------------------- calls written out ----
# A tool call the LLM wrote as words instead of making it: '[show_text] {"text": "🔥",
# "about": "fire emoji", "colour": "red"}' was read aloud and nothing was drawn, and the
# next requests copied it from the conversation.
_BRACKETED = re.compile(r"\[(\w+)\]\s*(?=\{)")
# …and with no JSON at all: "[show_text] 17:50", said aloud — for a tool
# whose one required field is text, what follows is that text
_PLAIN = re.compile(r"\[(\w+)\][ \t]*(?P<rest>[^\s{\[][^\n]*)")
_TAGGED = re.compile(r"<tool_call>")
_NAMED = re.compile(r'\{\s*"name"\s*:\s*"(\w+)"')
UNDECIDED = 200          # characters held at most while a reply might still be one


def plain_fields(tools) -> dict[str, str]:
    """The tools a call to may be written "[name] text": name -> its one required text
    field."""
    return {t.name: t.required[0] for t in tools if len(t.required) == 1
            and t.properties.get(t.required[0], {}).get("type") == "string"}


def written_call(text: str, names: set[str], plain=()) -> bool | None:
    """Is the reply, as far as it has come, a tool call written out: True, False, or
    None — not yet known (it is held back meanwhile)."""
    t = text.lstrip()
    if not t:
        return None
    if t[0] not in "[<{" or len(t) > UNDECIDED:
        return False
    if t[0] == "[":
        if m := _BRACKETED.match(t):
            return m.group(1) in names
        if (m := _PLAIN.match(t)) and m.group(1) in plain:
            return True
        partial = re.fullmatch(r"\[(\w*)(\])?\s*", t)    # "[show_te", "[show_text] "
        if partial and any(n.startswith(partial.group(1)) for n in names):
            return None
        return False                                     # "[laugh]", "[clear throat]"
    if t[0] == "<":
        return True if _TAGGED.match(t) else None if "<tool_call>".startswith(t) else False
    if m := _NAMED.match(t):
        return m.group(1) in names
    return None if re.fullmatch(r'\{\s*(?:"(?:n(?:a(?:m(?:e(?:"\s*:?\s*"?\w*)?)?)?)?)?)?',
                                t) else False


def parse_call(text: str, names: set[str], plain: dict[str, str] | None = None
               ) -> tuple[str, dict] | None:
    """(the tool's name, its arguments) from a call written out, or None."""
    t = text.strip()
    if plain and not _BRACKETED.match(t) and (m := _PLAIN.match(t)) and m.group(1) in plain:
        return m.group(1), {plain[m.group(1)]: m.group("rest").strip()}
    try:
        if m := _BRACKETED.match(t):
            name, args = m.group(1), json.loads(t[m.end():t.rindex("}") + 1])
        else:
            body = json.loads(t[t.index("{"):t.rindex("}") + 1])
            name, args = body.get("name", ""), body.get("arguments") or {}
            if isinstance(args, str):
                args = json.loads(args)
    except (ValueError, AttributeError):
        return None
    return (name, args) if name in names and isinstance(args, dict) else None


FOLLOW_UP = ("[The tool {name} was run for what they just asked, and gave: {result}. Say it "
             "to them now in your own words, as one short spoken sentence — never brackets, "
             "JSON or a tool's name.]")

try:
    from pipecat.frames.frames import (
        Frame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMMessagesAppendFrame,
        LLMTextFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class WrittenCalls(FrameProcessor):
        """Right after the LLM: a reply that is a tool call written out is not said — the
        tool is run, and the LLM, given its result, says it in words. The call never
        enters the conversation, so it is not copied. A second one in a row: the tool
        run, and "There you go." — never a loop."""

        def __init__(self, tools: list[Tool], queue: Callable[[list], Awaitable],
                     log: Callable[[str], None] = print) -> None:
            super().__init__()
            self._tools = {t.name: t for t in tools}
            self._plain = plain_fields(tools)      # "[show_text] 17:50"
            self._queue, self._log = queue, log
            self._held: list[LLMTextFrame] = []
            self._text, self._state = "", None     # None: undecided; True: a call; False
            self._following = False                # this reply answers our own follow-up

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if direction != FrameDirection.DOWNSTREAM:
                await self.push_frame(frame, direction)
                return
            if isinstance(frame, LLMFullResponseStartFrame):
                self._held, self._text, self._state = [], "", None
            elif isinstance(frame, LLMTextFrame) and self._state is not False:
                self._text += frame.text
                self._held.append(frame)
                if self._state is None:
                    self._state = written_call(self._text, set(self._tools), self._plain)
                if self._state is False:
                    await self._release(direction)
                return
            elif isinstance(frame, LLMFullResponseEndFrame):
                if self._state is True:
                    await self._run(direction)     # sets or clears _following itself
                else:
                    await self._release(direction)
                    self._following = False
                self._held, self._text, self._state = [], "", None
            await self.push_frame(frame, direction)

        async def _release(self, direction: FrameDirection) -> None:
            held, self._held = self._held, []
            for f in held:
                await self.push_frame(f, direction)

        async def _run(self, direction: FrameDirection) -> None:
            from mowca.activity import BOARD

            self._held = []
            call_ = parse_call(self._text, set(self._tools), self._plain)
            if call_ is None:
                self._log(f"tools: a call written out, unreadable — not said: "
                          f"{self._text[:120]!r}")
                await self.push_frame(LLMTextFrame("Sorry, I fumbled that — ask me again?"),
                                      direction)
                return
            name, args = call_
            BOARD.begin("tools")
            try:
                result = await call(self._tools[name], args)
            finally:
                BOARD.end("tools")
            said = str(result.get("result", result.get("error", "")))
            self._log(f"tools: {name}({', '.join(f'{k}={v!r}' for k, v in args.items())}) "
                      f"written out by the LLM — run, not said -> {said[:120]}")
            if self._following:                    # it did it again: no third round
                self._following = False
                await self.push_frame(LLMTextFrame("There you go."), direction)
                return
            self._following = True
            await self._queue([LLMMessagesAppendFrame(messages=[{
                "role": "user", "content": FOLLOW_UP.format(name=name, result=said[:600])}],
                run_llm=True)])
except ModuleNotFoundError:  # pragma: no cover — no pipecat
    WrittenCalls = None  # type: ignore[assignment,misc]
