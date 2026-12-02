"""Is it for Mowca? Words said near it are not always said to it: over the TV, the
transcriber made turns of "I hope you enjoyed this video", "he said, he said…" and
"she's talking about something else" — which skipped the music track.

So, with [address] on, a person's turn reaches the rules and the LLM only when
- it names Mowca, anywhere in it ("Mowca, what time is it?", "…, Mówco?"; NAME);
- or it comes in a conversation: a turn was let through, Mowca replied in it, greeted
  someone arriving, or told an answer someone had asked for (the Spark's),
  less than window_s ago — anyone's turn, Sam joining in
  as much as Alex who began it (each still labelled with their voice);
- or it is a command of the music's ("skip", "louder", "play some music"), or comes
  while a timer or alarm rings ("snooze").
With nobody in the presence sensor's view the mic stays open (presence.PresenceGate,
`names`), so the name works from behind its back; with no conversation going, nothing
else said there gets an answer. Typed turns are always for Mowca (text mode has no
gate). A turn that is not is taken out of the conversation unanswered. If it had cut
Mowca off, Mowca carries on from the sentence it was saying ("As I was saying — …").

**Told to keep quiet** ("Mowca, stop talking", "shut up now", "nie odzywaj się, Mowca";
HUSH — the whole turn, so "he told me to shut up" is not one), said to it or over its
speech, Mowca says "Okay." and keeps quiet until it is called by name: every other turn
is kept in the conversation, marked as overheard (OVERHEARD), and answered by nothing —
not the rules, not the LLM. It goes on listening and transcribing; the music plays on
and the jobs run (the Spark); what they would tell waits, as the arrival
greeting does; a ringing timer or alarm still rings and still takes "stop". This works
with [address] off too — then only the quiet is gated.

**Quiet means quiet**: only a call wakes it — the name at the start or the
end of a sentence, or set off by commas ("Mowca, …", "…, Mowca?", "okay, Mowca"), never
Whisper giving back its own prompt around the name ("Here we go to Mowca in
Kinsale.", "Talking to Mowca in Kinsale." over a video woke it twice in two
minutes); "don't speak" counts in a sentence of its own ("You were supposed to not
speak. Don't speak."); and the quiet outlasts a restart (Window's `path`).

Whisper is given HINT as its prompt, so it spells the name: without it "Movtsa" came
out "Mavsa", "Movtu", or nothing; with it "Mowca" (5 of 5). Noise it
turned into the prompt itself ("Mowca, Mowca." for silence, with the hint "Mowca,
Mówca.") — this one it never did, and an echo of it is dropped as noise all the same.
"""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

HINT = "Talking to Mowca."
WINDOW_S = 30.0

# English ears and Polish cases: Mowca / Mówca, the vocative Mówco, Mowcy, Mowcę …;
# what Whisper or a speaker makes of it — Moca, Mocca, Mocha, Moka, Mokka, Movtza
_NAME = re.compile(r"\b(?:m[oó]wc[aoyeęą]|mo(?:c|cc|k|kk)a|mocha|moo?v[tc]?[sz]ah?|mo[wf]tsa|"
                   r"mofca)\b", re.I)
# "Mówco, jaka jest pogoda?" came out "Mów co, jaka jest pogoda?" — at the start, with
# its comma only ("mów co chcesz" is "say what you like")
_SAY_WHAT = re.compile(r"^\W*m[oó]w co\s*,", re.I)
# the coffee, not Mowca: "a mocha, please", "kawa mokka"
_COFFEES = {"moca", "mocca", "mocha", "moka", "mokka"}
_BEFORE = re.compile(r"\b(?:a|an|the|one|two|my|your|iced|white|large|small|medium|"
                     r"caff?[eè]|caf[eé]|kaw[aęy]|kawiarka)\W*$", re.I)
_AFTER = re.compile(r"^\W*(?:latte|coffee|frappuccino|cake|kaw[aęy]|pot|chocolate|"
                    r"express|beans?)\b", re.I)
