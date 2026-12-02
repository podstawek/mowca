"""When has the person finished speaking? The end-of-turn detector, from [turn].

Silero VAD spots a pause of `[vad] stop_secs` (0.2 s); then:

- smart_turn (default): Smart Turn v3.2 (Pipecat's bundled local model) looks
  at up to 8 s of audio — intonation and rhythm, not words — and says
  COMPLETE (the turn ends) or INCOMPLETE (keep listening, ask again at the
  next pause). If it keeps saying INCOMPLETE, `max_silence_s` of silence ends
  the turn anyway.
- silence: a fixed wait of `silence_s` after the VAD
  pause ends the turn, finished sentence or not (total pause: stop_secs +
  silence_s).

Switchable so the two can be compared on the same sentences
(timers in TIME_COUNTERS.md).
"""

from __future__ import annotations

from collections.abc import Mapping

DETECTORS = ("smart_turn", "silence")


def describe(turn: Mapping) -> str:
    if turn["detector"] == "silence":
        return f"silence (a pause of stop_secs + {turn['silence_s']:g} s ends the turn)"
    return (f"smart_turn v3.2 (asked at each pause; {turn['max_silence_s']:g} s of silence "
            "always ends it)")


def check(turn: Mapping) -> None:
    if turn["detector"] not in DETECTORS:
        raise ValueError(f"[turn] detector: {turn['detector']!r} is not one of "
                         f"{', '.join(DETECTORS)} (--turn-detector)")


def user_turn_strategies(turn: Mapping):
    """[turn] -> Pipecat UserTurnStrategies (start: Pipecat's default VAD strategies)."""
    from pipecat.turns.user_stop import (
        SpeechTimeoutUserTurnStopStrategy,
        TurnAnalyzerUserTurnStopStrategy,
    )
    from pipecat.turns.user_turn_strategies import UserTurnStrategies

    detector = turn["detector"]
    if detector == "silence":
        stop = SpeechTimeoutUserTurnStopStrategy(user_speech_timeout=float(turn["silence_s"]))
    elif detector == "smart_turn":
        from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
        from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3

        analyzer = LocalSmartTurnAnalyzerV3(
            params=SmartTurnParams(stop_secs=float(turn["max_silence_s"])))
        stop = TurnAnalyzerUserTurnStopStrategy(turn_analyzer=analyzer)
    else:
        check(turn)  # raises
    return UserTurnStrategies(stop=[stop])
