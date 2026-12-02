"""News read like a bulletin: an opening line, then one headline at a time with an
anchor's lead-in, a pause between them, each one's key words on the matrix.

Three headlines summarised in one breath ran together — "just a stream of words, hard
to tell one headline from another" — and the matrix showed "news". Now a
news listing's note (newsarchive.py, headlines.py) asks the LLM for one line per
headline, each starting with its key words in double brackets:

    Not much going on today, but here is what there is.
    [[Bunker Vinyl]] I'm learning that the much-loved record shop in Cork city has closed …
    [[CUH stem cells]] In other news, patients are asking for the transplant lab to reopen …
    Are you interested in more Cork news?

and the Pacer, after the LLM, takes that reply over: each line's key words go on the
matrix (the bulletin's title during the opening), the line is said, and once it is
spoken a short pause (`[news] headline_pause_s`) comes before the next. Only replies to
such a note are paced — the note carries MARK — so every other reply goes straight
through, with no delay. Talking over it stops it; what was said goes into the
conversation.

The headlines were bare, and "Are you interested in more news?" came after every one
of them: the note now asks for the anchor's opening and lead-ins
(`opening`, LIST_FORMAT), and the Pacer strips the closing question from a headline's
line and says it once, at the end. The key words are for the matrix only: they were
put in front of a spoken line that did not repeat them ("Cork schools face closure: — In
other news, …") — no anchor reads a headline and then the story. Not any
more: the instruction asks for a sentence that stands on its own, and that is trusted.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import random
import re
import time
from collections.abc import Callable

MARK = "one line per headline"
LIST_FORMAT = (
    f"Then the stories, read the way a news anchor reads the bulletin, {MARK}: each line "
    f"starts with [[ the two or three words that matter most in it — its main name, place "
    f"or number — ]] and then its gist in one or two short spoken sentences that stand on "
    f"their own, each story led in as an anchor moves to it — \"I'm learning that …\", "
    f"\"In other news, …\", \"Oh, and there's also this: …\", \"Meanwhile, …\" — a "
    f"different lead-in each time, after the ]], and no dash or bullet; the key words are "
    f"only shown on the screen, never read out, so the spoken sentence must name its subject "
    f"itself — not \"[[CUH]] is at crisis point\" but \"[[CUH]] The hospital is at crisis "
    f"point\". "
    f"Any closing question comes once, after the last headline, on a line of its own — "
    f"never after each story")
NO_SOURCE = ("Do not name the outlet or say who reported it, unless they ask where it is "
             "from")
QUIET = 3                # this many stories or fewer: a quiet day
BUSY = 8                 # this many or more: a busy one
PAUSE_S = 1.2
STOP_WAIT_S = 30.0       # a line not reported spoken by then: go on anyway
# the bulletin's title ("Cork news", "Wikipedia news"), set by the note's maker: on the
# matrix while the opening line is said, which has no key words of its own
TITLE: list[str] = [""]
_TAG = re.compile(r"\[\[\s*([^\]\n]{1,60}?)\s*\]\]\s*")
_LEAD = re.compile(r"^\s*(?:[-*•—–]|\d+[.)])\s*")    # "1) ", "- " or "— " before a line
_TRAIL = re.compile(r"\s+(?:[-*•—–]|\d+[.)])$")
# a reply that ignored the format ("Budget 2027: … School abuse commission … Childcare
# costs …"): a pause between its sentences instead
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[\"'\u201c(A-ZÁÉÍÓÚ0-9€£])|\n+")
# a lead-in written before the key words — "… has closed. In other news, [[CUH]] …" —
# belongs to the line they begin, not to the end of the one before
_LEAD_IN = re.compile(r"(?:^|(?<=[.!?\"\u201d]))[ \t]*\n?[ \t]*"
                      r"([A-ZÁÉÍÓÚ][^.!?\[\]\n]{0,50}?[,:—-]?)[ \t]*(\[\[[^\]\n]{1,60}\]\])"
                      r"[ \t]*")
_ASKED = re.compile(r'Then ask exactly: "([^"]+)"')
# The LLM can stop after the opening: an earlier bulletin in the conversation, cut off or
# itself only an opening, is copied, and no wording of the note cured that ("Tell me
# what's in Wikipedia news" got "A lot has happened; here are the biggest stories." and
# silence, twice; 6 of the last 14 bulletins, and 6 of 6 replaying that conversation).
# So a reply with no key words and hardly any words is taken for an opening alone,
# and the stories in the note are read as they are: nothing invented, nothing to wait for.
OPENING_WORDS = 25
# Stories count as told once they are heard. Each "what's in the news?" moved on to the next
# three whether or not the last three were said: four requests cut short passed over twelve
# stories, among them the train collision in Spain. A news note leaves here how
# to give its stories back from the k-th on; the pacer takes it with the reply, and a bulletin
# cut short leaves in UNHEARD what is owed, settled before the next stories are picked.
PENDING: list = [None]          # the note just written: give_back(k), for the pacer
UNHEARD: list = [None]          # a bulletin cut short: give_back(), run by settle()
LEADS = ("In other news: ", "Meanwhile: ", "Oh, and there's also this: ")
_TITLED = re.compile(r'^"(.+?)"(?=\s*(?:—|\.|\(|$))', re.S)
# the words after the key words cannot stand alone — the key words were the sentence's
# subject ("[[Munster's biggest hospital]] is at a crisis point"): a
# sentence of its own begins with a capital, a digit, a quote or a currency sign
_HEADLESS = re.compile(r"^[a-záéíóúąćęłńóśźż]")
# …or, after an anchor's lead-in ("In other news, [[CUH]] has closed"), with a verb
_VERB_FIRST = re.compile(r"^(?:is|are|was|were|has|have|had|will|would|could|should|may|"
                         r"might|can|must|does|did|says|said|warns|warned|faces|faced|"
                         r"remains|remained|jest|są|był|była|było|byli|będzie|będą|ma|mają)\b",
                         re.IGNORECASE)


# openings in the spirit asked for — two drawn at random for each bulletin, as examples
# to vary from, never to repeat: "A lot has happened; here are the biggest stories" came
# back word for word for Wikipedia and again for Cork
OPENINGS = {
    "quiet": ("Not much going on today, but here is what there is.",
              "A slow news day, which I'm told is a good thing.",
              "Only a couple of things worth your attention.",
              "Quiet out there. Here's the little there is.",
              "The world kept its head down today; a few things did happen."),
    "busy": ("A lot has happened; here are the biggest stories.",
             "Busy day. Pour a coffee, there's a bit to get through.",
             "Plenty going on today — the ones that matter first.",
             "The news hasn't stopped, so I'll keep to the big ones.",
             "Where to start. The headlines that count, then."),
    "ordinary": ("Here is what is going on.",
                 "A fairly normal day out there; this is the shape of it.",
                 "Nothing earth-shattering, but a few things to know.",
                 "Right, the news. Here's the day so far.",
                 "The usual mix today — here's what stood out."),
    "more": ("More from today, then.",
             "Right, where were we.",
             "On we go.",
             "Since you asked, there's this too.",
             "A little more, then."),
}
# the opening said last time, so the next is not the same (set by the Pacer)
LAST_OPENING: list[str] = [""]


def opening(total: int, more: bool = False, pick=None) -> str:
    """The anchor's first line asked for before the headlines: one sentence in Mowca's own
    words setting the scene for how much there is — or, for a second helping, carrying
    on. `pick` chooses the examples (random.sample by default)."""
    if more:
        scene, pool = "", OPENINGS["more"]
    elif total <= QUIET:
        scene, pool = "a quiet day", OPENINGS["quiet"]
    elif total >= BUSY:
        scene, pool = "a busy day", OPENINGS["busy"]
    else:
        scene, pool = "an ordinary day", OPENINGS["ordinary"]
    pool = [o for o in pool if o != LAST_OPENING[0]]
    a, b = (pick or random.sample)(pool, 2)
    last = f' — not "{LAST_OPENING[0]}" again, which you said last time' \
        if LAST_OPENING[0] else ""
    if more:
        return (f"First, on a line of its own, a few words of your own carrying on, the way "
                f"an anchor does (\"{a}\" or \"{b}\" — in that spirit, in your own "
                f"words{last}).")
    n = "one story" if total == 1 else f"{total} stories"
    return (f"First, on a line of its own, one short sentence of your own setting the scene "
            f"the way an anchor opens a bulletin — {n} in all, {scene}; in your own words and "
            f"your own voice, a different opening every time, fitting the period and place "
            f"asked about, such as \"{a}\" or \"{b}\"{last}.")


def question_in(note: str) -> str:
    """The closing question the note asks for, or ""."""
    m = _ASKED.search(note)
    return m.group(1) if m else ""


def settle() -> None:
    """Before the next stories are picked: those of a bulletin cut short are untold."""
    give_back, UNHEARD[0] = UNHEARD[0], None
    if give_back is not None:
        give_back()


def stories_in(note: str) -> list[str]:
    """The numbered stories of a news note, in order: its "1) … 2) …" before "First, on a
    line" — only the next number ends a story, so a stray "3)" in the first stays in it."""
    head = note.split("First, on a line", 1)[0]
    at = head.find("1) ")
    if at < 0 or len(head) == len(note):
        return []
    stories, n, at = [], 1, at + 3
    while (following := head.find(f" {n + 1}) ", at)) >= 0:
        stories.append(head[at:following].strip())
        n, at = n + 1, following + len(f" {n + 1}) ")
    stories.append(head[at:].strip())
    return [story for story in stories if story]


