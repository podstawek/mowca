"""Background research, shadow mode (mowca/doubt.py): which answers may deserve a check,
decided after the reply — never before it."""

from __future__ import annotations

import asyncio
import json

import pytest
from pipecat.frames.frames import LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import doubt


@pytest.mark.parametrize("said,reply,noted,reason", [
    ("Do you know the placename called Kilbrittain?", "Kilbrittain is a village near Macroom.",
     False, "factual"),
    ("Who's the president of Poland?", "The current president is Andrzej Duda.", False, "timely"),
    ("Who won the All-Ireland?", "Kerry won it this year, I think.", False, "hedged"),
    ("Why is the sky blue?", "Blue light scatters most in the air.", False, None),
    ("How are you?", "I'm doing well, thanks for asking!", False, None),
    ("What's 17 times 23?", "That is three hundred and ninety-one.", True, None),   # a rule's
    ("Who's the president of Poland?", "[[Poland]] The president…", False, None),  # news list
    ("Between Kinsail and Blarney there is a town. What town is it?",
     "Kinsale, on your way to Blarney.", False, "factual"),
    ("What town am I passing?", "You're passing Kinsale, on your way to Blarney.", False,
     "factual"),
])
def test_the_filter(said, reply, noted, reason):
    assert doubt.gate(said, reply, noted) == reason


def test_the_check_reads_the_first_json_object():
    """"Extra data: line 2 column 1" twice: the model wrote two objects."""
    two = '{"check": true, "why": "specific fact", "question": "Q?"}\n{"check": false}'
    assert doubt.first_json(two) == {"check": True, "why": "specific fact", "question": "Q?"}
    assert doubt.first_json('Sure: {"check": false, "why": "vague"} — done.') == \
        {"check": False, "why": "vague"}
    assert doubt.first_json("no json here") == {} and doubt.first_json("{broken") == {}
    assert doubt.first_json("[1, 2]") == {}


def test_the_watcher_checks_after_the_reply_and_only_logs(monkeypatch):
    calls, written, logs = [], [], []

    def fake_check(base, model, said, reply, today, timeout=6.0):
        calls.append((said, reply))
        return {"check": True, "why": "specific fact",
                "question": "What is the origin of the placename Kilbrittain, Co Cork?"}

    monkeypatch.setattr(doubt, "check", fake_check)
    context = LLMContext(messages=[{"role": "user", "content": "[09:39, voice: Alex] Do you "
                                    "know the placename called Kilbrittain?"}])
    w = doubt.DoubtWatcher(context, {"base_url": "x", "model": "m"},
                           spark_free=lambda: True, log=logs.append, write=written.append)
    down, _ = asyncio.run(run_test(w, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame("Kilbrittain is a village near Macroom."),
        LLMFullResponseEndFrame(), SleepFrame(0.2)]))
    # the reply passes straight through: nothing held for the check
    assert "".join(f.text for f in down if isinstance(f, LLMTextFrame)) == \
        "Kilbrittain is a village near Macroom."
    assert calls == [("Do you know the placename called Kilbrittain?",
                      "Kilbrittain is a village near Macroom.")]
    assert written[0]["check"] and written[0]["mode"] == "shadow" and written[0]["spark_free"]
    assert any("would research (shadow)" in m for m in logs)


def test_a_tools_answer_and_a_kept_promise_are_not_checked(monkeypatch):
    """"What's in the latest news?" answered by the wiki tool was flagged "timely";
    "I'll think it through properly" is the ThoughtKeeper's, not a doubt."""
    from pipecat.frames.frames import FunctionCallsStartedFrame
    from pipecat.services.llm_service import FunctionCallFromLLM

    monkeypatch.setattr(doubt, "check", lambda *a, **k: pytest.fail("checked"))
    context = LLMContext(messages=[{"role": "user", "content": "[09:40] What's in the latest "
                                                                 "news?"}])
    call = FunctionCallFromLLM(function_name="wiki_news", tool_call_id="1", arguments={},
                               context=context)
    w = doubt.DoubtWatcher(context, {"base_url": "x", "model": "m"}, write=lambda e: None)
    asyncio.run(run_test(w, frames_to_send=[
        LLMFullResponseStartFrame(), FunctionCallsStartedFrame(function_calls=[call]),
        LLMFullResponseEndFrame(), LLMFullResponseStartFrame(),
        LLMTextFrame("Margaret Hamilton has died at 90. That's from Wikipedia."),
        LLMFullResponseEndFrame(), SleepFrame(0.1)]))
    context = LLMContext(messages=[{"role": "user", "content": "[17:05] How much is a ticket?"}])
    w = doubt.DoubtWatcher(context, {"base_url": "x", "model": "m"}, write=lambda e: None)
    asyncio.run(run_test(w, frames_to_send=[
        LLMFullResponseStartFrame(),
        LLMTextFrame("I\u2019ll think it through properly — just a moment."),
        LLMFullResponseEndFrame(), SleepFrame(0.1)]))


