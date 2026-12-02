"""The rules every context injector shares (mowca/inject.py)."""

from __future__ import annotations

import asyncio

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import announce, clock, house, lan_jobs

STAMP = "[Wednesday 30 September 2026, 09:00 IST] "


def test_said_by_person():
    assert clock.said_by_person(STAMP + "how full is bigpool?")
    assert clock.said_by_person("how full is bigpool?")                  # not stamped yet
    assert not clock.said_by_person(STAMP + "[News from the house's machines, …]")
    assert not clock.said_by_person("[Someone has just walked up to you. …]")
    assert clock.unstamp(STAMP + "hi") == "hi"


def injected(injector, text: str) -> str:
    context = LLMContext(messages=[{"role": "user", "content": text}])
    asyncio.run(run_test(injector, frames_to_send=[LLMContextFrame(context=context)]))
    return context.get_messages()[0]["content"]


def test_mowcas_own_prompts_get_no_notes():
    """A house warning mentions "machines", a job announcement "scheduled jobs":
    neither may drag the readings or the job list along (it did, before)."""
    hosts = {"bb": house.Host("bb", "gpubox", ssh="bb", words=("gpubox",))}
    facts = [house.Fact("bb.disk", "bb", "true", "df", words=("disk*",))]
    store = house.HouseStore(hosts, facts)
    injector = house.HouseInjector(store, house.Collector(store, log=lambda m: None))
    warning = STAMP + announce.announcement_prompt(["gpubox: disk 93% full"],
                                               "the house's machines")
    assert injected(injector, warning) == warning
    person = STAMP + "how are the machines?"
    assert "[House machines" in injected(house.HouseInjector(store, house.Collector(
        store, log=lambda m: None), budget_s=0.01), person)

    jobs = lan_jobs.JobStore(None)
    announcement = STAMP + announce.announcement_prompt(["backup: FAILED today 17:04"],
                                                    lan_jobs.ABOUT)
    assert injected(lan_jobs.JobsInjector(jobs), announcement) == announcement
    assert "[Scheduled jobs" in injected(lan_jobs.JobsInjector(jobs), STAMP + "any news?")


def test_what_was_said_after_the_same_kind_of_note_before():
    """Seven replies in a row were "X is on the screen"."""
    from mowca import inject

    marks = ("[Showing on the screen now",)
    messages = [
        {"role": "user", "content": STAMP + "show me an angry emoji\n[Showing on the screen now: "
                                            "\"😠\" — an angry face.]"},
        {"role": "assistant", "content": "[[angry]] An angry face is on the screen."},
        {"role": "user", "content": STAMP + "what's the weather?\n[Weather for Cork: …]"},
        {"role": "assistant", "content": "Rain, as ever."},
        {"role": "user", "content": STAMP + "show me the sun\n[Showing on the screen now: "
                                            "\"☀️\" — the sun.]"},
        {"role": "user", "content": STAMP + "now rain\n[Showing on the screen now: \"🌧\" — rain.]"},
        {"role": "assistant", "content": "Rain is on the screen."},
        {"role": "user", "content": STAMP + "now the kanji for sun"},
    ]
    said = inject.said_before(messages, marks)
    # the sun had no reply before the next message; the pacer's tags are not words
    assert said == ["An angry face is on the screen.", "Rain is on the screen."]
    hint = inject.variety_note(said)
    assert hint.startswith('[You have done this 2 times already in this conversation and said: '
                           '"An angry face is on the screen." / "Rain is on the screen."')
    assert "Say it another way this time" in hint and '"Here it is."' in hint
    assert inject.variety_note([]) is None
    assert inject.variety_note(["Done."]).startswith("[You have done this once already")
    assert inject.said_before(messages, ("[Weather",)) == ["Rain, as ever."]


