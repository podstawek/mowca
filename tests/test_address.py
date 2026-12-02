"""Only what is said to Mowca (mowca/address.py)."""

import asyncio

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    LLMContextFrame,
    TTSSpeakFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import activity, address, options, replies


def test_the_name_and_its_variants_anywhere_but_not_the_coffee():
    for said in ("Mowca, what time is it?", "What's the weather like, Mowca?",
                 "Hey Mocca, skip.", "Moca?", "Mocha, louder", "Moka, która godzina?",
                 "Mokka, jaka pogoda?", "Mówco, jaka jest pogoda?", "Mów co, jaka jest pogoda?",
                 "Moovtzah, hello", "Movtza, how are you", "Do you think Mowca is clever?"):
        assert address.named(said), said
    for said in ("I'll have a mocha, please.", "Mocha latte for me", "kawa mokka",
                 "mów co chcesz", "she's talking about something else",
                 "I hope you enjoyed this video, and I'll see you next time."):
        assert not address.named(said), said


def test_the_name_comes_off_the_ends_for_the_rules():
    assert address.unnamed("Mowca, skip.") == "Skip."
    assert address.unnamed("Hey Mowca, play some music.") == "Play some music."
    assert address.unnamed("What's the weather like, Mowca?") == "What's the weather like?"
    assert address.unnamed("Mów co, jaka jest pogoda?") == "Jaka jest pogoda?"
    assert address.unnamed("Do you think Mowca is clever?") == "Do you think Mowca is clever?"
    assert address.unnamed("Mowca?") == "Mowca?"                    # nothing else to say
    assert address.unnamed("mowcy nie ma") == "mowcy nie ma"        # about it, not to it
    assert address.unnamed("Mocha latte for me, Mowca") == "Mocha latte for me"


def test_a_conversation_runs_on_for_the_window_after_mowca_spoke():
    now = [0.0]
    w = address.Window(30.0, clock=lambda: now[0])
    never = lambda s: False                                       # noqa: E731
    assert address.why("what time is it", w, never) is None
    w.spoke(True)                                                 # a job's news: its own
    assert address.why("what time is it", w, never) is None
    w.spoke(False)
    w.extend()                                                    # "Mowca, …" let through
    now[0] = 25.0
    w.spoke(True)                                                 # the reply
    now[0] = 100.0
    assert address.why("what time is it", w, never) == "in the conversation"   # speaking
    w.spoke(False)
    now[0] = 129.0
    assert address.why("and tomorrow?", w, never) == "in the conversation"
    now[0] = 131.0
    assert address.why("and tomorrow?", w, never) is None
    assert address.why("skip", w, lambda s: s == "skip") == "a command"
    assert address.why("Mowca, and tomorrow?", w, never) == "named"


def gate(window, said=None, command=lambda s: False):
    lines = []
    return address.AddressGate(window, said or replies.Replies(), command=command,
                               log=lines.append, debug=lines.append), lines


def run(processor, context, before=()):
    out = asyncio.run(run_test(processor, frames_to_send=[
        *before, LLMContextFrame(context=context), SleepFrame(0.05)], expected_down_frames=None))
    return out[0]


def test_a_turn_not_for_mowca_is_taken_out_unanswered():
    """The TV's "she's talking about something else" skipped the music."""
    activity.BOARD.turn = None
    now = [1000.0]
    w = address.Window(30.0, clock=lambda: now[0])
    tv = "she's talking about something else"
    context = LLMContext(messages=[{"role": "user", "content": tv}])
    g, lines = gate(w)
    down = run(g, context)
    assert not any(isinstance(f, LLMContextFrame) for f in down)
    assert context.get_messages() == []
    assert "not for Mowca" in lines[-1]
    context.add_message({"role": "user", "content": "Mowca, what time is it?"})
    g, lines = gate(w)
    down = run(g, context)
    assert any(isinstance(f, LLMContextFrame) for f in down)
    assert context.get_messages()[-1]["content"] == "What time is it?"
    assert w.open()                                               # the conversation began
    context.add_message({"role": "user", "content": "And in Tokyo?"})   # Sam, joining in
    assert any(isinstance(f, LLMContextFrame) for f in run(gate(w)[0], context))


