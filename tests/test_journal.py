"""Heard in passing (mowca/journal.py)."""

import asyncio
import json
import time

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import activity, address, journal, replies

T0 = time.mktime((2026, 10, 24, 17, 5, 0, 0, 0, -1))     # Saturday 24 Oct 2026, 17:05


@pytest.fixture
def jrn(tmp_path):
    return journal.Journal(tmp_path / "journal.db")


def fill(j, lines):
    for t, who, how, said in lines:
        j.add(who, said, how, ts=T0 + t)
    j.flush()


TALK = [
    (0, "Alex", journal.TO_MOWCA, "Mowca, what's the weather tomorrow?"),
    (5, "Mowca", journal.MOWCA, "Cloudy, 12 degrees, rain after four."),
    (40, "Sam", journal.NOT_TO_MOWCA, "Dad, can we go to the cinema on Sunday?"),
    (52, "Alex", journal.NOT_TO_MOWCA, "Maybe, but you have a maths test on Monday."),
    (200, "Alex", journal.OVERHEARD, "Granny is coming on Wednesday, she lands at six."),
]


def test_kept_in_the_background_and_mode_600(jrn):
    jrn.add("Alex", "Hello there", journal.TO_MOWCA, ts=T0)
    assert jrn.db.execute("select count(*) from heard").fetchone()[0] == 0   # queued only
    assert jrn.flush() == 1 and jrn.open_rows()[0].said == "Hello there"
    assert oct(jrn.path.stat().st_mode & 0o777) == "0o600"
    jrn.add("Alex", "   ", journal.TO_MOWCA)                                    # nothing said
    assert jrn.flush() == 0


def test_a_stretch_is_summarised_once_it_is_over(jrn):
    fill(jrn, TALK)
    assert jrn.next_span(T0 + 300, quiet_s=600) == []                 # still going on
    span = jrn.next_span(T0 + 900, quiet_s=600)
    assert [r.said for r in span] == [said for *_, said in TALK]
    fill(jrn, [(2000, "Sam", journal.TO_MOWCA, "Mowca, tell me a joke")])
    assert len(jrn.next_span(T0 + 2100, quiet_s=600)) == len(TALK)    # a gap ends it


def test_a_long_stretch_in_parts(jrn):
    fill(jrn, [(t, "unknown", journal.NOT_TO_MOWCA, f"line {t}") for t in range(0, 5000, 100)])
    span = jrn.next_span(T0 + 5000, quiet_s=600, max_span_s=3600)
    assert span[0].said == "line 0" and span[-1].said == "line 3600"


def test_the_spark_s_reply_read_and_kept_as_facts(jrn):
    fill(jrn, TALK)
    span = jrn.next_span(T0 + 900)
    reply = "<think>hm</think>" + json.dumps({
        "summary": "Around 17:05 Sam asked to go to the cinema on Sunday.",
        "facts": [{"at": "17:05", "who": "Alex", "about": "Sam",
                   "fact": "Sam has a maths test on Monday 26 October 2026"},
                  {"at": "17:08", "who": "Alex", "about": "Granny",
                   "fact": "Granny is coming on Wednesday 28 October 2026, landing at six"},
                  {"fact": ""}]})
    summary, facts = journal.parse(reply, span)
    assert summary.startswith("Around 17:05") and len(facts) == 2
    assert facts[1]["ts"] == T0 + 200                    # the line at 17:08
    sid = jrn.summarised(span, summary, facts)
    assert jrn.open_rows() == [] and jrn.next_span(T0 + 9999) == []
    assert [n.note for n in jrn.about("When does Granny land?")] == [facts[1]["fact"]]
    assert [n.about for n in jrn.about("How is the maths test going to go?")] == ["Sam"]
    assert jrn.about("What's the weather like?") == []
    assert [s.id for s in jrn.summaries(T0 - 1, T0 + 1000)] == [sid]
    again = journal.Journal(jrn.path)                    # after a restart
    assert len(again.notes) == 2 and again.last_ts == T0 + 200
    with pytest.raises(ValueError):
        journal.parse("I can't do that", span)


def test_the_summariser_waits_for_the_spark_and_skips_what_is_too_short(jrn):
    asked = []

    async def ask(text):
        asked.append(text)
        return json.dumps({"summary": "Alex and Sam talked about the weekend.", "facts": []})

    free = [False]
    s = journal.Summariser(jrn, ask, spark_free=lambda: free[0], log=lambda m: None,
                           clock=lambda: T0 + 900)
    fill(jrn, TALK)
    assert asyncio.run(s.once()) is None and not asked              # the Spark is busy
    free[0] = True
    sid = asyncio.run(s.once())
    assert sid > 0 and "17:05 — Sam (not to Mowca): Dad, can we go" in asked[0]
    assert "Saturday 24 October 2026:" in asked[0]
    fill(jrn, [(700, "unknown", journal.NOT_TO_MOWCA, "Yes.")])     # a word, no more
    s._clock = lambda: T0 + 2000
    assert asyncio.run(s.once()) == journal.SKIPPED and len(asked) == 1


