"""Watching Mowca work, turn by turn, in a terminal.

    python -m mowca.watch               # live, from now (Ctrl-C to stop)
    python -m mowca.watch --since 10m   # the last ten minutes, then live
    python -m mowca.watch --since 16:00 --no-follow
    python -m mowca.watch -v            # every rule's timing, whole notes, all info lines

It reads Mowca's own log (~/.mowca/logs/voice.log, the same lines `tail -f` shows) and
draws each turn as it goes: what the microphone heard (VAD), what Whisper made of it
(STT), whether it was said to Mowca, what the rules added before the language model
(RULES), what was sent to the model (LLM) and the tool calls it made (TOOL) with their
results, every sentence given to the voice (TTS), and the timings — in the colours of
the matrix's status strip (activity.COLOURS), so the screen and the terminal agree:

    violet HEAR · blue STT · teal LLM · orange RULES/TOOL · yellow SPARK · red INTERNET
    · white TTS · green DONE

Work in the background (the Spark thinking, the Internet fetched) comes between the
turns in its colour — every fetch that lights the strip's red bar, the Spark's web
searches one by one and the routine refreshes (news, weather) one line per batch;
warnings and errors in red, always. Read only: it never touches
the running Mowca, and costs it nothing. No colour with --no-color, NO_COLOR set, or
the output not a terminal.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import shutil
import sys
import textwrap
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

if __name__ == "__main__":      # run as the watcher: pipecat's banner on import
    from loguru import logger  # (activity -> pipecat) is not wanted on the screen
    logger.remove()
from mowca.activity import COLOURS

LOG = Path(os.path.expanduser(os.environ.get("MOWCA_DIR", "~/.mowca"))) / "logs" / "voice.log"

_LINE = re.compile(r"^(?P<day>\d{4}-\d\d-\d\d) (?P<time>\d\d:\d\d:\d\d)\.(?P<ms>\d{3}) \| "
                   r"(?P<level>\w+)\s*\| (?P<src>\S+) - (?P<msg>.*)$")

# -------------------------------------------------------------------- look ----

STYLE = {                                   # label, colour — the strip's where it has one
    "vad": ("HEAR", COLOURS["vad"]),
    "stt": ("STT", COLOURS["stt"]),
    "turn": ("TURN", COLOURS["vad"]),
    "addr": ("ADDR", (150, 150, 150)),
    "voice": ("VOICE", (150, 150, 150)),
    "rule": ("RULE", COLOURS["rules"]),
    "rules": ("RULES", COLOURS["rules"]),
    "llm": ("LLM", COLOURS["llm"]),
    "tool": ("TOOL", COLOURS["tools"]),
    "tts": ("TTS", COLOURS["tts"]),
    "speak": ("SPEAK", COLOURS["tts"]),
    "done": ("DONE", COLOURS["done"]),
    "dgx": ("SPARK", COLOURS["dgx"]),
    "outside": ("NET", COLOURS["outside"]),
    "screen": ("SCREEN", (120, 120, 120)),
    "music": ("MUSIC", (120, 160, 200)),
    "info": ("·", (110, 110, 110)),
    "warn": ("WARN", (255, 70, 70)),
}
LABEL_W = 6


class Ink:
    """ANSI colours, bold, dim and italics — or nothing at all."""

    def __init__(self, on: bool) -> None:
        self.on = on

    def _w(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.on and text else text

    def rgb(self, rgb, text: str, bold: bool = False) -> str:
        r, g, b = rgb
        return self._w(("1;" if bold else "") + f"38;2;{r};{g};{b}", text)

    def dim(self, text: str) -> str:
        return self._w("2", text)

    def bold(self, text: str) -> str:
        return self._w("1", text)

    def italic(self, text: str) -> str:
        return self._w("3", text)


def schematic(ink: Ink) -> str:
    """The way a turn goes, in the strip's colours."""
    def c(stage: str, word: str) -> str:
        return ink.rgb(COLOURS[stage], word, bold=True)
    arrow = ink.dim(" ─▶ ")
    flow = (ink.dim("mic") + arrow + c("vad", "HEAR") + arrow + c("stt", "STT") + arrow
            + c("rules", "RULES") + arrow + c("llm", "LLM") + ink.dim(" ⇄ ")
            + c("tools", "TOOL") + arrow + c("tts", "TTS") + arrow + ink.dim("speaker")
            + "   " + c("done", "✓ DONE"))
    background = (ink.dim("in the background:  ") + c("dgx", "SPARK") + ink.dim(" thinking  ·  ")
                  + c("outside", "NET") + ink.dim(" beyond the LAN"))
    return f"  {flow}\n  {background}\n"


