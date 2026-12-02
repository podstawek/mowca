"""The voice's sounds held to a rate (mowca/sounds.py)."""

from mowca import clock, options, sounds, speech

ALL = speech.SOUNDS


def governor(rate="normal", filler=False, log=None):
    return sounds.Governor(ALL, rate, chance=lambda: 0.0 if filler else 1.0,
                           choose=lambda xs: xs[0], log=log)


def reply(g, *sentences):
    g.new_reply()
    return [g.apply(s) for s in sentences]


def test_after_a_sound_a_quiet_reply():
    """The LLM put a sound in 30 of 30 replies; two quiet replies after
    each left too few to hear: normal is every other reply at most."""
    g = governor()
    assert reply(g, "Hmm [sigh], rain.") == ["Hmm [sigh], rain."]
    assert reply(g, "Ha [laugh], good one.") == ["Ha, good one."]
    assert reply(g, "Ha [laugh], good one.") == ["Ha [laugh], good one."]
    assert reply(g, "Ugh [cough], Monday.") == ["Ugh, Monday."]
    assert sounds.RATES["lively"].gap == 0 and sounds.RATES["rare"].gap == 3


def test_at_most_two_sounds_in_a_reply_and_none_repeated_soon():
    g = governor("lively")
    assert reply(g, "Ha [laugh], good [chuckle] one [gasp].", "Well [sigh], maybe.") == \
        ["Ha [laugh], good [chuckle] one [gasp].", "Well, maybe."]          # too many
    assert reply(g, "Ha [laugh], again.") == ["Ha, again."]                  # a repeat
    assert reply(g, "Ha [laugh], third time.") == ["Ha [laugh], third time."]  # a reply on
    assert reply(governor("rare"), "Ha [laugh] [sigh].") == ["Ha [laugh]."]


def test_only_a_quiet_sound_once_the_reply_is_about_death_or_crime():
    g = governor("lively")
    assert reply(g, "Two people died in the crash [sigh].", "It's grim [chuckle].") == \
        ["Two people died in the crash [sigh].", "It's grim."]
    assert reply(g, "[shush] Sorry, she passed away?") == ["Sorry, she passed away?"]
    assert reply(g, "That's a good one [laugh].") == ["That's a good one [laugh]."]


def test_a_breath_at_the_start_waits_for_the_second_sentence_a_laugh_does_not():
    lines = []
    g = governor("lively", log=lines.append)
    assert reply(g, "[breath] Right.", "Here are the headlines.") == \
        ["Right.", "[breath] Here are the headlines."]
    assert reply(g, "[clear throat] Okay.") == ["Okay."]
    g.new_reply()
    assert "dropped [clear throat] (one sentence)" in lines[-1]
    assert reply(g, "[laugh] That's funny.") == ["[laugh] That's funny."]


def test_now_and_then_a_filler_of_its_own_never_with_another_sound_or_bad_news():
    g = governor("lively", filler=True)
    assert reply(g, "It's seven.", "The bus is due.") == \
        ["It's seven.", "[clear throat] The bus is due."]
    assert reply(g, "Ha [laugh].", "Anyway.") == ["Ha [laugh].", "Anyway."]
    assert reply(g, "He was killed.", "Police are looking.") == \
        ["He was killed.", "Police are looking."]
    g = governor(filler=False)
    assert reply(g, "It's seven.", "The bus is due.") == ["It's seven.", "The bus is due."]
    assert sounds.RATES["rare"].filler == 0


def test_styles_and_invented_tags_never_reach_the_voice_a_bare_dropped_sound_is_empty():
    g = governor("lively")
    assert reply(g, "[whispering] A secret [yawn].") == ["A secret."]
    assert reply(g, "[Soft Sigh] I'm sorry.") == ["[sigh] I'm sorry."]        # a sigh
    assert reply(g, "[Big Yawn] Late.") == ["Late."]                          # no such sound
    assert reply(g, "Ha [laugh].", "[laugh]") == ["Ha [laugh].", ""]
    assert speech.without_sounds("[sarcastic] Wonderful.") == "Wonderful."


def test_the_logged_replies_are_counted(tmp_path):
    lines = []
    g = governor(log=lines.append)
    reply(g, "Ha [laugh], good [chuckle] one [sigh].")
    g.new_reply()
    log = tmp_path / "voice.log"
    log.write_text("".join(f"2026-10-21 10:00:0{i}.000 | INFO | mowca.pipeline:x:1 - {m}\n"
                           for i, m in enumerate([*lines, "sounds: none — 'It is seven.'"])))
    out = sounds.report(log)
    assert "2 replies, 1 with a sound (50%" in out
    assert "[laugh] llm: 1" in out and "dropped [sigh] (too many): 1" in out


