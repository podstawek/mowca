"""Background research — when the fast LLM's own answer may be wrong (shadow mode first, on).

"Do you know the placename called Kilbrittain?" — the fast LLM answered from memory:
"from the Irish Cill Bhríde, Church of Brigid… near Clonakilty", and later "near the
border with County Limerick". The Spark, with the web, found Cill Briotáin.
Some answers deserve a check nobody asked for, while the Spark is free. Decided:

- nothing before or during the reply changes: after a reply the fast LLM wrote itself,
  a rule filter (< 1 ms) looks for what the fast LLM gets wrong — something that may
  have changed (current, latest, who is the…), a specific fact (a name's origin,
  history, dates, numbers, where a place is), or a reply that hedges — and skips what
  rules answered, chit-chat, the machines, news lists and deep answers;
- only then, a side request to the fast LLM (as the screen's summary is, off the
  critical path): would research likely change or substantially improve the answer,
  and if so, what exactly to research;
- **shadow mode (`[background] mode = "shadow"`): only logged** — the voice log and
  ~/.mowca/background-research-shadow.jsonl, with whether the Spark was free — so how
  often it fires, and on what, is reviewed (`python -m mowca.doubt report`) before
  `mode = "on"` starts jobs.

**Doubted by the person** ("I'm not sure you got it right", "that's wrong", "are you
sure?", "nie sądzę"; DISPUTE): the question before it is checked, past the filter and
the side request's yes or no — its words only make the question to research. "What town
is between Kinsale and Blarney?" got "Kinsale", twice, then "no other town":
Alex doubted it twice, and the filter, looking only at his last words
and Mowca's hedges, saw nothing. A question is checked once however often it is doubted;
an answer a rule gave (grounded) is not.

With "on": the Spark checks it with the conversation and Mowca's
reply (the web allowed), at the lowest priority — only while it is free, dropped the
moment a person asks for anything, one at a time, PER_HOUR at most; "AGREED" is kept to
itself, and a correction is said at the next pause.
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from collections import Counter
from collections.abc import Callable
from pathlib import Path

SHADOW_LOG = Path("~/.mowca/background-research-shadow.jsonl").expanduser()
PER_HOUR = 6                   # research jobs an hour at most (mode on)
CONTEXT_TURNS = 6              # exchanges the Spark sees with the check
# the Spark's instruction, after the conversation: agree in one word, or correct Mowca
RESEARCH_REQUEST = (
    "[Not from the person: a check of Mowca's own last reply, which was given from memory. "
    "Research this properly, the web included when you have it: {question}. If Mowca's "
    "reply was right in substance (wording and small roundings do not count), reply with "
    "exactly the one word AGREED and nothing else. Otherwise reply as Mowca correcting "
    "itself, in up to three spoken sentences: first what it had wrong, then the right "
    "facts.]")
DOUBTED = " The person doubted Mowca's answer: look at it afresh, not to confirm it."
_AGREED = re.compile(r"^\W*agreed\b\W*$", re.I)


def agreed(answer: str | None) -> bool:
    """The Spark found nothing to correct."""
    return bool(answer) and bool(_AGREED.match(answer.strip()))

# what changes over time
_TIMELY = re.compile(
    r"\b(current(?:ly)?|latest|newest|now|today'?s|this (?:year|season|month|week)|recent(?:ly)?|"
    r"still|any more|anymore|these days|who(?:'s| is| are) the (?:\w+ ){0,2}(?:president|prime "
    r"minister|taoiseach|tánaiste|minister|ceo|head|leader|chair|mayor|king|queen|pope|coach|"
    r"manager|champion|owner)|who won|who is winning|how much (?:is|does|are)|price of|"
    r"aktualn\w*|obecn\w*|teraz|najnowsz\w*)\b", re.I)
# the facts a model makes up
_FACTUAL = re.compile(
    r"\b(origin|originate[sd]?|etymolog\w*|(?:name|word) (?:come|comes|came) from|meaning of|what "
    r"does .{1,30} mean|named after|history of|founded|established|built (?:in|by)|"
    r"when (?:was|were|did|is)|how (?:old|tall|high|long|far|big|many|deep)|population|"
    r"where (?:is|are|was)|"
    # "What town am I passing?", "between Kinsale and Blarney"
    r"(?:what|which) (?:town|village|city|county|river|road|mountain|lake|island|street|"
    r"country|parish|bridge)|between [\w'-]+ and [\w'-]+|on the way (?:to|from)|nearest|"
    r"closest|how (?:do|can|would) i get to|jakie miasto|jaka (?:wieś|miejscowość|rzeka)|"
    r"pomiędzy|"
    r"located|who (?:was|were|invented|discovered|wrote|built|founded|designed)|"
    r"placename|place name|skąd (?:pochodzi|się wzięł)|pochodzenie|znaczenie|kiedy)\b", re.I)
# the reply hedges
_HEDGE = re.compile(
    r"\b(i'?m not (?:sure|certain)|i don'?t (?:know|have "
    r"(?:any |the |reliable )?"
    r"(?:information|details|data))|as far as i know|as of my (?:last|knowledge)|i believe|"
    r"i think|probably|possibly|it'?s (?:likely|possible)|might be|may be|not entirely sure|"
    r"nie jestem pewn\w*|chyba|prawdopodobnie)\b", re.I)
# the person doubts the answer just given — the whole turn, short (DISPUTE above)
DISPUTE = re.compile(
    r"^\W*(?:(?:no|nope|hmm|well|but|oh|really|actually|nie|ale|hmm)\W+)*(?:"
    r"i'?m not (?:so )?sure (?:you(?:'re| are)? (?:got (?:it|that) )?right|about that|that'?s "
    r"(?:right|correct|true|it))|"
    r"(?:that'?s|that is|you(?:'re| are)|it'?s|it is) (?:not (?:right|correct|true|it)|wrong|"
    r"incorrect|mistaken)|"
    r"i don'?t think (?:so|that'?s (?:right|correct|true|it)|you(?:'re| are)(?: right)?|it is|"
    r"it'?s (?:right|correct|that))|"
    r"(?:are|r) you (?:sure|certain)|you sure|you got (?:it|that) wrong|wrong answer|"
    r"that doesn'?t sound right|i doubt (?:it|that)|"
    r"nie sądzę|nie wydaje mi się|to nieprawda|mylisz się|chyba nie|jesteś (?:pewien|pewna|"
    r"pewny)|to (?:nie tak|źle)|źle)\b", re.I)


def disputes(said: str) -> bool:
    """ "I'm not sure you got it right", "No, I don't think you are" — a short turn
    doubting Mowca's answer."""
    return len(said.split()) <= 12 and bool(DISPUTE.search(said))