def test_a_stretch_the_spark_cannot_summarise_is_given_up_after_a_few_tries(jrn):
    async def ask(text):
        raise TimeoutError

    s = journal.Summariser(jrn, ask, log=lambda m: None, clock=lambda: T0 + 900)
    fill(jrn, TALK)
    for _ in range(journal.MAX_TRIES):
        assert asyncio.run(s.once()) is None
    assert jrn.open_rows() == []                          # closed as FAILED


@pytest.mark.parametrize(("said", "asked"), [
    ("What did we talk about yesterday?", True),
    ("What did Sam say about the cinema?", True),
    ("What were you and Sam talking about this morning?", True),
    ("O czym rozmawialiśmy wczoraj?", True),
    ("Do you remember anything from our conversations?", True),
    ("What did you say?", False),                         # say it again
    ("What were we talking about?", False),               # this conversation: the LLM's
    ("What's the weather tomorrow?", False),
    # neither heard as a recall
    ("Do you remember anything that we talked about this morning?", True),
    ("But about what we discussed earlier in the morning.", True),
    ("What did we talk about in the afternoon?", True),
    ("I don't know what you said.", False),
])
def test_recall_needs_a_time_or_a_name(said, asked):
    assert journal.recall_asked(said) is asked


def test_the_time_asked_about():
    now = T0 + 3 * 3600                                    # Saturday 20:05
    start, end, words = journal.period("What did we talk about yesterday morning?", now)
    assert words == "yesterday morning" and time.localtime(start).tm_mday == 23
    assert time.localtime(start).tm_hour == 5 and time.localtime(end).tm_hour == 12
    start, _, words = journal.period("What did Sam say on Thursday?", now)
    assert words == "Thursday" and time.localtime(start).tm_mday == 22
    assert journal.period("What did Sam say?", now)[2] == "the last week"


def frames(processor, context, extra=()):
    return asyncio.run(run_test(processor, frames_to_send=[
        LLMContextFrame(context=context), *extra, SleepFrame(0.05)],
        expected_down_frames=None))[0]


def test_the_recorder_keeps_turns_with_their_voice_and_mowca_s_replies(jrn):
    context = LLMContext(messages=[
        {"role": "assistant", "content": "[sigh] Finally."},
        {"role": "user", "content": "[Saturday 24 October 2026, 17:05, voice: Sam] Is it "
                                    "raining?\n[Weather: …]"}])
    rec = journal.Recorder(jrn)
    frames(rec, context)
    context.add_message({"role": "assistant", "content": "It is. [[rain]] Bring a coat."})
    seen = rec._seen
    rec = journal.Recorder(jrn)                         # a processor runs once: its memory on
    rec._seen = seen
    rec._context = context
    rec.catch_up()
    jrn.flush()
    got = [(r.who, r.how, r.said) for r in jrn.open_rows()]
    assert got[:2] == [("Mowca", "Mowca", "Finally."), ("Sam", "to Mowca", "Is it raining?")]
    assert ("Mowca", "Mowca", "It is.  Bring a coat.") in got
    assert sum(1 for g in got if g[2] == "Finally.") == 1          # once only
    context.add_message({"role": "user", "content": "[News: …]"})   # Mowca's own prompt
    frames(journal.Recorder(jrn), context)
    jrn.flush()
    assert not any(r.said.startswith("[") for r in jrn.open_rows())


def test_the_address_gate_hands_over_what_it_keeps_from_the_rules(jrn):
    activity.BOARD.turn = None
    voices = iter(["Sam", None])

    async def who():
        return next(voices)

    w = address.Window(30.0, clock=lambda: 1000.0)
    hook = journal.gate_hook(jrn, who)

    def gate():
        return address.AddressGate(w, replies.Replies(), log=lambda m: None, heard=hook)

    context = LLMContext(messages=[{"role": "user", "content": "Can we go to the cinema?"}])
    frames(gate(), context)
    context.add_message({"role": "user", "content": "Mowca, stop talking."})
    frames(gate(), context)
    jrn.flush()
    assert [(r.who, r.how) for r in jrn.open_rows()] == [("Sam", "not to Mowca"),
                                                          ("unknown", "to Mowca")]


