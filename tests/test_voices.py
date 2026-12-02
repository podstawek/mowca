"""Speaker recognition (mowca/voices.py): the voiceprint store, the labels, the voice in
the time stamp and the listener's chunking — with a fake embedder, no model needed."""

from __future__ import annotations

import asyncio
import contextlib
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest
from pipecat.frames.frames import InputAudioRawFrame, LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import clock, speech, voices

ALEX = voices.unit([1.0, 0.1, 0.0])
BASIA = voices.unit([0.1, 1.0, 0.0])
NOW = time.strptime("2026-10-03 09:00", "%Y-%m-%d %H:%M")


def store(tmp_path, **kw):
    return voices.Voices("titanet", directory=tmp_path / "voices", log=lambda m: None, **kw)


def test_voiceprints_are_private_files_and_reload(tmp_path):
    v = store(tmp_path)
    v.save("Alex", ALEX, 30.0)
    path = tmp_path / "voices" / "alex.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    again = store(tmp_path)
    assert list(again.prints) == ["Alex"] and again.prints["Alex"].seconds == 30.0
    assert again.forget("alex") and not path.exists() and not again.forget("Alex")


def test_another_models_voiceprints_are_not_used(tmp_path):
    store(tmp_path).save("Alex", ALEX, 30.0)
    said = []
    other = voices.Voices("campplus", directory=tmp_path / "voices", log=said.append)
    assert other.prints == {} and "enrol again" in said[0]


def test_adding_folds_in_by_seconds(tmp_path):
    v = store(tmp_path)
    v.save("Alex", ALEX, 30.0)
    vp = v.save("Alex", BASIA, 10.0, add=True)
    assert vp.seconds == 40.0 and float(vp.vector @ ALEX) > float(vp.vector @ BASIA)


def test_identify_needs_the_threshold_and_a_margin(tmp_path):
    v = store(tmp_path, threshold=0.6)
    v.save("Alex", ALEX, 30.0)
    v.save("Basia", BASIA, 30.0)
    assert v.identify(voices.unit([1.0, 0.2, 0.1]))[0] == "Alex"
    assert v.identify(voices.unit([0.0, 0.0, 1.0]))[0] is None          # nobody's
    assert v.identify(voices.unit([1.0, 1.0, 0.0]))[0] is None          # both alike


def scored(alex, sam):
    """A voiceprint scoring these similarities with E1 (Alex) and E2 (Sam)."""
    return np.array([alex, sam, (1 - alex ** 2 - sam ** 2) ** 0.5], np.float32)


E1, E2 = np.array([1.0, 0, 0], np.float32), np.array([0, 1.0, 0], np.float32)


@pytest.mark.parametrize("said,seconds,alex,sam,last,expect", [
    # the turns, 10:12-10:14, as scored
    ("Do you know what my name is?", 1.7, 0.58, 0.19, None, "Alex"),
    ("Um,", 0.4, 0.15, -0.02, "Alex", "Alex"),                 # too short: kept
    ("I'm going to try it.", 0.5, 0.25, 0.25, "Alex", "Alex"),  # a tie: kept
    ("Ask me, Sam.", 1.1, 0.44, 0.19, "Alex", "Alex"),        # short but clear
    ("What's your name?", 0.7, 0.06, 0.44, "Alex", "Sam"),    # was kept as Alex
    ("What is my name?", 0.8, 0.22, 0.26, "Alex", "unknown"),   # sounds more like Sam
    ("What's my name?", 0.8, 0.17, 0.63, None, "Sam"),
    ("Why?", 0.78, 0.39, 0.23, "Sam", voices.TOO_SHORT),      # sounds more like Alex
    ("Yeah.", 0.4, 0.20, 0.06, None, "Alex"),                   # nobody to keep: too weak
    ("Only that it will still survive.", 2.6, 0.36, 0.20, "Alex", "unknown"),
    # 10:55-10:57
    ("You're not really helpful.", 1.52, 0.13, 0.49, None, "Sam"),     # a clear lead
    ("I don't want to know what the hell is going on.", 1.74, 0.40, 0.09, None, "unknown"),
    ("It came out.", 0.92, 0.03, 0.47, None, "Sam"),
    ("Oh, I'm the imposter in Among Us.", 2.48, 0.17, 0.56, None, "Sam"),
    ("Say a few questions… how to play Among Us?", 5.3, 0.46, 0.35, None, "unknown"),
])
def test_short_turns(tmp_path, said, seconds, alex, sam, last, expect):
    v = store(tmp_path)
    v.save("Alex", E1, 30.0)
    v.save("Sam", E2, 30.0)
    s = voices.Speakers(v, min_s=0.8)
    if last:
        s.named(last)
    if said == "Yeah.":
        expect = voices.TOO_SHORT                               # under SHORT_MIN_S
    assert s.label(scored(alex, sam), seconds)[0] == expect, said