# the forms one calls it by: taken off the ends ("mowcy nie ma", "Mowca isn't here", stays)
_CALL = r"(?:m[oó]wc[ao]|mo(?:c|cc|k|kk)a|mocha|moo?v[tc]?[sz]ah?|mo[wf]tsa|mofca|m[oó]w co)"
_GREETING = r"(?:(?:hey|hi|hello|ok(?:ay)?|so|well|hej|cze[śs][ćc]|halo|dobra|s[łl]uchaj)\W+)?"


# "stop talking", "be quiet", "przestań mówić", "bądź cicho" — the whole turn, the name off
_PLEASE_EN = r"(?:ok(?:ay)?|now|please|just|and|so|hey|alright|right|oh|yes|no|can you|could you|" \
             r"would you|will you|god|oh god|come on|i said|i told you)"
_PLEASE_PL = r"(?:proszę|prosze|dobra|dobrze|teraz|już|juz|możesz|mozesz|no|a|i|to|weź|wez)"
_LATER = (r"(?:now|please|for now|for a (?:bit|while|moment|minute)|already|ok(?:ay)?|thanks|"
          r"thank you|right now|teraz|proszę|prosze|już|juz|na (?:chwilę|chwile|razie|moment)|"
          r"dzięki|dzieki|dziękuję|dziekuje)")
_HUSH_EN = (r"(?:(?:stop|quit) (?:talking|speaking|chatting|answering|responding|replying)|"
            r"(?:do not|don['\u2019]?t) (?:talk|speak|say anything|answer|respond|reply|"
            r"interrupt)(?: any ?more)?|shut up|shush|hush|zip it|pipe down|quiet|"
            r"(?:be|keep|stay|go|remain) (?:quiet|silent)|not (?:a|another) word|"
            r"go to sleep|(?:enough|no more) talking|quiet mode|silent mode)")
_HUSH_PL = (r"(?:przestań|przestan|przestańcie|przestancie) (?:mówić|mowic|gadać|gadac|"
            r"się odzywać|sie odzywac|odpowiadać|odpowiadac)|"
            r"nie (?:mów|mow|gadaj|odzywaj się|odzywaj sie|odpowiadaj|przeszkadzaj)(?: nic)?|"
            r"(?:bądź|badz|siedź|siedz) cicho|cicho(?: bądź| badz| sza)?|cisza|sza|"
            r"zamknij się|zamknij sie|zamilcz|milcz|ucisz się|ucisz sie|ani słowa|ani slowa|"
            r"idź spać|idz spac|tryb cichy")
# the name may stand among the lead-in words: "Okay, now Mowca don't speak." was answered
# with the Pi's uptime — unnamed() takes the name off only at the ends
HUSH = {lang: re.compile(rf"^\W*(?:(?:{lead}|{_CALL})\W+)*(?:{core})(?:\W+{_LATER})*\W*$",
                         re.I)
        for lang, lead, core in (("en", _PLEASE_EN, _HUSH_EN), ("pl", _PLEASE_PL, _HUSH_PL))}
QUIET_SAYS = {"en": "Okay.", "pl": "Dobrze."}
OVERHEARD = "[Overheard while told to keep quiet — not said to you, left unanswered.]"
KEEP_OVERHEARD = 40          # turns kept while quiet; older ones go (a TV on for hours)
JUST_SPOKE_S = 5.0           # "shut up" right after Mowca spoke is to it, window or not


def hushes(text: str) -> str | None:
    """"Stop talking" and its kin, in English or Polish: the language, or None — the whole
    turn, or a sentence of its own in it ("You were supposed to not speak. Don't speak.",
    "We don't speak. Mowca, don't speak.")."""
    for part in [text, *re.split(r"(?<=[.!?])\s+", text.strip())]:
        plain = unnamed(part)
        lang = next((lang for lang, rx in HUSH.items() if rx.match(plain)), None)
        if lang:
            return lang
    return None


def _words(text: str) -> list[str]:
    return re.findall(r"[a-ząćęłńóśźż0-9']+", text.lower())


# Whisper's prompt around the name — "talking to" before it, "in Kinsale, Cork"
# after it (set_hint): the name with either is the prompt given back, not a call
_ECHO = {"before": ["talking", "to"], "after": []}