def test_mowcas_own_prompts_and_ruled_answers_are_not_checked(monkeypatch):
    monkeypatch.setattr(doubt, "check", lambda *a, **k: pytest.fail("checked"))
    for content in ("[09:40] [Someone has just walked up to you. Greet them.]",
                    "[09:40] What's 17 times 23?\n[Calculated exactly: 391]"):
        w = doubt.DoubtWatcher(LLMContext(messages=[{"role": "user", "content": content}]),
                               {"base_url": "x", "model": "m"}, write=lambda e: None)
        asyncio.run(run_test(w, frames_to_send=[
            LLMFullResponseStartFrame(), LLMTextFrame("It is three hundred and ninety-one."),
            LLMFullResponseEndFrame(), SleepFrame(0.1)]))


def test_the_report(tmp_path):
    path = tmp_path / "shadow.jsonl"
    rows = [{"ts": 1e12, "gate": "factual", "check": True, "why": "specific fact",
             "question": "Origin of Kilbrittain?", "spark_free": True, "ms": 200, "said": "x"},
            {"ts": 1e12, "gate": "timely", "check": False, "said": "Is it raining now?",
             "ms": 150}]
    path.write_text("\n".join(json.dumps(r) for r in rows))
    text = doubt.report(path, days=1e9)
    assert "2 exchange(s) passed the filter, 1 would have been researched" in text
    assert "Origin of Kilbrittain?" in text and "Is it raining now?" in text


def test_an_archive_search_grounds_nothing():
    assert not doubt.grounded("")
    assert not doubt.grounded("News archive (kept since 16 Feb 2024), items about \"cork "
                              "opera house\": 1) …]")
    assert doubt.grounded("Calculated exactly: 391]")
    assert doubt.grounded("Weather for Cork now: 15 °C]")


# ------------------------------------------------------------------ mode on ----

class ResearchDesk:
    """A deep desk recording what background research starts."""

    def __init__(self):
        self.started, self.jobs = [], []

    def pending(self):
        return [j for j in self.jobs if not j.done]

    def start(self, question, messages, ask=None, by="the Spark", keep=None):
        from types import SimpleNamespace
        job = SimpleNamespace(id=len(self.started) + 1, by=by, done=False, keep=keep,
                              answer=None)
        self.started.append((question, messages, by))
        self.jobs.append(job)
        return job


def watcher(desk, clock=lambda: 1e9, spark_free=lambda: True, logs=None):
    context = LLMContext(messages=[
        {"role": "user", "content": "[18:33] hello"},
        {"role": "assistant", "content": "Hello."},
        {"role": "user", "content": "[18:33] Where is Dingle"}])
    return doubt.DoubtWatcher(context, {"base_url": "x", "model": "m"}, spark_free=spark_free,
                              mode="on", log=logs.append if logs is not None else None,
                              clock=clock,
                              write=lambda e: None, desk=desk, ask=object())


def researched(w, reply="Dingle is in County Kerry, about 130 km from Cork."):
    asyncio.run(run_test(w, frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame(reply), LLMFullResponseEndFrame(),
        SleepFrame(0.2)]))


def test_mode_on_sends_the_check_to_the_spark_and_tells_only_a_correction(monkeypatch):
    """A confident answer that may be wrong is checked while the
    Spark is free; "AGREED" is kept to itself, a correction is told at the next pause."""
    from mowca import deep

    monkeypatch.setattr(doubt, "check", lambda *a, **k: {
        "check": True, "why": "specific fact", "question": "Where is Dingle, County Kerry?"})
    desk, logs = ResearchDesk(), []
    researched(watcher(desk, logs=logs))
    [(question, messages, by)] = desk.started
    assert question == "Where is Dingle, County Kerry?" and by == deep.RESEARCH
    assert messages[-1]["role"] == "user" and "AGREED" in messages[-1]["content"] \
        and "Where is Dingle, County Kerry?" in messages[-1]["content"]
    assert messages[-2]["content"] == "Dingle is in County Kerry, about 130 km from Cork."
    assert any("researching #1" in m for m in logs)
    job = desk.jobs[0]
    job.answer = "Agreed."
    assert job.keep(job) is False                      # nothing to tell
    job.answer = "I had that wrong: Dingle is about 150 km from Cork, in County Kerry."
    assert job.keep(job) is True
    job.answer = None                                  # a failed check: nothing either
    assert job.keep(job) is False