def test_a_kept_name_lasts_two_minutes(tmp_path):
    v = store(tmp_path)
    v.save("Alex", E1, 30.0)
    v.save("Sam", E2, 30.0)
    now = [0.0]
    s = voices.Speakers(v, clock=lambda: now[0])
    s.named("Alex")
    assert s.label(scored(0.15, 0.0), 0.4)[0] == "Alex"
    now[0] = voices.KEEP_S + 1
    assert s.label(scored(0.15, 0.0), 0.4)[0] == voices.TOO_SHORT
    assert s.label(scored(0.36, 0.2), 1.0)[0] == "unknown"
    assert s.decision.line().startswith("unknown (Alex 0.36, Sam 0.20), 1.00 s")


def test_chunks_and_combine():
    samples = np.zeros(int(7.2 * voices.RATE), np.float32)
    assert [len(c) / voices.RATE for c in voices.chunks(samples)] == [3.0, 3.0, 1.2]
    assert len(voices.chunks(samples[:int(6.3 * voices.RATE)])) == 2      # 0.3 s tail dropped
    both = voices.combine([(ALEX, 3.0), (BASIA, 1.0)])
    assert float(both @ ALEX) > float(both @ BASIA)
    assert voices.combine([]) is None


def test_the_voice_goes_inside_the_newest_persons_stamp():
    messages = [{"role": "user", "content": "[Warning: battery low]"},
                {"role": "user", "content": "What's the time?"}]
    clock.stamp_messages(messages, NOW, voice="Alex")
    assert messages[0]["content"].startswith("[Saturday") and "voice" not in messages[0]["content"]
    said = messages[1]["content"]
    assert said.startswith("[09:00, voice: Alex] ")       # the day's date is on the first
    assert clock.unstamp(said) == "What's the time?" and clock.said_by_person(said)
    assert clock.stamp_messages(messages, NOW, voice="Basia") == 0      # history kept


def test_the_stamper_asks_only_when_a_person_spoke():
    asked = []

    async def who():
        asked.append(1)
        return "unknown"

    for content, expect in (("Hello", 1), ("[The person has just arrived]", 0)):
        asked.clear()
        context = LLMContext(messages=[{"role": "user", "content": content}])
        asyncio.run(run_test(clock.TimeStamper(lambda: NOW, voice=who),
                             frames_to_send=[LLMContextFrame(context=context)]))
        assert len(asked) == expect


def test_the_llm_is_told_what_the_voice_means():
    text = speech.reply_instruction("You are Mowca.", "en")
    assert voices.VOICE_INSTRUCTION in text and "never proof" in text


class FakeEmbedder:
    """The 'voice' is the audio's loudness: quiet = Alex, loud = Basia."""

    def __init__(self):
        self.pool = ThreadPoolExecutor(1)
        self.sizes = []

    def embed(self, samples, rate=voices.RATE):
        self.sizes.append(round(len(samples) / rate, 2))
        return ALEX if float(np.abs(samples).mean()) < 0.2 else BASIA


def frame(seconds, level):
    pcm = (np.full(int(seconds * voices.RATE), level * 32767)).astype(np.int16).tobytes()
    return InputAudioRawFrame(audio=pcm, sample_rate=voices.RATE, num_channels=1)