def test_mowca_s_own_prompts_pass_and_only_its_speech_in_a_conversation_extends_it():
    now = [0.0]
    w = address.Window(30.0, clock=lambda: now[0])
    greeting = "[Someone has just walked up to you. Greet them.]"
    context = LLMContext(messages=[{"role": "user", "content": greeting}])
    assert any(isinstance(f, LLMContextFrame) for f in run(gate(w)[0], context))
    spoken = [BotStartedSpeakingFrame(), BotStoppedSpeakingFrame()]
    run(gate(w)[0], LLMContext(), before=spoken)
    assert not w.open()                                           # a job's news, unasked
    w.extend()                                                    # the arrival greeting
    now[0] = 29.0
    run(gate(w)[0], LLMContext(), before=spoken)                  # …spoken
    now[0] = 58.0
    assert w.open()


def test_cut_off_by_words_not_for_it_mowca_carries_on():
    said = replies.Replies()
    question = "[21:00, voice: Alex] tell me about the storm"
    reply = ("The storm reaches Cork tonight. Winds will gust to 110 kilometres an hour. "
             "Stay indoors if you can.")
    said.last = replies.Reply(question, reply, started=0.0, spoken_s=3.0, interrupted=True)
    context = LLMContext(messages=[
        {"role": "user", "content": question},
        {"role": "assistant", "content": "The storm reaches Cork tonight."},
        {"role": "user", "content": "I hope you enjoyed this video"}])
    activity.BOARD.turn = None
    g, lines = gate(address.Window(30.0, clock=lambda: 1e6), said)
    down = run(g, context)
    spoken = [f.text for f in down if isinstance(f, TTSSpeakFrame)]
    assert spoken == ["As I was saying — Winds will gust to 110 kilometres an hour. "
                      "Stay indoors if you can."]
    assert context.get_messages()[-1] == {"role": "assistant", "content": reply}
    assert said.last is None and "carrying on" in lines[-1]


def test_what_is_left_to_say_from_the_sentence_under_way():
    text = "One two three. Four five six seven. Eight."
    assert replies.unheard(text, 0.0) == text
    assert replies.unheard(text, 1.0) == "Four five six seven. Eight."
    assert replies.unheard(text, 60.0) == ""


def test_whisper_giving_its_prompt_back_is_noise():
    assert replies.is_noise("Talking to Mowca.", 2.0, address.HINT)
    assert replies.is_noise("talking to Mowca", None, address.HINT)
    assert not replies.is_noise("Mowca, what time is it?", 2.0, address.HINT)
    assert not replies.is_noise("Talking to Mowca.", 2.0)          # no hint: words
    assert dict((o.key, o.default) for o in options.OPTIONS if o.section == "address") == \
        {"enabled": False, "window_s": 30.0, "stt_hint": address.HINT}


def test_the_prompt_given_back_with_words_missing_is_noise():
    hint = "Talking to Mowca in Kinsale, Cork."           # config.toml
    for said in ("Talking to Mowca, Cork.", "Mowca in Kinsale, Cork.",
                 "Talking to Mowca in Kinsal.", "Talking to Mowca in Kinsale."):
        assert replies.is_noise(said, 2.0, hint), said
    for said in ("Mowca, Cork.", "Hey Mowca, are you there?", "Talking to Mowca is fun.",
                 "I am talking to Mowca in Cork.", "Mowca."):
        assert not replies.is_noise(said, 2.0, hint), said