def test_the_instruction_follows_the_rate_and_names_only_the_voices_sounds():
    note = speech.sounds_instruction(("laugh", "breath"), "normal")
    assert "[laugh], [breath]" in note and "at most two" in note and "gasp" not in note
    assert "at most one" in speech.sounds_instruction(("laugh",), "rare")
    assert options.SOUNDS_RATES == speech.SOUNDS_RATES == tuple(sounds.RATES)
    assert options._sounds_rate(" Lively ") == "lively"


def test_a_leading_clear_throat_is_no_copied_note():
    assert clock._REPLY_NOTE.match("[clear throat] Right, the news.") is None
    assert clock._REPLY_NOTE.match("[Calculated exactly 5 + 5] = 10")


def test_sounds_rate_comes_from_the_table_or_the_flag():
    tts = {"engine": "chatterbox", "base_url": "http://x/v1",
           "chatterbox": {"model": "chatterbox-turbo", "voices": {"en": "george"},
                          "sounds": ["laugh"]}}
    assert speech.speech_config({"language": "en"}, tts).voice("en")[0].sounds_rate == "normal"
    _, out = speech.apply_overrides({}, tts, sounds_rate="lively")
    assert speech.speech_config({"language": "en"}, out).voice("en")[0].sounds_rate == "lively"
    tts["chatterbox"]["sounds_rate"] = "wild"
    try:
        speech.speech_config({"language": "en"}, tts)
        raise AssertionError("accepted")
    except ValueError as e:
        assert "rare, normal, lively" in str(e)


def test_a_reply_begins_at_a_user_turn_an_llm_reply_or_a_rule_after_the_llm():
    import asyncio

    from pipecat.frames.frames import (
        LLMFullResponseStartFrame,
        TTSSpeakFrame,
        UserStartedSpeakingFrame,
    )
    from pipecat.tests.utils import run_test

    class Count(sounds.Governor):
        n = 0

        def new_reply(self, asked=""):
            Count.n += 1

    frames = [UserStartedSpeakingFrame(), LLMFullResponseStartFrame(), TTSSpeakFrame("a"),
              TTSSpeakFrame("b"), UserStartedSpeakingFrame(), TTSSpeakFrame("c")]
    asyncio.run(run_test(sounds.ReplyMarks(Count(ALL)), frames_to_send=frames))
    assert Count.n == 4       # the user, the LLM, the rule after it, the user; b and c go on


def test_a_sound_named_otherwise_is_the_one_the_voice_makes():
    g = governor("lively")
    assert reply(g, "Oh [heavy sigh], rain.") == ["Oh [sigh], rain."]
    assert reply(g, "Ha [laughs softly], yes.") == ["Ha [laugh], yes."]


def test_a_serious_question_makes_the_whole_reply_serious_from_its_first_word():
    g = governor("lively")
    g.new_reply()
    g.apply("Fine.")
    g.new_reply("A man was killed in a crash on the M50 last night.")
    assert g.apply("[shush] Sorry, which crash?") == "Sorry, which crash?"
    g.new_reply("Tell me a joke.")
    assert g.apply("[laugh] Okay.") == "[laugh] Okay."


def test_a_dropped_tag_leaves_no_stray_comma_and_shush_never_opens_a_reply():
    g = governor()
    reply(g, "Hmm [sigh], rain.")
    assert reply(g, "[laugh], darling, I'm a box.") == ["darling, I'm a box."]
    assert reply(g, "Ugh [cough], rain.") == ["Ugh [cough], rain."]
    assert reply(g, "Ha [laugh] , yes.") == ["Ha, yes."]
    g = governor("lively")
    assert reply(g, "[shush] Oh, not again.") == ["Oh, not again."]
    assert reply(g, "Keep it down [shush], the baby's asleep.") == \
        ["Keep it down [shush], the baby's asleep."]


def test_a_copied_voice_label_or_stamp_is_never_spoken():
    """"Good morning [voice: unknown]." was spoken aloud."""
    g = governor()
    assert reply(g, "Good morning [voice: unknown].") == ["Good morning."]
    assert speech.unlabelled("Hi [18:29, voice: Alex] there") == "Hi there"
    assert speech.unlabelled("a list [1] stays") == "a list [1] stays"
    import asyncio
    assert asyncio.run(speech.sound_filter(())("Morning [voice: Alex].", "sentence")) == "Morning."
