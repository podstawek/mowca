"""End-of-turn detector: [turn] -> Pipecat strategies."""

from __future__ import annotations

import pytest
from pipecat.turns.user_stop import (
    SpeechTimeoutUserTurnStopStrategy,
    TurnAnalyzerUserTurnStopStrategy,
)

from mowca import turns

SMART = {"detector": "smart_turn", "silence_s": 0.6, "max_silence_s": 3.0}


def test_smart_turn_is_the_default_with_its_safety_net():
    (stop,) = turns.user_turn_strategies(dict(SMART, max_silence_s=2.5)).stop
    assert isinstance(stop, TurnAnalyzerUserTurnStopStrategy)
    assert stop._turn_analyzer.params.stop_secs == 2.5
    assert "smart_turn v3.2" in turns.describe(SMART)


def test_silence_detector_uses_a_fixed_wait():
    turn = dict(SMART, detector="silence", silence_s=0.4)
    (stop,) = turns.user_turn_strategies(turn).stop
    assert isinstance(stop, SpeechTimeoutUserTurnStopStrategy)
    assert stop._user_speech_timeout == 0.4
    assert "stop_secs + 0.4 s" in turns.describe(turn)


def test_unknown_detector_names_the_flag():
    message = r"'silense' is not one of smart_turn, silence \(--turn-detector\)"
    with pytest.raises(ValueError, match=message):
        turns.check(dict(SMART, detector="silense"))