def set_hint(hint: str) -> None:
    """The prompt Whisper is given ([address] stt_hint): what it says around the name."""
    m = _NAME.search(hint or "")
    _ECHO["before"] = _words(hint[:m.start()])[-2:] if m else []
    _ECHO["after"] = _words(hint[m.end():])[:2] if m else []


def _alike(heard: list[str], hint: list[str]) -> bool:
    """The hint's words as Whisper gives them back, spelling aside: "in Kinsal" for
    "in Kinsale"."""
    from difflib import SequenceMatcher

    return len(heard) == len(hint) and all(
        a == b or (len(b) > 3 and SequenceMatcher(None, a, b).ratio() >= 0.75)
        for a, b in zip(heard, hint, strict=True))


def _echo(text: str, m: re.Match) -> bool:
    before, after = _words(text[:m.start()]), _words(text[m.end():])
    lead, tail = _ECHO["before"], _ECHO["after"]
    return bool((lead and _alike(before[-len(lead):], lead))
                or (tail and _alike(after[:len(tail)], tail))
                or (len(tail) > 1 and _alike(after[:1], tail[1:2])))   # "Mowca Kinsale"


def _calls(text: str) -> list[re.Match]:
    """The places `text` names Mowca (the coffee and Whisper's prompt left out)."""
    out = []
    for m in _NAME.finditer(text):
        if m.group(0).lower() in _COFFEES and (_BEFORE.search(text[:m.start()])
                                               or _AFTER.match(text[m.end():])):
            continue
        if _echo(text, m):
            continue
        out.append(m)
    return out


_OPENS = re.compile(rf"(?:^|[.!?,;:\u2014\u2013-])\W*{_GREETING}$|(?:^|[.!?,;:]\s*)"
                    r"(?:(?:hey|hi|hello|ok(?:ay)?|oh|so|well|dear|now|right|hej|halo|"
                    r"dobra|słuchaj|sluchaj)\W+)+$", re.I)
_CLOSES = re.compile(r"^\s*(?:$|[.!?,;:\u2014\u2013])")
# the word right before the name makes it a word about Mowca, not a call: "What did you
# say to Mowca?", "This is Mowca.", "…talked about speed to Mowca, which…" (Nov 2026)
_ABOUT = frozenset((
    "to", "about", "with", "for", "of", "at", "from", "by", "on", "into", "is", "was",
    "are", "were", "be", "called", "named", "meet", "ask", "tell", "like", "love", "the",
    "a", "this", "that", "my", "our", "your", "his", "her", "their", "o", "z", "do", "dla",
    "jest", "to"))
_LAST_WORD = re.compile(r"([^\W\d_]+)\s+$")


def _about(text: str, m: re.Match) -> bool:
    w = _LAST_WORD.search(text[:m.start()])
    return bool(w) and w.group(1).lower() in _ABOUT


def called(text: str) -> bool:
    """Is Mowca called — the name at a sentence's start or end, or set off by commas: what
    wakes it from keeping quiet. "Mowca, …", "Hey Mowca", "…, Mowca?", "Okay, Mowca." do;
    "Here we go to Mowca in Kinsale" does not."""
    if _SAY_WHAT.match(text):
        return True
    return any((_OPENS.search(text[:m.start()]) or _CLOSES.match(text[m.end():]))
               and not _about(text, m) for m in _calls(text))


def named(text: str) -> bool:
    """Does `text` name Mowca?"""
    return bool(_SAY_WHAT.match(text) or _calls(text))


def unnamed(text: str) -> str:
    """`text` without the name it begins or ends with ("Mowca, skip" → "Skip"; "what's
    the time, Mowca?" → "What's the time?"), so the rules read the request; the name
    inside a sentence stays, and so does a bare "Mowca?"."""
    if not named(text):
        return text
    lead = re.match(rf"^\W*{_GREETING}(?P<n>{_CALL})\b\s*[,.!?:;—–-]*\s*", text, flags=re.I)
    coffee = lead and lead.group("n").lower() in _COFFEES and _AFTER.match(text[lead.end("n"):])
    out = text[lead.end():] if lead and not coffee else text
    start = out != text
    end = re.search(rf"[\s,;:—–-]+{_CALL}(?P<p>\W*)$", out, flags=re.I)
    if end and _calls(out[end.start():]):
        out = out[:end.start()] + (end.group("p").strip()[:1] or "")
    out = out.strip()
    if not re.search(r"\w", out):
        return text.strip()
    return out[0].upper() + out[1:] if start else out