_SMALL_TALK = re.compile(
    r"^\W*(?:hi|hello|hey|thanks|thank you|ok(?:ay)?|good (?:morning|night|evening|"
    r"afternoon)|how are you|bye|see you|yes|no|sure|great|cool|nice|cześć|dzięki|dobranoc)\b",
    re.I)


def gate(said: str, reply: str, noted: bool) -> str | None:
    """Why this exchange may deserve a check ("timely" | "factual" | "hedged"), or None.
    noted: a rule gave the LLM facts for it — those answers are grounded already."""
    if noted or not said.strip() or "[[" in reply or len(reply.split()) < 4:
        return None
    if _SMALL_TALK.match(said) and len(said.split()) <= 6:
        return None
    if _HEDGE.search(reply):
        return "hedged"
    if _TIMELY.search(said):
        return "timely"
    if _FACTUAL.search(said):
        return "factual"
    return None


def grounded(notes: str) -> bool:
    """A rule gave the LLM facts for the answer — not a news-archive search, which finds
    whatever shares a word ("When was the Cork Opera House built?" got Cork news, and
    "1882")."""
    kept = [n for n in ("[" + notes).split("\n[") if n.strip("[] \n")
            and not n.lstrip("[").startswith(("News archive", "Remembered, and may",
                                              "Music:"))]
    return bool(kept)


