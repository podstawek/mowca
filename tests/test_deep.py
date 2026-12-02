"""Deep answers: "think it through" -> the Spark in the background -> told later."""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import deep
from mowca.activity import BOARD

NOW = datetime(2026, 9, 28, 14, 0).timestamp()
STAMP = "[Monday 28 September 2026, 14:00 IST] "


def test_triggers_in_english_and_polish():
    for text in ("Think it through: should I repaint the shed or replace it?",
                 "ask the Spark why the sky is blue", "Can you think hard about this?",
                 "Zastanów się, czy warto kupić pompę ciepła", "zapytaj Sparka o to"):
        assert deep.asks_for_deep(text), text
    for text in ("What time is it?", "I think it's raining", "Tell me about Spark plugs? no",
                 "Is the Spark up?"):
        assert not deep.asks_for_deep(text), text


def test_yes_counts_only_right_after_an_offer():
    offer = "Roughly yes, it depends on insulation. Want me to think it through?"
    assert deep.accepts_offer(STAMP + "Yes please", offer)
    assert deep.accepts_offer(STAMP + "tak, proszę", offer)
    assert not deep.accepts_offer(STAMP + "Yes please", "It's 14:00.")
    assert not deep.accepts_offer(STAMP + "no thanks", offer)
    assert not deep.accepts_offer(STAMP + "yes but first tell me what time it is and "
                                  "whether the backup worked", offer)


def test_label_strips_stamp_notes_and_trims():
    assert deep.label(STAMP + "why is the sky blue?\n[House machines …]") == "why is the sky blue?"
    assert deep.label("word " * 40).endswith(" …")