class Window:
    """The conversation going on: open for `seconds` after a turn was let through or
    Mowca spoke in it, or someone arrived (extend), and while Mowca speaks in it. Speech of
    its own outside one (a job's news, a chime) opens none: words over it
    are not for Mowca, and it carries on."""

    def __init__(self, seconds: float = WINDOW_S,
                 clock: Callable[[], float] = time.monotonic,
                 path: str | Path | None = None) -> None:
        self.seconds, self._clock = seconds, clock
        self._until = -1e18
        self.speaking = False
        self.quiet = False            # told to keep quiet: no window until the name
        self._talking = False         # Mowca speaking, in a conversation or not
        self._spoke_at = -1e18
        self._path = Path(path).expanduser() if path else None
        if self._path is not None:    # told before a restart: still quiet
            with contextlib.suppress(OSError, ValueError, AttributeError):
                self.quiet = bool(json.loads(self._path.read_text()).get("quiet"))

    def _save(self) -> None:
        if self._path is not None:
            with contextlib.suppress(OSError):
                self._path.write_text(json.dumps({"quiet": self.quiet, "ts": time.time()}))

    def extend(self) -> None:
        if not self.quiet:
            self._until = max(self._until, self._clock() + self.seconds)

    def spoke(self, on: bool) -> None:
        if not on and self._talking:
            self._spoke_at = self._clock()
        self._talking = on
        if on:
            self.speaking = self.speaking or self.open()
        elif self.speaking:
            self.speaking = False
            self.extend()

    def open(self) -> bool:
        return not self.quiet and (self.speaking or self._clock() <= self._until)

    def just_spoke(self) -> bool:
        """Mowca speaks, or did a moment ago — its own news included."""
        return self._talking or self._clock() - self._spoke_at < JUST_SPOKE_S

    def hush(self) -> None:
        self.quiet, self.speaking, self._until = True, False, -1e18
        self._save()

    def wake(self) -> None:
        self.quiet = False
        self._save()

    def since(self) -> float:
        """Seconds since the window was last extended (0 while Mowca speaks)."""
        return 0.0 if self.speaking else max(0.0, self._clock() - (self._until - self.seconds))


def why(said: str, window: Window, command: Callable[[str], bool]) -> str | None:
    """Why a person's turn is for Mowca — "named", "in the conversation", "a command"
    — or None: it is not."""
    if named(said):
        return "named"
    if window.open():
        return "in the conversation"
    if command(said):
        return "a command"
    return None