def listener(tmp_path):
    v = store(tmp_path)
    v.save("Alex", ALEX, 30.0)
    v.save("Basia", BASIA, 30.0)
    lines = []
    emb = FakeEmbedder()
    return voices.VoiceListener(emb, voices.Speakers(v), log=lines.append), emb, lines


def test_the_listener_embeds_while_the_person_talks(tmp_path):
    ear, emb, lines = listener(tmp_path)

    async def turn():
        ear._audio(frame(1.0, 0.1))                 # before the VAD noticed: pre-roll
        ear._started()
        for _ in range(35):                          # 7 s of Alex, in 0.2 s frames
            ear._audio(frame(0.2, 0.1))
        assert len(ear._jobs) == 2                   # two chunks already on their way
        ear._stopped(0.2)
        return await ear.who()

    assert asyncio.run(turn()) == "Alex"
    assert emb.sizes == [3.0, 3.0, 1.2]              # 0.4 pre-roll + 7 s - 0.2 s stop
    assert lines[-1].startswith("voices: Alex (Alex 1.00, Basia 0.20)")


def test_a_short_answer_and_a_new_voice(tmp_path):
    ear, _emb, _lines = listener(tmp_path)

    async def say(seconds, level):
        ear._started()
        ear._audio(frame(seconds, level))
        ear._stopped(0.0)
        return await ear.who()

    async def turns():
        return [await say(3.0, 0.1), await say(0.6, 0.5), await say(2.5, 0.5)]

    assert asyncio.run(turns()) == ["Alex", "Basia", "Basia"]    # short but clear


def test_a_sliver_of_speech_is_not_embedded(tmp_path):
    """a 20 ms tail — all that was left of "Thank you." after the VAD's
    stop seconds — went to the model, which has no frames for under 25 ms and gave an
    empty vector; the scores' matmul failed and the turn was lost. Too little is
    nothing: no job, "can't tell"; and an empty vector scores nobody."""
    ear, emb, _lines = listener(tmp_path)

    async def say(seconds):
        ear._started()
        ear._audio(frame(seconds, 0.1))
        ear._stopped(0.0)
        return await ear.who()

    assert asyncio.run(say(0.02)) == voices.TOO_SHORT and emb.sizes == []
    assert asyncio.run(say(0.3)) == voices.TOO_SHORT and emb.sizes == [0.3]
    v = store(tmp_path)
    v.save("Alex", ALEX, 30.0)
    assert v.scores(np.zeros(0, dtype=np.float32)) == []
    assert v.identify(np.zeros(0, dtype=np.float32)) == (None, [])


def test_the_stamper_goes_on_without_a_voice_that_fails():
    lines = []

    async def who():
        raise ValueError("matmul: size 192 is different from 0")

    context = LLMContext(messages=[{"role": "user", "content": "Thank you."}])
    asyncio.run(run_test(clock.TimeStamper(lambda: NOW, voice=who, log=lines.append),
                         frames_to_send=[LLMContextFrame(context=context)]))
    said = context.get_messages()[-1]["content"]
    assert said.startswith("[Saturday") and "voice" not in said and said.endswith("Thank you.")
    assert lines == ["voices: failed — ValueError: matmul: size 192 is different from 0; "
                     "no voice in the stamp"]


def test_speech_that_never_became_a_message_is_dropped(tmp_path, monkeypatch):
    ear, _emb, _lines = listener(tmp_path)
    now = [1000.0]
    monkeypatch.setattr(voices.time, "monotonic", lambda: now[0])

    async def run():
        ear._started()
        ear._audio(frame(2.0, 0.5))                  # a cough Whisper made nothing of
        ear._stopped(0.0)
        now[0] += voices.STALE_S + 1
        ear._started()
        ear._audio(frame(2.0, 0.1))
        ear._stopped(0.0)
        return await ear.who()

    assert asyncio.run(run()) == "Alex"


def test_no_speech_heard_is_said(tmp_path):
    ear, _emb, lines = listener(tmp_path)
    assert asyncio.run(ear.who()) == voices.TOO_SHORT and "too short" in lines[0]