def test_research_is_lowest_priority_and_capped():
    desk, logs = ResearchDesk(), []
    w = watcher(desk, spark_free=lambda: False, logs=logs)
    w._research("Where is Dingle?", "Dingle is in Kerry.", "factual", "specific fact", False)
    assert desk.started == [] and any("the Spark is busy" in m for m in logs)
    now = [1e9]
    w = watcher(desk, clock=lambda: now[0], logs=logs)
    ask = lambda: w._research("Where is Dingle?", "Dingle is in Kerry.", "factual",  # noqa: E731
                              "specific fact", True)
    ask()
    ask()                                              # one at a time
    assert len(desk.started) == 1 and any("one is running already" in m for m in logs)
    desk.jobs[0].done = True
    for _ in range(doubt.PER_HOUR):
        now[0] += 60
        ask()
        desk.jobs[-1].done = True
    assert len(desk.started) == doubt.PER_HOUR and any("this hour already" in m for m in logs)
    now[0] += 3600
    ask()
    assert len(desk.started) == doubt.PER_HOUR + 1


def test_shadow_mode_starts_nothing(monkeypatch):
    monkeypatch.setattr(doubt, "check", lambda *a, **k: {
        "check": True, "why": "specific fact", "question": "Where is Dingle?"})
    desk = ResearchDesk()
    context = LLMContext(messages=[{"role": "user", "content": "[18:33] Where is Dingle"}])
    w = doubt.DoubtWatcher(context, {"base_url": "x", "model": "m"}, mode="shadow",
                           write=lambda e: None, desk=desk, ask=object())
    researched(w)
    assert desk.started == []


def test_agreed():
    assert doubt.agreed("AGREED") and doubt.agreed(" Agreed. ") and not doubt.agreed("")
    assert not doubt.agreed("Agreed that it is in Kerry, but it is 150 km from Cork.")


@pytest.mark.parametrize("said,doubts", [
    ("I'm not sure you got it right.", True),
    ("No, I don't think you are.", True),
    ("Are you sure?", True),
    ("That's wrong.", True),
    ("Nie sądzę.", True),
    ("No.", False),
    ("I'm not sure what to cook", False),
    ("Are you sure the shop is open? I want to go and buy bread and milk later today", False),
])
def test_doubting_the_answer(said, doubts):
    assert doubt.disputes(said) == doubts


def doubted(messages, reply, monkeypatch, check=None):
    monkeypatch.setattr(doubt, "check", check or (lambda *a, **k: {
        "check": False, "question": "Which town lies between Kinsale and Blarney?"}))
    desk, logs = ResearchDesk(), []
    w = doubt.DoubtWatcher(LLMContext(messages=messages), {"base_url": "x", "model": "m"},
                           mode="on", log=logs.append, write=lambda e: None, desk=desk,
                           ask=object())
    researched(w, reply)
    return desk, logs


TOWN = [
    {"role": "user", "content": "[20:09, voice: Alex] Between Kinsail and Blarney there "
                                "is a town. What town is it?"},
    {"role": "assistant", "content": "Kinsale — you're —"},
    {"role": "user", "content": "[20:09, voice: Alex] No."},
    {"role": "assistant", "content": "Then you're between Kinsale and Blarney — no other "
                                     "town."},
    {"role": "user", "content": "[20:09, voice: Alex] I'm not sure you got it right."}]


def test_a_doubted_answer_is_researched_even_when_the_check_says_no(monkeypatch):
    """"Kinsale" twice, then "no other town"; doubted twice, never
    checked. The question before the doubt is researched, the side check's no overruled."""
    desk, logs = doubted(TOWN, "I did — it's Kinsale.", monkeypatch)
    [(question, messages, _)] = desk.started
    assert question == "Which town lies between Kinsale and Blarney?"
    assert "doubted" in messages[-1]["content"] and messages[-1]["content"].endswith("]")
    assert messages[-2]["content"] == "I did — it's Kinsale."
    assert any("is doubted" in m for m in logs)


def test_a_doubt_is_researched_once_and_a_no_to_an_offer_is_none(monkeypatch):
    monkeypatch.setattr(doubt, "check", lambda *a, **k: {"check": False})
    desk = ResearchDesk()
    w = doubt.DoubtWatcher(LLMContext(messages=TOWN), {"base_url": "x", "model": "m"},
                           mode="on", write=lambda e: None, desk=desk, ask=object())

    async def twice():
        w._disputed("I did.")
        desk.jobs and setattr(desk.jobs[0], "done", True)
        w._disputed("I did, really.")                  # doubted again: not again
        await asyncio.gather(*w._tasks)

    asyncio.run(twice())
    assert len(desk.started) == 1
    offer = [{"role": "user", "content": "[20:09, voice: Alex] Where is Blarney?"},
             {"role": "assistant", "content": "Near Cork. Want me to look it up?"},
             {"role": "user", "content": "[20:09, voice: Alex] I don't think so."}]
    desk, _ = doubted(offer, "Fine, I won't.", monkeypatch)
    assert desk.started == []


def test_a_doubt_with_the_check_failing_is_researched_as_said(monkeypatch):
    def broken(*a, **k):
        raise OSError("down")

    desk, _ = doubted(TOWN, "I did.", monkeypatch, check=broken)
    [(question, _, _)] = desk.started
    assert question.startswith("Between Kinsail and Blarney")