try:
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        Frame,
        LLMContextFrame,
        TTSSpeakFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca import replies
    from mowca.clock import said_by_person, unstamp

    class AddressGate(FrameProcessor):
        """Right after the user's turn is put together, before every rule: a turn not
        for Mowca goes no further (see the module's doc)."""

        def __init__(self, window: Window, said: replies.Replies,
                     command: Callable[[str], bool] = lambda s: False,
                     log: Callable[[str], None] | None = None,
                     debug: Callable[[str], None] | None = None,
                     filtering: bool = True,
                     ringing: Callable[[], bool] = lambda: False,
                     heard: Callable[[str, str], Awaitable[None]] | None = None,
                     carry_on: Callable[[], bool] = lambda: False) -> None:
            super().__init__()
            self._heard = heard              # journal.py: the turns kept from the rules
            self._window, self._said, self._command = window, said, command
            self._log, self._debug = log or (lambda m: None), debug or (lambda m: None)
            self._filtering = filtering      # [address] on; off, only the quiet is gated
            self._ringing = ringing          # a timer or alarm rings: "stop" while quiet
            self._carry_on = carry_on        # a bulletin cut short goes on (pacer.py)

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, BotStartedSpeakingFrame):
                self._window.spoke(True)
            elif isinstance(frame, BotStoppedSpeakingFrame):
                self._window.spoke(False)
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                messages = frame.context.get_messages()
                last = messages[-1] if messages else None
                content = last.get("content") if last else None
                if last is not None and last.get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    said = unstamp(content)
                    since = self._window.since()
                    lang = hushes(said)
                    if lang and (named(said) or not self._filtering or self._window.open()
                                 or self._window.just_spoke()) and not (
                            self._window.quiet and not called(said)):
                        await self._journal(said, "to Mowca")
                        await self._hush(frame.context, said, lang)
                        return
                    if self._window.quiet:
                        if called(said):
                            self._window.wake()
                            self._log("address: called by name — no longer keeping quiet")
                        elif self._ringing() and self._command(said):
                            await self.push_frame(frame, direction)   # "stop" to the alarm
                            return
                        else:
                            await self._journal(said, "overheard")
                            self._overheard(frame.context, last, said)
                            return
                    if replies.is_echo(said, self._said.last):
                        await self._drop(frame.context, messages, said, "Mowca's own voice")
                        return
                    reason = why(said, self._window, self._command) if self._filtering \
                        else "named" if named(said) else "in the conversation"
                    if reason is None:
                        await self._journal(said, "not to Mowca")
                        await self._drop(frame.context, messages, said)
                        return
                    if reason == "named":
                        plain = unnamed(said)
                        if plain != said:
                            last["content"] = content[:len(content) - len(said)] + plain
                    (self._debug if reason == "in the conversation" else self._log)(
                        f"address: for Mowca — {reason}"
                        + (f" ({since:.0f} s after it spoke)" if reason ==
                           "in the conversation" else "") + f": {said[:60]!r}")
                    self._window.extend()
            await self.push_frame(frame, direction)

        async def _journal(self, said: str, how: str) -> None:
            if self._heard is not None:
                await self._heard(said, how)

        async def _hush(self, context, said: str, lang: str) -> None:
            from mowca.activity import BOARD

            self._window.hush()
            BOARD.answered()                        # the turn finishes: the music plays on
            self._said.last = None                  # nothing to carry on with
            ack = QUIET_SAYS[lang]
            context.add_message({"role": "assistant", "content": ack})
            self._log(f"address: told to keep quiet — {said[:60]!r}; "
                      f"answering nothing until called by name")
            await self.push_frame(TTSSpeakFrame(ack, append_to_context=False))

        def _overheard(self, context, last: dict, said: str) -> None:
            from mowca.activity import BOARD

            BOARD.answered()
            last["content"] = f"{last['content']}\n{OVERHEARD}"
            messages = context.get_messages()
            heard = [i for i, m in enumerate(messages)
                     if isinstance(m.get("content"), str) and m["content"].endswith(OVERHEARD)]
            if len(heard) > KEEP_OVERHEARD:
                gone = set(heard[:len(heard) - KEEP_OVERHEARD])
                context.set_messages([m for i, m in enumerate(messages) if i not in gone])
            self._log(f"address: keeping quiet — heard {said[:80]!r}")

        async def _drop(self, context, messages: list[dict], said: str,
                        what: str = "not for Mowca") -> None:
            from mowca.activity import BOARD

            context.set_messages(messages[:-1])
            BOARD.answered()                        # the turn finishes: the music comes back
            r = self._said.last
            if r is not None and r.interrupted and self._carry_on():
                self._log(f"address: {what} — {said[:80]!r}; the bulletin carries on")
                self._said.last = None              # nothing for the mender: pacer keeps it
                return
            rest = replies.unheard(r.text, r.spoken_s) if r is not None and r.interrupted \
                and r.started is not None and "[[" not in r.text else ""
            self._log(f"address: {what} — {said[:80]!r}"
                      + (f"; it cut Mowca off after {r.spoken_s:.1f} s — carrying on"
                         if rest else ""))
            if not rest:
                return
            context.set_messages(replies.restored(context.get_messages(), r))
            self._said.last = None                  # nothing for the mender: it is all said
            await self.push_frame(TTSSpeakFrame(f"As I was saying — {rest}",
                                                append_to_context=False))
except ModuleNotFoundError:  # pragma: no cover
    AddressGate = None  # type: ignore[assignment,misc]