def read_out(stories: list[str]) -> list[tuple[str, str]]:
    """The note's stories as lines to say, for an LLM that said none: the archive's long
    entries ("title" — summary, dates, outlet) by their title, key words its first words."""
    lines = []
    for i, story in enumerate(stories):
        titled = _TITLED.match(story)
        said = titled.group(1) if titled else story
        key = " ".join(said.split()[:3]).strip(" ,.;:'\"")
        lead = LEADS[(i - 1) % len(LEADS)] if i else ""
        lines.append((key, f"{lead}{said}"))
    return lines


def without_question(said: str, question: str) -> str:
    """A headline's line without the closing question tacked onto it — asked for once,
    it came after every headline."""
    if not question:
        return said
    out = re.sub(rf"\s*{re.escape(question.rstrip('?.!'))}[?.!]*", "", said,
                 flags=re.IGNORECASE)
    return out.strip() if out.strip() else said


def segments(text: str) -> tuple[list[tuple[str, str]], str]:
    """(complete lines as (key words, words to say), the unfinished rest). A line is
    complete once the next one has begun — or, at the end, everything (final=True in
    split_all)."""
    text = _LEAD_IN.sub(_lead_in_inside, text)
    starts = [m.start() for m in re.finditer(r"\[\[", text)]   # a line ends where the next
    if starts and "]]" not in text[starts[-1]:]:                  # one's "[[" begins — once
        starts.pop()                   # its key words are whole: a lead-in may precede them
    if not starts:
        if len(text.strip()) < 2 or text.lstrip().startswith("["):
            return [], text                       # a tag may be coming
        *done, rest = _SENTENCE.split(text)
        return [("", d.strip()) for d in done if d.strip()], rest
    done = []
    head = text[:starts[0]]
    if head.strip():
        done.extend(_untagged(head))
    for a, b in itertools.pairwise(starts):
        done.append(_line(text[a:b]))
    return done, text[starts[-1]:]


