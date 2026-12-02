"""Remembering (mowca/memory.py): "remember that Sam is my son" asked back and kept;
each fact its teller's; pinned ones in the system prompt; the rest when their subject
comes up."""

from __future__ import annotations

import asyncio
import os

import pytest
from pipecat.frames.frames import LLMContextFrame, TTSSpeakFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import memory


@pytest.fixture
def mem(tmp_path):
    return memory.Memory(tmp_path / "memory.db")


def test_the_file_is_private(mem):
    assert oct(os.stat(mem.path).st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("said,kind", [
    ("Please remember that Sam is my son", "remember"),
    ("Remember that you're sitting in the living room", "remember"),
    ("Don't forget that our address is 12 Main Street", "remember"),
    ("Zapamiętaj, że Sam to mój syn", "remember"),
    ("Forget that", "forget"), ("forget that Sam is my son", "forget"),
    ("Zapomnij, że mam psa", "forget"),
    ("Do you remember who Sam is?", "recall"), ("What do you remember?", "recall"),
    ("remember this moment", None), ("Remember the time", None),     # calc.py's marks
    ("Ah, forget it", None), ("forget about it", None),               # never mind
    ("Can you remember things?", None), ("I remember the old house", None),
    # missed: words before it, "the fact that"
    ("no, just remember the fact that I (Alex) attend this course every Monday", "remember"),
    ("Actually, remember that the bins go out on Thursday", "remember"),
    ("Just remember for me that Sam has football on Saturdays", "remember"),
    ("Remember when we went to Kerry?", None),                        # asks, not tells
])
def test_what_is_asked(said, kind):
    found = memory.wants(said)
    assert (found[0] if found else None) == kind


def test_owners():
    assert memory.owner_of("Alex", "Alex") == "Alex"
    assert memory.owner_of(None, "Alex") == "Alex"                    # typed
    assert memory.owner_of("unknown", "Alex") is None
    assert memory.owner_of("can't tell (too short)", "Alex") is None


def test_only_the_teller_changes_a_fact(mem):
    a = mem.add("Sam is Alex's son.", "Alex", True, "Sam is my son")
    f = mem.add("Sam's favourite colour is green.", "Sam", False, "my favourite…")
    assert not mem.forget(a, "Sam")                                 # not his
    mem.add("Sam's favourite colour is blue.", "Sam", False, "now blue", replaces=(f, a))
    facts = {x.fact for x in mem.all()}
    assert "Sam is Alex's son." in facts                            # Alex's, untouched
    assert "Sam's favourite colour is green." not in facts          # his own: replaced
    assert mem.forget(a, "Alex")


def test_pinned_in_the_prompt_the_rest_on_topic(mem):
    mem.add("Sam is Alex's son.", "Alex", True, "")
    mem.add("The spare key is under the blue pot.", "Alex", False, "")
    block = memory.block(mem)
    assert "Sam is Alex's son. (told by Alex" in block and "spare key" not in block
    assert "is you" in block                                           # "Mowca" is itself
    assert [f.fact for f in mem.about("where is the spare key?")] == \
        ["The spare key is under the blue pot."]
    assert mem.about("what's the weather?") == []
    assert memory.block(None) == ""


def test_tidy_read_back():
    assert memory.tidy("Got it, Sam is your son.") == "Sam is your son"
    assert memory.tidy("I'll remember that the Wi-Fi password is in the drawer") == \
        "the Wi-Fi password is in the drawer"
    assert memory.tidy("The household has a cat") == "the household has a cat"
    assert memory.tidy("I'll forget that") == ""
    assert memory.tidy("I've remembered that our address is 12 Main Street") == \
        "our address is 12 Main Street"


class Talk:
    """A MemoryKeeper fed one message at a time, the question carried over."""

    def __init__(self, mem, replies):
        self.mem, self.replies, self.asked, self.shown = mem, list(replies), None, []
        self.context = LLMContext(messages=[])
        self.mine = set()

    def say(self, text, voice="Alex"):
        k = memory.MemoryKeeper(self.mem, {"base_url": "x", "model": "m"}, "Alex",
                                show=self.shown.append, log=lambda m: None)
        k.asked = self.asked
        k._mine = self.mine
        replies = self.replies
        memory_llm = memory.llm_json
        memory.llm_json = lambda *a, **kw: replies.pop(0)
        stamp = f"[15:00, voice: {voice}] " if voice else "[15:00] "
        self.context.add_message({"role": "user", "content": stamp + text})
        try:
            down, _ = asyncio.run(run_test(k, frames_to_send=[
                LLMContextFrame(context=self.context), SleepFrame(0.1)]))
        finally:
            memory.llm_json = memory_llm
        self.asked = k.asked
        spoken = [f.text for f in down if isinstance(f, TTSSpeakFrame)]
        return spoken, any(isinstance(f, LLMContextFrame) for f in down)


def test_remember_is_asked_back_and_kept_on_yes(mem):
    t = Talk(mem, [{"fact": "Sam is Alex's son.", "back": "Got it, Sam is your son",
                    "pinned": True, "replaces": []}])
    spoken, llm = t.say("Please remember that Sam is my son")
    assert spoken == ["I'll remember that Sam is your son — right?"] and not llm
    assert mem.all() == []                                            # not before yes
    spoken, _ = t.say("yes")
    assert spoken == ["Saved — I'll remember."]
    [f] = mem.all()
    assert (f.fact, f.owner, f.pinned) == ("Sam is Alex's son.", "Alex", True)
    assert t.shown == ["Remembered"]
    assert t.context.get_messages()[-1]["role"] == "assistant"        # known this session


def test_no_keeps_nothing_and_someone_elses_yes_is_not_an_answer(mem):
    t = Talk(mem, [{"fact": "The wifi password is in the drawer.", "back": "the wifi "
                    "password is in the drawer", "pinned": False, "replaces": []}] * 2)
    t.say("Remember that the wifi password is in the drawer")
    spoken, _ = t.say("no")
    assert spoken == ["Okay, I won't."] and mem.all() == []
    t.say("Remember that the wifi password is in the drawer")
    spoken, llm = t.say("yes", voice="Sam")                          # not Alex's answer
    assert llm and mem.all() == []


def test_an_unknown_voice_keeps_nothing(mem):
    spoken, _ = Talk(mem, []).say("Remember that I like jazz", voice="unknown")
    assert "couldn't tell whose voice" in spoken[0] and mem.all() == []


def test_forget_only_your_own(mem):
    mem.add("Sam is Alex's son.", "Alex", True, "")
    fid = mem.add("Sam likes Minecraft.", "Sam", False, "")
    t = Talk(mem, [{"id": 1, "back": "Sam is your son"},
                   {"id": fid, "back": "you like Minecraft"}])
    spoken, _ = t.say("forget that Sam is my son", voice="Sam")
    assert spoken == ["That one was Alex's — only Alex can change it."]
    spoken, _ = t.say("Forget that", voice="Sam")       # his last: memory just spoken of
    assert spoken == ["I'll forget that you like Minecraft — right?"]
    spoken, _ = t.say("yes", voice="Sam")
    assert spoken == ["Done — I've forgotten it."]
    assert [f.fact for f in mem.all()] == ["Sam is Alex's son."]


def test_recall_lists_everything(mem):
    mem.add("Sam is Alex's son.", "Alex", True, "")
    inj = memory.MemoryInjector(mem)
    note = asyncio.run(inj.note("[15:00] What do you remember?", []))
    assert "Sam is Alex's son. (told by Alex" in note and "answer from these only" in note
    empty = memory.MemoryInjector(memory.Memory(mem.path.parent / "other.db"))
    assert "nothing yet" in asyncio.run(empty.note("[15:00] What do you remember?", []))


def test_the_system_prompt_carries_the_pinned_facts(mem):
    from mowca import speech

    mem.add("Mowca is in the living room.", "Alex", True, "")
    speech.EXTRAS.append(lambda: memory.block(mem))
    try:
        text = speech.reply_instruction("You are Mowca.", "en")
        assert "Mowca is in the living room." in text
        assert speech.current_instruction() == text
    finally:
        speech.EXTRAS.pop()



def test_this_course_is_named_from_the_conversation(mem):
    """"I attend this course every Monday" — the fact names the course."""
    asked = []
    t = Talk(mem, [])
    t.context.add_message({"role": "user", "content": "[23:08] Tell me about the evening pottery "
                                                      "class"})
    t.context.add_message({"role": "assistant", "content": "It runs one evening a week at "
                                                           "the community centre."})

    def fake(base, model, system, said, timeout=6.0):
        asked.append(said)
        return {"fact": "Alex attends the community centre's pottery class every "
                        "Monday.", "back": "you attend it every Monday", "pinned": True}

    real, memory.llm_json = memory.llm_json, fake
    try:
        k = memory.MemoryKeeper(mem, {"base_url": "x", "model": "m"}, "Alex",
                                log=lambda m: None)
        t.context.add_message({"role": "user", "content": "[23:09, voice: Alex] no, just "
                               "remember the fact that I attend this course every Monday"})
        asyncio.run(run_test(k, frames_to_send=[LLMContextFrame(context=t.context),
                                                SleepFrame(0.1)]))
    finally:
        memory.llm_json = real
    assert "Conversation before:" in asked[0] and "evening pottery class" \
        in asked[0]
    assert k.asked is not None and "pottery" in k.asked.fact


def test_a_mention_not_caught_is_never_claimed_as_saved(mem):
    inj = memory.MemoryInjector(mem)
    note = asyncio.run(inj.note("[23:10] could you maybe remember I am away next week", []))
    assert note is not None and "Nothing was saved" in note
    assert asyncio.run(inj.note("[23:10] I remember the old house", [])) is None



def test_forget_that_out_of_the_blue_is_never_mind(mem):
    """"Forget that." after some confusion about a cymbal was asked back as
    forgetting what Alex does on Mondays."""
    mem.add("Alex goes swimming on Mondays and Fridays.", "Alex", True, "")
    t = Talk(mem, [])
    t.context.add_message({"role": "user", "content": "[15:00, voice: Alex] What about the "
                                                      "cymbal?"})
    t.context.add_message({"role": "assistant", "content": "Did you mean the musical one?"})
    for said in ("Forget that.", "Forget it.", "Forget about that.", "Forget what I said."):
        spoken, llm = t.say(said)
        assert spoken == [] and llm, said                  # the LLM: "never mind"
        t.context.add_message({"role": "assistant", "content": "Okay."})
    assert len(mem.all()) == 1


def test_forget_that_right_after_a_kept_fact_was_used(mem):
    fid = mem.add("Alex goes swimming on Mondays and Fridays.", "Alex", True, "")
    t = Talk(mem, [{"id": fid, "back": "you go swimming on Mondays and Fridays"}])
    t.context.add_message({"role": "user", "content": "[15:00, voice: Alex] Where do I go "
                           "on Monday?\n[Remembered, and may matter here: …]"})
    t.context.add_message({"role": "assistant", "content": "Swimming, on Mondays."})
    spoken, _ = t.say("Forget that.")
    assert spoken == ["I'll forget that you go swimming on Mondays and Fridays — right?"]



def test_never_mind_is_told_to_the_llm(mem):
    inj = memory.MemoryInjector(mem)
    note = asyncio.run(inj.note("[15:00, voice: Alex] Forget that.", []))
    assert note.startswith("[Nothing was forgotten")