def test_conversation_keeps_recent_text_turns_only():
    messages = [{"role": "system", "content": "sys"}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"} for i in range(30)]
    kept = deep.conversation(messages, turns=3)
    assert [m["content"] for m in kept] == ["m24", "m25", "m26", "m27", "m28", "m29"]


def run_desk(ask, max_jobs=3, starts=(("q1", []),), settle=0.05):
    """Start jobs, let them run, return (desk, started jobs, hints seen)."""
    hints = []

    async def on_change(pending):
        hints.append(pending)

    async def scenario():
        desk = deep.DeepDesk(ask, max_jobs=max_jobs, clock=lambda: NOW, on_change=on_change,
                             log=lambda m: None)
        jobs = [desk.start(q, msgs) for q, msgs in starts]
        await asyncio.sleep(settle)
        return desk, jobs

    desk, jobs = asyncio.run(scenario())
    return desk, jobs, hints


def test_answer_is_told_once_and_the_hint_follows_pending_jobs():
    async def ask(messages):
        return "  Cats purr for many reasons.  "

    desk, (_job,), hints = run_desk(ask)
    (key, line), = desk.unannounced(NOW)
    assert line == ('their earlier question "q1". The answer from the Spark: '
                    'Cats purr for many reasons.')
    desk.mark_announced([key])
    assert desk.unannounced(NOW) == [] and desk.jobs == []
    assert hints == [1, 0]


def test_failures_are_told_too():
    async def ask(messages):
        raise ConnectionRefusedError()

    desk, _, _ = run_desk(ask)
    (_, line), = desk.unannounced(NOW)
    assert "could not answer it: the Spark is not reachable." in line
    assert line.endswith("\"I couldn't get an answer to that — the Spark is not reachable.\"")


def test_two_answers_are_told_one_per_pause():
    async def ask(messages):
        return "answer to " + messages[-1]["content"]

    desk, _, _ = run_desk(ask, starts=(("a", [{"role": "user", "content": "a"}]),
                                       ("b", [{"role": "user", "content": "b"}])))
    (key, line), = desk.unannounced(NOW)
    assert '"a"' in line
    desk.mark_announced([key])
    assert '"b"' in desk.unannounced(NOW)[0][1]


def test_max_jobs_and_status():
    async def ask(messages):
        await asyncio.sleep(10)
        return "late"

    async def scenario():
        desk = deep.DeepDesk(ask, max_jobs=2, clock=lambda: NOW, log=lambda m: None)
        started = [desk.start(q, []) for q in ("a", "b", "c")]
        status = desk.status_note(NOW + 45)
        await desk.close()
        return started, status

    started, status = asyncio.run(scenario())
    assert started[2] is None and all(started[:2])
    assert status == ('"a", asked today 14:00, thinking for 45 seconds; '
                      '"b", asked today 14:00, thinking for 45 seconds')


def injected(desk, messages):
    context = LLMContext(messages=messages)
    asyncio.run(run_test(deep.DeepInjector(desk),
                         frames_to_send=[LLMContextFrame(context=context)]))
    return context.get_messages()[-1]["content"]


class FakeDesk:
    def __init__(self, busy=0, checking=()):
        self.started, self.busy, self.ready = [], busy, []
        self.checking = [deep.DeepJob(i, q, NOW, by=deep.RESEARCH) for i, q in enumerate(checking)]

    def pending(self):
        return [deep.DeepJob(0, "", NOW)] * (self.busy + len(self.started)) + self.checking

    def start(self, question, messages):
        if self.busy:
            return None
        self.started.append((question, messages))
        return object()

    def unannounced(self, now):
        return list(self.ready)

    def mark_announced(self, keys):
        self.ready = []

    def status_note(self, now):
        return '"why is the sky blue?", thinking for 40 seconds'


def test_injector_sends_asks_for_an_acknowledgement_only():
    desk = FakeDesk()
    content = injected(desk, [{"role": "user", "content": STAMP + "think it through: why do "
                                                                 "cats purr?"}])
    assert "Do not answer the question yourself" in content
    (question, messages), = desk.started
    assert question == "think it through: why do cats purr?"
    assert "Do not answer" not in messages[-1]["content"]  # the Spark sees the words as said


def test_injector_takes_the_earlier_question_on_yes():
    desk = FakeDesk()
    injected(desk, [
        {"role": "user", "content": STAMP + "Should I get a heat pump?"},
        {"role": "assistant", "content": "It depends on insulation. Want me to think it through?"},
        {"role": "user", "content": STAMP + "yes please"}])
    assert desk.started[0][0] == "Should I get a heat pump?"


def test_yes_think_it_through_after_an_offer_sends_the_earlier_question():
    desk = FakeDesk()
    injected(desk, [
        {"role": "user", "content": STAMP + "Who was president when Wałęsa was?"},
        {"role": "assistant", "content": "I'd need to go online. Would you like me to think "
                                         "it through?"},
        {"role": "user", "content": STAMP + "Yes, think it through."}])
    assert desk.started[0][0] == "Who was president when Wałęsa was?"


def test_a_bare_look_it_up_is_the_question_being_checked_never_a_piece():
    """"Can you look it up?" sent the Spark "The information is..." while Mowca's own check
    of "When was the 35mm film invented?" was running."""
    said = [{"role": "user", "content": STAMP + "When was the 35mm film invented?"},
            {"role": "assistant", "content": "That isn't in the article."},
            {"role": "user", "content": STAMP + "The information is..."},
            {"role": "assistant", "content": "That information is not in my knowledge."},
            {"role": "user", "content": STAMP + "Can you look it up?"}]
    desk = FakeDesk(checking=["When was the 35mm film invented?"])
    injected(desk, [dict(m) for m in said])
    assert desk.started[0][0] == "When was the 35mm film invented?"
    desk = FakeDesk()                                 # no check running: not the piece
    injected(desk, said)
    assert desk.started[0][0] == "When was the 35mm film invented?"
    assert deep.unfinished(STAMP + "The information is...") and not deep.unfinished("Why?")


def test_asking_for_a_finished_answer_gets_it_in_that_turn():
    desk = FakeDesk()
    desk.ready = [("deep/1", 'their earlier question "tides?". The Spark\'s answer: The moon.')]
    content = injected(desk, [{"role": "user", "content": STAMP + "do you have the answer"}])
    assert "The moon." in content and desk.ready == []


def test_injector_busy_status_and_own_prompts():
    assert "already thinking about 3" in injected(
        FakeDesk(busy=3), [{"role": "user", "content": "ask the spark about tides"}])
    pending = FakeDesk(busy=1)
    assert "thinking for 40 seconds" in injected(
        pending, [{"role": "user", "content": STAMP + "are you still thinking?"}])
    assert "thinking for 40 seconds" in injected(    # "I'm not", said the LLM
        pending, [{"role": "user", "content": STAMP + "Are you thinking anything through?"}])
    own = FakeDesk()
    prompt = '[From the Spark …: the answer to "think it through: tides": …]'
    assert injected(own, [{"role": "user", "content": STAMP + prompt}]) == STAMP + prompt
    assert own.started == []


def test_spark_asker_against_a_fake_llama_server():
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            reply = {"choices": [{"message": {"content": "<think>hmm</think>Because of tides.",
                                              "reasoning_content": "…"}}]}
            data = json.dumps(reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cfg = {"base_url": f"http://127.0.0.1:{server.server_port}/v1", "model": "m",
           "timeout_s": 5, "thinking": False}
    try:
        answer = asyncio.run(deep.spark_asker(cfg, "Polish")([{"role": "user", "content": "q"}]))
    finally:
        server.shutdown()
        server.server_close()
    assert answer == "Because of tides."
    assert seen["body"]["messages"][0]["role"] == "system"
    assert "in Polish" in seen["body"]["messages"][0]["content"]
    assert seen["body"]["chat_template_kwargs"] == {"enable_thinking": False}


def test_prompts_carry_the_answer():
    line = 'their earlier question "why?". The Spark\'s answer: Because.'
    assert "Because." in deep.delivery_prompt([line])
    assert "Because." in deep.greeting_addendum([line])


def test_the_question_before_a_chain_of_yeses():
    """Offer, "Yes." (to something else), offer again, "Yes, please": the Spark was
    sent "Yes."."""
    from mowca import deep

    assert deep.just_yes("[Wednesday 30 September 2026, 20:13 IST (UTC+01:00)] Yes.")
    assert deep.just_yes("okay sure")
    assert not deep.just_yes("Yes, tell me more about the solid-state batteries.")


def test_think_this_question_through_and_honest_status():
    import asyncio

    from pipecat.frames.frames import (
        LLMContextFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import run_test

    from mowca import deep

    stamp = "[Wednesday 30 September 2026, 21:14 IST (UTC+01:00)] "
    assert deep.asks_for_deep("can you think this question through please?")

    started = []

    class Desk:
        def pending(self):
            return []

        def running_within(self, seconds, by=None, but=None):
            return False

        def unannounced(self, now):
            return []

        def start(self, question, messages, **kw):
            started.append(question)
            return type("Job", (), {"id": 1})()

    macau = [{"role": "user", "content": stamp + "What is the game of Macau really?"},
             {"role": "assistant", "content": "A card game."}]
    context = LLMContext(messages=[*macau, {"role": "user", "content": stamp +
                                            "Can you think this question through please?"}])
    asyncio.run(run_test(deep.DeepInjector(Desk()),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert started == ["What is the game of Macau really?"]         # labelled by the question

    context = LLMContext(messages=[*macau, {"role": "user", "content": stamp +
                                            "Are you still thinking this through?"}])
    asyncio.run(run_test(deep.DeepInjector(Desk()),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert deep.NOTHING_PENDING in context.get_messages()[-1]["content"]

    started.clear()                     # only pointing back
    context = LLMContext(messages=[*macau, {"role": "user", "content": stamp +
                                            "Please think this through and look into this."}])
    asyncio.run(run_test(deep.DeepInjector(Desk()),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert started == ["What is the game of Macau really?"]

    started.clear()                     # the investigator took it: no second job
    context = LLMContext(messages=[*macau, {"role": "user", "content": stamp +
                                            "Please think this through.\n[Mowca sent this to "
                                            "its investigator on the Spark, …]"}])
    asyncio.run(run_test(deep.DeepInjector(Desk(), answered_by=("[Mowca sent this to its "
                                                                "investigator",)),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert started == []

    started.clear()                     # the LLM promised, but no rule had fired
    context = LLMContext(messages=[*macau, {"role": "user", "content": stamp +
                                            "Could you reconsider that?"}])
    asyncio.run(run_test(deep.ThoughtKeeper(context, Desk()), frames_to_send=[
        LLMFullResponseStartFrame(),
        LLMTextFrame("I'll think this through properly and let you know."),
        LLMFullResponseEndFrame()]))
    assert started == ["Could you reconsider that?"]

    # one reply, two keepers: explore's sent it to the investigator a moment before,
    # or a follow-up while the first is worked on
    started.clear()
    job = type("Job", (), {"by": "the investigator on the Spark", "asked_at": 100.0})()
    busy = type("Busy", (Desk,), {"pending": lambda self: [job],
                                  "_clock": staticmethod(lambda: 105.0),
                                  "running_within": deep.DeepDesk.running_within})
    asyncio.run(run_test(deep.ThoughtKeeper(context, busy()), frames_to_send=[
        LLMFullResponseStartFrame(),
        LLMTextFrame("I'll think this through properly and let you know."),
        LLMFullResponseEndFrame()]))
    assert started == []
    busy._clock = staticmethod(lambda: 100.0 + deep.KEPT_BY_RUNNING_S + 1)  # long ago
    asyncio.run(run_test(deep.ThoughtKeeper(context, busy()), frames_to_send=[
        LLMFullResponseStartFrame(),
        LLMTextFrame("I'll think this through properly and let you know."),
        LLMFullResponseEndFrame()]))
    assert started == ["Could you reconsider that?"]


# ------------------------------------------------------------------ know more ----

SPARK_REPLY = """SHORT: The mola mola is a huge, round fish that floats near the surface.

FULL: The mola mola, or ocean sunfish, is the heaviest bony fish, up to two tonnes. It
eats mostly jellyfish and grows astonishingly fast.

**Its fins** are odd: a tall dorsal fin and an anal fin do the swimming, and the
tail is replaced by a stiff rudder called the clavus. It sculls with the two fins.

It basks on its side at the surface, warming up after deep dives and letting gulls
pick off its parasites. Females carry hundreds of millions of eggs.
"""


def test_the_spark_answers_twice_short_and_full():
    short, full = deep.split_answer(SPARK_REPLY)
    assert short == "The mola mola is a huge, round fish that floats near the surface."
    assert "**" not in full and len(deep.paragraphs(full)) == 3
    assert deep.split_answer("Just an investigator's report.") == \
        ("Just an investigator's report.", None)
    one_block = " ".join(f"Sentence {i}." for i in range(12))
    assert len(deep.paragraphs(one_block)) == 3                  # 5 + 5 + 2 sentences


def told_desk(tmp_path):
    async def ask(messages):
        return SPARK_REPLY

    desk = deep.DeepDesk(ask, clock=lambda: NOW, log=lambda m: None,
                         answers=tmp_path / "deep-answers.jsonl")

    async def run():
        desk.start("Tell me about the mola mola", [])
        await asyncio.gather(*(j.task for j in desk.jobs))

    asyncio.run(run())
    return desk


def test_a_told_answer_offers_more_and_is_kept(tmp_path):
    from mowca import headlines

    desk = told_desk(tmp_path)
    [(key, line)] = desk.unannounced(NOW)
    assert "huge, round fish" in line and "whether they would like to hear more" in line
    assert "two tonnes" not in line                              # the full one is kept back
    desk.mark_announced([key])
    assert headlines.LAST_TOLD[0] == deep.SPARK and desk.told[0].next == 0
    saved = json.loads((tmp_path / "deep-answers.jsonl").read_text())
    assert saved["question"] == "Tell me about the mola mola" and "clavus" in saved["full"]


def test_yes_then_more_then_about_the_fins_then_all_of_it(tmp_path):
    desk = told_desk(tmp_path)
    desk.mark_announced([k for k, _ in desk.unannounced(NOW)])
    offer = "… it floats near the surface. Would you like to hear more?"
    note = injected(desk, [{"role": "assistant", "content": offer},
                           {"role": "user", "content": STAMP + "Yes please"}])
    assert "(part 1 of 3)" in note and "two tonnes" in note and "hear more" in note
    note = injected(desk, [{"role": "user", "content": STAMP + "Tell me more about the fins"}])
    assert "(part 2 of 3)" in note and "clavus" in note
    note = injected(desk, [{"role": "user", "content": STAMP + "go on"}])
    assert "(part 3 of 3)" in note and "do not offer more" in note
    note = injected(desk, [{"role": "user", "content": STAMP + "tell me more"}])
    assert "that was all of it" in note


def test_an_earlier_answer_is_found_after_a_restart(tmp_path):
    from mowca import headlines

    told_desk(tmp_path).mark_announced(["deep/1"])
    headlines.LAST_TOLD[0] = "the news archive"               # something else spoke since

    async def ask(messages):
        return ""

    later = deep.DeepDesk(ask, clock=lambda: NOW, log=lambda m: None,
                          answers=tmp_path / "deep-answers.jsonl")
    assert later.told and later.told[0].next == 3              # loaded: all told before
    note = injected(later, [{"role": "user", "content": STAMP +
                             "What did the Spark say about the mola mola fins?"}])
    assert "clavus" in note
    headlines.LAST_TOLD[0] = "the news archive"
    assert injected(later, [{"role": "user", "content": STAMP + "go on"}]) == STAMP + "go on"
    headlines.LAST_TOLD[0] = ""


def test_the_longer_answer_is_written_side_by_side_and_may_come_later(tmp_path):
    from mowca import headlines

    full = SPARK_REPLY.split("FULL:", 1)[1]
    gate = None

    async def short(messages):
        return "The mola mola is a huge, round fish."

    async def longer(messages):
        await gate.wait()
        return full

    async def run():
        nonlocal gate
        gate = asyncio.Event()
        desk = deep.DeepDesk(short, clock=lambda: NOW, log=lambda m: None,
                             answers=tmp_path / "a.jsonl", ask_full=longer)
        desk.start("Tell me about the mola mola", [])
        await desk.jobs[0].task                               # the short one is back
        [(key, line)] = desk.unannounced(NOW)
        assert "hear more" in line                            # offered while still writing
        desk.mark_announced([key])
        assert BOARD._active["dgx"] == 1                     # the Spark still thinking: lit
        assert desk.unannounced(NOW) == []                    # nobody asked for it yet
        gate.set()
        await asyncio.sleep(0.01)
        assert BOARD._active["dgx"] == 0
        assert desk.unannounced(NOW) == []                    # asked for later: on request
        assert "(part 1 of 3)" in desk.more_note(desk.told[-1])
        assert "clavus" in (tmp_path / "a.jsonl").read_text()   # saved once it arrived

    asyncio.run(run())
    headlines.LAST_TOLD[0] = ""


def test_yes_while_the_longer_answer_is_written_is_a_promise_kept(tmp_path):
    """"Would you like to hear more?" "Yes." "The Spark is still working on it — I'll let
    you know" — and then nothing. Now it is told at the next pause."""
    from mowca import headlines

    full = SPARK_REPLY.split("FULL:", 1)[1]
    gate = None

    async def short(messages):
        return "Pyszna kanapka means a tasty sandwich."

    async def longer(messages):
        await gate.wait()
        return full

    async def run():
        nonlocal gate
        gate = asyncio.Event()
        lines = []
        desk = deep.DeepDesk(short, clock=lambda: NOW, log=lines.append,
                             answers=tmp_path / "a.jsonl", ask_full=longer)
        desk.start("Pyszna kanapka?", [])
        await desk.jobs[0].task
        [(key, _)] = desk.unannounced(NOW)
        desk.mark_announced([key])
        told = desk.told[-1]
        note = desk.more_note(told)                           # "yes" — too early
        assert "you will tell them then" in note and told.owed
        gate.set()
        await asyncio.sleep(0.01)
        [(key, line)] = desk.unannounced(NOW)                 # ready: owed, told unasked
        assert key.startswith("more/") and "part 1 of 3" in line and "hear more" in line
        assert "as promised" in lines[-1]
        assert "longer answer" in deep.delivery_prompt([line])
        desk.mark_announced([key])
        assert desk.unannounced(NOW) == [] and not told.owed
        assert "(part 2 of 3)" in desk.more_note(told)         # "yes" again: what follows

    asyncio.run(run())
    headlines.LAST_TOLD[0] = ""


def test_an_investigation_has_no_longer_answer(tmp_path):
    async def ask(messages):
        return "short"

    async def longer(messages):
        raise AssertionError("never asked")

    async def run():
        desk = deep.DeepDesk(ask, log=lambda m: None, ask_full=longer)
        desk.start("why is gpubox slow?", [], ask=ask, by="the investigator on the Spark")
        await desk.jobs[0].task
        assert desk.jobs[0].full_task is None

    asyncio.run(run())


def test_yes_to_the_acknowledgement_is_not_a_new_question():
    ack = "I'll think it through properly and tell you when I know."
    assert not deep.accepts_offer(STAMP + "Yes please", ack)
    assert deep.accepts_offer(STAMP + "Yes please",
                              "Pick the cheaper one. Want me to think it through properly?")


def test_the_spark_never_sees_the_correction_rule():
    """The Spark once began its answer "Hold on, let me check that again.":
    the correction note and the fast LLM's opening are not sent to it."""
    from mowca.inject import CORRECTION_NOTE

    messages = [
        {"role": "user", "content": STAMP + "Pishnaka Napka. Think again.\n" + CORRECTION_NOTE},
        {"role": "assistant", "content": "Hold on, let me check that again. I can't confirm "
                                         "a meaning from this."},
        {"role": "user", "content": STAMP + "Please think it through."},
    ]
    sent = deep.conversation(messages, 10)
    assert sent[0]["content"] == STAMP + "Pishnaka Napka. Think again."
    assert sent[1]["content"] == "I can't confirm a meaning from this."
    assert "Hold on" not in str(sent) and "[The person says" not in str(sent)


@pytest.mark.parametrize("said,asked", [
    # "deeper research" went to the fast LLM, which promised and didn't
    ("CAn you do a deeper research on the name, where it originated from?", True),
    ("Can you research it?", True), ("Look it up please", True), ("Dig deeper into this", True),
    ("Can you check online?", True), ("Google it", True), ("Poszukaj tego w internecie", True),
    ("I would like you to research the name", True),
    ("I did some research on it myself", False),                  # told, not asked
    ("Tell me more about the Flatley story", False), ("How deep is the lake?", False),
])
def test_research_wordings(said, asked):
    assert deep.asks_for_deep(said) == asked


@pytest.mark.parametrize("reply,promise", [
    ("I'll look into the origins and anglicization of the name Killbritain.", True),
    ("Let me research that for you.", True), ("I'll find out and let you know.", True),
    ("Hold on, let me check that again.", False),                 # the correction's opener
    ("Here it is.", False),
    ("I\u2019ll think it through properly — just a moment.", True),   # U+2019: never kept
    ("I'm checking the latest sci-fi movies on Netflix — I'll let you know.", True),
    ("I'm looking into recent animated series — I'll have a list for you shortly.", True),
])
def test_research_promises(reply, promise):
    from mowca.clock import plain
    assert bool(deep._THOUGHT_PROMISE.search(plain(reply))) == promise


@pytest.mark.parametrize("said,is_nudge", [
    ("try harder", True), ("You're not thinking it through", True), ("Come on!", True),
    ("Are you sure?", True), ("Spróbuj jeszcze raz", True),
    ("What is the Japanese for Europe?", False), ("Try the other folder", False),
    ("You're not wrong about the weather", False),
])
def test_a_nudge_is_not_a_question(said, is_nudge):
    assert deep.nudge("[16:53] " + said) is is_nudge


def test_a_promise_with_a_curly_apostrophe_is_kept_and_a_nudge_names_the_question_before():
    """16:54: "I'll think it through properly" with a U+2019 started nothing;
    the next reply did, for "You're not thinking it through"."""
    started = []

    class Desk:
        def start(self, question, messages, **kw):
            started.append(question)
            return type("Job", (), {"id": 1})()

        def pending(self):
            return []

        def running_within(self, seconds, by=None, but=None):
            return False

    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )

    stamp = "[16:54, screen showed: Thinking it through / キリン] "
    context = LLMContext(messages=[
        {"role": "user", "content": stamp + "What is the Japanese for Europe?"},
        {"role": "assistant", "content": "I\u2019ll think it through properly — just a moment."},
        {"role": "user", "content": "[16:55] You're not thinking it through"}])
    asyncio.run(run_test(deep.ThoughtKeeper(context, Desk()), frames_to_send=[
        LLMFullResponseStartFrame(),
        LLMTextFrame("I\u2019ll think it through properly — just a moment."),
        LLMFullResponseEndFrame()]))
    assert started == ["What is the Japanese for Europe?"]


@pytest.mark.parametrize("said,reply,sent", [
    ("What's the Japanese char for Kirin beer?", "I don't know that — ask Alex.", True),
    ("Who's the mayor of Baku?", "I don't know who the mayor of Baku is — that information "
     "isn't in my sources.", True),
    ("among us", "I can't help with that game — ask Alex.", False),       # not a question
    ("What's 17 times 23?\n[Calculated exactly: 391]", "I don't know.", False),   # a rule answered
    ("Do you know if you can hear me?", "I don't know if you can hear me well.", False),
    ("What is the Japanese for Europe?", "It's ヨーロッパ.", False),       # it knew
])
def test_the_fast_llm_not_knowing_sends_the_question_to_the_spark(said, reply, sent):
    """"I don't know that — ask Alex" to Alex: the Spark is asked instead, and
    tells when it knows — only for a factual question no rule answered."""
    started = []

    class Desk:
        def start(self, question, messages, **kw):
            started.append(question)
            return type("Job", (), {"id": 1})()

        def pending(self):
            return []

        def running_within(self, seconds, by=None, but=None):
            return False

    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )

    context = LLMContext(messages=[{"role": "user", "content": "[16:52, voice: Alex] " + said}])
    asyncio.run(run_test(deep.ThoughtKeeper(context, Desk()), frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame(reply), LLMFullResponseEndFrame()]))
    assert started == ([said.split("\n")[0]] if sent else [])


@pytest.mark.parametrize("offer,taken", [
    # "Would you like me to look it up?" + "yes" went to the wrong place
    ("I don't know the best platform for a 4-wheel robot. Would you like me to look it up?", True),
    ("Want me to think it through?", True), ("Shall I find out?", True),
    ("Would you like more details?", False), ("The flag of Chile is on the screen.", False),
])
def test_offers_to_look_it_up(offer, taken):
    assert deep.accepts_offer("yes", offer) == taken


def test_the_llm_has_a_spark_tool():
    started = []

    class Desk:
        def start(self, question, messages, **kw):
            started.append(question)
            return object()

        def pending(self):
            return []

        def running_within(self, seconds, by=None, but=None):
            return False

    t = deep.tool(Desk(), lambda: [{"role": "user", "content": "x"}])
    assert t.name == "think_it_through" and "search the web" in t.description
    assert "think it through" in t.run("best platform for a 4-wheel robot")
    assert started == ["best platform for a 4-wheel robot"]



def test_a_tool_that_sent_it_means_no_second_job():
    """think_it_through sent "JakoJako", then "I'll think it through" started it again —
    asked twice, told twice."""
    from pipecat.frames.frames import (
        FunctionCallFromLLM,
        FunctionCallsStartedFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.tests.utils import SleepFrame

    started = []

    class Desk:
        def start(self, question, messages, **kw):
            started.append(question)
            return type("Job", (), {"id": 1})()

        def pending(self):
            return []

        def running_within(self, seconds, by=None, but=None):
            return False

    context = LLMContext(messages=[{"role": "user", "content": "[11:00, voice: Alex] Find "
                                    "me info about the electronic music artist JakoJako"}])
    call = FunctionCallFromLLM(function_name="think_it_through", tool_call_id="1",
                               arguments={"question": "JakoJako"}, context=context)
    keeper = deep.ThoughtKeeper(context, Desk())
    asyncio.run(run_test(keeper, frames_to_send=[
        LLMFullResponseStartFrame(), FunctionCallsStartedFrame(function_calls=[call]),
        LLMFullResponseEndFrame(), LLMFullResponseStartFrame(),
        LLMTextFrame("I'll think it through and tell you when I know more."),
        LLMFullResponseEndFrame(), SleepFrame(0.1)]))
    assert started == []


def test_more_about_a_place_is_the_answer_just_told(tmp_path):
    """"Tell me more about Ireland specifically" after the climbing answer got part 2 of an
    older Red Bull answer, whose text had "Ireland" and "specifically" both."""
    from mowca import headlines

    async def ask(messages):
        return ""

    desk = deep.DeepDesk(ask, clock=lambda: NOW, log=lambda m: None,
                         answers=tmp_path / "a.jsonl")
    desk.told = [
        deep.Told("What is the Red Bull Homerun in Cork?", "the Spark",
                  "A Formula One show on the streets of Cork.",
                  "Red Bull brings the show to Ireland.\n\nThe highlight is the car, "
                  "specifically the RB7.", NOW, next=1),
        deep.Told("Which is the best month to climb mountains?", "the Spark",
                  "It depends on the range.",
                  "In the Himalayas, May is best.\n\nIn the Alps, July to early September."
                  "\n\nIn Ireland, May to September, though Carrauntoohil has four seasons "
                  "in an afternoon.", NOW, next=1)]
    headlines.LAST_TOLD[0] = deep.SPARK
    try:
        note = injected(desk, [{"role": "user", "content": STAMP +
                                "Tell me more about Ireland specifically"}])
        assert "climb mountains" in note and "Carrauntoohil" in note and "RB7" not in note
    finally:
        headlines.LAST_TOLD[0] = ""


def test_more_after_an_unrelated_reply_is_not_the_sparks_answer(tmp_path):
    """"Where is Lodz" / "Lodz is in Poland." / "Tell me more" got part 1 of the
    Europe-in-Japanese answer told before: the subject had moved on."""
    from mowca import headlines

    async def ask(messages):
        return ""

    desk = deep.DeepDesk(ask, clock=lambda: NOW, log=lambda m: None,
                         answers=tmp_path / "a.jsonl")
    desk.told = [deep.Told("What is the Japanese for Europe?", "the Spark",
                           "Europe is ヨーロッパ in katakana.",
                           "The standard way to say Europe is ヨーロッパ.\n\nThe kanji 欧州 is "
                           "read oshū.", NOW, next=1)]
    headlines.LAST_TOLD[0] = deep.SPARK
    try:
        delivery = "About Europe in Japanese: it's ヨーロッパ. Would you like more?"
        for said in ("Tell me more", "yes"):
            desk.told[0].next = 1
            note = injected(desk, [{"role": "assistant", "content": delivery},
                                   {"role": "user", "content": STAMP + said}])
            assert "More from the Spark's longer answer" in note and "欧州" in note
        for said in ("Tell me more", "yes"):
            desk.told[0].next = 1
            assert injected(desk, [
                {"role": "assistant", "content": "Lodz is in Poland."},
                {"role": "user", "content": STAMP + said}]) == STAMP + said
    finally:
        headlines.LAST_TOLD[0] = ""


def test_more_about_this_kanji_is_not_an_old_answer_with_kanji_in_it(tmp_path):
    """"Can you tell me more about how this kanji is built?" right after the
    kanji for cloud was drawn got part 3 of the dekoboko answer told 13 hours before —
    the one word "kanji" in both made it the topic and the previous reply its telling."""
    from mowca import headlines

    async def ask(messages):
        return ""

    clock = [NOW]
    desk = deep.DeepDesk(ask, clock=lambda: clock[0], log=lambda m: None,
                         answers=tmp_path / "a.jsonl")
    desk.told = [deep.Told("the kanji for dekoboko", "the Spark",
                           "You were right, and I was wrong. The kanji is 凸凹.",
                           "The kanji is 凸凹 — deko for a bump, boko for a hollow.\n\nIt is "
                           "almost always written in kana in everyday life.\n\nThe kanji form "
                           "is formal.", NOW, next=1)]
    headlines.LAST_TOLD[0] = deep.SPARK
    try:
        previous = 'The screen shows "雲", the kanji for cloud.'
        for said in ("Can you tell me more about how this kanji is built? What parts does "
                     "it consist of?", "tell me more", "more about the kanji"):
            assert injected(desk, [{"role": "assistant", "content": previous},
                                   {"role": "user", "content": STAMP + said}]) == STAMP + said
        # the dekoboko answer itself just told: "tell me more" is its next part — unless
        # hours have passed
        delivery = "About the kanji for dekoboko: it is 凸凹, a bump and a hollow. Want more?"
        note = injected(desk, [{"role": "assistant", "content": delivery},
                               {"role": "user", "content": STAMP + "tell me more"}])
        assert "More from the Spark's longer answer" in note and "written in kana" in note
        clock[0] = NOW + deep.TOLD_FRESH_S + 1
        desk.told[0].next = 1
        assert injected(desk, [{"role": "assistant", "content": delivery},
                               {"role": "user", "content": STAMP + "tell me more"}]) \
            == STAMP + "tell me more"
        # named, it is found at any age
        assert "More from the Spark's longer answer" in injected(desk, [
            {"role": "assistant", "content": previous},
            {"role": "user", "content": STAMP + "tell me more about dekoboko"}])
    finally:
        headlines.LAST_TOLD[0] = ""


# ------------------------------------------------------- research nobody asked for ----

def test_a_check_that_agrees_is_kept_to_itself_and_one_that_corrects_is_told(tmp_path):
    answers = {"Where is Dingle?": "AGREED",
               "How far is Dingle from Cork?": "I had that wrong: it is about 150 km."}

    async def ask(messages):
        return answers[messages[-1]["content"]]

    logs = []
    desk = deep.DeepDesk(ask, clock=lambda: NOW, log=logs.append, answers=tmp_path / "a.jsonl")

    async def go():
        keep = lambda j: bool(j.answer) and j.answer.strip().upper() != "AGREED"  # noqa: E731
        for q in answers:
            job = desk.start(q, [{"role": "user", "content": q}], ask=ask, by=deep.RESEARCH,
                             keep=keep)
            await job.task

    asyncio.run(go())
    assert any("kept to itself — Where is Dingle?" in m for m in logs)
    [(_key, line)] = desk.unannounced(NOW)
    assert "How far is Dingle from Cork?" in line and "Mowca's own check" in line \
        and "150 km" in line


def test_research_gives_way_to_what_a_person_asks(tmp_path):
    async def ask(messages):
        await asyncio.Event().wait()
        return ""

    logs = []
    desk = deep.DeepDesk(ask, clock=lambda: NOW, log=logs.append, answers=tmp_path / "a.jsonl")

    async def go():
        research = desk.start("Where is Dingle?", [], ask=ask, by=deep.RESEARCH)
        await asyncio.sleep(0.01)
        asked = desk.start("Why is the sky blue?", [])
        await asyncio.sleep(0.01)
        assert research.task.cancelled() and [j.question for j in desk.pending()] == \
            ["Why is the sky blue?"]
        assert asked is not None and any("research dropped" in m for m in logs)
        asked.task.cancel()

    asyncio.run(go())


def test_a_request_said_in_pieces_is_one_job(tmp_path):
    """"Can you find out… on the web?", "What you know about", "The upcoming
    Mac Studio" — three investigations; the first told a dwarf planet story unasked."""
    async def ask(messages):
        await asyncio.Event().wait()
        return ""

    now = [NOW]
    logs = []
    desk = deep.DeepDesk(ask, clock=lambda: now[0], log=logs.append,
                         answers=tmp_path / "a.jsonl")
    by = "the investigator on the Spark"
    first = "Can you find out... Hey, Mowca, can you find out on the web?"

    async def go():
        a = desk.start(f"{first} (following on from: Tell me something interesting.)", [],
                       ask=ask, by=by)
        now[0] += 3
        b = desk.start(f"What you know about (following on from: {first})", [], ask=ask, by=by)
        now[0] += 5
        c = desk.start("The Upcoming. Upcoming Mac Studio. (following on from: "
                       f"{first} / What you know about)", [], ask=ask, by=by)
        await asyncio.sleep(0.01)
        assert a.task.cancelled() and b.task.cancelled()
        assert desk.pending() == [c]
        assert sum("only a piece of the request" in m for m in logs) == 2
        now[0] += 30                                   # a new question, much later
        d = desk.start(f"Look it up on the web. (following on from: {first})", [],
                       ask=ask, by=by)
        e = desk.start("Who won? (following on from: Look it up on the web.)", [],
                       ask=ask, by="the Spark")       # another desk's job: not this one's
        assert desk.pending() == [c, d, e]
        for job in (c, d, e):
            job.task.cancel()

    asyncio.run(go())


def test_the_lead_in_has_no_example_subject():
    said = deep.delivery_prompt(['their earlier question "What you know about".'])
    assert "heat pump" not in said and "pompy" not in said
    assert "never a subject neither of them mentions" in said
    assert deep.subjectless("What you know about") and \
        not deep.subjectless("The upcoming Mac Studio")


def test_the_llms_own_sentence_as_the_question_is_the_persons_instead():
    """think_it_through(question="I'll look into that properly. Would you like me to?")
    for "Tell me how far it is from here to Dublin"."""
    started = []

    class Desk:
        def start(self, question, messages, **kw):
            started.append(question)
            return object()

        def pending(self):
            return []

    said = [{"role": "user", "content": "[Thursday 29 October 2026, 19:51 GMT (UTC+00:00), "
                                        "voice: Alex] Tell me how far it is from here to "
                                        "Dublin.\n[a note]"}]
    t = deep.tool(Desk(), lambda: said)
    t.run("I\u2019ll look into that properly. Would you like me to?")
    assert started == ["Tell me how far it is from here to Dublin."]


def test_a_question_about_the_house_machines_is_not_researched():
    """"You can definitely reach Nasbox. Try again." went to the Spark's research, which
    said Mowca had no way to reach the network."""
    started = []

    class Desk:
        def start(self, question, messages, **kw):
            started.append(question)
            return object()

        def pending(self):
            return []

    t = deep.tool(Desk(), lambda: [], machines=lambda q: "nasbox" in q)
    assert "investigate" in t.run("You can definitely reach Nasbox. Try again.")
    assert started == []
    t.run("best platform for a 4-wheel robot")
    assert started == ["best platform for a 4-wheel robot"]


def test_no_promise_kept_after_the_status_strip_was_explained():
    """16:50: "The yellow bar is the Spark… I'm looking into the details for
    you" sent "Can you explain the yellow bar?" to the Spark — the legend is all there is."""
    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )

    from mowca import legend

    started = []

    class Desk:
        def start(self, question, messages, **kw):
            started.append(question)
            return type("Job", (), {"id": 1})()

        def pending(self):
            return []

        def running_within(self, seconds, by=None, but=None):
            return False

    reply = "I'm looking into the details for you, and I'll tell you more when I know."
    context = LLMContext(messages=[
        {"role": "user", "content": "[16:50] Can you explain the yellow bar?\n"
                                    + legend.note("yellow", showing=True)}])
    asyncio.run(run_test(deep.ThoughtKeeper(context, Desk()), frames_to_send=[
        LLMFullResponseStartFrame(), LLMTextFrame(reply), LLMFullResponseEndFrame()]))
    assert started == []


def test_the_deep_rule_leaves_the_status_strip_alone():
    note = asyncio.run(deep.DeepInjector.note(
        type("D", (), {})(), "[16:50] Can you explain the yellow bar in more detail?", []))
    assert note is None