def split_all(text: str) -> list[tuple[str, str]]:
    """Every line of a finished reply; untagged lines after the last headline (the
    closing question) are their own."""
    done, rest = segments(text)
    if not rest.strip():
        return done
    if _TAG.match(rest.lstrip()):
        key, said = _line(rest)
        body, *after = said.split("\n")
        return [*done, (key, body.strip()), *_untagged("\n".join(after))]
    return [*done, *_untagged(rest)]


def _lead_in_inside(m: re.Match) -> str:
    """The lead-in before the key words goes after them — and the key words stay
    spoken when the words that follow them start with a verb."""
    lead, tag = m.group(1), m.group(2)
    after = m.string[m.end():].lstrip()
    if _VERB_FIRST.match(after):
        key = _TAG.match(tag).group(1).strip()
        return f" {tag} {lead} {key} "
    return f" {tag} {lead} "


def subject(key: str, said: str) -> str:
    """The line's words, with the key words put back when they were its subject —
    "[[Munster's biggest hospital]] is at a crisis point" was heard as "is at a
    crisis point"."""
    return f"{key} {said}" if key and _HEADLESS.match(said) else said


def _line(chunk: str) -> tuple[str, str]:
    m = _TAG.search(chunk)
    key = m.group(1).strip() if m else ""
    said = _TAG.sub("", chunk, count=1)
    said = _TRAIL.sub("", said.strip())                   # "2) " left before the next line
    return key, subject(key, _LEAD.sub("", said).strip())


