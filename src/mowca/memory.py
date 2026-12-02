"""Remembering: "please remember that Sam is my son", "forget that", "what do you
remember?" — facts the household tells Mowca, kept for good.

- **Whose:** every fact is its teller's, by voice (voices.py; typed: `[memory]
  typed_owner`). Mowca knows everyone's facts; each person can change or forget only
  their own. An unknown voice can't save or forget.
- **Asked first:** the fast LLM turns the words into one plain fact in the third person
  ("Sam is Alex's son"), says whether it matters in most conversations (pinned) or
  only when its subject comes up, and which of the teller's own facts it replaces;
  Mowca reads it back — "I'll remember that Sam is your son — right?" — and saves on
  yes. Forgetting is asked the same way.
- **Known how:** pinned facts are in the system prompt (`block()`), refreshed when a
  conversation starts — never mid-conversation, where it would make the LLM read the
  whole conversation again; within one, the asked-and-saved exchange itself tells it.
  The others come as a note when a message names their subject, and for "do you
  remember…?" / "what do you remember?".
- **Where:** ~/.mowca/memory.db (mode 600), never leaving the LAN (the LLM on gpubox
  reads it as it reads everything else).
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ASK_S = 120.0                  # a "right?" left unanswered this long is dropped
MAX_PINNED = 30                # in the system prompt; more stay recallable

# what may come before it: "no, just remember the fact that I…" was missed
_LEAD = (r"(?:(?:ok(?:ay)?|so|and|also|please|mowca|hey mowca|no|nope|yes|yeah|just|"
         r"actually|well|then|but|instead|oh|right|now|alright|sorry|wait)\W+)*")
_REMEMBER = re.compile(
    r"^\W*" + _LEAD + r"(?:can you |could you |would you |i want you to |i'd like you to "
    r"|i need you to )?(?:please |just )?(?:remember|keep in mind|note down|make a note|"
    r"don't forget)\W+(?:for me\W+)?(?:the fact that\W+|that\W+|this\W+|:\s*)?"
    r"(?P<what>.+)$|"
    r"^\W*(?:proszę\W+)?(?:zapamiętaj|zapamiętasz|pamiętaj)\W+(?:że\W+|to\W+)?(?P<pl>.+)$",
    re.I)
_FORGET = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|so|and|please|mowca)\W+)*(?:can you |could you |please )?forget"
    r"\W+(?:that|what i (?:said|told you)(?: about)?|about|the fact that)\b\W*(?P<what>.*)$|"
    r"^\W*(?:proszę\W+)?zapomnij\W+(?:że|to|o tym,? że|o)\b\W*(?P<pl>.*)$", re.I)
# "forget it", "ah, forget about it": never mind — not a fact to forget
_NEVER_MIND = re.compile(r"^\W*(?:\w+\W+)?forget (?:it|about it)\W*$", re.I)
# remembering mentioned but not caught: the LLM must not say it saved anything
_MENTIONS = re.compile(r"\b(?:remember|keep in mind|note (?:that|this|down)|don't forget|"
                       r"zapamiętaj|zapamiętasz)\b", re.I)
_NOT_A_REQUEST = re.compile(r"\b(?:do you|did you|can you|i|we|you|they|he|she)\s+"
                            r"remember\b(?!\s+(?:that|the fact))|\bremember when\b", re.I)
_RECALL = re.compile(
    r"\b(?:do you remember|what do you remember|what have i asked you to remember|what did "
    r"i ask you to remember|what do you know about (?:me|us|the house|our)|"
    r"czy pamiętasz|co pamiętasz|co wiesz o (?:mnie|nas))\b", re.I)
_YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|right|correct|exactly|that's right|that's it|"
                  r"sure|ok(?:ay)?|please do|do it|tak|dobrze|zgadza się|właśnie|jasne)\b",
                  re.I)
_NO = re.compile(r"^\W*(?:no|nope|wrong|not quite|that's not|don't|cancel|never mind|nie|"
                 r"źle|anuluj)\b", re.I)
_POLISH = re.compile(r"[ąćęłńóśźż]|\b(?:zapamiętaj|zapomnij|pamiętasz|że|mój|moja|nasz)\b",
                     re.I)
# moments are calc.py's ("remember this moment", "remember the time")
_MOMENT = re.compile(r"^\W*(?:(?:the|this|that|the current|the exact)\s+)?(?:moment|time|"
                     r"exact time|point in time|timestamp)\b", re.I)
_STOP = frozenset(("a", "an", "the", "and", "or", "but", "of", "to", "in", "on", "at", "for",
    "from", "with", "about", "by", "is", "are", "was", "were", "be", "been", "it", "its",
    "this", "that", "these", "those", "there", "here", "what", "which", "who", "when", "where",
    "why", "how", "do", "does", "did", "i", "you", "he", "she", "we", "they", "me", "my",
    "your", "our", "their", "his", "her", "him", "us", "them", "have", "has", "had", "not",
    "no", "yes", "remember", "please", "mowca", "something", "anything"))


@dataclass
class Fact:
    id: int
    fact: str
    owner: str
    pinned: bool
    said: str
    created: float


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-ząćęłńóśźż0-9']+", text.lower()) if w not in _STOP
            and len(w) > 2}


# ---------------------------------------------------------------------- store ----

class Memory:
    def __init__(self, path: str | Path = "~/.mowca/memory.db") -> None:
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = not self.path.exists()
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        if new:
            os.chmod(self.path, 0o600)
        self.db.execute("create table if not exists facts (id integer primary key, fact text "
                        "not null, owner text not null, pinned integer not null, said text, "
                        "created real not null)")
        self.db.commit()

    def all(self) -> list[Fact]:
        return [Fact(r[0], r[1], r[2], bool(r[3]), r[4] or "", r[5]) for r in
                self.db.execute("select id, fact, owner, pinned, said, created from facts "
                                "order by created")]

    def get(self, fid: int) -> Fact | None:
        return next((f for f in self.all() if f.id == fid), None)

    def add(self, fact: str, owner: str, pinned: bool, said: str, replaces=(),
            now: float | None = None) -> int:
        for fid in replaces:                       # only the teller's own facts
            self.db.execute("delete from facts where id = ? and owner = ?", (fid, owner))
        cur = self.db.execute("insert into facts (fact, owner, pinned, said, created) "
                              "values (?, ?, ?, ?, ?)",
                              (fact, owner, int(pinned), said, now or time.time()))
        self.db.commit()
        return cur.lastrowid

    def forget(self, fid: int, owner: str) -> bool:
        cur = self.db.execute("delete from facts where id = ? and owner = ?", (fid, owner))
        self.db.commit()
        return cur.rowcount > 0

    def pinned(self) -> list[Fact]:
        return [f for f in self.all() if f.pinned][-MAX_PINNED:]

    def about(self, text: str, limit: int = 5) -> list[Fact]:
        """Facts not in the prompt whose subject the text names: two shared words, or a
        shared name ("Sam")."""
        pinned = {f.id for f in self.pinned()}
        words = _words(text)
        names = set(re.findall(r"\b[A-ZĄĆĘŁŃÓŚŹŻ][a-ząćęłńóśźż]+", text)) - {"I"}
        out = []
        for f in self.all():
            if f.id in pinned:
                continue
            common = words & _words(f.fact)
            if len(common) >= 2 or (names & set(re.findall(r"\b[A-Z][\w']+", f.fact))):
                out.append(f)
        return out[-limit:]


def _when(ts: float) -> str:
    return time.strftime("%-d %b %Y", time.localtime(ts))


def listed(facts: list[Fact]) -> str:
    return "\n".join(f"- {f.fact} (told by {f.owner}, {_when(f.created)})" for f in facts)


def block(memory: Memory | None) -> str:
    """The pinned facts, for the system prompt; "" when there are none."""
    facts = memory.pinned() if memory is not None else []
    if not facts:
        return ""
    return ("Things the household asked you to remember (\"Mowca\" in them is you) — true "
            "unless someone tells you otherwise; use them when they matter, never recite "
            "them unasked:\n"
            + listed(facts))


# ----------------------------------------------------------------- the LLM ----

REMEMBER_PROMPT = (
    "You keep the household's facts for Mowca, a voice assistant at home. {owner} asked "
    "Mowca to remember something. Facts already kept (id, who told it, fact):\n{facts}\n\n"
    "Reply with JSON only, no other text: {{\"fact\": what to remember as one short "
    "sentence in English, in the third person, naming people (\"{owner}\" for I, me, my), "
    "\"back\": the same said back to {owner} by Mowca — {owner} is you, Mowca is I (\"I'm "
    "in the living room\") — short, in the language they used, no greeting or filler, "
    "\"pinned\": true when it matters in most "
    "conversations (who people are, "
    "where Mowca is, the household, pets, names, how Mowca should talk), false when it "
    "matters only when its subject comes up (a number, a detail, a one-off), \"replaces\": "
    "[ids of facts told by {owner} that this one updates or contradicts]}}. Words like "
    "'this', 'it', 'that course' mean what the conversation before was about: name it in "
    "the fact. Nothing to remember: {{\"fact\": \"\"}}.")
FORGET_PROMPT = (
    "You keep the household's facts for Mowca, a voice assistant at home. {owner} asked "
    "Mowca to forget something. Facts kept (id, who told it, fact):\n{facts}\n\nReply with "
    "JSON only: {{\"id\": the id of the fact they mean, or null if none, \"back\": that "
    "fact said back to {owner}, in the second person, short, in the language they used, no "
    "filler}}.")


def _kept(memory: Memory) -> str:
    facts = memory.all()
    return "\n".join(f"{f.id} | {f.owner} | {f.fact}" for f in facts) or "(none)"


def llm_json(base_url: str, model: str, system: str, said: str,
             timeout: float = 6.0) -> dict:
    body = {"model": model, "max_tokens": 200, "temperature": 0,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": said}]}
    request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions",
                                     json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = json.load(response)["choices"][0]["message"].get("content") or ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else {}


# ----------------------------------------------------------------- deciding ----

def before(messages: list[dict], turns: int = 4) -> str:
    """The last few exchanges before the newest message, as plain lines: what "this"
    and "it" refer to."""
    from mowca.clock import unstamp

    lines = []
    for m in messages[:-1][-2 * turns:]:
        content = m.get("content")
        if m.get("role") in ("user", "assistant") and isinstance(content, str):
            text = unstamp(content).split("\n[")[0].strip()
            if text and not text.startswith("["):
                who = "Person" if m["role"] == "user" else "Mowca"
                lines.append(f"{who}: {text[:300]}")
    return "\n".join(lines)


_STAMP_VOICE = re.compile(r"^\[[^\]]*?, voice: ([^\],]+)")   # ", screen showed: …" may follow


def stamp_voice(text: str) -> str | None:
    """The voice in the time stamp (voices.py) as written — "unknown" included — or None
    when there is none (typed, or voices off)."""
    m = _STAMP_VOICE.match(text)
    return m.group(1).strip() if m else None


def owner_of(voice: str | None, typed_owner: str) -> str | None:
    """Whose words: the voice's name; typed (no voice in the stamp): typed_owner; an
    unknown or uncertain voice: None."""
    if voice is None:
        return typed_owner or None
    v = voice.strip()
    if not v or v.lower().startswith(("unknown", "can't tell", "cannot tell", "?")):
        return None
    return v.split(",")[0].strip()


def wants(said: str) -> tuple[str, str] | None:
    """("remember" | "forget" | "recall", the words) or None."""
    m = _FORGET.match(said)
    if m and not _NEVER_MIND.match(said):
        return "forget", (m.group("what") or m.group("pl") or "").strip()
    m = _REMEMBER.match(said)
    if m:
        what = (m.group("what") or m.group("pl") or "").strip()
        if what and not _MOMENT.match(what) and len(what.split()) >= 2 \
                and not re.match(r"(?:when|how|what|who|where|if|whether)\b", what, re.I):
            return "remember", what              # "remember when we…?" asks, not tells
    if _RECALL.search(said):
        return "recall", said
    return None


@dataclass
class Asked:
    kind: str                  # "remember" | "forget"
    owner: str
    at: float
    polish: bool
    fact: str = ""
    pinned: bool = False
    replaces: tuple[int, ...] = ()
    said: str = ""
    fid: int = 0
    back: str = ""


_FILLER = re.compile(r"^\W*(?:(?:got it|okay|ok|sure|alright|right|noted|dobrze|jasne)\W+|"
                     r"i(?:'ll|'ve| will| have) (?:remember(?:ed)?|forget|forgotten|"
                     r"note[d]?|keep in mind)(?: that)?\W*|zapami[ęe]tam,? (?:że)?\W*|"
                     r"zapomn[ęe],? (?:że)?\W*)+", re.I)


def tidy(back: str) -> str:
    """The read-back as it follows "I'll remember that": no "Got it,", and lower case
    unless it starts with a name ("the Wi-Fi password…", "Sam is your son")."""
    back = _FILLER.sub("", back.strip()).rstrip(". —-?")
    first = back.split(" ", 1)[0]
    if first in ("The", "A", "An", "Your", "Our", "My", "You", "You're", "There", "It",
                 "Twój", "Twoja", "Masz", "Mamy", "Nasz", "Nasza", "Jest"):
        back = back[0].lower() + back[1:]
    return back


def question(asked: Asked) -> str:
    if asked.kind == "remember":
        return (f"Zapamiętam, że {asked.back} — dobrze?" if asked.polish else
                f"I'll remember that {asked.back} — right?")
    return (f"Zapomnę, że {asked.back} — dobrze?" if asked.polish else
            f"I'll forget that {asked.back} — right?")


def done(asked: Asked) -> str:
    if asked.kind == "remember":
        return "Zapamiętane." if asked.polish else "Saved — I'll remember."
    return "Zapomniane." if asked.polish else "Done — I've forgotten it."


try:
    from pipecat.frames.frames import Frame, LLMContextFrame, TTSSpeakFrame
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.clock import said_by_person, unstamp
    from mowca.inject import ContextInjector, person_said

    class MemoryKeeper(FrameProcessor):
        """Before the LLM: "remember that…" and "forget that…" are asked back and done
        here; a yes or no to the question too."""

        def __init__(self, memory: Memory, llm: dict, typed_owner: str = "",
                     voice_of: Callable[[str], str | None] | None = None,
                     show: Callable[[str], object] | None = None,
                     log: Callable[[str], None] | None = None,
                     clock: Callable[[], float] = time.time) -> None:
            super().__init__()
            self._memory, self._llm, self._typed = memory, llm, typed_owner
            self._voice_of = voice_of or stamp_voice
            self._show = show or (lambda s: None)
            self._log = log or (lambda m: None)
            self._clock = clock
            self.asked: Asked | None = None
            self._mine: set[str] = set()     # what this rule said in the conversation

        def _about_memory(self, messages: list[dict] | None) -> bool:
            """The talk was just about kept facts: Mowca's last reply was this rule's
            (saved, forgotten, asked back), or answered a message carrying them."""
            if not messages:
                return False
            replies = [i for i, m in enumerate(messages[:-1]) if m.get("role") == "assistant"]
            if not replies:
                return False
            last = replies[-1]
            if messages[last].get("content") in self._mine:
                return True
            asked = next((m.get("content") for m in reversed(messages[:last])
                          if m.get("role") == "user"), None)
            return isinstance(asked, str) and "[Remembered" in asked

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                messages = frame.context.get_messages()
                last = messages[-1] if messages else None
                content = last.get("content") if last else None
                if last is not None and last.get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    said = unstamp(person_said(messages)).split("\n")[0].strip()
                    reply = await self._answer(said, content, messages)
                    if reply is not None:
                        self._mine.add(reply)
                        frame.context.add_message({"role": "assistant", "content": reply})
                        await self.push_frame(TTSSpeakFrame(reply, append_to_context=False))
                        return                         # answered here: not for the LLM
            await self.push_frame(frame, direction)

        async def _answer(self, said: str, stamped: str,
                          messages: list[dict] | None = None) -> str | None:
            import asyncio

            from mowca.activity import BOARD

            owner = owner_of(self._voice_of(stamped), self._typed)
            asked, self.asked = self.asked, None
            if asked is not None and self._clock() - asked.at <= ASK_S \
                    and len(said.split()) <= 8:
                if owner != asked.owner:
                    pass                               # someone else spoke: not an answer
                elif _YES.match(said):
                    return self._do(asked)
                elif _NO.match(said):
                    self._log(f"memory: not {asked.kind} — {asked.fact or asked.back!r}")
                    return "Dobrze, nie." if asked.polish else "Okay, I won't."
            found = wants(said)
            if found is None or found[0] == "recall":
                return None
            kind, what = found
            if kind == "forget" and what.strip(" .!?").lower() in ("", "that", "this", "it") \
                    and not self._about_memory(messages):
                # "Forget that." after some confusion is "never mind" — not the last fact
                # kept, asked back for forgetting
                self._log(f"memory: {said!r} — no kept fact was spoken of; left to the LLM")
                return None
            BOARD.begin("rules", mark=False)
            BOARD.end("rules", used=True)
            polish = bool(_POLISH.search(said))
            if owner is None:
                self._log(f"memory: {kind} refused — the voice is not known")
                return ("Nie rozpoznaję twojego głosu, więc nie mogę tego zapisać jako "
                        "twojego." if polish else
                        "I couldn't tell whose voice that was, so I can't keep it as yours — "
                        "could you say it again, a bit longer?")
            try:
                if kind == "remember":
                    # the turns before: "I attend this course" names the course
                    asked = (f"Conversation before:\n{before(messages or [])}\n\nThey said: "
                             f"{said}" if before(messages or []) else said)
                    got = await asyncio.to_thread(
                        llm_json, self._llm["base_url"], self._llm["model"],
                        REMEMBER_PROMPT.format(owner=owner, facts=_kept(self._memory)), asked)
                    fact = (got.get("fact") or "").strip()
                    if not fact:
                        return None                    # nothing to keep: the LLM answers
                    mine = {f.id for f in self._memory.all() if f.owner == owner}
                    replaces = tuple(i for i in got.get("replaces") or [] if i in mine)
                    self.asked = Asked("remember", owner, self._clock(), polish, fact,
                                       bool(got.get("pinned")), replaces, said,
                                       back=tidy(got.get("back") or "") or tidy(fact))
                else:
                    if not what or re.match(r"^\W*$", what):     # "forget that": the last
                        mine = [f for f in self._memory.all() if f.owner == owner]
                        if not mine:
                            return ("Nie zapisałem niczego od ciebie." if polish else
                                    "I haven't kept anything from you.")
                        f = mine[-1]
                        got = await asyncio.to_thread(
                            llm_json, self._llm["base_url"], self._llm["model"],
                            FORGET_PROMPT.format(owner=owner, facts=f"{f.id} | {f.owner} | "
                                                 f"{f.fact}"), f"forget: {f.fact}")
                        got["id"] = f.id
                    else:
                        got = await asyncio.to_thread(
                            llm_json, self._llm["base_url"], self._llm["model"],
                            FORGET_PROMPT.format(owner=owner, facts=_kept(self._memory)), said)
                    f = self._memory.get(got.get("id")) if got.get("id") else None
                    if f is None:
                        return ("Nie mam niczego takiego zapisanego." if polish else
                                "I don't have anything like that kept.")
                    if f.owner != owner:
                        self._log(f"memory: {owner} can't forget {f.owner}'s {f.fact!r}")
                        return (f"To zapisał(a) {f.owner} — tylko {f.owner} może to zmienić."
                                if polish else
                                f"That one was {f.owner}'s — only {f.owner} can change it.")
                    self.asked = Asked("forget", owner, self._clock(), polish, f.fact,
                                       fid=f.id,
                                       back=tidy(got.get("back") or "") or tidy(f.fact))
            except (OSError, ValueError, KeyError) as exc:
                self._log(f"memory: the LLM failed — {exc!r}")
                return ("Nie udało mi się tego teraz zapisać." if polish else
                        "I couldn't work that out just now — try again in a moment?")
            self._log(f"memory: asking {owner} — {kind} {self.asked.fact!r}"
                      + (" (pinned)" if self.asked.pinned else ""))
            return question(self.asked)

        def _do(self, asked: Asked) -> str:
            if asked.kind == "remember":
                fid = self._memory.add(asked.fact, asked.owner, asked.pinned, asked.said,
                                       asked.replaces)
                self._log(f"memory: #{fid} kept for {asked.owner} — {asked.fact!r}"
                          + (" (pinned)" if asked.pinned else "")
                          + (f", replacing {list(asked.replaces)}" if asked.replaces else ""))
                self._show("Remembered" if not asked.polish else "Zapamiętane")
            else:
                self._memory.forget(asked.fid, asked.owner)
                self._log(f"memory: #{asked.fid} forgotten for {asked.owner} — "
                          f"{asked.fact!r}")
                self._show("Forgotten" if not asked.polish else "Zapomniane")
            return done(asked)

    class MemoryInjector(ContextInjector):
        """Facts not in the prompt, when a message names their subject; everything kept,
        for "what do you remember?"."""

        marks = ("[Remembered",)

        def __init__(self, memory: Memory, log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._memory, self._log = memory, log or (lambda m: None)

        async def note(self, text: str, messages: list[dict]) -> str | None:
            said = unstamp(text).split("\n")[0]
            found = wants(said)
            if found and found[0] == "recall":
                facts = self._memory.all()
                self._log(f"memory: recall — {len(facts)} fact(s)")
                if not facts:
                    return ("[Remembered: nothing yet — nobody has asked Mowca to remember "
                            "anything. Say so.]")
                return ("[Remembered — everything the household asked you to remember "
                        "(\"Mowca\" in them is you; who told you, when):\n" + listed(facts)
                        + "\nSay them from your own point of view (Mowca is I; the person is "
                        "you), answer from these only; "
                        "what is not here you don't remember — say so, never guess.]")
            if found and found[0] == "forget":       # the keeper left it: "never mind"
                self._log("memory: 'forget that' as never mind — told so")
                return ("[Nothing was forgotten from your memory: here \"forget that\" means "
                        "never mind — drop what was being talked about, briefly; never say "
                        "you have forgotten or deleted anything.]")
            facts = self._memory.about(said)
            if _MENTIONS.search(said) and not _NOT_A_REQUEST.search(said) and not found:
                self._log("memory: 'remember' mentioned, not asked as a fact — told so")
                return ("[Nothing was saved to your memory this turn. If they want you to "
                        "remember something, ask them to say it as \"remember that …\"; "
                        "never say you will remember it or have noted it.]")
            if not facts:
                return None
            self._log(f"memory: {len(facts)} fact(s) about it")
            return ("[Remembered, and may matter here (\"Mowca\" is you; who told you, "
                    "when):\n"
                    + listed(facts) + "]")
except ModuleNotFoundError:  # pragma: no cover
    MemoryKeeper = MemoryInjector = None  # type: ignore[assignment,misc]