def test_a_note_for_a_subject_heard_and_the_summaries_asked_for(jrn):
    fill(jrn, TALK)
    span = jrn.next_span(T0 + 900)
    jrn.summarised(span, "Around 17:05 Sam asked Alex about the cinema on Sunday.",
                   [{"ts": T0 + 200, "who": "Alex", "about": "Granny",
                     "fact": "Granny is coming on Wednesday 28 October 2026"}])
    inj = journal.JournalInjector(jrn, clock=lambda: T0 + 86400)       # Sunday
    note = asyncio.run(inj.note("[17:00] When is Granny coming?", []))
    assert note.startswith("[Heard in passing — not told to remember")
    assert "Granny is coming on Wednesday 28 October 2026 (Alex said it, yesterday 17:08)" in note
    note = asyncio.run(inj.note("[17:00] What did we talk about yesterday?", []))
    assert "diary" in note and "Sam asked Alex about the cinema" in note
    note = asyncio.run(inj.note("[17:00] What did Sam say about school on Monday?", []))
    assert "nothing summarised" in note
    assert asyncio.run(inj.note("[17:00] Tell me a joke", [])) is None


@pytest.mark.parametrize(("said", "asked"), [
    ("How long was I away?", True),
    ("How long have I been gone?", True),
    ("When did we last talk?", True),
    ("When did you last see me?", True),
    ("How long was the film?", False),
    ("How long will the battery last?", False),
    ("I was away last week.", False),
])
def test_how_long_was_i_away_is_asked(said, asked):
    assert journal.away_asked(said) is asked


# Alex said they were going out at 11:47, the session's end cleared the
# conversation, and at 13:29 "How long was I away?" got "about three hours".
SUNDAY = time.mktime((2026, 11, 15, 0, 0, 0, 0, 0, -1))
GOING_OUT = [
    (11 * 3600 + 47 * 60, "Alex", journal.TO_MOWCA, "I'm going out."),
    (11 * 3600 + 48 * 60, "Mowca", journal.MOWCA, "Don't forget the coffee, then."),
    (11 * 3600 + 48 * 60 + 57, "Alex", journal.TO_MOWCA, "Harbour Market in Galway."),
    (13 * 3600 + 29 * 60, "Alex", journal.TO_MOWCA, "How long was I away?"),
]
BACK = [{"role": "user", "content": "[Sunday 15 November 2026, 13:28 GMT (UTC+00:00)] "
                                    "[Your sensor has just noticed someone near you]"},
        {"role": "assistant", "content": "Well, well, look who wandered in."}]


def test_how_long_i_was_away_comes_from_the_diary(jrn):
    for t, who, how, said in GOING_OUT:
        jrn.add(who, said, how, ts=SUNDAY + t)
    jrn.flush()
    inj = journal.JournalInjector(jrn, clock=lambda: SUNDAY + 13 * 3600 + 29 * 60 + 8)
    note = asyncio.run(inj.note("[13:29, voice: Alex] How long was I away?", BACK))
    assert note.startswith("[Before this conversation")
    assert "today 11:48, 1 hour 39 minutes before this conversation began at 13:28" in note
    assert "11:48 Alex: Harbour Market in Galway." in note
    assert "How long was I away" not in note             # this conversation's own line


def test_nothing_before_is_said_not_guessed(jrn):
    inj = journal.JournalInjector(jrn, clock=lambda: SUNDAY + 13 * 3600 + 30 * 60)
    note = asyncio.run(inj.note("[13:29] How long was I away?", BACK))
    assert "never guess" in note


def test_a_recall_also_gives_the_lines_no_summary_holds(jrn):
    jrn.add("Alex", "Tell me about the parkrun and the Irish course " * 2, journal.TO_MOWCA,
            ts=SUNDAY + 9 * 3600)
    jrn.flush()
    jrn.summarised(jrn.open_rows(), "Around 09:00 Alex talked about parkrun.", [])
    for t, who, how, said in GOING_OUT[:3]:
        jrn.add(who, said, how, ts=SUNDAY + t)
    jrn.flush()
    jrn.close(jrn.open_rows(), journal.SKIPPED)          # too short to summarise
    inj = journal.JournalInjector(jrn, clock=lambda: SUNDAY + 13 * 3600 + 30 * 60)
    note = asyncio.run(inj.note(
        "[13:29, voice: Alex] Do you remember anything that we talked about this morning?",
        BACK))
    assert "Alex talked about parkrun" in note
    assert "Said after that, not summarised" in note and "Harbour Market in Galway" in note