CHECK_PROMPT = (
    "A voice assistant answered a question from its own memory, without looking anything "
    "up; today is {today}, and its memory stops some time before that. Decide whether "
    "careful research on the web would likely CHANGE or substantially improve the answer: "
    "it may be out of date, a specific fact that is easy to get wrong (a name's origin, a "
    "date, a number, where a place is, who someone is), or too vague to be useful. Not for "
    "opinions, advice, general knowledge it surely has right, or small talk. Reply with "
    "JSON only: {{\"check\": true or false, \"why\": \"out of date\" | \"specific fact\" | "
    "\"vague\" | \"hedged\", \"question\": the one self-contained question to research, "
    "with the place or name in full}}.")


def check(base_url: str, model: str, said: str, reply: str, today: str,
          timeout: float = 6.0) -> dict:
    body = {"model": model, "max_tokens": 120, "temperature": 0,
            "messages": [{"role": "system", "content": CHECK_PROMPT.format(today=today)},
                         {"role": "user", "content": f"Question: {said}\nAnswer: {reply}"}]}
    request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions",
                                     json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = json.load(response)["choices"][0]["message"].get("content") or ""
    return first_json(re.sub(r"<think>.*?</think>", "", text, flags=re.S))


def first_json(text: str) -> dict:
    """The first JSON object in the reply — a greedy brace-to-brace match took two
    objects, or one with text after it, and failed ("Extra data")."""
    start = text.find("{")
    if start < 0:
        return {}
    try:
        value, _ = json.JSONDecoder().raw_decode(text[start:])
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def record(entry: dict, path: Path = SHADOW_LOG) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def report(path: Path = SHADOW_LOG, days: float = 7.0) -> str:
    """What the shadow mode saw: how often the filter and the check fired, and on what."""
    if not path.exists():
        return "no shadow records yet"
    since = time.time() - days * 86400
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("ts", 0) >= since:
            rows.append(row)
    if not rows:
        return f"no shadow records in the last {days:g} days"
    wanted = [r for r in rows if r.get("check")]
    out = [f"last {days:g} days: {len(rows)} exchange(s) passed the filter, "
           f"{len(wanted)} would have been researched "
           f"({sum(1 for r in wanted if r.get('spark_free'))} with the Spark free)",
           "filter: " + ", ".join(f"{k} {v}" for k, v in Counter(r['gate'] for r in rows).items()),
           "check said: " + ", ".join(f"{k} {v}" for k, v in
                                      Counter(r.get('why', '-') for r in wanted).items()),
           f"check took: median {sorted(r.get('ms', 0) for r in rows)[len(rows) // 2]} ms",
           "", "would research:"]
    for r in wanted[-15:]:
        out.append(f"  {time.strftime('%d %b %H:%M', time.localtime(r['ts']))} "
                   f"[{r['gate']}/{r.get('why')}] {r.get('question')}")
    passed = [r for r in rows if not r.get("check")][-8:]
    if passed:
        out += ["", "filter passed, check said no:"]
        out += [f"  {time.strftime('%d %b %H:%M', time.localtime(r['ts']))} [{r['gate']}] "
                f"{r.get('said', '')[:90]}" for r in passed]
    return "\n".join(out)