def _untagged(text: str) -> list[tuple[str, str]]:
    parts = (_LEAD.sub("", t).strip() for t in _SENTENCE.split(text))
    return [("", t) for t in parts if t]


def for_screen(key: str) -> str:
    """The key words, cut to what the matrix shows at a glance in some font."""
    from mowca.screen import GLANCE, fits

    words = key.split()
    for n in range(len(words), 0, -1):
        out = " ".join(words[:n])
        if len(out) <= GLANCE and fits(out):
            return out
    return key[:GLANCE]


try:
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        Frame,
        InterruptionFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
        TTSSpeakFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class Pacer(FrameProcessor):
        """After the LLM: a reply to a news listing, said one headline at a time."""

        def __init__(self, context, show: Callable[[str], object] | None = None,
                     pause_s: float = PAUSE_S, paced: bool = True,
                     log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._context, self._pause_s, self._paced = context, pause_s, paced
            self._show = show or (lambda s: None)
            self._log = log or (lambda m: None)
            self._on = False                      # this reply is being paced
            self._text = ""
            self._lines: asyncio.Queue | None = None
            self._said: list[str] = []
            self._task: asyncio.Task | None = None
            self._spoken = asyncio.Event()
            self._speaking = asyncio.Event()
            self._began = 0.0
            self._question = ""                   # the closing question the note asks for
            self._stories: list[str] = []         # the stories the note holds
            self._heard: list[tuple[str, str]] = []   # the lines the LLM gave for this reply
            self._give_back: Callable[[int], object] | None = None   # (headlines, newsarchive)
            self._base = 0                        # stories heard before this run of lines
            self._done = 0                        # … and in it
            self._unread: list[str] = []          # a bulletin cut short: its stories to go
            self._stripped = False                # … taken off a headline's line

        def _asked_for_lines(self) -> bool:
            messages = self._context.get_messages()
            last = next((m for m in reversed(messages) if m.get("role") == "user"), None)
            content = last.get("content") if last else None
            if not (isinstance(content, str) and MARK in content):
                return False
            self._question = question_in(content)
            self._stories = stories_in(content)
            self._give_back, PENDING[0] = PENDING[0], None
            self._base = 0
            return True

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, BotStoppedSpeakingFrame):
                self._spoken.set()
            elif isinstance(frame, BotStartedSpeakingFrame):
                self._speaking.set()
            elif isinstance(frame, InterruptionFrame):
                self._stop("talked over")
                if (give_back := PENDING[0]) is not None:     # cut before the reply began
                    PENDING[0], UNHEARD[0] = None, lambda: give_back(0)
            if isinstance(frame, LLMFullResponseStartFrame) \
                    and direction == FrameDirection.DOWNSTREAM:
                self._unread = []                 # a new reply: nothing to carry on with
            if isinstance(frame, LLMFullResponseStartFrame) and \
                    direction == FrameDirection.DOWNSTREAM and self._asked_for_lines():
                self._stop("a new reply")
                self._on, self._text, self._said, self._heard = True, "", [], []
                self._lines = asyncio.Queue()
                self._began = time.perf_counter()
                self._task = asyncio.create_task(self._speak(self._lines))
                return                            # the reply is ours: nothing downstream
            if self._on and isinstance(frame, LLMTextFrame):
                self._text += frame.text
                done, self._text = segments(self._text)
                for line in done:
                    self._queue(line)
                return
            if self._on and isinstance(frame, LLMFullResponseEndFrame):
                for line in split_all(self._text):
                    self._queue(line)
                for line in self._left_out():
                    self._lines.put_nowait(line)
                self._lines.put_nowait(None)      # the end
                self._on, self._text = False, ""
                return
            await self.push_frame(frame, direction)

        def _queue(self, line: tuple[str, str]) -> None:
            self._heard.append(line)
            self._lines.put_nowait(line)

        def _left_out(self) -> list[tuple[str, str]]:
            """The note's stories, and its question, when the LLM said an opening alone."""
            words = sum(len(said.split()) for _, said in self._heard)
            if not self._stories or any(key for key, _ in self._heard) or words > OPENING_WORDS:
                return []
            self._log(f"pacer: the LLM gave an opening alone — reading the note's "
                      f"{len(self._stories)} stories")
            asked = self._question and not any(self._question in s for _, s in self._heard)
            return [*read_out(self._stories), *([("", self._question)] if asked else [])]

        async def _speak(self, lines: asyncio.Queue) -> None:
            n = 0
            self._stripped = False
            self._done = 0
            finished = False
            try:
                while (line := await lines.get()) is not None:
                    key, said = line
                    if key and self._question:
                        kept = without_question(said, self._question)
                        self._stripped |= kept != said
                        said = kept
                    if not said:
                        continue
                    await self._say(n, key, said)
                    n += 1
                    self._done += bool(key)
                if self._stripped and not any(self._question.rstrip("?.!").lower()
                                              in s.lower() for s in self._said):
                    await self._say(n, "", self._question)      # once, at the end
                    n += 1
                self._log(f"pacer: {n} line(s), {self._pause_s:g} s apart")
                finished = True
            finally:
                if not finished:
                    self._cut_short()
                self._remember()

        def _cut_short(self) -> None:
            """Stories not heard are owed: told again next time, or now (carry_on)."""
            heard = self._done
            self._unread = self._stories[heard:]
            self._stories, self._base = self._unread, self._base + heard
            if (give_back := self._give_back) is not None:
                upto = self._base
                UNHEARD[0] = lambda: give_back(upto)
                self._log(f"pacer: {upto} story(ies) heard — the rest are still to tell")

        def carry_on(self) -> bool:
            """What cut the bulletin short was not someone talking to Mowca: its stories
            to go, read from the note. False: nothing to carry on with."""
            if not self._unread:
                return False
            lines = read_out(self._unread)
            lines[0] = (lines[0][0], f"As I was saying — {lines[0][1]}")
            self._unread, UNHEARD[0] = [], None
            self._lines, self._said, self._heard = asyncio.Queue(), [], []
            for line in [*lines, *([("", self._question)] if self._question else [])]:
                self._lines.put_nowait(line)
            self._lines.put_nowait(None)
            self._began = time.perf_counter()
            self._task = asyncio.create_task(self._speak(self._lines))
            return True

        async def _say(self, n: int, key: str, said: str) -> None:
            """One line: its key words (the bulletin's title for the opening) on the
            matrix, the words spoken, the pause after."""
            if n and self._paced:
                await asyncio.sleep(self._pause_s)
            shown = for_screen(key) if key else for_screen(TITLE[0]) if not n and TITLE[0] \
                else ""
            if shown:
                self._show(shown)
            if not n:                             # the cost of pacing: a whole line
                waited = 1000 * (time.perf_counter() - self._began)
                self._log(f"pacer: first line {waited:.0f} ms after the reply began")
                if not key:
                    LAST_OPENING[0] = said
            self._spoken.clear()
            self._speaking.clear()
            self._said.append(f"[[{key}]] {said}" if key else said)
            await self.push_frame(TTSSpeakFrame(said, append_to_context=False))
            if self._paced and shown:
                # again once it is heard: after a pause the status board ends the
                # turn, the line's speech opens a new one, and the panel drops an
                # answer shown before it — the second headline's key words vanished
                # at once
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._speaking.wait(), STOP_WAIT_S)
                self._show(shown)
            if self._paced:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._spoken.wait(), STOP_WAIT_S)

        def _remember(self) -> None:
            """What was said, into the conversation (the reply never reached the
            assistant aggregator) — with its key words, one line each: an earlier reply
            without them taught the LLM to leave them out next time."""
            if self._said:
                self._context.add_message({"role": "assistant",
                                           "content": "\n".join(self._said)})
                self._said = []

        def _stop(self, why: str) -> None:
            self._on, self._text = False, ""
            if self._task is not None and not self._task.done():
                self._task.cancel()
                self._log(f"pacer: stopped ({why}) after {len(self._said)} line(s)")
            self._task = None

        async def cleanup(self) -> None:
            self._stop("closing")
            await super().cleanup()
except ModuleNotFoundError:  # pragma: no cover
    Pacer = None  # type: ignore[assignment,misc]
