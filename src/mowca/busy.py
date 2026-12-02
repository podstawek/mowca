"""What Mowca is doing in the background: "what are you thinking about?", "what are
you checking the Internet for?", "why is the red light flashing?", "are you online?"
(docs/CONTEXT_SOURCES.md row 11c; asked for when the yellow and red bars
flashed for a Spark answer searching the web and there was no way to ask what for).

Every piece of background work tells the strip's board when it begins and ends — the
DGX and outside-LAN bars — and says what it is (activity.StageBoard.begin(what=…)):
the Spark thinking about a question, a DuckDuckGo search and its words, a page being
read, the news feeds refreshing, the Spark indexing news, Mowca checking its own
answer. This rule answers from that ledger: what runs now and for how long, what
finished within activity.RECENT_S (the light has only just stopped), or that nothing
is — never the LLM's guess ("still looking into it" with nothing running was once a
real answer). A finished deep answer waiting to be told is left to the deep rule, which
tells it.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from mowca.activity import RECENT_S

MARKS =("[What Mowca is doing in the background", "[Nothing is running in the background")

_ASKS = re.compile(
    r"\b(?:what (?:are|were) you (?:doing|thinking(?: about| of)?|working on|checking|"
    r"looking (?:up|for|into)|searching(?: for)?|researching|up to|busy with|downloading|"
    r"fetching|reading)(?: (?:on|from|in) the (?:internet|web|net|background))?\b"
    r"|what(?:'s| is) (?:on your mind|going on|happening|keeping you busy|the spark doing|"
    r"the spark (?:thinking|working) (?:about|on))\b"
    r"|(?:why|what) (?:is|are|was|were) (?:the|that|your|those) (?:\w+ )?(?:lights?|leds?|"
    r"lamps?|bars?) (?:on|flashing|blinking|blinking for|lit|for|about)\b"
    r"|(?:are you|you'?re|you are) (?:online|on the (?:internet|web)|searching|browsing|"
    r"googling|surfing|connecting|still (?:searching|researching|working|busy))\b"
    r"|(?:what|who) are you (?:connecting|talking|reaching out) to\b"
    r"|is (?:the spark|anything|something) (?:still )?(?:running|working|thinking|busy)\b"
    # "are you thinking anything through?" got the LLM's "I'm not thinking anything
    # through right now" while the Spark was
    # ("still thinking" is the deep rule's: its status, or the answer ready)
    r"|(?:are|were) you (?:thinking|mulling|pondering|working|looking|chewing)"
    r"(?: (?:about|over|on|into|through))? (?:anything|something)\b"
    r"|(?:are|were) you thinking (?:(?:it|this|that) )?(?:through|over)\b"
    r"|is there anything (?:still )?(?:pending|in progress|on the go|running|you(?:'re| are) "
    r"(?:thinking|working) (?:about|on|through))\b"
    r"|(?:anything|something) (?:running|going on) in the background\b"
    r"|co (?:teraz )?robisz|nad czym (?:teraz )?myślisz|czego (?:teraz )?szukasz|"
    r"(?:myślisz|zastanawiasz się) (?:jeszcze )?nad czymś|przemyśliwasz coś|"
    r"co sprawdzasz|dlaczego (?:lampka |dioda )?(?:świeci|miga))", re.I)
# the screen's own questions ("what are you doing with the colour?") are not this rule's
_NOT = re.compile(r"\b(?:screen|display|matrix|colou?r|kanji|flag|emoji|brightness|ekran\w*)\b",
                  re.I)

NOTHING = ("[Nothing is running in the background right now: nothing on the Spark, nothing "
           "on the Internet in the last minute and a half. Say so plainly — never claim to "
           "be working on something.]")


def asks_doing(text: str) -> bool:
    """Is this a question about what Mowca is doing in the background, or why a light
    is on?"""
    first = text.split("\n")[0]
    return bool(_ASKS.search(first)) and not _NOT.search(first)


def _dur(seconds: float) -> str:
    s = round(seconds)
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    return f"{m} min" + (f" {s} s" if s and m < 5 else "")


def _distinct(items: list[tuple[str, str, float]], limit: int = 5) -> tuple[list, int]:
    """The first `limit` entries with distinct descriptions, and how many more there were."""
    seen: set[str] = set()
    kept = []
    for stage, what, t in items:
        if what in seen:
            continue
        seen.add(what)
        kept.append((stage, what, t))
    return kept[:limit], max(0, len(kept) - limit)


def describe(running: list[tuple[str, str, float]],
             finished: list[tuple[str, str, float]]) -> str:
    """The note for the LLM from the board's ledger."""
    if not running and not finished:
        return NOTHING
    parts = []
    live, more = _distinct(running)
    if live:
        parts.append("running now: " + "; ".join(f"{what} (for {_dur(t)})" for _, what, t in live)
                     + (f"; and {more} more" if more else ""))
    done = [f for f in finished if f[1] not in {w for _, w, _ in live}]
    done, more = _distinct(done, 4)
    if done:
        parts.append("just finished: " + "; ".join(f"{what} ({_dur(t)} ago)" for _, what, t in done)
                     + (f"; and {more} more" if more else ""))
    return ("[What Mowca is doing in the background — " + ". ".join(parts) + ". Tell them in "
            "a sentence or two, in plain words, only what is listed here (the yellow light "
            "is the Spark working, the red one the Internet). An answer being worked out is "
            "told when it is ready; don't offer to look anything else up.]")


try:
    from mowca.inject import ContextInjector

    class BusyInjector(ContextInjector):
        """ "What are you thinking about?" — the board's ledger, not a guess."""

        marks = MARKS

        def __init__(self, board=None, ready: Callable[[], bool] = lambda: False,
                     log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._board, self._ready, self._log = board, ready, log

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp
            said = unstamp(text).split("\n")[0]
            if not asks_doing(said):
                return None
            if self._ready():
                return None                 # a finished answer waits: the deep rule tells it
            board = self._board
            if board is None:
                from mowca.activity import BOARD
                board = BOARD
            running, finished = board.doing()
            if self._log:
                self._log(f"busy: asked — {len(running)} running, {len(finished)} finished "
                          f"in the last {int(RECENT_S)} s")
            return describe(running, finished)
except ImportError:  # pipecat not installed: the rule still works on its own
    pass