def test_speech_only_drops_the_pauses():
    rate = voices.RATE
    quiet, loud = np.zeros(rate, np.float32) + 0.001, np.zeros(rate, np.float32) + 0.3
    kept = voices.speech_only(np.concatenate([quiet, loud, quiet, loud]))
    assert abs(len(kept) / rate - 2.0) < 0.05


def test_the_last_chunk_waits_for_smart_turn(tmp_path):
    ear, emb, _lines = listener(tmp_path)

    async def run():
        ear._started()
        ear._audio(frame(2.0, 0.1))
        ear._stopped(0.0)
        held = list(emb.sizes)                      # Smart Turn is deciding now
        await asyncio.sleep(voices.HOLD_S + 0.05)
        await asyncio.sleep(0.05)                   # the worker thread
        return held, list(emb.sizes)

    held, after = asyncio.run(run())
    assert held == [] and after == [2.0]


def test_speaking_again_releases_the_held_chunk(tmp_path):
    ear, emb, _lines = listener(tmp_path)

    async def run():
        ear._started()
        ear._audio(frame(1.0, 0.1))
        ear._stopped(0.0)
        ear._started()                              # Smart Turn said "not finished"
        ear._audio(frame(1.0, 0.1))
        ear._stopped(0.0)
        return await ear.who()

    assert asyncio.run(run()) == "Alex" and emb.sizes == [1.0, 1.0]


@pytest.mark.parametrize("said", [
    "What's my name?", "Who am I?", "Do you know who I am?", "Do you recognise my voice?",
    "Can you recognize me?", "Who's speaking?", "What is my name? from the end of the day.",
    "Jak mam na imię?", "Kim jestem?", "Czy mnie poznajesz?", "Rozpoznajesz mój głos?",
    "Do you know my name?",
])
def test_asks_who(said):
    assert voices.asks_who(said)


@pytest.mark.parametrize("said", [
    "What's your name?", "Who is the president of Ireland?", "Who am I meeting today?",
    "Who won the match?", "My name is Sam", "What's the weather?",
])
def test_does_not_ask_who(said):
    assert not voices.asks_who(said)


def test_the_note_answers_from_this_message():
    named = voices.Decision("Sam", [("Sam", 0.63), ("Alex", 0.17)], 0.8)
    note = voices.who_note(named, ["Alex", "Sam"], 0.5)
    assert note.startswith("[Who is speaking") and "earlier answers" in note
    assert "Sam (a confident guess; similarity Sam 0.63, Alex 0.17)" in note
    assert "You sound like Sam" in note
    kept = voices.Decision("Alex", [("Alex", 0.2)], 0.4, " — too short, kept Alex")
    assert "kept from the turn before" in voices.who_note(kept, ["Alex"], 0.5)
    unknown = voices.Decision("unknown", [("Alex", 0.36), ("Sam", 0.2)], 2.6)
    note = voices.who_note(unknown, ["Alex", "Sam"], 0.5)
    assert "don't recognise" in note and "Don't guess" in note and "Alex, Sam" in note
    short = voices.Decision(voices.TOO_SHORT, [], 0.3, " — too short to tell")
    assert "full sentence" in voices.who_note(short, ["Alex"], 0.5)


