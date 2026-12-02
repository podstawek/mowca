"""Time awareness: user messages stamped once, append-only."""

from __future__ import annotations

import asyncio
import time

from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import clock, speech

MONDAY = time.strptime("2026-09-28 21:43", "%Y-%m-%d %H:%M")
TUESDAY = time.strptime("2026-09-29 07:05", "%Y-%m-%d %H:%M")


def test_stamp_reads_naturally_and_carries_the_utc_offset():
    text = clock.stamp(MONDAY)
    assert text.startswith("[Monday 28 September 2026, 21:43")
    assert text.endswith("(UTC+01:00)]")                  # Irish summer time, not India's +05:30
    winter = time.strptime("2026-12-01 09:00", "%Y-%m-%d %H:%M")
    assert clock.stamp(winter).endswith("(UTC+00:00)]")
    assert clock.said_by_person(clock.stamp(MONDAY) + " hi")
    assert clock.unstamp(clock.stamp(MONDAY) + " hi") == "hi"


def test_only_new_user_messages_are_stamped_and_history_is_never_rewritten():
    messages = [{"role": "user", "content": "what's the weather?"},
                {"role": "assistant", "content": "Mild."}]
    assert clock.stamp_messages(messages, MONDAY) == 1
    first = messages[0]["content"]
    assert first.startswith("[Monday 28 September 2026, 21:43")
    messages.append({"role": "user", "content": "and tomorrow?"})
    assert clock.stamp_messages(messages, TUESDAY) == 1  # only the new one
    assert messages[0]["content"] == first  # unchanged: the prefix cache holds
    assert messages[1]["content"] == "Mild."  # assistant untouched
    assert messages[2]["content"].startswith("[Tuesday 29 September 2026, 07:05")


def test_non_text_content_is_left_alone():
    messages = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]
    assert clock.stamp_messages(messages, MONDAY) == 0


def test_time_stamper_stamps_the_context_on_its_way_to_the_llm():
    context = LLMContext(messages=[{"role": "user", "content": "what day is it?"}])
    down, _ = asyncio.run(run_test(clock.TimeStamper(clock=lambda: MONDAY),
                                   frames_to_send=[LLMContextFrame(context=context)]))
    assert [type(f) for f in down] == [LLMContextFrame]
    assert context.get_messages()[0]["content"].startswith("[Monday 28 September 2026, 21:43")


def test_system_instruction_explains_the_stamps():
    text = speech.reply_instruction("You are Mowca.", "en")
    assert clock.TIME_INSTRUCTION in text
    assert text.endswith("Reply in English.")


def test_the_date_once_a_day_then_the_time():
    """Stamps were half of the conversation's tokens: the day's first
    message carries the date, the rest the time — a new day the date again."""
    def at(text):
        return time.strptime(text, "%Y-%m-%d %H:%M")

    m = [{"role": "user", "content": "Hello"}]
    clock.stamp_messages(m, at("2026-10-04 09:00"))
    m += [{"role": "assistant", "content": "Hi."},
          {"role": "user", "content": "[The person has just arrived]"},
          {"role": "user", "content": "What time is it?"}]
    clock.stamp_messages(m, at("2026-10-04 09:05"), voice="Alex")
    m.append({"role": "user", "content": "Morning!"})
    clock.stamp_messages(m, at("2026-10-05 08:00"))
    assert m[0]["content"].startswith("[Sunday 4 October 2026, 09:00 ")
    assert m[2]["content"] == "[09:05] [The person has just arrived]"
    assert m[3]["content"] == "[09:05, voice: Alex] What time is it?"
    assert m[4]["content"].startswith("[Monday 5 October 2026, 08:00 ")
    assert clock.unstamp(m[3]["content"]) == "What time is it?"
    assert clock.said_by_person(m[3]["content"]) and not clock.said_by_person(m[2]["content"])
    assert clock.stamp_messages(m, at("2026-10-05 08:01")) == 0          # history kept