try:
    import asyncio

    from pipecat.frames.frames import (
        Frame,
        FunctionCallsStartedFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.clock import plain, said_by_person, unstamp

    class DoubtWatcher(FrameProcessor):
        """After the LLM: an answer that may deserve research, checked off the critical
        path; in shadow mode only logged. Mode on (decided with Alex): the
        Spark researches it — lowest priority (only while free; dropped the moment a
        person asks for anything; one at a time; PER_HOUR an hour) — and the answer is
        told at the next pause only when it corrects what Mowca said; when the Spark
        agrees, nothing is said."""

        def __init__(self, context, llm: dict, spark_free: Callable[[], bool] = lambda: True,
                     mode: str = "shadow", log: Callable[[str], None] | None = None,
                     clock: Callable[[], float] = time.time,
                     write: Callable[[dict], None] = record,
                     desk=None, ask=None, turns: int = CONTEXT_TURNS) -> None:
            super().__init__()
            self._context, self._llm, self._spark_free = context, llm, spark_free
            self._mode, self._log, self._clock, self._write = mode, log or (lambda m: None), \
                clock, write
            self._desk, self._ask, self._turns = desk, ask, turns   # mode on: the Spark
            self._started: list[float] = []                       # research, this hour
            self._text = ""
            self._tooled = False          # a tool answered this turn: grounded, not checked
            self._doubted: set[str] = set()     # questions checked for being doubted
            self._tasks: set[asyncio.Task] = set()

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if direction == FrameDirection.DOWNSTREAM and self._mode != "off":
                if isinstance(frame, LLMFullResponseStartFrame):
                    self._text = ""
                elif isinstance(frame, LLMTextFrame):
                    self._text += frame.text
                elif isinstance(frame, FunctionCallsStartedFrame):
                    self._text = ""                  # a tool round: the answer comes next
                    self._tooled = True              # …from a tool's facts: grounded
                elif isinstance(frame, LLMFullResponseEndFrame) and self._text.strip():
                    reply, self._text = self._text.strip(), ""
                    tooled, self._tooled = self._tooled, False
                    if not tooled:                   # "What's in the latest news?" answered
                        self._consider(reply)        # by the wiki tool was flagged
            await self.push_frame(frame, direction)

        def _consider(self, reply: str) -> None:
            from mowca import deep

            last = next((m for m in reversed(self._context.get_messages())
                         if m.get("role") == "user" and isinstance(m.get("content"), str)), None)
            if last is None or not said_by_person(last["content"]):
                return                               # Mowca's own prompts: greetings, news
            if any(mark in last["content"] for mark in deep.SENT) or \
                    deep._THOUGHT_PROMISE.search(plain(reply)):
                return      # sent off already, or a promise the ThoughtKeeper keeps
            text = unstamp(last["content"])
            said, _, notes = text.partition("\n[")
            if disputes(said):               # unless a rule took the doubt (irish.py's)
                if not grounded(notes):
                    self._disputed(reply)
                return
            reason = gate(said, reply, noted=grounded(notes))
            if reason is None:
                return
            self._spawn(self._check(said.strip(), reply, reason))

        def _spawn(self, coro) -> None:
            task = asyncio.create_task(coro)
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        def _disputed(self, reply: str) -> None:
            """The person doubts the answer: the question before the doubt is checked,
            with every reply Mowca gave to it since."""
            messages = self._context.get_messages()
            before = next((m["content"] for m in reversed(messages) if m.get("role") ==
                           "assistant" and isinstance(m.get("content"), str)), "")
            if before.rstrip().endswith("?"):
                return                       # "I don't think so" to "Want me to…?": a no
            for i in range(len(messages) - 2, -1, -1):
                m = messages[i]
                if m.get("role") != "user" or not isinstance(m.get("content"), str) \
                        or not said_by_person(m["content"]):
                    continue
                question, _, notes = unstamp(m["content"]).partition("\n[")
                question = question.strip()
                if not question or disputes(question) or (
                        _SMALL_TALK.match(question) and len(question.split()) <= 6):
                    continue
                break
            else:
                return
            if grounded(notes) or question in self._doubted:
                return                       # a rule's answer, or being checked already
            self._doubted.add(question)
            replies = [r["content"] for r in messages[i + 1:]
                       if r.get("role") == "assistant" and isinstance(r.get("content"), str)]
            said = " / ".join([*replies, reply])
            self._log(f"doubt: the answer to {question!r} is doubted — checking it")
            self._spawn(self._check(question, said, "disputed", doubted=True, last=reply))

        async def _check(self, said: str, reply: str, reason: str,
                         doubted: bool = False, last: str | None = None) -> None:
            started = time.perf_counter()
            today = time.strftime("%A %-d %B %Y", time.localtime(self._clock()))
            try:
                got = await asyncio.to_thread(check, self._llm["base_url"], self._llm["model"],
                                              said, reply, today)
            except Exception as exc:  # a failed check is only a missed chance
                self._log(f"doubt: the check failed — {exc!r}")
                if not doubted:
                    return
                got = {}                     # doubted: researched as asked
            ms = round((time.perf_counter() - started) * 1000)
            wanted = doubted or bool(got.get("check"))
            free = bool(self._spark_free())
            entry = {"ts": self._clock(), "mode": self._mode, "gate": reason,
                     "check": wanted, "why": got.get("why"), "question": got.get("question"),
                     "said": said, "reply": reply[:600], "spark_free": free, "ms": ms}
            try:
                self._write(entry)
            except OSError as exc:
                self._log(f"doubt: not recorded — {exc}")
            if not wanted:
                self._log(f"doubt: {reason}, checked — not needed ({ms} ms)")
                return
            question = (got.get("question") or said).strip()
            if self._mode != "on":
                self._log(f"doubt: would research ({self._mode}) — {question!r} "
                          f"[{reason}/{got.get('why')}; the Spark "
                          f"{'free' if free else 'busy'}; check {ms} ms]")
                return
            self._research(question, last or reply, reason, got.get("why"), free)

        def _research(self, question: str, reply: str, reason: str, why: str | None,
                      free: bool) -> None:
            """The Spark checks the reply, if it may: free, nothing of ours running, and
            fewer than PER_HOUR this hour."""
            from mowca import deep

            why_not = None
            now = self._clock()
            self._started = [t for t in self._started if now - t < 3600]
            if self._desk is None or self._ask is None:
                why_not = "no Spark"
            elif not free:
                why_not = "the Spark is busy"
            elif any(j.by == deep.RESEARCH for j in self._desk.pending()):
                why_not = "one is running already"
            elif len(self._started) >= PER_HOUR:
                why_not = f"{PER_HOUR} this hour already"
            if why_not:
                self._log(f"doubt: not researched — {why_not}: {question!r} [{reason}/{why}]")
                return
            request = RESEARCH_REQUEST.format(question=question)
            if reason == "disputed":
                request = request[:-1] + DOUBTED + "]"
            # the reply is not in the context yet (the aggregator is downstream): added
            messages = [*deep.conversation(self._context.get_messages(), self._turns),
                        {"role": "assistant", "content": reply},
                        {"role": "user", "content": request}]
            job = self._desk.start(question, messages, ask=self._ask, by=deep.RESEARCH,
                                   keep=lambda j: bool(j.answer) and not agreed(j.answer))
            if job is None:
                self._log(f"doubt: not researched — the desk is full: {question!r}")
                return
            self._started.append(now)
            self._log(f"doubt: researching #{job.id} — {question!r} [{reason}/{why}]; told "
                      f"only if it corrects what was said")

        async def cleanup(self) -> None:
            for t in list(self._tasks):
                t.cancel()
            await super().cleanup()
except ModuleNotFoundError:  # pragma: no cover
    DoubtWatcher = None  # type: ignore[assignment,misc]


if __name__ == "__main__":  # pragma: no cover
    if sys.argv[1:2] == ["report"]:
        print(report(days=float(sys.argv[2]) if len(sys.argv) > 2 else 7.0))
    else:
        print("usage: python -m mowca.doubt report [DAYS]")