def test_the_rule_adds_the_note(tmp_path):
    ear, _emb, _lines = listener(tmp_path)
    ear.speakers.decide(BASIA, 2.0)
    context = LLMContext(messages=[{"role": "user", "content": clock.stamp(NOW)
                                    + " What's my name?"}])
    asyncio.run(run_test(voices.VoiceInjector(ear, log=lambda m: None),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert "[Who is speaking" in context.get_messages()[-1]["content"]
    assert "Basia (a confident guess" in context.get_messages()[-1]["content"]


def test_two_voices_in_one_message(tmp_path):
    ear, _emb, lines = listener(tmp_path)

    async def run():
        for level in (0.1, 0.5):                     # Alex prompts, Basia asks
            ear._started()
            ear._audio(frame(2.0, level))
            ear._stopped(0.0)
        return await ear.who()

    assert asyncio.run(run()) == "Alex, then Basia"
    assert "two voices" in lines[-1]


def test_an_interrupted_turn_keeps_its_speech_for_the_next(tmp_path):
    """Speech straight after a turn interrupts the pipeline and cancels the stamp's
    wait: the chunks used to be gone with it (a 5 s question judged on 0.48 s)."""
    ear, emb, lines = listener(tmp_path)
    slow = threading.Event()
    plain = emb.embed

    def blocked(samples, rate=voices.RATE):
        slow.wait(2)                                 # still embedding when cancelled
        return plain(samples, rate)

    emb.embed = blocked

    async def run():
        ear._started()
        ear._audio(frame(3.0, 0.5))                  # Basia's question: one chunk in work
        asked = asyncio.ensure_future(ear.who())
        await asyncio.sleep(0.01)                    # who() is waiting for the chunk…
        asked.cancel()                               # …and the interruption cancels it
        with contextlib.suppress(asyncio.CancelledError):
            await asked
        slow.set()
        ear._stopped(0.0)
        return await ear.who()

    assert asyncio.run(run()) == "Basia"
    assert "3.00 s" in lines[-1]                     # the first chunk was kept


# ---------------------------------------------------------------- learning voices ----
# a voice learnt from talk — "learn my voice", or Mowca asking a new voice's
# name — not only from passages read at the command line.

def near(direction, rng, spread=0.15):
    """A turn's voiceprint: the voice's direction and some noise, as turns vary."""
    return voices.unit(np.asarray(direction) + rng.normal(0, spread, len(direction)))


KASIA = voices.unit(np.r_[np.zeros(8), np.ones(8)])
ALEX16 = voices.unit(np.r_[np.ones(8), np.zeros(8)])


def learning(tmp_path, ask_new=True):
    known = store(tmp_path)
    known.save("Alex", ALEX16, 30)
    listener = SimpleNamespace(newcomers=voices.Newcomers(known), turn=(None, 0.0, ""),
                               speakers=voices.Speakers(known))
    return listener, voices.VoiceLearner(listener, ask_new=ask_new, log=lambda m: None)


def heard(listener, vector, seconds=6.0, label="unknown"):
    """What who() leaves for the rule: the turn, and — unknown — among the newcomers."""
    listener.turn = (vector, seconds, label)
    if label == "unknown":
        listener.newcomers.add(vector, seconds, listener.speakers.voices.scores(vector))


def test_newcomers_gathered_by_voice_and_never_someone_known(tmp_path):
    rng = np.random.default_rng(1)
    listener, _ = learning(tmp_path)
    n = listener.newcomers
    for _ in range(3):
        assert n.add(near(KASIA, rng), 6.0, n.voices.scores(KASIA))
    assert not n.add(near(KASIA, rng), 0.6, [])                         # too short
    assert not n.add(ALEX16, 6.0, n.voices.scores(ALEX16))              # Alex heard poorly
    found = n.gathered(near(KASIA, rng))
    assert found and found[1] == 18.0 and found[2] == 3 and not n.ready(found)
    n.add(near(KASIA, rng), 6.0, [])
    assert n.ready(n.gathered(near(KASIA, rng)))
    assert n.gathered(voices.unit(rng.normal(0, 1, 16))) is None or \
        n.gathered(voices.unit(rng.normal(0, 1, 16)))[2] < 4           # someone else: not her
    n.take(KASIA)
    assert n.gathered(KASIA) is None


def test_learn_my_voice_asks_the_name_reads_it_back_and_saves_on_yes(tmp_path):
    rng = np.random.default_rng(2)
    listener, learner = learning(tmp_path)
    heard(listener, near(KASIA, rng))
    reply, _ = learner._answer("Can you learn my voice?")
    assert reply.startswith("I've only heard about 6 seconds of your voice")
    for _ in range(3):
        heard(listener, near(KASIA, rng))
    reply, _ = learner._answer("Now please enroll my voice.")
    assert reply == "Happy to — what's your name?"
    heard(listener, near(ALEX16, rng), label="Alex")                   # Alex, in between
    assert learner._answer("What a day.") == (None, None)
    heard(listener, near(KASIA, rng), 2.0)
    assert learner._answer("Kasia.")[0] == "I'll remember your voice as Kasia — right?"
    heard(listener, near(KASIA, rng), 1.0)
    assert learner._answer("Yes.")[0] == "Done — I'll know your voice from now on, Kasia."
    assert "Kasia" in listener.speakers.voices.prints
    assert listener.speakers.voices.identify(KASIA)[0] == "Kasia"     # known at once
    assert (tmp_path / "voices" / "kasia.json").exists()


def test_a_name_in_the_request_and_a_name_someone_else_has(tmp_path):
    rng = np.random.default_rng(3)
    listener, learner = learning(tmp_path)
    for _ in range(4):
        heard(listener, near(KASIA, rng))
    reply, _ = learner._answer("I'm Alex, learn my voice please.")
    assert reply.startswith("I already know a Alex, and you don't sound like them")
    assert learner._answer("Kasia")[0] == "I'll remember your voice as Kasia — right?"
    assert learner._answer("No.")[0] == "Okay, I won't."
    assert "Kasia" not in listener.speakers.voices.prints


def test_a_new_voice_is_asked_its_name_once(tmp_path):
    rng = np.random.default_rng(4)
    listener, learner = learning(tmp_path)
    for _ in range(3):
        heard(listener, near(KASIA, rng))
        assert learner._answer("What's the weather like?") == (None, None)
    heard(listener, near(KASIA, rng))
    assert learner._answer("And tomorrow?") == (None, None)              # answered first…
    assert learner.question().startswith("You know what — I don't think we've met.")
    heard(listener, near(KASIA, rng), 2.0)
    assert learner._answer("I'm Kasia.")[0].startswith("Nice to meet you, Kasia. Shall I")
    heard(listener, near(KASIA, rng), 1.0)
    assert learner._answer("Sure.")[0] == "Done — I'll know your voice from now on, Kasia."
    other = voices.unit(np.r_[np.ones(4), -np.ones(4), np.ones(4), -np.ones(4)])   # like no one
    for _ in range(5):
        heard(listener, near(other, rng, 0.1))
    assert learner._answer("Hello?") == (None, None)                     # another new voice
    assert learner.question().startswith("By the way, I don't know your voice yet")
    heard(listener, near(other, rng, 0.1))
    assert learner._answer("Why do you ask?") == (None, None)            # not a name: open
    heard(listener, near(other, rng, 0.1), 1.6)
    assert learner._answer("My name is Ula.")[0].startswith("Nice to meet you, Ula. Shall I")
    heard(listener, near(other, rng, 0.1), 1.0)
    assert learner._answer("No, thanks.")[0] == "Okay, I won't."
    for _ in range(3):
        heard(listener, near(other, rng, 0.1))
        assert learner._answer("Tell me a joke.") == (None, None)        # asked once only
    heard(listener, near(other, rng, 0.1))
    assert learner._answer("My name is Ula, remember.") == (None, None)  # she said no
    learner.reset()
    for _ in range(4):
        heard(listener, near(other, rng, 0.1))
    assert learner._answer("Hi.") == (None, None) and learner.to_ask     # a new session


def test_the_name_asked_after_a_pause_and_never_over_someone(tmp_path, monkeypatch):
    """"What's your name?" tacked on to an answer about Brazil's elections."""
    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        BotStoppedSpeakingFrame,
        TTSSpeakFrame,
        UserStartedSpeakingFrame,
    )
    from pipecat.tests.utils import SleepFrame

    monkeypatch.setattr(voices, "ASK_PAUSE_S", 0.1)
    rng = np.random.default_rng(6)

    def asked(*frames, quiet=False):
        listener, learner = learning(tmp_path)
        learner.quiet = lambda: quiet
        for _ in range(4):
            heard(listener, near(KASIA, rng))
        context = LLMContext(messages=[{"role": "user",
                                        "content": "[19:14, voice: unknown] And tomorrow?"}])
        down, _ = asyncio.run(run_test(learner, frames_to_send=[
            LLMContextFrame(context=context), SleepFrame(0.05), *frames, SleepFrame(0.3)],
            expected_down_frames=None))
        return [f.text for f in down if isinstance(f, TTSSpeakFrame)], context, learner

    said, context, learner = asked()
    assert said == []                                        # not until the answer is heard
    said, context, learner = asked(BotStoppedSpeakingFrame())
    assert len(said) == 1 and said[0].startswith("You know what")
    assert context.get_messages()[-1] == {"role": "assistant", "content": said[0]}
    assert learner.pending["kind"] == "name"
    said, _, learner = asked(BotStoppedSpeakingFrame(), SleepFrame(0.03),
                             UserStartedSpeakingFrame())
    assert said == [] and learner.to_ask                     # someone spoke: later
    said, _, learner = asked(BotStoppedSpeakingFrame(), SleepFrame(0.03),
                             BotStartedSpeakingFrame())
    assert said == [] and learner.to_ask                     # the answer went on: later
    said, _, learner = asked(BotStoppedSpeakingFrame(), quiet=True)
    assert said == []                     # told to keep quiet: no name asked


def test_a_new_voice_saying_its_name_unasked_is_offered(tmp_path):
    """Ula: "My name is Ula, remember." — the LLM said "I remember", and
    nothing was kept."""
    rng = np.random.default_rng(5)
    listener, learner = learning(tmp_path, ask_new=False)
    heard(listener, near(KASIA, rng))
    assert learner._answer("My name is Ula.") == (None, None)           # too little heard
    for _ in range(3):
        heard(listener, near(KASIA, rng))
        assert learner._answer("It's Monday, isn't it?") == (None, None)  # no introduction
    heard(listener, near(KASIA, rng), 2.0)
    reply, _ = learner._answer("My name is Ula, remember.")
    assert reply.startswith("Nice to meet you, Ula. Shall I remember your voice")
    heard(listener, near(KASIA, rng), 1.0)
    assert learner._answer("Yes.")[0] == "Done — I'll know your voice from now on, Ula."
    assert listener.speakers.voices.identify(KASIA)[0] == "Ula"


def test_forget_my_voice_by_the_voice_itself(tmp_path):
    listener, learner = learning(tmp_path)
    heard(listener, ALEX16, label="Alex")
    assert learner._answer("Forget my voice.")[0] == "I'll forget your voice, Alex — right?"
    assert learner._answer("Yes.")[0] == "Done — I've forgotten your voice."
    assert "Alex" not in listener.speakers.voices.prints
    heard(listener, KASIA)
    assert learner._answer("Forget my voice.")[0].startswith("I don't know your voice")


@pytest.mark.parametrize(("said", "bare", "name"), [
    ("My name is Kasia.", False, "Kasia"),
    ("I'm Anne Marie, learn my voice", False, "Anne Marie"),
    ("Mam na imię Zosia.", False, "Zosia"),
    ("Kasia.", True, "Kasia"),
    ("Kasia.", False, None),
    ("Yes.", True, None),
    ("I'm fine, thanks.", False, None),
    ("What's your name?", True, None),
])
def test_the_name_given(said, bare, name):
    assert voices.name_in(said, bare) == name


def test_only_an_introduction_unasked():
    assert voices.name_in("My name is Ula, remember.", introduced=True) == "Ula"
    assert voices.name_in("Nazywam się Ula.", introduced=True) == "Ula"
    for said in ("It's Monday.", "This is Lula da Silva?", "I'm Hungry.", "I am Groot"):
        assert voices.name_in(said, introduced=True) is None


def test_the_learner_answers_in_the_pipeline_and_the_llm_gets_the_rest(tmp_path):
    from pipecat.frames.frames import TTSSpeakFrame

    rng = np.random.default_rng(5)
    listener, learner = learning(tmp_path)
    for _ in range(4):
        heard(listener, near(KASIA, rng))
    context = LLMContext(messages=[{"role": "user", "content": "[09:00, voice: unknown] "
                                                               "Please learn my voice."}])
    down, _ = asyncio.run(run_test(learner, frames_to_send=[LLMContextFrame(context=context)],
                                   expected_down_frames=None))
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == \
        ["Happy to — what's your name?"]
    assert not any(isinstance(f, LLMContextFrame) for f in down)
    assert context.get_messages()[-1] == {"role": "assistant",
                                          "content": "Happy to — what's your name?"}