def test_a_trim_keeps_the_date():
    from mowca import history

    def at(text):
        return time.strptime(text, "%Y-%m-%d %H:%M")

    m = []
    for i in range(30):
        m.append({"role": "user", "content": f"Question number {i} about something or other"})
        clock.stamp_messages(m, at(f"2026-10-04 10:{i:02d}"), voice="Alex")
        m.append({"role": "assistant", "content": f"Answer number {i}, at some length too."})
    kept, dropped, _ = history.trim(m, 200)
    assert dropped and kept[0]["content"].startswith("[Sunday 4 October 2026, ")
    assert ", voice: Alex] Question number" in kept[0]["content"]
    assert clock.unstamp(kept[0]["content"]).startswith("Question number")


def _scrub(pieces):
    from pipecat.frames.frames import (
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.tests.utils import run_test

    frames = [LLMFullResponseStartFrame(), *(LLMTextFrame(p) for p in pieces),
              LLMFullResponseEndFrame()]
    received = asyncio.run(run_test(clock.StampScrubber(), frames_to_send=frames))[0]
    return "".join(f.text for f in received if isinstance(f, LLMTextFrame))


def test_a_reply_never_speaks_a_time_stamp():
    """"[18:29, voice: Alex] The latest headlines…" was spoken aloud."""
    assert _scrub(["[18:29, voice: Alex] The latest", " headlines."]) == "The latest headlines."
    assert _scrub(["[", "18", ":30, voi", "ce: Alex]", " A hijacking", " attempt."]) == \
        "A hijacking attempt."
    assert _scrub(["[18:23] Alex, the weather"]) == "Alex, the weather"
    assert _scrub(["[Sunday 4 October 2026, 18:29 IST (UTC+01:00)] Hello."]) == "Hello."


def test_other_replies_pass_untouched():
    assert _scrub(["Good evening", " — it's mild."]) == "Good evening — it's mild."
    assert _scrub(["[laughs] That's", " funny."]) == "[laughs] That's funny."
    assert _scrub(["It's 18:29 now."]) == "It's 18:29 now."


def test_the_stamp_says_what_the_screen_showed():
    import time as _time

    now = _time.strptime("2026-10-05 15:02", "%Y-%m-%d %H:%M")
    messages = [{"role": "user", "content": "[Monday 5 October 2026, 14:00 IST (UTC+01:00)] hi"},
                {"role": "assistant", "content": "Hello."},
                {"role": "user", "content": "you've just shown it"}]
    clock.stamp_messages(messages, now, "Alex", "€ symbol")
    stamped = messages[-1]["content"]
    assert stamped == "[15:02, voice: Alex, screen showed: € symbol] you've just shown it"
    assert clock.unstamp(stamped) == "you've just shown it"
    assert clock.voice_of(stamped) == "Alex"                 # the voice ends at the comma
    full = clock.dated(stamped, messages[0]["content"])        # a trim restores the date
    assert full.startswith("[Monday 5 October 2026, 15:02") and "screen showed: € symbol]" in full
    other = [{"role": "user", "content": "what's on your screen?"}]
    clock.stamp_messages(other, now, None, "12°C")             # no voice (typed): still told
    assert "screen showed: 12°C]" in other[0]["content"]
    assert clock.unstamp(other[0]["content"]) == "what's on your screen?"


def test_plain_straightens_the_llms_quotes():
    curly = "I\u2019ll think it through \u2014 \u201cproperly\u201d"
    assert clock.plain(curly) == "I'll think it through — \"properly\""
    assert clock.plain("I'll") == "I'll"


def test_a_copied_note_is_not_spoken():
    """"[Calculated exactly 5 + 5] = 10" and a whole reply of "[Calculated exactly 15 hours 3
    minutes until battery must switch off]": the brackets never reach speech."""
    assert _scrub(["[Calculated exactly 5 + 5]", " = 10"]) == "10"
    assert _scrub(["[Calculated exactly 15 hours 3 minutes until battery must switch off]"]) == ""
    assert _scrub(["[Showing on the screen now: coral] Coral is", " on the screen."]) == \
        "Coral is on the screen."
    assert _scrub(["[[Cork]] A flood", " in Cork."]) == "[[Cork]] A flood in Cork."   # the pacer's
    assert _scrub(["Plain text", " stays."]) == "Plain text stays."