def test_the_name_among_the_words_before_a_hush():
    # "Okay, now Mowca don't speak." got the Pi's uptime instead
    for said in ("Okay, now Mowca don't speak.", "Now Mowca, don't speak.",
                 "Okay, now Mowca, be quiet."):
        assert address.hushes(said) == "en", said
    for said in ("Don't speak to Mowca like that.", "Mowca now speaks Irish."):
        assert address.hushes(said) is None, said


def test_told_to_keep_quiet_in_english_and_polish_the_whole_turn_only():
    for said in ("Mowca, stop talking.", "Don't talk Mowca", "Don\u2019t talk, Mowca.",
                 "Shut up now.", "Okay, be quiet for now.", "Quiet!", "Mowca, go to sleep",
                 "Mowca, przestań mówić.", "Nie odzywaj się, Mowca.", "Bądź cicho.",
                 "Zamknij się!", "Mówco, idź spać"):
        assert address.hushes(said), said
    assert address.hushes("Shut up now, Mowca!") == "en"
    assert address.hushes("Bądź cicho, Mowca.") == "pl"
    for said in ("He told me to shut up", "stop the music", "stop", "quieter please",
                 "Mowca, what time is it?", "silence of the lambs", "nie mów mu tego",
                 "I like quiet places", "Silence", "Mute yourself"):   # the music's
        assert address.hushes(said) is None, said


def stamped(text):
    return {"role": "user", "content": f"[09:00, voice: Alex] {text}"}


def test_keeping_quiet_until_called_by_name_with_what_is_heard_kept():
    activity.BOARD.turn = None
    now = [1000.0]
    w = address.Window(30.0, clock=lambda: now[0])
    w.extend()                                                    # a conversation on
    context = LLMContext(messages=[stamped("Mowca, stop talking.")])
    g, lines = gate(w)
    down = run(g, context)
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == ["Okay."]
    assert not any(isinstance(f, LLMContextFrame) for f in down)
    assert w.quiet and not w.open() and "keep quiet" in lines[-1]
    assert context.get_messages()[-1] == {"role": "assistant", "content": "Okay."}

    context.add_message(stamped("Sam's train comes at six."))  # a fact, overheard
    g, lines = gate(w)
    down = run(g, context)
    assert not any(isinstance(f, LLMContextFrame | TTSSpeakFrame) for f in down)
    kept = context.get_messages()[-1]["content"]
    assert kept.startswith("[09:00, voice: Alex] Sam's train") and address.OVERHEARD in kept
    w.extend()
    assert not w.open()                                           # an arrival opens nothing
    context.add_message(stamped("Be quiet."))                     # to someone else: overheard
    run(gate(w)[0], context)
    assert w.quiet and address.OVERHEARD in context.get_messages()[-1]["content"]

    context.add_message(stamped("Mowca, when is Sam's train?"))
    g, lines = gate(w)
    down = run(g, context)
    assert any(isinstance(f, LLMContextFrame) for f in down)
    assert not w.quiet and w.open() and "no longer keeping quiet" in lines[0]
    assert context.get_messages()[-1]["content"].endswith("When is Sam's train?")


def test_shut_up_over_its_own_news_counts_but_not_out_of_the_blue():
    activity.BOARD.turn = None
    now = [1000.0]
    w = address.Window(30.0, clock=lambda: now[0])
    context = LLMContext(messages=[stamped("Shut up now.")])      # the TV, nobody asked
    run(gate(w)[0], context)
    assert not w.quiet and context.get_messages() == []
    run(gate(w)[0], LLMContext(), before=[BotStartedSpeakingFrame(), BotStoppedSpeakingFrame()])
    now[0] += 2                                                   # over a job's news
    context = LLMContext(messages=[stamped("Shut up now.")])
    run(gate(w)[0], context)
    assert w.quiet