def test_a_rule_that_opts_in_is_asked_for_other_words_from_the_second_time():
    from mowca import inject

    class Stub(inject.ContextInjector):
        marks = ("[Stub",)
        varied = True

        async def note(self, text, messages):
            return "[Stub: shown.]"

    class Plain(Stub):
        varied = False

    def run(injector, messages):
        context = LLMContext(messages=messages)
        asyncio.run(run_test(injector, frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"]

    first = run(Stub(), [{"role": "user", "content": STAMP + "show it"}])
    assert first.endswith("[Stub: shown.]") and "already in this conversation" not in first
    history = [{"role": "user", "content": first},
               {"role": "assistant", "content": "It is on the screen."},
               {"role": "user", "content": STAMP + "show another"}]
    second = run(Stub(), [dict(m) for m in history])
    assert "[Stub: shown.]\n[You have done this once already in this conversation and said: " \
           '"It is on the screen.". Say it another way this time' in second
    plain = run(Plain(), [dict(m) for m in history])
    assert plain.endswith("[Stub: shown.]") and "already in this conversation" not in plain


def test_an_earlier_note_is_not_read_as_the_persons_words():
    """The investigation acknowledgement says "do not offer to think it through";
    the deep-answer rule once took that for the person asking (a second job)."""
    from mowca import deep, explore

    started = []

    class Desk:
        def pending(self):
            return []

        def start(self, question, messages, **kw):
            started.append(question)
            return object()

    message = STAMP + "Can you find out which process uses the most memory?\n" + \
        explore.ACK_NOTE
    assert injected(deep.DeepInjector(Desk()), message) == message
    assert started == []


def test_no_readings_next_to_an_explore_answer():
    """Readings beside "how big is the books folder?" made Qwen guess a size
    instead of using the looked-up one (bench/llm/whytools.py)."""
    from mowca import explore

    hosts = {"bb": house.Host("bb", "gpubox", ssh="bb", words=("gpubox",))}
    facts = [house.Fact("bb.disk", "bb", "true", "df", words=("disk*",))]
    store = house.HouseStore(hosts, facts)

    def injector():  # one per pipeline run, as in the voice loop
        return house.HouseInjector(store, house.Collector(store, log=lambda m: None),
                                   answered_by=explore.MARKS)

    answered = STAMP + "How big is the books folder on gpubox?\n[Machines, looked up now: …]"
    assert injected(injector(), answered) == answered
    assert "[House machines" in injected(injector(), STAMP + "Is gpubox up?")


def test_a_correction_makes_mowca_check_again():
    """ "You recorded moment at 7:13, and I asked the question at 7:17" — after Mowca's
    "1 minute and 3 seconds"."""
    from mowca import inject

    def run(text, answered=True):
        messages = ([{"role": "user", "content": STAMP + "How long since?"},
                     {"role": "assistant", "content": "1 minute and 3 seconds."}]
                    if answered else [])
        context = LLMContext(messages=[*messages, {"role": "user", "content": STAMP + text}])
        asyncio.run(run_test(inject.CorrectionInjector(),
                             frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"][len(STAMP + text):].strip()

    assert run("You recorded moment at 7:13, and I asked the question at 7:17") == \
        inject.CORRECTION_NOTE
    assert run("Are you sure?") == inject.CORRECTION_NOTE
    assert run("Tell me a joke") == ""
    assert run("Are you sure?", answered=False) == ""              # nothing to correct yet


def test_that_is_wrong_after_the_time_gets_the_time_worked_out_again():
    """ "What time?" — "It's twenty past eight" (it was 20:08) — "that's wrong" — Qwen
    re-read the stamp the same way and said it checked out."""
    from mowca import inject

    context = LLMContext(messages=[
        {"role": "user", "content": STAMP + "What time?"},
        {"role": "assistant", "content": "It's twenty past eight, evening."},
        {"role": "user", "content": STAMP + "that's wrong"}])
    asyncio.run(run_test(inject.CorrectionInjector(),
                         frames_to_send=[LLMContextFrame(context=context)]))
    note = context.get_messages()[-1]["content"]
    assert "Hold on, let me check that again" in note
    assert "Worked out again exactly, just now: the time here is" in note
    assert "in words:" in note and "not your earlier answer or a time stamp" in note


def test_short_time_questions_get_the_exact_time():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from mowca import calc

    now = datetime(2026, 10, 2, 20, 8, tzinfo=ZoneInfo("Europe/Dublin"))
    for q in ("What time?", "What time now?", "And the time?", "Time please"):
        kind, line = calc.calculate_from_text(q, now)
        assert kind == "time" and "eight oh-eight in the evening" in line, q
    assert calc.calculate_from_text("What time does the shop open?", now) is None


def test_what_the_person_said_comes_with_straight_quotes():
    """Typed or transcribed with U+2019, the rules still see "don't"."""
    from mowca import inject
    said = inject.person_said([{"role": "user", "content": "[12:00] Don\u2019t think it through"}])
    assert said == "[12:00] Don't think it through"


def test_a_claimed_message_gets_no_other_note():
    """"Cork" in answer to a trivia question was also the day's Cork news:
    a message that carries a claiming note is another rule's whole, and left alone."""
    from mowca import inject, trivia

    class Stub(inject.ContextInjector):
        marks = ("[Stub",)

        async def note(self, text, messages):
            return "[Stub: news for Cork.]"

    def run(text):
        context = LLMContext(messages=[{"role": "user", "content": text}])
        asyncio.run(run_test(Stub(), frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"]

    assert set(trivia.MARKS) <= set(inject.CLAIMS)
    plain = STAMP + "Cork."
    assert run(plain).endswith("[Stub: news for Cork.]")
    judged = plain + '\n[Trivia — your question "Which county?" (from GeoNames) was answered ' \
                     '"Cork.": RIGHT. Say they are right…]'
    assert run(judged) == judged
    asked = plain + '\n[Trivia question, from GeoNames: ask them exactly this …]'
    assert run(asked) == asked


def test_what_was_heard_while_keeping_quiet_is_not_joined_in():
    """"Is the music playing?", overheard, was answered with "come back"."""
    from mowca import inject
    from mowca.address import OVERHEARD
    messages = [{"role": "user", "content": f"[09:37] Is the music playing?\n{OVERHEARD}"},
                {"role": "user", "content": "[09:37, voice: Alex] Come back."}]
    assert inject.person_said(messages) == "[09:37, voice: Alex] Come back."
