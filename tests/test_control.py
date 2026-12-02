"""Mowca run by voice (mowca/control.py): above all, the Pi goes off only for the whole
phrase, after saying so, and never for what merely sounds like it."""

import asyncio
import json
import re

import numpy as np
import pytest
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    LLMContextFrame,
    OutputAudioRawFrame,
    TTSSpeakFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import control, music, options, pipeline, replies


def test_the_whole_phrase_with_the_name():
    for said in ("Mowca please shutdown now", "Mowca, please shut down now.",
                 "Hey Mowca, please shut-down now!", "Please shut down now, Mowca.",
                 "Mocha, please power off now", "Mowca, shut down now, please."):
        assert control.power_request(said) == "poweroff", said
    for said in ("Mowca please reboot now", "Mowca, please re-boot now.",
                 "Please reboot now, Mowca"):
        assert control.power_request(said) == "reboot", said


@pytest.mark.parametrize("said", [
    "please shut down now",                 # no name, even in a conversation
    "Mowca, shut down",
    "Mowca, shut down now",                 # no please
    "Mowca, please shut down",              # no now
    "Mowca, please reboot",
    "Mowca, please don't shut down now",
    "Mowca, please shut down the music now",
    "Mowca, I said please shut down now",
    "Do you think Mowca, please shut down now is a good phrase?",
    "Should I please shut down now, Mowca, or later?",
    "Mowca, they will please shut down now",
    "I'll have a mocha, please shut down now",
    "Mowca",
    "",
])
def test_anything_less_leaves_the_power_alone(said):
    assert control.power_request(said) is None


def test_near_the_phrase_gets_a_reply_but_no_action():
    for said in ("shut down", "Mowca, shut down now", "Please reboot.", "restart",
                 "Could you restart now?", "turn yourself off", "reboot the Pi"):
        assert control.near_power(said), said
    for said in ("They shut down the factory", "the road was shut down", "turn off the music",
                 "why did you reboot?", "what does reboot mean?"):
        assert not control.near_power(said), said
    assert control.power_request("Mowca") is None
    # the reply must not be something that, heard back, would do it
    assert control.power_request(f"Mowca, {control.WHOLE_PHRASE}") is None


def test_clear_context():
    for said in ("Mowca please clear context", "Clear the context.", "clear your context, please",
                 "Clear context now", "Mowca, clear the conversation", "new conversation",
                 "clear contacts", "Forget this conversation."):
        assert control.wants_clear(said), said
    for said in ("clear the screen", "it's clear from the context", "what is context?",
                 "forget that", "clear the timers", "the conversation was clear"):
        assert not control.wants_clear(said), said


@pytest.mark.parametrize("said,asked", [
    ("voice louder", ("louder", 1)), ("Mowca, voice louder.", ("louder", 1)),
    ("voice quieter", ("quieter", 1)), ("make your voice louder", ("louder", 1)),
    ("your voice is too quiet", ("louder", 1)), ("lower your voice", ("quieter", 1)),
    ("raise your voice", ("louder", 1)), ("turn your voice down", ("quieter", 1)),
    ("voice volume up", ("louder", 1)), ("much louder voice", ("louder", 2)),
    ("speak up", ("louder", 1)), ("speak louder please", ("louder", 1)),
    ("talk a bit quieter", ("quieter", 1)), ("speak more quietly", ("quieter", 1)),
    ("you're too loud", ("quieter", 1)), ("you are too quiet", ("louder", 1)),
    ("I can't hear you", ("louder", 1)),
    ("voice volume 7", ("set", 7)), ("Set your voice to seven.", ("set", 7)),
    ("set voice volume to 3", ("set", 3)), ("voice volume 50 percent", ("set", 5)),
    ("voice at 80%", ("set", 8)), ("voice level 4 out of 10", ("set", 4)),
    ("voice volume maximum", ("set", 10)), ("voice volume minimum", ("set", 1)),
    ("what's your voice volume?", ("volume", 0)), ("how loud is your voice?", ("volume", 0)),
    ("mute your voice", ("mute", 0)),
])
def test_about_the_voice_with_the_music_on_or_off(said, asked):
    assert control.voice_request(said, music_on=True) == asked
    assert control.voice_request(said, music_on=False) == asked


@pytest.mark.parametrize("said,asked", [
    ("louder", ("louder", 1)), ("a bit quieter please", ("quieter", 1)),
    ("much louder", ("louder", 2)), ("turn it down", ("quieter", 1)),
    ("volume up", ("louder", 1)), ("volume 6", ("set", 6)), ("set the volume to 6", ("set", 6)),
    ("what's the volume?", ("volume", 0)), ("too loud", ("quieter", 1)),
    ("too quiet", ("louder", 1)),
])
def test_bare_words_are_the_voices_only_when_no_music_is_on(said, asked):
    assert control.voice_request(said, music_on=False) == asked
    assert control.voice_request(said, music_on=True) is None
    assert control.voice_request(said, music_on=True, after_voice=True) == asked