def test_while_quiet_a_ringing_alarm_still_takes_stop_and_the_rest_waits():
    activity.BOARD.turn = None
    w = address.Window(30.0, clock=lambda: 1000.0)
    w.hush()
    ringing = [True]

    def g():
        return address.AddressGate(w, replies.Replies(), command=lambda s: s.startswith("Stop"),
                                   ringing=lambda: ringing[0])
    context = LLMContext(messages=[stamped("Stop.")])
    assert any(isinstance(f, LLMContextFrame) for f in run(g(), context))
    ringing[0] = False
    context = LLMContext(messages=[stamped("Stop.")])             # "skip" for the music: no
    assert not any(isinstance(f, LLMContextFrame) for f in run(g(), context))
    assert w.quiet


def test_with_address_off_only_the_quiet_is_gated():
    activity.BOARD.turn = None
    w = address.Window(30.0, clock=lambda: 1000.0)
    def g():
        return address.AddressGate(w, replies.Replies(), filtering=False)
    context = LLMContext(messages=[stamped("what time is it")])
    assert any(isinstance(f, LLMContextFrame) for f in run(g(), context))
    context.add_message(stamped("Przestań mówić."))
    down = run(g(), context)
    assert [f.text for f in down if isinstance(f, TTSSpeakFrame)] == ["Dobrze."]
    context.add_message(stamped("what time is it"))
    assert not any(isinstance(f, LLMContextFrame) for f in run(g(), context))


def test_what_is_overheard_is_kept_up_to_a_limit():
    activity.BOARD.turn = None
    w = address.Window(30.0, clock=lambda: 1000.0)
    w.hush()
    context = LLMContext(messages=[stamped(f"the TV, line {i}\n{address.OVERHEARD}")
                                   for i in range(address.KEEP_OVERHEARD + 2)])
    context.add_message(stamped("the TV, the last line"))
    run(gate(w)[0], context)
    kept = context.get_messages()
    assert len(kept) == address.KEEP_OVERHEARD
    assert "line 3" in kept[0]["content"] and "the last line" in kept[-1]["content"]


def test_the_end_of_a_longer_hint_is_noise_too():
    hint = "Talking to Mowca in Kinsale, Cork."
    assert replies.is_noise("Kinsale, Cork.", 2.0, hint)
    assert replies.is_noise("in Kinsale, Cork", None, hint)
    assert not replies.is_noise("Cork.", 2.0, hint)                  # one word: maybe said
    assert not replies.is_noise("Tell me about Kinsale, Cork.", 2.0, hint)
    assert not replies.is_noise("Mowca.", 2.0, hint)                  # the name: a call


def test_mowcas_own_words_coming_back_are_not_answered():
    """"a Mac with an M3 Max" cut itself off, and got "Yes, a Mac."."""
    reply = replies.Reply("q", text="I'm running on macbox, a Mac with an M3 Max. "
                                    "[sigh] The crash happened later. Busy day.",
                          interrupted=True)
    for echo in ("A Mac.", "Crash happened.", "Easy day.", "Macbox."):  # from the log
        assert replies.is_echo(echo, reply), echo
    for person in ("Stop.", "No, a Mac.", "Mowca, a Mac.", "Yes.", "What's a Mac?",
                   "Where did you take this information from?", "Translate this into Irish.",
                   "A.", "Tell me about the crash that happened later in Florida, then."):
        assert not replies.is_echo(person, reply), person
    assert not replies.is_echo("A Mac.", None)
    reply.interrupted = False                          # not cut off: someone answering
    assert not replies.is_echo("A Mac.", reply)


def test_an_echo_is_dropped_and_the_reply_goes_on():
    said = replies.Replies()
    said.last = replies.Reply("[10:00] Where do you run?", started=0.0, spoken_s=2.0,
                              interrupted=True,
                              text="I run on a Mac with an M3 Max. Its fans are loud. It is old.")
    messages = [{"role": "user", "content": "[10:00] Where do you run?"},
                {"role": "user", "content": "[10:00] A Mac."}]
    context = LLMContext(messages=messages)
    activity.BOARD.turn = None
    g, lines = gate(address.Window(60.0, clock=lambda: 1e6), said)
    down = run(g, context)
    spoken = [f.text for f in down if isinstance(f, TTSSpeakFrame)]
    assert spoken == ["As I was saying — Its fans are loud. It is old."]
    assert "Mowca's own voice" in lines[-1]
    assert not any(isinstance(f, LLMContextFrame) for f in down)



