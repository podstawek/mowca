"""What Mowca said, kept when cut off (mowca/replies.py): a reply cut off left the
question looking unanswered, and it was answered again."""

from __future__ import annotations

from mowca import replies

BATTERY = ("I run on a 12-volt, 8 amp-hour LiFePO4 battery with its own protection board. "
           "It's currently charging at 2.6 amps and will be full in about an hour and 25 "
           "minutes.")
ASKED = "[10:38, voice: Alex] What battery are you using?"


def test_heard_is_the_sentences_that_fit_the_time():
    assert replies.heard(BATTERY, 60) == BATTERY
    first = replies.heard(BATTERY, 6.5)
    assert first.startswith("I run on a 12-volt") and first.endswith("—")
    assert "protection board." in first
    assert replies.heard(BATTERY, 0.5).endswith("—")


def cut(text=BATTERY, spoken=6.5):
    return replies.Reply(ASKED, text, started=0.0, spoken_s=spoken, interrupted=True)


def test_a_reply_kept_nowhere_goes_in_before_the_next_words():
    messages = [{"role": "user", "content": ASKED},
                {"role": "user", "content": "[10:38] Right."}]
    out = replies.mend(messages, cut())
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assert out[1]["content"].startswith("I run on a 12-volt")


def test_a_reply_kept_too_short_is_lengthened():
    messages = [{"role": "user", "content": ASKED},
                {"role": "assistant", "content": "I run on a 12-volt,"},
                {"role": "user", "content": "[10:38] Right."}]
    out = replies.mend(messages, cut(spoken=20))
    assert out[1]["content"] == BATTERY


def test_nothing_to_mend():
    full = [{"role": "user", "content": ASKED}, {"role": "assistant", "content": BATTERY}]
    assert replies.mend(full, cut(spoken=20)) is None                 # kept whole
    assert replies.mend(full, replies.Reply(ASKED, BATTERY)) is None  # not interrupted
    paced = [{"role": "user", "content": ASKED},
             {"role": "assistant", "content": "[[Bunker Vinyl]] The shop closed."}]
    assert replies.mend(paced, cut("[[Bunker Vinyl]] The shop closed. More.")) is None


def test_tool_calls_are_stepped_over():
    messages = [{"role": "user", "content": ASKED},
                {"role": "assistant", "tool_calls": [{"id": "1"}]},
                {"role": "tool", "content": "{}", "tool_call_id": "1"},
                {"role": "user", "content": "[10:38] Right."}]
    out = replies.mend(messages, cut())
    assert [m["role"] for m in out] == ["user", "assistant", "tool", "assistant", "user"]


def test_whispers_you_is_noise():
    assert replies.is_noise("You") and replies.is_noise(" you. ")
    assert not replies.is_noise("Thank you.") and not replies.is_noise("Right.")


def test_whispers_thank_you_from_half_a_second_is_noise():
    """"Thank you." 24 times in a day from 0.38–0.60 s of music or the
    tail of Mowca's own voice — each a turn with words. Said in earnest it takes longer."""
    assert replies.is_noise("Thank you.", 0.46) and replies.is_noise("Bye.", 0.4)
    assert replies.is_noise("Thanks for watching!", 0.5) and replies.is_noise("Dziękuję.", 0.5)
    assert not replies.is_noise("Thank you.", 0.8)            # long enough to be meant
    assert not replies.is_noise("Thank you.", None)           # length unknown: kept
    assert not replies.is_noise("Thank you, that's all.", 0.4)
    assert replies.is_noise("You.", 2.0)                      # "You" whatever the length


def test_the_filter_measures_the_turn_on_the_board():
    import asyncio

    from pipecat.frames.frames import TranscriptionFrame
    from pipecat.tests.utils import run_test

    from mowca import activity

    def heard(text, started, stopped, now=1010.0):
        activity.BOARD.turn = activity.Turn(started=started, vad_stopped_at=stopped)
        lines, frame = [], TranscriptionFrame(text, "user", "2026-10-16T19:39:37")
        out = asyncio.run(run_test(replies.NoiseFilter(log=lines.append, clock=lambda: now),
                                   frames_to_send=[frame], expected_down_frames=None))
        # a dropped turn is over, as an answered one: the music comes back
        assert activity.BOARD.turn.llm_ran == bool(lines)
        activity.BOARD.turn = None
        return [f.text for f in out[0] if isinstance(f, TranscriptionFrame)], lines

    assert heard("Thank you.", 1000.0, 1000.46) == \
        ([], ["replies: 'Thank you.' dropped — Whisper's word for a noise from 0.46 s"])
    assert heard("Thank you.", 1000.0, 1000.9) == (["Thank you."], [])
    assert heard("Thank you.", 1000.0, None, now=1000.4)[0] == []   # not stopped yet: so far
    activity.BOARD.turn = None
    assert heard("Thank you.", 1000.0, 1000.4)[0] == []


def test_the_recorder_and_mender_in_a_pipeline():
    import asyncio

    from pipecat.frames.frames import (
        BotStartedSpeakingFrame,
        InterruptionFrame,
        LLMContextFrame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.aggregators.llm_context import LLMContext
    from pipecat.tests.utils import SleepFrame, run_test

    now = [0.0]
    context = LLMContext(messages=[{"role": "user", "content": ASKED}])
    said = replies.Replies()
    recorder = replies.ReplyRecorder(context, said, clock=lambda: now[0])

    async def speak():
        await run_test(recorder, frames_to_send=[
            LLMFullResponseStartFrame(), LLMTextFrame(BATTERY), LLMFullResponseEndFrame(),
            SleepFrame(0.05), BotStartedSpeakingFrame(), SleepFrame(0.05)])
    asyncio.run(speak())
    now[0] = 6.5
    asyncio.run(run_test(replies.ReplyRecorder(context, said, clock=lambda: now[0]),
                         frames_to_send=[InterruptionFrame(), SleepFrame(0.05)]))
    assert said.last.interrupted and said.last.spoken_s == 6.5
    context.add_message({"role": "user", "content": "[10:39] Right."})
    asyncio.run(run_test(replies.ReplyMender(said), frames_to_send=[
        LLMContextFrame(context=context)]))
    assert [m["role"] for m in context.get_messages()] == ["user", "assistant", "user"]
    assert said.last is None
