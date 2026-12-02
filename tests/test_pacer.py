"""News read one headline at a time (mowca/pacer.py): a pause between, each one's key
words on the matrix — "a stream of words, hard to tell one headline from another".
"""

from __future__ import annotations

import asyncio
import itertools
import time

from pipecat.frames.frames import (
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    TTSSpeakFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.tests.utils import SleepFrame, run_test

from mowca import pacer

REPLY = ("[[Bunker Vinyl]] The record shop in Cork city has closed. It was ten years old.\n"
         "[[CUH stem cells]] Patients want the transplant lab back.\n"
         "Are you interested in more Cork news?")


def test_lines_are_split_by_their_key_words():
    assert pacer.split_all(REPLY) == [
        ("Bunker Vinyl", "The record shop in Cork city has closed. It was ten years old."),
        ("CUH stem cells", "Patients want the transplant lab back."),
        ("", "Are you interested in more Cork news?")]


def test_a_line_is_ready_once_the_next_one_begins():
    done, rest = pacer.segments(REPLY[:REPLY.index("]] Patients") + 2])
    assert done == [("Bunker Vinyl", "The record shop in Cork city has closed. It was ten "
                                     "years old.")]
    assert rest.startswith("[[CUH")
    assert pacer.segments("[[Bunk") == ([], "[[Bunk")       # a tag may be coming
    # not before the next one's key words are whole: a lead-in may still come inside
    assert pacer.segments(REPLY[:90]) == ([], REPLY[:90])


BULLETIN = ("Not much going on today, but here is what there is.\n"
            "[[Bunker Vinyl]] I'm learning that Bunker Vinyl, the record shop in Cork city, "
            "has closed.\n"
            "[[CUH stem cells]] In other news, patients want the CUH stem cell lab back.\n"
            "Are you interested in more Cork news?")


def test_the_opening_line_comes_first_and_a_lead_in_before_the_tag_moves_inside():
    assert pacer.split_all(BULLETIN)[0] == \
        ("", "Not much going on today, but here is what there is.")
    moved = ("[[Bunker Vinyl]] The record shop has closed. In other news, [[CUH stem cells]] "
             "patients want the lab back.")
    assert pacer.split_all(moved) == [
        ("Bunker Vinyl", "The record shop has closed."),
        ("CUH stem cells", "In other news, patients want the lab back.")]
    done, rest = pacer.segments(moved[:moved.index("[[CUH") + 6])
    assert done == [] and rest.endswith("In other news, [[CUH ")    # not cut off yet


def test_the_closing_question_asked_after_every_headline_is_said_once():
    """"Are you interested in more news?" came after each of three headlines.
    """
    q = "Are you interested in more Cork news?"
    assert pacer.without_question(f"The shop has closed. {q}", q) == "The shop has closed."
    assert pacer.without_question("The shop has closed.", q) == "The shop has closed."
    assert pacer.without_question(q, q) == q                  # nothing else in the line
    note = f"{pacer.LIST_FORMAT}. Then ask exactly: \"{q}\" (in the language you reply in)"
    assert pacer.question_in(note) == q
    reply = (f"[[Bunker Vinyl]] The record shop in Cork city has closed. {q}\n"
             f"[[CUH stem cells]] Patients want the transplant lab back. {q}")
    _, _, said_at, context = run(reply, note, paced=True, pause_s=0.05)
    assert [t for t, _ in said_at] == [
        "The record shop in Cork city has closed.", "Patients want the transplant lab back.", q]
    assert context.get_messages()[-1]["content"].count(q) == 1


def test_the_opening_shows_the_bulletin_title_and_an_anchors_lead_in_keeps_the_subject():
    pacer.TITLE[0] = "Cork news"
    try:
        _, shown, said_at, _ = run(BULLETIN, pacer.LIST_FORMAT, paced=True, pause_s=0.05)
    finally:
        pacer.TITLE[0] = ""
    assert shown[:2] == ["Cork news", "Cork news"] and shown[2] == "Bunker Vinyl"
    assert [t for t, _ in said_at][:2] == [
        "Not much going on today, but here is what there is.",
        "I'm learning that Bunker Vinyl, the record shop in Cork city, has closed."]
    assert pacer.LAST_OPENING[0] == "Not much going on today, but here is what there is."
    pacer.LAST_OPENING[0] = ""


def test_a_headline_is_for_the_screen_never_said_before_the_story():
    """"Cork schools face closure: — In other news, over 300,000 …": the key
    words had been put in front of a line that did not repeat them, and a dash came
    with the lead-in."""
    _, shown, said_at, _ = run("[[Cork schools]] — In other news, over 300,000 public sector "
                               "workers strike on Wednesday.\n[[Waterford fire]] – Oh, and "
                               "there's also this: a house fire in Waterford.",
                               pacer.LIST_FORMAT, paced=True, pause_s=0.05)
    assert [t for t, _ in said_at] == [
        "In other news, over 300,000 public sector workers strike on Wednesday.",
        "Oh, and there's also this: a house fire in Waterford."]
    assert shown[0] == "Cork schools"


def test_key_words_that_were_the_subject_are_said():
    """"is at a crisis point, with staff shortages …", "will escalate unless …", "seized at
    Rosslare Port — …": the LLM had made the key words the subject of the
    sentence, and they went to the screen only."""
    reply = ("The news in Cork today is heavy.\n"
             "[[Munster's biggest hospital]] is at a crisis point, says TD Pádraig Rice.\n"
             "[[Public sector strikes]] will escalate unless the government acts.\n"
             "[[Rosslare fireworks]] — seized at Rosslare Port, a shipment from France.\n"
             "[[Bunker Vinyl]] The record shop has closed.\n"
             "Are you interested in more Cork news?")
    assert [said for _, said in pacer.split_all(reply)] == [
        "The news in Cork today is heavy.",
        "Munster's biggest hospital is at a crisis point, says TD Pádraig Rice.",
        "Public sector strikes will escalate unless the government acts.",
        "Rosslare fireworks seized at Rosslare Port, a shipment from France.",
        "The record shop has closed.",
        "Are you interested in more Cork news?"]
    # after an anchor's lead-in, the key words stay when a verb follows them
    assert pacer.split_all("[[Bunker Vinyl]] The shop has closed. In other news, [[CUH]] has "
                           "closed its lab.")[1] == \
        ("CUH", "In other news, CUH has closed its lab.")
    assert pacer.split_all("Meanwhile, [[CUH stem cells]] patients want the lab back.") == [
        ("CUH stem cells", "Meanwhile, patients want the lab back.")]
    assert pacer.subject("CUH", "9 patients wait.") == "9 patients wait."
    assert 'not "[[CUH]] is at crisis point"' in pacer.LIST_FORMAT


def test_the_opening_fits_how_much_there_is_and_is_never_the_same_twice():
    first = lambda pool, n: pool[:n]                              # noqa: E731
    assert "quiet day" in pacer.opening(2, pick=first) and "2 stories" in pacer.opening(2)
    assert "busy day" in pacer.opening(11) and "Pour a coffee" in pacer.opening(11, pick=first)
    assert "ordinary day" in pacer.opening(5) and "one story" in pacer.opening(1)
    assert "carrying on" in pacer.opening(11, more=True)
    assert "different opening every time" in pacer.opening(3)
    pacer.LAST_OPENING[0] = "Not much going on today, but here is what there is."
    try:
        note = pacer.opening(2, pick=first)
        assert "A slow news day" in note                       # the one said last is skipped
        assert 'not "Not much going on today, but here is what there is." again' in note
    finally:
        pacer.LAST_OPENING[0] = ""


def test_a_reply_without_key_words_is_paced_by_sentence():
    text = ("Budget 2027: welfare and tax under review. A school abuse commission opens a "
            "survey. Are you interested in more Irish news?")
    assert [s for _, s in pacer.split_all(text)] == [
        "Budget 2027: welfare and tax under review.",
        "A school abuse commission opens a survey.",
        "Are you interested in more Irish news?"]


def test_numbered_lines_lose_their_numbers():
    assert pacer.split_all("1) [[Floods]] Rain in Thailand.\n2) [[Budget]] Pubs get €75m.") \
        == [("Floods", "Rain in Thailand."), ("Budget", "Pubs get €75m.")]


def test_the_key_words_fit_a_glance():
    from mowca.screen import fits

    assert pacer.for_screen("Bunker Vinyl") == "Bunker Vinyl"
    for key in ("Stem cell transplant lab at Cork University Hospital",
                "Pacific nations press for action"):
        assert len(pacer.for_screen(key)) <= 24 and fits(pacer.for_screen(key))


def run(reply: str, note: str, paced: bool, pause_s: float = 0.0):
    context = LLMContext(messages=[{"role": "user", "content": "[07:15] What's the Cork news?"
                                                               f"\n[{note}]"}])
    shown, said_at = [], []

    class Spy(pacer.Pacer):
        async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
            if isinstance(frame, TTSSpeakFrame):
                said_at.append((frame.text, time.monotonic()))
            await super().push_frame(frame, direction)
            if isinstance(frame, TTSSpeakFrame) and paced:   # as if spoken at once
                self._speaking.set()
                self._spoken.set()

    p = Spy(context, shown.append, pause_s=pause_s, paced=paced)
    frames = [LLMFullResponseStartFrame(), *(LLMTextFrame(c) for c in
                                             (reply[i:i + 7] for i in range(0, len(reply), 7))),
              LLMFullResponseEndFrame(), SleepFrame(0.2 + 3 * pause_s)]
    down, _ = asyncio.run(run_test(p, frames_to_send=frames))
    return down, shown, said_at, context


def test_a_news_reply_is_said_line_by_line_with_its_key_words_shown():
    down, shown, said_at, context = run(REPLY, pacer.LIST_FORMAT, paced=True, pause_s=0.15)
    assert [t for t, _ in said_at] == [             # the key words are never read out
        "The record shop in Cork city has closed. It was ten years old.",
        "Patients want the transplant lab back.",
        "Are you interested in more Cork news?"]
    # each shown again once heard: a new turn on the status board clears what was shown
    # before it, and the second headline's key words vanished
    assert shown == ["Bunker Vinyl", "Bunker Vinyl", "CUH stem cells", "CUH stem cells"]
    gaps = [b - a for (_, a), (_, b) in itertools.pairwise(said_at)]
    assert all(g >= 0.14 for g in gaps)                      # the pause between lines
    assert not any(isinstance(f, LLMTextFrame) for f in down)    # never read as one stream
    remembered = context.get_messages()[-1]
    assert remembered["role"] == "assistant"
    assert remembered["content"].startswith(          # keeps the
        "[[Bunker Vinyl]] The record")
    # key words: a reply stored without them taught the LLM to leave them out


def test_other_replies_go_straight_through():
    down, shown, said_at, _ = run("It's twenty past seven.", "Some other note", paced=True)
    assert said_at == [] and shown == []
    assert "".join(f.text for f in down if isinstance(f, LLMTextFrame)) == \
        "It's twenty past seven."


def test_talking_over_it_stops_it_and_keeps_what_was_said():
    context = LLMContext(messages=[{"role": "user", "content": f"x\n[{pacer.LIST_FORMAT}]"}])

    async def go():
        p = pacer.Pacer(context, pause_s=0.0, paced=True)
        from pipecat.frames.frames import InterruptionFrame
        frames = [LLMFullResponseStartFrame(), LLMTextFrame(REPLY), LLMFullResponseEndFrame(),
                  SleepFrame(0.1), InterruptionFrame(), SleepFrame(0.1)]
        await run_test(p, frames_to_send=frames)

    asyncio.run(go())
    said = context.get_messages()[-1]
    assert said["role"] == "assistant" and "Bunker Vinyl" in said["content"]
    assert "CUH" not in said["content"]                   # never reached


NOTE = ("Wikipedia news, most important first: 1) Five officers are killed in Rafah, 3) of them "
        "off duty. 2) Bolivia declares a state of emergency. 3) A jet crashes in Florida. "
        "First, on a line of its own, one short sentence. " + pacer.LIST_FORMAT + ". Then ask "
        "exactly: \"Are you interested in more news headlines?\" (in your language)")


def test_stories_are_read_from_the_note():
    assert pacer.stories_in(NOTE) == ["Five officers are killed in Rafah, 3) of them off duty.",
                                      "Bolivia declares a state of emergency.",
                                      "A jet crashes in Florida."]
    assert pacer.stories_in("No stories here. First, on a line of its own, …") == []
    assert pacer.stories_in("1) Not a note") == []
    archive = ('1) "Bowel cancer symptoms" — Ciara died. When: happened Sun. Reported Mon by '
               'CorkBeo. 2) "Tolls rise" First, on a line')
    assert pacer.read_out(pacer.stories_in(archive)) == [
        ("Bowel cancer symptoms", "Bowel cancer symptoms"),
        ("Tolls rise", "In other news: Tolls rise")]


def test_an_opening_alone_is_followed_by_the_stories_in_the_note():
    """"tell me what's in Wikipedia news" got "A lot has happened; here are the
    biggest stories." and silence, twice: the LLM copies earlier cut-off bulletins."""
    for opening in ("A lot has happened; here are the biggest stories.",
                    "Busy day. Pour a coffee, there's a bit to get through."):
        _, shown, said_at, context = run(opening, NOTE, paced=True)
        said = [t for t, _ in said_at]
        assert said[-4:] == ["Five officers are killed in Rafah, 3) of them off duty.",
                             "In other news: Bolivia declares a state of emergency.",
                             "Meanwhile: A jet crashes in Florida.",
                             "Are you interested in more news headlines?"]
        assert "Bolivia declares a" in shown             # its key words, on the screen
        remembered = context.get_messages()[-1]["content"]
        assert "[[Five officers are]] Five officers" in remembered   # teaches the right shape


def test_stories_the_llm_did_read_are_not_read_again():
    _, _, said_at, _ = run("Busy day.\n[[Rafah]] Five officers were killed.", NOTE, paced=True)
    assert [t for t, _ in said_at] == ["Busy day.", "Five officers were killed."]
    plain = " ".join(["Word"] * (pacer.OPENING_WORDS + 1)) + "."   # untagged, but a real reply
    _, _, said_at, _ = run(plain, NOTE, paced=True)
    assert [t for t, _ in said_at] == [plain]
    _, _, said_at, _ = run("Busy day.", pacer.LIST_FORMAT, paced=True)    # nothing in the note
    assert [t for t, _ in said_at] == ["Busy day."]


class Told:
    """What a desk gets back: give_back(k)."""

    def __init__(self):
        self.back = []


def cut_after(heard: int, reply: str, note: str = NOTE):
    """A bulletin talked over once `heard` of its lines were spoken; the pacer and what is owed."""
    told = Told()
    pacer.UNHEARD[0] = None
    pacer.PENDING[0] = told.back.append
    context = LLMContext(messages=[{"role": "user", "content": f"[07:15] news\n[{note}]"}])
    said = []

    class Spy(pacer.Pacer):
        async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
            if isinstance(frame, TTSSpeakFrame):
                said.append(frame.text)
                if len(said) <= heard:
                    self._speaking.set()
                    self._spoken.set()
            await super().push_frame(frame, direction)

    p = Spy(context, pause_s=0.0, paced=True)
    frames = [LLMFullResponseStartFrame(), LLMTextFrame(reply), LLMFullResponseEndFrame(),
              SleepFrame(0.1), InterruptionFrame(), SleepFrame(0.05)]
    asyncio.run(run_test(p, frames_to_send=frames))
    return p, told, said, context


TWO = "Busy day.\n[[Rafah]] Five officers were killed.\n[[Bolivia]] An emergency is declared."


def test_stories_cut_short_are_given_back_from_the_first_not_heard():
    """Four requests cut short passed over twelve stories."""
    _, told, _, context = cut_after(2, TWO)            # the opening and the first story heard
    assert told.back == []                             # not yet: only when more are picked
    pacer.settle()
    assert told.back == [1]
    pacer.settle()
    assert told.back == [1]                            # once
    assert "Five officers" in context.get_messages()[-1]["content"]


def test_a_bulletin_heard_to_the_end_owes_nothing():
    told = Told()
    pacer.UNHEARD[0], pacer.PENDING[0] = None, told.back.append
    run(TWO, NOTE, paced=True)
    pacer.settle()
    assert told.back == []


def test_cut_before_the_reply_began_all_of_it_is_owed():
    told = Told()
    pacer.UNHEARD[0], pacer.PENDING[0] = None, told.back.append
    context = LLMContext(messages=[{"role": "user", "content": "[07:15] news"}])
    asyncio.run(run_test(pacer.Pacer(context), frames_to_send=[InterruptionFrame()]))
    pacer.settle()
    assert told.back == [0]


def test_cut_by_its_own_echo_the_bulletin_carries_on_from_the_note():
    told = Told()
    pacer.UNHEARD[0], pacer.PENDING[0] = None, told.back.append
    context = LLMContext(messages=[{"role": "user", "content": f"[07:15] news\n[{NOTE}]"}])
    said = []

    class Spy(pacer.Pacer):
        async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
            if isinstance(frame, TTSSpeakFrame):
                said.append(frame.text)
                if len(said) != 2:                     # the first story never finishes
                    self._speaking.set()
                    self._spoken.set()
            await super().push_frame(frame, direction)

    answers = []

    async def go():
        p = Spy(context, pause_s=0.0, paced=True)

        async def echo():                              # its transcript, a moment after
            await asyncio.sleep(0.25)
            answers.append(p.carry_on())
            await asyncio.sleep(0.1)
            answers.append(p.carry_on())               # read: nothing more to carry on with

        frames = [LLMFullResponseStartFrame(), LLMTextFrame(TWO), LLMFullResponseEndFrame(),
                  SleepFrame(0.1), InterruptionFrame(), SleepFrame(0.5)]
        await asyncio.gather(run_test(p, frames_to_send=frames), echo())

    asyncio.run(go())
    assert answers == [True, False]
    assert said[2:] == ["As I was saying — Five officers are killed in Rafah, 3) of them off duty.",
                        "In other news: Bolivia declares a state of emergency.",
                        "Meanwhile: A jet crashes in Florida.",
                        "Are you interested in more news headlines?"]
    pacer.settle()
    assert told.back == []                             # all heard in the end