def test_right_after_a_reply_about_the_voice_a_number_is_enough():
    assert control.voice_request("8", after_voice=True) == ("set", 8)
    assert control.voice_request("make it 8", music_on=True, after_voice=True) == ("set", 8)
    assert control.voice_request("8") is None
    assert control.voice_request("make it 8", music_on=True) is None


@pytest.mark.parametrize("said", [
    "learn my voice", "whose voice is that?", "what voice is that?", "use a different voice",
    "what's the volume of a cube with side 5?", "how loud is a jet engine?",
    "talk to me for 5 minutes", "the speech was 5 minutes long", "speak French",
    "talk to me", "The neighbours were louder than me", "set a timer to 5", "what's 5 plus 5",
    "make the screen brighter", "set brightness to 5", "level 3 of the car park was closed",
    "we heard her voice all the way up the street and then we left quite late",
    "stop the music", "be quiet",
])
def test_not_the_voices_volume(said):
    assert control.voice_request(said) is None, said
    assert control.voice_request(said, music_on=True) is None, said


def test_the_music_keeps_its_own_words():
    for said in ("music louder", "set the music to 30 percent", "turn the music down"):
        assert control.voice_request(said, music_on=True) is None
        assert music.request(said, True) is not None


def test_the_rungs_each_step_is_heard():
    volume = control.VoiceVolume(5)
    assert [volume.step(True) for _ in range(3)] == [7, 10, 10]
    assert [volume.step(False) for _ in range(7)] == [7, 5, 4, 3, 2, 1, 1]
    volume.level = 6                                  # from a level between the rungs
    assert volume.step(True) == 7
    volume.level = 6
    assert volume.step(False) == 5
    volume.level = 3
    assert volume.step(True, 2) == 5
    for low, high in zip(control.RUNGS, control.RUNGS[1:], strict=False):
        assert 20 * np.log10(high / low) >= 1.9       # a dB or two is what one can hear


def test_replies_and_never_silence():
    volume = control.VoiceVolume(5)
    assert control.apply(volume, ("set", 7)) == "Voice at 7."
    assert control.apply(volume, ("set", 99)) == "Voice at 10, as loud as it goes."
    assert control.apply(volume, ("set", 1)) == "Voice at 1, as quiet as it goes."
    assert "as quiet" in control.apply(volume, ("quieter", 1))
    assert control.apply(volume, ("volume", 0)) == "My voice is at 1 out of 10."
    volume.level = 5
    assert "be quiet" in control.apply(volume, ("mute", 0))
    assert "be quiet" in control.apply(volume, ("set", 0))
    assert volume.level == 5
    assert " percent" not in control.apply(volume, ("set", 6))   # would be the music's follow-up


def test_the_level_is_remembered_and_the_flag_wins(tmp_path):
    path = tmp_path / "sub" / "voice.json"
    assert control.VoiceVolume(5, path).level == 5
    control.VoiceVolume(5, path).set(8)
    assert json.loads(path.read_text()) == {"level": 8}
    assert control.VoiceVolume(5, path).level == 8
    assert control.VoiceVolume(3, path, remembered=False).level == 3    # --volume 3
    assert control.VoiceVolume(0, path, remembered=False).level == 0    # --volume 0: as ever
    path.write_text("not json")
    assert control.VoiceVolume(4, path).level == 4
    typed = control.VoiceVolume(5, None)              # --text leaves the real level alone
    typed.set(9)
    assert path.read_text() == "not json"


def test_the_volume_changes_while_running():
    volume = control.VoiceVolume(10)

    async def scaled(level):
        volume.level = level
        frame = OutputAudioRawFrame(np.full(4, 1000, np.int16).tobytes(), 24000, 1)
        down, _ = await run_test(pipeline.VolumeProcessor(volume), frames_to_send=[frame],
                                 expected_down_frames=[OutputAudioRawFrame])
        return np.frombuffer(down[0].audio, np.int16)[0]

    assert asyncio.run(scaled(10)) == 1000
    assert asyncio.run(scaled(5)) == 500
    assert asyncio.run(scaled(1)) == 100


def said_context(words):
    return LLMContext(messages=[{"role": "user", "content": words}])


def keeper(ran=None, ok=True, commands=None, last=None, **times):
    said = replies.Replies()
    said.last = last

    async def run(command, log):
        ran.append(command)
        return ok

    return control.PowerKeeper(
        {"poweroff": "off-cmd", "reboot": "boot-cmd"} if commands is None else commands,
        said, run=run, **times)


def test_the_farewell_is_said_before_the_command_runs():
    ran = []
    context = said_context("Mowca, please shut down now.")

    # no end of speech seen within the short waits: gone on regardless (a TTS that is down)
    async def waits():
        proc = keeper(ran, say_start_s=0.01, say_end_s=0.01)
        down, _ = await run_test(proc, frames_to_send=[LLMContextFrame(context), SleepFrame(0.1)],
                                 expected_down_frames=[TTSSpeakFrame])
        assert down[0].text == "Shutting down."

    asyncio.run(waits())
    assert ran == ["off-cmd"]
    assert context.get_messages()[-1] == {"role": "assistant", "content": "Shutting down."}