# ------------------------------------------------------------------ events ----

@dataclass
class Event:
    at: str                     # HH:MM:SS
    stage: str                  # a STYLE key
    text: str
    mark: str = " "             # ◀ heard, ▶ sent, ↳ result, ♪ voiced…
    more: list[str] = field(default_factory=list)   # lines under it
    timing: bool = False        # a ⏱ line: dim
    opens: bool = False         # the start of a turn
    closes: bool = False        # the end of one
    day: str = ""               # YYYY-MM-DD: a line when it changes


def _quote(text: str) -> str:
    return f"“{text}”"


def _clip(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _secs(value: str) -> str:
    try:
        return f"{float(value.rstrip('s')):.2f} s"
    except ValueError:
        return value


_STAMP = re.compile(r"^\[[^\]]*\]\s*")
_SERVICE = re.compile(r"^(?P<svc>\w+?(?P<kind>STT|LLM|TTS)Service#\d+)")

# background work, by module: the strip's live bars
_SPARK = ("mowca.deep", "mowca.doubt", "mowca.journal", "mowca.newsarchive")
_NET = ("mowca.external", "mowca.web", "mowca.headlines", "mowca.weather", "mowca.currency",
        "mowca.encyclopedia")
_RULE_MODULES = ("mowca.calc", "mowca.house", "mowca.inventory", "mowca.legend", "mowca.busy",
                 "mowca.memory", "mowca.timers", "mowca.control", "mowca.brightness",
                 "mowca.introspect", "mowca.provenance", "mowca.glyphs", "mowca.colours",
                 "mowca.irish", "mowca.japanese", "mowca.counting", "mowca.trivia",
                 "mowca.images", "mowca.power", "mowca.places", "mowca.inject")
_MINOR = ("mowca.sounds", "mowca.history", "mowca.pacer")   # shown with -v only
# routine work between turns — feeds refreshed, news indexed: with -v only
_ROUTINE = ("mowca.newsarchive", "mowca.headlines", "mowca.weather",
            "mowca.currency", "mowca.encyclopedia", "mowca.house", "mowca.brightness")
# between turns, still worth a line: the Spark's work, a timer or alarm, power, presence
_BETWEEN = ("mowca.deep", "mowca.doubt", "mowca.journal", "mowca.timers",
            "mowca.control", "mowca.power", "mowca.presence", "mowca.announce", "mowca.web")
# the red bar: each fetch beyond the house (external.py's "200 in" lines; kiwix is "on
# the LAN"). Those close together are one line — the Spark's two web searches
# and the 13:08 refreshes lit the bar and the watcher showed nothing
_FETCH = re.compile(r"^external: (?P<what>\S+) (?:200 in (?P<ms>\d+) ms|(?P<failed>failed) after)")
_FEEDS = ("mowca.headlines", "mowca.weather", "mowca.currency", "mowca.encyclopedia")
FETCH_GAP_S = 5.0           # fetches further apart than this: lines of their own
TURN_IDLE_S = 30.0          # a turn with nothing for this long is over


class Reader:
    """Log lines in, events out — keeping what a turn needs (when the person stopped,
    which rules added notes) across lines."""

    def __init__(self, verbose: bool = False, background: bool = True) -> None:
        self.verbose, self.background = verbose, background
        self._vad: Event | None = None      # a VAD start, held until something is heard
        self._done: Event | None = None     # "turn over", held for the barge-in's numbers
        self._in_turn = False
        self._answered = False              # this turn's LLM or voice ran already
        self._turn_seen = 0.0               # when the turn last had something
        self._held: list[Event] = []        # a turn's first lines, until it is known to be
        #                                     said to Mowca — overheard talk is one line
        self._stopped_at: float | None = None
        self._rules: list[tuple[str, str]] = []
        self._rules_ran, self._rules_ms = 0, 0.0
        self._last: Event | None = None     # for a traceback's lines
        self._fetches: list[tuple[Event, float, int]] = []   # (line, when, ms): one batch

    def feed(self, line: str) -> list[Event]:
        if not line.strip():                  # the log went quiet: a batch is complete
            return self._emit(self.flush())
        m = _LINE.match(line.rstrip("\n"))
        if not m:
            if self._last is not None and self._last.stage == "warn" and line.strip():
                self._last.more.append(line.rstrip())
            return []
        at, level, src, msg = m["time"], m["level"], m["src"], m["msg"]
        stamp = _seconds(m["time"], m["ms"])
        module = src.split(":", 1)[0]
        if self._in_turn and not 0 <= stamp - self._turn_seen < TURN_IDLE_S:
            self._in_turn = False                    # nothing came of it (or a new day)
        early, taken = self._net(at, m["day"], stamp, level, module, msg)
        if taken:
            return self._emit(early)
        if not self._in_turn and level not in ("WARNING", "ERROR", "CRITICAL") \
                and not self.verbose and module.startswith(_ROUTINE):
            return self._emit(early)
        out = self._read(at, stamp, level, module, msg)
        if self._in_turn and out:
            self._turn_seen = stamp
        for ev in out:
            ev.day = m["day"]
        return self._emit(early + out)

    def _emit(self, out: list[Event]) -> list[Event]:
        out = self._hold(out)
        events = []
        for ev in out:
            if self._done is not None and ev is not self._done:
                events.append(self._done)     # nothing more to add to it
                self._done = None
            if ev is not self._done:
                events.append(ev)
        if events:
            self._last = events[-1]
        return events

    # -- the Internet: the red bar's fetches ------------------------------------
    def _net(self, at: str, day: str, stamp: float, level: str, module: str,
             msg: str) -> tuple[list[Event], bool]:
        """(earlier fetches now complete, whether this line was taken). A fetch waits for
        the next few: "4 fetches: wikipedia.current_events ×3, …" is one line."""
        if self.verbose:
            return [], False                         # every line its own, as logged
        found = _FETCH.match(msg) if module == "mowca.external" else None
        lan = msg.endswith("— on the LAN")
        if found and not lan:
            early = self.flush() if self._fetches and \
                stamp - self._fetches[-1][1] > FETCH_GAP_S else []
            if not (self.background or self._in_turn):
                return early, True
            ev = Event(at, "outside", _clip(msg, 160), "✘" if found["failed"] else "⇅",
                       day=day)
            if found["failed"]:
                return [*early, *self.flush(), ev], True
            self._fetches.append((ev, stamp, int(found["ms"])))
            return early, True
        if module == "mowca.external":
            return self.flush(), True                # on the LAN: no red bar
        if module == "mowca.web" and self._fetches:   # the search it says: one line
            while self._fetches and stamp - self._fetches[-1][1] <= 2.0:
                self._fetches.pop()
            return self.flush(), False
        if module.startswith(_FEEDS) and self._fetches and not self._in_turn \
                and level == "INFO":
            return self.flush(label=msg), True       # "headlines: 33 headline(s)"
        return self.flush(), False

    def flush(self, label: str = "") -> list[Event]:
        """The fetches waiting, as one line."""
        batch, self._fetches = self._fetches, []
        if not batch:
            return []
        first = batch[0][0]
        if len(batch) == 1 and not label:
            return [first]
        names: dict[str, int] = {}
        for ev, _, _ in batch:
            what = _FETCH.match(ev.text)
            name = what["what"] if what else ev.text
            names[name] = names.get(name, 0) + 1
        listed = ", ".join(n + (f" ×{k}" if k > 1 else "") for n, k in names.items())
        took = batch[-1][1] - (batch[0][1] - batch[0][2] / 1000)    # start to end
        n = len(batch)
        text = (f"{label} — " if label else "") + \
            f"{n} fetch{'es' if n > 1 else ''} ({took:.1f} s): {listed}"
        return [Event(first.at, "outside", _clip(text, 200), "⇅", day=first.day)]

    def _hold(self, events: list[Event]) -> list[Event]:
        """A new turn's lines wait for the address's verdict: said to Mowca, they all
        come; overheard, one dim line instead of five."""
        out = []
        for ev in events:
            if ev.opens and ev.stage in ("vad", "stt"):
                out += self._held                    # an earlier one never got a verdict
                self._held = [ev]
            elif self._held and ev.stage == "stt" and ev.mark == "✘":   # a noise, dropped
                first, self._held = self._held[0], []
                out += [first, ev] if self.verbose else [
                    Event(first.at, "stt", ev.text, "✘", timing=True, day=first.day)]
                self._in_turn = False
            elif self._held and (ev.stage in ("vad", "stt", "voice") or
                                 (ev.stage == "info" and not ev.text.startswith("address"))):
                self._held.append(ev)
            elif self._held and ev.stage == "addr" and ev.mark in ("✘", "◌"):
                heard = next((h.text for h in self._held if h.stage == "stt"
                              and h.mark == "◀"), "")
                first = self._held[0]
                why = ev.text
                self._held = []
                if self.verbose:
                    out += [first, ev]
                else:
                    out.append(Event(first.at, "addr", f"overheard {heard} — {why}",
                                     ev.mark, timing=True, day=first.day))
            elif self._held and ev.stage in ("addr", "rule", "rules", "llm", "tool") \
                    and not ev.text.startswith("Mowca's own prompt"):
                out += [*self._held, ev]             # it goes on: the turn is real
                self._held = []
            elif self._held:
                out.append(ev)                       # another block's line: pass it by
            elif ev.stage == "voice" and not self._in_turn:
                continue                              # the voice of overheard talk
            elif ev.stage == "addr" and ev.mark in ("✘", "◌") and not self.verbose:
                continue                              # its words were in an earlier line
            else:
                out.append(ev)
        return out

    # -- one line ------------------------------------------------------------
    def _read(self, at: str, stamp: float, level: str, module: str, msg: str) -> list[Event]:
        if level in ("WARNING", "ERROR", "CRITICAL"):
            return [Event(at, "warn", msg, "⚠")]
        if module.startswith("pipecat"):
            return self._pipecat(at, stamp, msg)
        if module == "mowca.inject" and msg.startswith("rules: "):
            return self._rule_timing(msg)
        if module == "mowca.tools" and msg.startswith("tools: "):
            return self._tool(at, msg)
        if module == "mowca.address":
            text = msg.removeprefix("address: ")
            ok = text.startswith(("for Mowca", "called by name", "told to keep quiet"))
            quiet = text.startswith(("keeping quiet", "told to keep quiet"))
            text = re.sub(r"(?::| —(?: heard)?)\s*['\"].*$", "", text)  # the words: STT's
            if not ok and not text.startswith("told to keep quiet"):
                self._in_turn = False                          # no reply comes: it is over
            return [Event(at, "addr", _clip(text, 160), "✔" if ok else "◌" if quiet else "✘")]
        if module == "mowca.voices" and msg.startswith("voices: "):
            return [Event(at, "voice", _clip(msg.removeprefix("voices: "), 120))]
        if module == "mowca.replies" and "dropped" in msg:
            return [Event(at, "stt", _clip(msg.removeprefix("replies: "), 140), "✘")]
        if module == "mowca.screen":
            return [Event(at, "screen", _clip(msg, 120), "▣")] if self.verbose or \
                msg.startswith("screen:") else []
        if module == "mowca.pipeline" and msg.startswith("barge-in:"):
            heard = re.search(r"barge-in: ([\d.]+ s spoken), (not )?interrupted", msg)
            if heard and self._done is not None:
                done, self._done = self._done, None
                done.text = f"{heard.group(1)}" + ("" if heard.group(2) else
                                                   " — talked over")
                return [done]
            return []
        if module == "mowca.playback":
            return [Event(at, "speak", _clip(msg, 120), " ", timing=True)] if self.verbose \
                else []
        if not self._in_turn and not self.verbose and module.startswith("mowca") \
                and not module.startswith(_BETWEEN) and module != "mowca.explore":
            return []
        if module.startswith(_SPARK):
            return [Event(at, "dgx", _clip(msg, 200), "◆")] if self.background or \
                self._in_turn else []
        if module == "mowca.web" and "the house's copy" in msg:   # kiwix: not red
            return [Event(at, "info", _clip(msg, 160))] if self._in_turn or self.verbose \
                else []
        if module.startswith(_NET):
            return [Event(at, "outside", _clip(msg, 160), "⇅")] if self.background or \
                self._in_turn else []
        if module == "mowca.explore":
            ok = "investigat" in msg or "$" in msg
            if ok:
                return [Event(at, "dgx", _clip(msg, 200), "◆")]
            return [Event(at, "info", _clip(msg, 160))] if self.verbose else []
        if module == "mowca.music":
            return [Event(at, "music", _clip(msg.removeprefix("music: "), 140), "♫")] \
                if self.verbose or "heard" in msg else []
        if module.startswith(_RULE_MODULES):
            return [Event(at, "rule", _clip(msg, 200), "✚")]
        if module.startswith(_MINOR) and not self.verbose:
            return []
        if module.startswith("mowca"):
            return [Event(at, "info", _clip(f"{module.removeprefix('mowca.')}: "
                                             f"{msg.split(': ', 1)[-1]}", 180))] \
                if self.verbose or self._in_turn else []
        return []

    def _pipecat(self, at: str, stamp: float, msg: str) -> list[Event]:
        if "User started speaking" in msg and "VADUserTurnStart" in msg:
            self._vad = Event(at, "vad", "a voice — listening", "●")
            return []
        if "User stopped speaking" in msg:
            self._stopped_at = stamp
            return []
        if msg.startswith("End of Turn result:"):
            done = "COMPLETE" in msg
            return [Event(at, "turn", "finished speaking" if done else "only a pause — "
                          "listening on", "◼" if done else "…", timing=True)] if self.verbose \
                else []
        if msg.startswith("Transcription: ["):
            heard = msg[len("Transcription: ["):].rstrip("]")
            events = [Event(at, "stt", _quote(heard), "◀")]
            if self._vad is not None:                   # the voice that was heard
                events.insert(0, self._vad)
                self._vad = None
            self._turn_seen = stamp
            if not self._in_turn or self._answered:     # a new turn — or one talked over
                events[0].opens, self._in_turn, self._answered = True, True, False
                self._rules, self._rules_ran, self._rules_ms = [], 0, 0.0
            return events
        svc = _SERVICE.match(msg)
        if svc and ": Generating chat from context " in msg:
            return self._llm(at, msg.split(": Generating chat from context ", 1)[1])
        if svc and ": Generating TTS [" in msg:
            said = msg.split(": Generating TTS [", 1)[1].rstrip("]")
            ev = Event(at, "tts", _quote(said), "♪")
            if not self._in_turn:                       # told unprompted: its own block
                ev.opens, self._in_turn = True, True
            self._answered, self._turn_seen = True, stamp
            return [ev]
        if svc and re.search(r" (TTFB|TTFA|TTFAT): ", msg):
            kind = svc["kind"]
            what, value = re.search(r" (TTFB|TTFA|TTFAT): ([\d.]+s)", msg).groups()
            if kind == "LLM" and what == "TTFB":
                return [Event(at, "llm", f"first token {_secs(value)}", "⏱", timing=True)]
            if kind == "STT" and what == "TTFB":
                return [Event(at, "stt", f"transcribed in {_secs(value)}", "⏱", timing=True)]
            if kind == "TTS" and what == "TTFA":
                return [Event(at, "tts", f"first audio {_secs(value)}", "⏱", timing=True)]
            return []
        if msg == "Bot started speaking":
            after = (f" — {stamp - self._stopped_at:.2f} s after the person stopped"
                     if self._stopped_at is not None and 0 <= stamp - self._stopped_at < 60
                     else "")
            self._stopped_at = None
            return [Event(at, "speak", "speaking" + after, "▶")]
        if msg == "Bot stopped speaking":
            self._in_turn = False
            self._done = Event(at, "done", "turn over", "✓", closes=True)
            return [self._done]                         # held: the barge-in line adds to it
        return []

    def _rule_timing(self, msg: str) -> list[Event]:
        m = re.match(r"rules: (\w+?)(?:Injector)? ([\d.]+) ms( \(answered\))?", msg)
        if not m:
            return []
        name, ms, answered = m.groups()
        self._rules_ran += 1
        self._rules_ms += float(ms)
        if answered:
            self._rules.append((name, ms))
        if self.verbose:
            return [Event("", "rules", f"{name} {ms} ms" + (" — added a note" if answered
                                                            else ""), "·", timing=True)]
        return []

    def _llm(self, at: str, body: str) -> list[Event]:
        events = []
        if self._rules_ran:
            added = ", ".join(f"{n} ({ms} ms)" for n, ms in self._rules) or "nothing"
            events.append(Event(at, "rules", f"{self._rules_ran} rules in "
                                f"{self._rules_ms:.1f} ms · added: {added}", "∑", timing=True))
            self._rules, self._rules_ran, self._rules_ms = [], 0, 0.0
        try:
            messages = ast.literal_eval(body.strip())
        except (ValueError, SyntaxError, MemoryError):
            return [*events, Event(at, "llm", "a request (context not readable)", "▶")]
        if not isinstance(messages, list) or not messages:
            return events
        last = messages[-1]
        size = sum(len(str(m.get("content") or "")) for m in messages)
        info = f"{len(messages)} messages · {size // 1000} k characters"
        self._answered = True
        if last.get("role") == "tool":
            ev = Event(at, "llm", "again, with the tool's result (above)", "▶")
        else:
            content = str(last.get("content") or "")
            said, *notes = content.split("\n[")
            unstamped = _STAMP.sub("", said)
            if unstamped.strip():
                said = unstamped
            elif notes:                             # a prompt of Mowca's own, not words heard
                said, notes = "[" + notes[0], notes[1:]
            if said.startswith("["):
                ev = Event(at, "llm", "Mowca's own prompt: " + _clip(
                    said.strip("[]"), 400 if self.verbose else 110), "▶")
                if not self._in_turn or self._answered:     # it speaks first: its block
                    ev.opens, self._in_turn = True, True
                self._stopped_at = None             # nobody's words to time it from
            else:
                ev = Event(at, "llm", _quote(said), "▶")
            limit = 400 if self.verbose else 110
            ev.more = [f"+ [{_clip(n, limit)}" for n in notes]
            if last.get("role") != "user":
                ev.text = f"{last.get('role')}: {_clip(content, 160)}"
        ev.more.append(info)
        return [*events, ev]

    def _tool(self, at: str, msg: str) -> list[Event]:
        call, _, result = msg.removeprefix("tools: ").partition(" -> ")
        return [Event(at, "tool", _clip(call, 200), "⚙",
                      more=[f"↳ {_clip(result, 300 if self.verbose else 160)}"] if result else [])]


def _weekday(day: str) -> str:
    return datetime.strptime(day, "%Y-%m-%d").strftime("%A %-d %B %Y")


def _seconds(clock: str, ms: str) -> float:
    h, m, s = map(int, clock.split(":"))
    return h * 3600 + m * 60 + s + int(ms) / 1000


# -------------------------------------------------------------------- drawing ----

class Printer:
    def __init__(self, ink: Ink, width: int | None = None,
                 write: Callable[[str], None] | None = None) -> None:
        self.ink = ink
        self._day = ""
        self.width = width or shutil.get_terminal_size((100, 30)).columns
        self._write = write or (lambda s: (sys.stdout.write(s), sys.stdout.flush()))

    def event(self, ev: Event) -> None:
        ink = self.ink
        if ev.day and ev.day != self._day:
            self._day = ev.day
            self._write("\n" + ink.bold(f"━━ {_weekday(ev.day)} ━━") + "\n")
        if ev.opens:
            rule = "─" * max(10, min(self.width, 110) - 12)
            self._write("\n" + ink.dim(f"── {ev.at} {rule}") + "\n")
        label, colour = STYLE[ev.stage]
        bar = ink.rgb(colour, "▌")
        tag = ink.rgb(colour, f"{label:<{LABEL_W}}", bold=not ev.timing)
        when = ink.dim(ev.at or " " * 8)
        mark = ink.rgb(colour, ev.mark) if ev.mark.strip() else " "
        indent = 8 + 1 + 2 + LABEL_W + 1 + 2
        room = max(30, self.width - indent)
        text = ev.text
        if ev.stage == "warn":
            text = ink.rgb(colour, text)
        elif ev.timing:
            text = ink.dim(text)
        elif ev.stage in ("stt", "tts") or (ev.stage == "llm" and text.startswith("“")):
            text = ink.italic(text)
        lines = textwrap.wrap(ev.text, room) or [""]
        first = text if len(lines) == 1 else self._style_like(ev, lines[0])
        out = [f"{when} {bar} {tag} {mark} {first}"]
        pad = " " * 8 + " " + bar + " " + " " * LABEL_W + "   "
        for extra in lines[1:]:
            out.append(pad + self._style_like(ev, extra))
        for line in ev.more:
            for i, part in enumerate(textwrap.wrap(line, room - 2) or [""]):
                out.append(pad + ("" if i == 0 else "  ") + ink.dim(part))
        self._write("\n".join(out) + "\n")

    def _style_like(self, ev: Event, text: str) -> str:
        ink = self.ink
        if ev.stage == "warn":
            return ink.rgb(STYLE["warn"][1], text)
        if ev.timing:
            return ink.dim(text)
        if ev.stage in ("stt", "tts", "llm"):
            return ink.italic(text)
        return text


# ---------------------------------------------------------------------- input ----

def _since(value: str | None, now: datetime) -> datetime | None:
    if not value:
        return None
    m = re.fullmatch(r"(\d+)\s*([smhd])", value.strip())
    if m:
        n, unit = int(m[1]), m[2]
        return now - timedelta(**{{"s": "seconds", "m": "minutes", "h": "hours",
                                   "d": "days"}[unit]: n})
    m = re.fullmatch(r"(\d{1,2}):(\d\d)", value.strip())
    if m:
        return now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
    raise ValueError(f"--since: '10m', '2h' or '16:00', not {value!r}")


def _stamp_of(line: str) -> datetime | None:
    m = _LINE.match(line)
    if not m:
        return None
    return datetime.strptime(f"{m['day']} {m['time']}", "%Y-%m-%d %H:%M:%S")


def history(path: Path, since: datetime) -> Iterator[str]:
    """The lines from `since` on: the rotated log before voice.log too, if it reaches
    back that far."""
    older = sorted(path.parent.glob(path.stem + ".*" + path.suffix),
                   key=lambda p: p.stat().st_mtime)
    files = [p for p in older if datetime.fromtimestamp(p.stat().st_mtime) >= since][-1:]
    for p in [*files, path]:
        keep = False
        with p.open(errors="replace") as f:
            for line in f:
                if not keep:
                    at = _stamp_of(line)
                    keep = at is not None and at >= since
                if keep:
                    yield line


def follow(path: Path, start_at_end: bool = True, poll_s: float = 0.25,
           stop: Callable[[], bool] = lambda: False, quiet: bool = False) -> Iterator[str]:
    """New lines as they are written, the log's rotation included (loguru renames
    voice.log and starts a new one). quiet: an empty line when the log goes quiet, so
    what waits for the next line (a batch of fetches) is shown."""
    f, inode, said = None, None, True
    while not stop():
        if f is None:
            try:
                f = path.open(errors="replace")
                inode = os.fstat(f.fileno()).st_ino
                if start_at_end:
                    f.seek(0, os.SEEK_END)
                start_at_end = False            # a new file after rotation: from its start
            except FileNotFoundError:
                time.sleep(poll_s)
                continue
        line = f.readline()
        if line:
            yield line
            said = False
            continue
        if quiet and not said:
            said = True
            yield ""
        try:
            if os.stat(path).st_ino != inode:   # rotated: read the new one
                f.close()
                f = None
                continue
        except FileNotFoundError:
            pass
        time.sleep(poll_s)


def run(lines: Iterable[str], printer: Printer, reader: Reader) -> None:
    for line in lines:
        for ev in reader.feed(line):
            printer.event(ev)
    for ev in reader.feed(""):               # what waited for a next line
        printer.event(ev)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m mowca.watch",
                                 description="Mowca at work, turn by turn, from its log.")
    ap.add_argument("--since", help="start this far back: 10m, 2h, 1d, or a time like 16:00")
    ap.add_argument("--no-follow", action="store_true", help="print and stop; do not wait")
    ap.add_argument("--file", type=Path, default=LOG, help=f"the log (default {LOG})")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="every rule's timing, whole notes, all info lines")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="no background work between turns (Spark, Internet)")
    ap.add_argument("--no-color", action="store_true", help="plain text")
    args = ap.parse_args(argv)

    colour = not args.no_color and "NO_COLOR" not in os.environ and sys.stdout.isatty()
    ink = Ink(colour)
    printer = Printer(ink)
    reader = Reader(verbose=args.verbose, background=not args.quiet)
    try:
        since = _since(args.since, datetime.now())
    except ValueError as exc:
        ap.error(str(exc))
    sys.stdout.write("\n" + ink.bold("Mowca — watching ") + ink.dim(str(args.file)) + "\n")
    sys.stdout.write(schematic(ink))
    try:
        if since is not None:
            run(history(args.file, since), printer, reader)
        if not args.no_follow:
            if since is None:
                sys.stdout.write(ink.dim("  live from now — Ctrl-C to stop\n"))
            run(follow(args.file, start_at_end=True, quiet=True), printer, reader)
    except KeyboardInterrupt:
        sys.stdout.write("\n")
    except BrokenPipeError:              # piped into head or less, and closed
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
