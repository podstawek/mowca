"""Barge-in (mowca/bargein.py): the gate's hold, and the per-reply measurement."""

from __future__ import annotations

import asyncio
import struct

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InputAudioRawFrame,
    InterruptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection

from mowca import bargein


def gate(hold_s=0.3):
    now = [0.0]
    g = bargein.Gate(1000, hold_s, clock=lambda: now[0])
    return g, now


def speak(g, now, levels, step=0.02):
    passed = []
    for level in levels:
        passed.append(g.admit(level))
        now[0] += step
    return passed


def test_while_silent_everything_goes_through():
    g, now = gate()
    assert speak(g, now, [10, 5000, 300]) == [True, True, True]


def test_a_loud_frame_holds_the_gate_open_for_the_word():
    """"Enough" is loud at the start and quiet after: frame by frame, most of it was
    dropped; held, all of it goes through."""
    g, now = gate()
    g.start()
    word = [1500, 800, 600, 900, 700, 400, 300, 200, 200, 200, 200, 200, 200, 200, 200,
            200, 200, 200]                       # 0.36 s: loud, then under the threshold
    passed = speak(g, now, word)
    assert passed[:15] == [True] * 15            # the first frame + 0.3 s held
    assert not any(passed[16:])                  # the hold ends: echo stays out
    frame_by_frame, now2 = gate(hold_s=0)
    frame_by_frame.start()
    assert sum(speak(frame_by_frame, now2, word)) == 1


def test_the_reply_is_measured_for_the_log():
    g, now = gate()
    g.start()
    speak(g, now, [300] * 200)                   # 4 s of echo
    now[0] += 0.0
    speak(g, now, [2500, 900, 800])              # a voice comes in
    now[0] += 0.4
    g.interrupted()
    line = g.stop()
    assert line.startswith("barge-in: 4.5 s spoken, interrupted 0.46 s after the first loud")
    assert "p50 300" in line and "max 2500" in line and "(threshold 1000)" in line
    assert "203 frames: 1 loud, 0 steady, 2 held, 200 dropped" in line
    g.start()
    speak(g, now, [100] * 3)
    assert g.stop() is None                       # a blip is not worth a line


def test_the_processor_drops_held_frames_and_logs(monkeypatch):
    from mowca.pipeline import MicGateProcessor

    lines, pushed = [], []
    gate_proc = MicGateProcessor(1000, 300, log=lines.append)

    async def push(frame, direction=FrameDirection.DOWNSTREAM):
        pushed.append(frame)

    monkeypatch.setattr(gate_proc, "push_frame", push)

    def frame(level):
        return InputAudioRawFrame(audio=struct.pack("320h", *([level] * 320)),
                                  sample_rate=16000, num_channels=1)

    async def run():
        down = FrameDirection.DOWNSTREAM
        await gate_proc.process_frame(BotStartedSpeakingFrame(), down)
        for level in [200] * 20 + [3000] + [200] * 5:
            await gate_proc.process_frame(frame(level), down)
        await gate_proc.process_frame(InterruptionFrame(), FrameDirection.UPSTREAM)
        await gate_proc.process_frame(BotStoppedSpeakingFrame(), down)

    asyncio.run(run())
    audio = [f for f in pushed if isinstance(f, InputAudioRawFrame)]
    assert len(audio) == 21                      # 15 before it, the loud frame, 5 after
    assert [round(f.audio[0] + 256 * f.audio[1]) for f in audio[14:16]] == [200, 3000]
    assert lines and "1 loud, 0 steady, 5 held, 20 dropped" in lines[0]