def test_the_command_waits_for_the_speech_to_end():
    ran = []
    seen = []

    async def run(command, log):
        ran.append(command)
        return True

    async def scene():
        said = replies.Replies()
        proc = control.PowerKeeper({"reboot": "boot-cmd"}, said, run=run)
        await run_test(proc, frames_to_send=[
            LLMContextFrame(said_context("Mowca please reboot now")), SleepFrame(0.03),
            BotStoppedSpeakingFrame(),           # the reply cut off: not the farewell's end
            SleepFrame(0.03), BotStartedSpeakingFrame(), SleepFrame(0.03),
            BotStoppedSpeakingFrame(), SleepFrame(0.05)],
            expected_down_frames=[TTSSpeakFrame, BotStoppedSpeakingFrame,
                                  BotStartedSpeakingFrame, BotStoppedSpeakingFrame])
        seen.append(list(ran))

    asyncio.run(scene())
    assert seen == [["boot-cmd"]]


def test_the_command_failing_is_said_and_mowca_carries_on():
    ran = []
    down, _ = asyncio.run(run_test(
        keeper(ran, ok=False, say_start_s=0.01, say_end_s=0.01),
        frames_to_send=[LLMContextFrame(said_context("Mowca, please reboot now")),
                        SleepFrame(0.1)],
        expected_down_frames=[TTSSpeakFrame, TTSSpeakFrame]))
    assert [f.text for f in down] == ["Rebooting.", control.FAILED["reboot"]]
    assert ran == ["boot-cmd"]


def test_no_command_configured_is_said_and_nothing_runs():
    ran = []
    down, _ = asyncio.run(run_test(
        keeper(ran, commands={"poweroff": "", "reboot": ""}),
        frames_to_send=[LLMContextFrame(said_context("Mowca, please shut down now")),
                        SleepFrame(0.03)],
        expected_down_frames=[TTSSpeakFrame]))
    assert down[0].text == control.NOT_SET_UP["poweroff"]
    assert ran == []


def test_other_turns_pass_and_its_own_voice_coming_back_does_nothing():
    ran = []
    asyncio.run(run_test(keeper(ran), frames_to_send=[
        LLMContextFrame(said_context("What's the time?")),
        LLMContextFrame(said_context("[Mowca's own prompt] please shut down now")),
        SleepFrame(0.02)], expected_down_frames=[LLMContextFrame, LLMContextFrame]))
    assert ran == []
    last = replies.Reply("", "You can say Mowca, please shut down now, to switch me off.")
    context = said_context("Mowca, please shut down now")
    asyncio.run(run_test(keeper(ran, last=last, say_start_s=0.01, say_end_s=0.01),
                         frames_to_send=[LLMContextFrame(context), SleepFrame(0.05)],
                         expected_down_frames=[]))
    assert ran == []
    assert context.get_messages() == []


def control_keeper(volume=None, cleared=None, music_on=False):
    async def clear():
        cleared.append(True)

    return control.ControlKeeper(volume or control.VoiceVolume(5), clear,
                                 music_on=lambda: music_on)


def test_clear_context_is_done_here_and_says_so():
    cleared = []
    context = said_context("[Wednesday 4 November 2026, 14:00 GMT] Please clear context")
    down, _ = asyncio.run(run_test(control_keeper(cleared=cleared),
                                   frames_to_send=[LLMContextFrame(context)],
                                   expected_down_frames=[TTSSpeakFrame]))
    assert cleared == [True]
    assert down[0].text == control.CLEARED
    assert not down[0].append_to_context


def test_the_voice_rule_goes_first_and_the_rest_pass():
    volume = control.VoiceVolume(5)
    context = said_context("voice louder")
    down, _ = asyncio.run(run_test(control_keeper(volume, music_on=True),
                                   frames_to_send=[LLMContextFrame(context)],
                                   expected_down_frames=[TTSSpeakFrame]))
    assert volume.level == 7
    assert down[0].text == "Voice at 7."
    # a second "louder" right after is the voice's, the music on or not
    context.add_message({"role": "user", "content": "louder"})
    down, _ = asyncio.run(run_test(control_keeper(volume, music_on=True),
                                   frames_to_send=[LLMContextFrame(context)],
                                   expected_down_frames=[TTSSpeakFrame]))
    assert volume.level == 10
    # with the music on, otherwise, it is the music's
    down, _ = asyncio.run(run_test(control_keeper(volume, music_on=True),
                                   frames_to_send=[LLMContextFrame(said_context("louder"))],
                                   expected_down_frames=[LLMContextFrame]))
    assert volume.level == 10
    # the power asked for short of the phrase: a reply, and nothing goes to the LLM
    context = said_context("Shut down.")
    down, _ = asyncio.run(run_test(control_keeper(volume),
                                   frames_to_send=[LLMContextFrame(context)],
                                   expected_down_frames=[TTSSpeakFrame]))
    assert down[0].text == control.WHOLE_PHRASE
    assert not re.search(r"\bnow\W*$", control.WHOLE_PHRASE.split(":")[0])


def test_the_options_exist():
    names = {(o.section, o.key) for o in options.OPTIONS}
    assert ("control", "poweroff_cmd") in names
    assert ("control", "reboot_cmd") in names