# told to keep quiet at 12:55 and 12:57, it woke at 12:56 and 12:57 to
# Whisper giving back its prompt over a video, and answered the noise after it
HINT_NOW = "Talking to Mowca in Kinsale, Cork."


def test_whisper_s_prompt_around_the_name_is_no_call(monkeypatch):
    monkeypatch.setattr(address, "_ECHO", dict(address._ECHO))
    address.set_hint(HINT_NOW)
    for said in ("Here we go to Mowca in Kinsale.", "Talking to Mowca in Kinsale.",
                 "Mowca in Kinsale, Cork. Thank you. And this is what the"):
        assert not address.named(said) and not address.called(said), said
    for said in ("Okay, Mowca.", "Mowca, reactivation.", "Hey Mowca.", "Mowca.",
                 "Mowca, what's your battery level?", "What time is it, Mowca?",
                 "Mowca what time is it"):
        assert address.called(said), said
    assert address.named("I think Mowca is clever") and \
        not address.called("I think Mowca is clever")             # about it, not to it


def test_while_quiet_the_prompt_given_back_wakes_nothing(monkeypatch):
    monkeypatch.setattr(address, "_ECHO", dict(address._ECHO))
    address.set_hint(HINT_NOW)
    activity.BOARD.turn = None
    w = address.Window(30.0)
    w.hush()
    for said in ("Here we go to Mowca in Kinsale.", "Talking to Mowca in Kinsale.",
                 "It's so good."):
        context = LLMContext(messages=[stamped(said)])
        down = run(gate(w)[0], context)
        assert not any(isinstance(f, LLMContextFrame | TTSSpeakFrame) for f in down), said
        assert w.quiet
    context = LLMContext(messages=[stamped("Okay, Mowca.")])
    assert any(isinstance(f, LLMContextFrame) for f in run(gate(w)[0], context))
    assert not w.quiet


def test_don_t_speak_in_a_sentence_of_its_own():
    for said in ("God don't speak.", "You were supposed to not speak. Don't speak.",
                 "We don't speak. Mowca don't speak."):
        assert address.hushes(said) == "en", said
    for said in ("We don't speak.", "I don't speak French.", "He told me to shut up."):
        assert address.hushes(said) is None, said


def test_keeping_quiet_outlasts_a_restart(tmp_path):
    path = tmp_path / "quiet.json"
    w = address.Window(30.0, path=path)
    assert not w.quiet
    w.hush()
    assert address.Window(30.0, path=path).quiet                  # Mowca restarted
    w.wake()
    assert not address.Window(30.0, path=path).quiet
    path.write_text("not json")
    assert not address.Window(30.0, path=path).quiet


def test_the_prompt_misspelt_and_the_name_spoken_of_wake_nothing(monkeypatch):
    """"Mowca in Kinsal, Cork." woke it; "What did you say to
    Mowca?", "This is Mowca." — the name spoken of, not called."""
    monkeypatch.setattr(address, "_ECHO", dict(address._ECHO))
    address.set_hint(HINT_NOW)
    for said in ("Mowca in Kinsal, Cork.", "What did you say to Mowca?",
                 "This is Mowca.", "And PIE. We talked about Speed to Mowca, which is, you"):
        assert not address.called(said), said
    for said in ("He, he, Mowca.", "Hello, Mowca.", "Mowca turn the music off.",
                 "Wait, let's go Mowca.", "Thank you Mowca", "Talk to me, Mowca.",
                 "Mowca in the kitchen, can you hear me?"):
        assert address.called(said), said
