"""The status strip explained: "what do the bars on your screen mean?", "what does the red
bar mean?".

The strip (activity.py) is the matrix's bottom two rows: eight bars, one per part of
Mowca a turn uses. What each is, its colour in words and what lights it, is kept beside
its RGB in activity.LEGEND; this rule turns that into a note for the LLM — the whole
strip, with the bar asked about first — and adds what the strip shows at that moment
(what is flashing, what this turn has lit). busy.py keeps the other side: "why is the
red light flashing?" — what is running, from the board's ledger; both notes can come
with one question.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

from mowca.activity import GREY, HOLD_S, LEGEND, LIVE, SHOW_AFTER_S, STAGES

MARKS = ("[Mowca's status strip",)

# colour words as people say them -> the legend's
_SAID = {"violet": "violet", "purple": "violet", "magenta": "violet", "pink": "violet",
         "blue": "blue", "teal": "teal", "turquoise": "teal", "cyan": "teal", "aqua": "teal",
         "orange": "orange", "amber": "orange", "yellow": "yellow", "gold": "yellow",
         "red": "red", "white": "white", "green": "green", "grey": "grey", "gray": "grey"}
_COLOUR = "|".join(sorted(_SAID, key=len, reverse=True))
_THING = r"(?:bars?|lights?|lines?|stripes?|strips?|blocks?|segments?|leds?|lamps?|squares?|ones?)"
_MEANING = (r"(?:mean|means|meaning|for|stand for|stands for|signify|signifies|"
            r"indicate|indicates|explain|why|what(?:'s| is| are| does| do)|"
            r"which|tell me about|flashing|blinking)")
_STRIP = re.compile(r"\bstatus (?:bars?|strip|line|lights?|indicators?|leds?)\b|"
                    r"\b(?:bars?|lights?|stripes?|strip|leds?|segments?) (?:at|along|on) the "
                    r"bottom\b|\bbottom (?:of (?:the|your) )?(?:screen|display|matrix)\b|"
                    r"\b(?:colou?red|little|small) (?:bars|lights|stripes|segments|blocks|"
                    r"lines|leds)\b", re.I)
_NAMED = re.compile(r"\bstatus (?:bars?|strip|line|lights?|indicators?)\b", re.I)
_BARS = re.compile(r"\b(?:the|those|these|your|its) (?:bars|stripes|segments|blocks)\b", re.I)
_SCREENISH = re.compile(r"\b(?:screen|display|matrix|bottom|your|status)\b", re.I)
_ONE = re.compile(rf"\b(?P<c>{_COLOUR})\b(?: \w+){{0,2}}? {_THING}\b", re.I)
_ASKING = re.compile(rf"\b{_MEANING}\b", re.I)
# a light somewhere else: "the red light on a car", "the green line" (the Luas)
_ELSEWHERE = re.compile(r"\b(?:car|cars|traffic|road|street|luas|train|tram|bus|bike|phone|"
                        r"tv|television|router|camera|dashboard|wine|flag|map|chart|graph|"
                        r"cooker|oven|washing|charger|socket|laptop|printer|modem)\b", re.I)


# Following on, bar by bar: "what's the next bar?" right after one was explained
# — the strip went back to its usual work. The last bar explained, for this long:
FOLLOW_S = 180.0
LAST: dict = {"position": None, "at": -1e18}
_WORDS_N = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6,
            "seventh": 7, "eighth": 8, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4, "5th": 5,
            "6th": 6, "7th": 7, "8th": 8, "one": 1, "two": 2, "three": 3, "four": 4,
            "five": 5, "six": 6, "seven": 7, "eight": 8}
_BAR = r"(?:bars?|lights?|segments?|stripes?|blocks?|colou?rs?)"
_NTH = re.compile(r"\b(?P<n>first|second|third|fourth|fifth|sixth|seventh|eighth|[1-8](?:st|nd|"
                  rf"rd|th))\b(?: \w+)?? (?P<t>{_BAR}|ones?)\b|\b{_BAR} (?:number |no\.? )?"
                  r"(?P<n2>[1-8]|one|two|three|four|five|six|seven|eight)\b", re.I)
_LAST_BAR = re.compile(rf"\b(?:the )?last {_BAR}\b", re.I)
_NEXT = re.compile(rf"\b(?:next|following)(?: {_BAR}| ones?)?\b|\bthe ones? after(?: that| it)?\b"
                   r"|\bafter (?:that|it)\b|\b(?:and|what about) (?:the )?(?:next|then)\b", re.I)
_PREVIOUS = re.compile(rf"\b(?:previous|preceding)(?: {_BAR}| ones?)?\b|\bthe ones? before"
                       r"(?: that| it)?\b|\bbefore (?:that|it)\b|\bgo back\b", re.I)
_FOLLOW_ON = re.compile(rf"\b{_BAR}\b|\bones?\b|\b(?:and|what about|how about) (?:the )?"
                        r"(?:next|previous|one)\b|\b(?:after|before) (?:that|it)\b", re.I)
# the music's "next": "skip to the next track", "play the next song"
_NOT_BARS = re.compile(r"\b(?:tracks?|songs?|tunes?|pieces?|music|album|episodes?|videos?|"
                       r"stations?|chapters?|play|skip|weather|week|day|time|bus|train)\b",
                       re.I)


def _colour_at(position: int) -> str:
    stage = next(s for s in STAGES if _position(s) == position)
    return LEGEND[stage][0]


def remember(position: int | None, now: float | None = None) -> None:
    """The bar just explained, for "and the next one?"."""
    if position:
        LAST["position"], LAST["at"] = position, time.monotonic() if now is None else now


def following(now: float | None = None) -> int | None:
    """The bar last explained, while a follow-up can still mean it."""
    now = time.monotonic() if now is None else now
    return LAST["position"] if now - LAST["at"] <= FOLLOW_S else None


def asks(text: str, now: float | None = None) -> str | None:
    """A question about the strip: "" for the strip as a whole, a colour ("red") for one
    bar, "end" past the last bar ("the next one?" after green), None when it is not one."""
    nth = _NTH.search(text)
    last = following(now)
    if nth and (last or (re.search(_BAR, nth.group(0), re.I) and (
            _ASKING.search(text) or _SCREENISH.search(text)))):
        n = _WORDS_N[(nth.group("n") or nth.group("n2")).lower()]
        if not (nth.group("t") or "").lower().startswith("one") or last:
            return _colour_at(n)
    if _LAST_BAR.search(text) and (last or _ASKING.search(text)) and not _NOT_BARS.search(text):
        return _colour_at(8)
    if last and _FOLLOW_ON.search(text) and len(text.split()) <= 12 \
            and not _NOT_BARS.search(text):
        step = 1 if _NEXT.search(text) else -1 if _PREVIOUS.search(text) else 0
        if step:
            n = last + step
            return "end" if not 1 <= n <= 8 else _colour_at(n)
    if not _ASKING.search(text):
        # "Colour bars on your status bar, please." (16:56): the strip named
        # outright is about it, asked or not
        return "" if _NAMED.search(text) else None
    screenish = bool(_SCREENISH.search(text) or _STRIP.search(text))
    if _ELSEWHERE.search(text) and not screenish:
        return None
    one = _ONE.search(text)
    if one and (screenish or not re.search(r"\blines?\b", one.group(0), re.I)):
        return _SAID[one.group("c").lower()]   # the strip is what Mowca shows in these colours
    if _STRIP.search(text) or (_BARS.search(text) and _SCREENISH.search(text)):
        return ""
    return None


def _bars(colour: str) -> list[tuple[int, str]]:
    """(position, stage) of the bars of that colour; position counts the eight bars."""
    out = []
    for stage in STAGES:
        if LEGEND[stage][0] == colour:
            out.append((_position(stage), stage))
    return out


def _position(stage: str) -> int:
    order = [s for s in STAGES if s != "tools"]          # rules and tools share bar 4
    return order.index("rules" if stage == "tools" else stage) + 1


_ORDINAL = {1: "1st", 2: "2nd", 3: "3rd"}


def _nth(n: int) -> str:
    return _ORDINAL.get(n, f"{n}th")


def legend_text() -> str:
    parts = []
    for stage in STAGES:
        colour, meaning = LEGEND[stage]
        parts.append(f"{_nth(_position(stage))}, {colour} — {meaning}")
    return "; ".join(parts)


def now_text(working: set[str], used: set[str]) -> str:
    def named(stages: set[str]) -> str:
        return ", ".join(f"{LEGEND[s][0]} ({LEGEND[s][1].split(':')[0]})"
                         for s in STAGES if s in stages)
    if not working and not used:
        return "Right now the strip is dark: nothing is running."
    text = ""
    if working:
        text += f"Flashing right now (working): {named(working)}. "
    if used:
        text += f"Lit steady (used in this turn): {named(used)}. "
    return text + ("The violet, blue and teal bars lit now are this very question being "
                   "heard and answered." if used & {"vad", "stt", "llm"} or
                   working & {"vad", "stt", "llm"} else "")


def shown(colour: str) -> frozenset[str]:
    """The bars shown while `colour`'s is explained: that colour's ("orange": both halves),
    all of them for the strip as a whole or the grey bar, none for a colour not there."""
    if colour == "grey":
        return frozenset(STAGES)
    if colour == "":
        return frozenset()           # the whole strip: each bar as it is spoken of (Narrator)
    if colour == "end":
        return frozenset({"done"})   # the last one, still
    return frozenset(s for _, s in _bars(colour))


def showing_text(colour: str) -> str:
    if colour == "":
        return (" While you explain, the strip shows each bar alone, fading slowly in and "
                "out, as you speak of it — so give each bar its own short sentence, in "
                "order, naming its colour; the rest stay dark, for "
                f"{SHOW_AFTER_S:g} seconds after you finish too.")
    what = ("every bar, in grey" if colour == "grey" else "the green bar" if colour == "end"
            else f"only the {colour} bar")
    return (f" While you explain, the strip shows {what}, fading slowly in and out, instead "
            f"of its usual work — for {SHOW_AFTER_S:g} seconds after you finish too; if they "
            f"ask, that is why.")


def note(colour: str, working: set[str] = frozenset(), used: set[str] = frozenset(),
         showing: bool = False) -> str:
    head = (f"{MARKS[0]} — the bottom two rows of its 64 by 32 LED screen: eight bars, "
            f"left to right, one for each part of Mowca a turn uses. A bar flashes while "
            f"that part works, stays lit once it has worked in this turn, and is dark grey "
            f"when this turn did not use it; when the turn ends the green bar lights, and "
            f"{HOLD_S:g} seconds later the strip goes dark. The yellow and red bars also "
            f"flash outside a turn, whenever that background work runs. The teal bar is "
            f"easily taken for green, and the violet for purple or pink.")
    asked = ""
    if colour == "end":
        asked = (" Asked for the bar after the green one: there is none — the green bar, "
                 "the 8th, done, is the last; the strip has eight.")
    elif colour == "grey":
        asked = (" Asked about a grey bar: a part of Mowca this turn did not use — the "
                 "whole strip turns grey when a turn starts, and each bar lights as its "
                 "part works.")
    elif colour:
        bars = _bars(colour)
        if bars:
            asked = f" Asked about the {colour} bar: " + "; ".join(
                f"it is the {_nth(n)} from the left — {LEGEND[s][1]}"
                + (" (a live light: it shows that work whenever it runs, turn or no turn)"
                   if s in LIVE else "") for n, s in bars) + "."
        else:
            asked = f" There is no {colour} bar on the strip."
    now = showing_text(colour) if showing else " " + now_text(set(working), set(used))
    return (f"{head}{asked} All the bars: {legend_text()}.{now}"
            f" Explain from this, in a sentence or two unless asked for all of it — it is "
            f"all there is to it: nothing to check or look into.]")


# -- following the explanation as it is spoken --------------------------------------

_TALKED_OF = re.compile(rf"\b(?P<c>{_COLOUR})\b|\b(?P<n>first|second|third|fourth|fifth|"
                        r"sixth|seventh|eighth|[1-8](?:st|nd|rd|th))\b(?: \w+)?? (?:bar|one)\b",
                        re.I)


def talked_of(sentence: str) -> frozenset[str]:
    """The bar a spoken sentence is about: the first colour or place it names ("The
    yellow bar is the Spark." → dgx; orange: both halves); none when it names none."""
    for m in _TALKED_OF.finditer(sentence):
        if m.group("c"):
            colour = _SAID[m.group("c").lower()]
            if colour == "grey":
                continue
            return shown(colour)
        return shown(_colour_at(_WORDS_N[m.group("n").lower()]))
    return frozenset()


class Narrator:
    """Shows, while the strip is explained, the bar of the sentence being heard.

    The voice is given the reply a sentence at a time, ahead of playing it (voiced(), a
    TTS text transformer); each sentence's text comes past the speaker once its audio has
    been played (spoken(), after the output transport). So the sentence playing is the
    first one given and not yet past: its bar is shown — a sentence naming none keeps
    the bar before it. Only while a show is on (StageBoard.show)."""

    def __init__(self, board=None) -> None:
        if board is None:
            from mowca.activity import BOARD
            board = BOARD
        self._board = board
        self._queue: list[frozenset[str]] = []

    def voiced(self, text: str) -> None:
        if not self._board.show_on():
            self._queue.clear()
            return
        self._queue.append(talked_of(text))
        if len(self._queue) == 1:
            self._point(self._queue[0])

    def spoken(self) -> None:
        if self._queue:
            self._queue.pop(0)
        if self._queue:
            self._point(self._queue[0])

    def interrupted(self) -> None:
        self._queue.clear()

    def _point(self, stages: frozenset[str]) -> None:
        if stages and self._board.retarget(stages):
            remember(min(_position(s) for s in stages))

    def for_voice(self):
        """voiced() as a text transformer for a TTS service: the text is not changed."""
        async def transform(text: str, aggregation_type) -> str:
            self.voiced(text)
            return text
        return transform


try:
    from pipecat.frames.frames import Frame, InterruptionFrame, TTSTextFrame
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class SpokenWatcher(FrameProcessor):
        """After the output transport: a sentence's text comes by once it was played."""

        def __init__(self, narrator: Narrator) -> None:
            super().__init__()
            self._narrator = narrator

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, TTSTextFrame) and direction == FrameDirection.DOWNSTREAM:
                self._narrator.spoken()
            elif isinstance(frame, InterruptionFrame):
                self._narrator.interrupted()
            await self.push_frame(frame, direction)
except ImportError:  # pipecat not installed
    pass


try:
    from mowca.inject import ContextInjector

    class LegendInjector(ContextInjector):
        """ "What does the red bar on your screen mean?" — activity.LEGEND, and what
        the strip shows now."""

        marks = MARKS

        def __init__(self, board=None, log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._board, self._log = board, log

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp
            said = unstamp(text).split("\n")[0]
            colour = asks(said)
            if colour is None:
                return None
            board = self._board
            if board is None:
                from mowca.activity import BOARD
                board = BOARD
            working, used = board.lit()
            bars = shown(colour)        # only the bar(s) described, until it is explained;
            board.show(bars, GREY if colour == "grey" else None)   # the whole strip: each
            if bars and colour not in ("grey", "end"):            # as it is spoken of
                remember(min(_position(s) for s in bars))
            elif colour == "end":
                remember(8)
            if self._log:
                what = f"the {colour} bar" if colour else "the strip"
                self._log(f"legend: asked about {what} — flashing {sorted(working) or '-'}, "
                          f"lit {sorted(used) or '-'}")
            return note(colour, working, used, showing=True)
except ImportError:  # pipecat not installed: the rule still works on its own
    pass