def test_a_steady_voice_under_the_threshold_gets_through():
    """volume 8: spoken over twice, p90 1,933 and 1,146 against the echo's
    110-380, one frame over 3,000 — not interrupted. A voice steadily over 1,500 opens
    the gate; the echo's lone frames over it do not."""
    now = [0.0]
    g = bargein.Gate(3000, 0.3, clock=lambda: now[0], steady_rms=1500, steady_frames=5)
    g.start()
    echo = [200, 1700, 300, 250, 2100, 400, 300, 900, 200, 300, 250, 200, 1200, 300] * 4
    assert not any(speak(g, now, echo))            # 2-3 frames over 1,500 in 300 ms
    voice = [1200, 1800, 1600, 900, 2000, 1700, 1100, 2200, 1900, 800, 1600]
    passed = speak(g, now, voice)
    assert passed.index(True) == 7                 # the 5th frame over 1,500 in 300 ms
    assert all(passed[7:]) and g.opened is False   # opened once, then held
    line = g.stop()
    assert "0 loud, 4 steady" in line and "densest 300 ms: 7 frame(s) over 1500" in line
    peaks_only = bargein.Gate(3000, 0.3, clock=lambda: now[0])
    peaks_only.start()
    assert not any(speak(peaks_only, now, voice))  # as before: nothing got through


def test_the_voice_between_replies_is_measured_too():
    """To compare: how loud a voice is when Mowca is quiet, and what gets through while
    it speaks (the XVF3800 turns the room down during playback)."""
    g, now = gate()
    speak(g, now, [20] * 50 + [2400] * 40 + [20] * 10)     # a question, between replies
    g.start()
    speak(g, now, [30] * 100)
    line = g.stop()
    assert line.endswith("; a voice before it: p50 2400, p90 2400")


def test_a_reply_cut_by_stopping_the_loop_is_still_logged(monkeypatch):
    from pipecat.frames.frames import CancelFrame

    from mowca.pipeline import MicGateProcessor

    lines = []
    proc = MicGateProcessor(500, 300, log=lines.append)

    async def push(frame, direction=FrameDirection.DOWNSTREAM):
        pass

    monkeypatch.setattr(proc, "push_frame", push)

    async def run():
        down = FrameDirection.DOWNSTREAM
        await proc.process_frame(BotStartedSpeakingFrame(), down)
        for _ in range(20):
            await proc.process_frame(InputAudioRawFrame(audio=struct.pack("320h", *([25] * 320)),
                                                        sample_rate=16000, num_channels=1), down)
        await proc.process_frame(CancelFrame(), down)

    asyncio.run(run())
    assert lines and lines[0].endswith("(the voice loop stopped)")


def test_an_echo_close_to_the_threshold_is_flagged():
    g, now = gate()
    g.start()
    speak(g, now, [300] * 50 + [900] + [300] * 50)          # 900 of 1000, nobody spoke
    line = g.stop()
    assert "not interrupted — the loudest frame reached 90% of the threshold" in line
    g.start()
    speak(g, now, [300] * 60)
    assert "reached" not in g.stop()


def test_the_speaker_running_dry_is_noticed(monkeypatch):
    """a 9.9 ms output buffer ran dry when the loop was late — pops from
    clean audio. A dry device (all of it free before a write) is counted in speech only."""
    from mowca import pipeline, playback

    class Stream:
        def __init__(self):
            self.free, self.written = 0, []

        def get_write_available(self):
            return self.free

        def write(self, audio):
            self.written.append(audio)

    out = pipeline._RoomyOutput.__new__(pipeline._RoomyOutput)
    out._out_stream, out._period = Stream(), 960
    out._dry, out._dry_said, out._wrote = 0, 0.0, False
    out._watch = playback.Watch(48000, log=lambda m: None, warn=lambda m: None)
    warned = []
    monkeypatch.setattr(pipeline.logger, "warning", warned.append)
    monkeypatch.setattr(pipeline.time, "monotonic", lambda: 5.0)
    speech, silence = b"\x01\x02" * 1920, b"\0" * 3840
    out._out_stream.free = 1920
    out._write(speech)                        # the first write: empty, not dry
    out._write(silence)                       # dry in silence: unheard
    assert out._dry == 0
    out._write(speech)
    out._out_stream.free = 0
    out._write(speech)                        # full: in time
    assert out._dry == 1 and warned == []     # logged at most every DRY_LOG_S
    monkeypatch.setattr(pipeline.time, "monotonic", lambda: 20.0)
    out._out_stream.free = 1920
    out._write(speech)
    assert warned and "ran dry 2 time(s)" in warned[0] and out._dry == 0
    assert len(out._out_stream.written) == 5
