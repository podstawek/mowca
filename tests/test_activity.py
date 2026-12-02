"""The status strip's logic (mowca/activity.py) — a fake clock steps through turns."""

from __future__ import annotations

from mowca import activity as a


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def wait(self, s, board=None):
        """Advance in small steps, ticking the board as the display loop does."""
        end = self.t + s
        while self.t < end:
            self.t = min(end, self.t + 0.05)
            if board:
                board.tick()


def bar(board, stage):
    """The colour of a stage's bar right now, sampled over a flash period: "flash",
    a colour (solid), "grey" or None (dark)."""
    seen = set()
    clock = board._clock
    start = clock.t
    for i in range(4):
        clock.t = start + i / (a.FLASH_HZ * 4)
        seen.add(board.strip()[a.SLOTS[stage][0]])
    clock.t = start
    if len(seen) > 1:
        return "flash"
    (colour,) = seen
    return "grey" if colour == a.GREY else colour


def board():
    clock = Clock()
    return a.StageBoard(clock), clock


def test_a_voice_turn_from_start_to_clear():
    b, clock = board()
    assert all(c is None for c in b.strip())               # no turn: dark
    b.vad_start()
    assert bar(b, "vad") == "flash" and bar(b, "stt") == "grey"   # a turn: all grey first
    clock.wait(1.0, b)
    b.vad_stop()
    assert bar(b, "stt") == "flash"
    clock.wait(0.4, b)
    assert bar(b, "vad") == a.COLOURS["vad"]                     # worked: stays on
    b.transcribed()
    b.begin("rules", mark=False)
    b.end("rules", used=True)
    b.llm_start()
    assert bar(b, "llm") == "flash"
    b.speaking(True)
    clock.wait(0.5, b)
    b.llm_end()
    clock.wait(1.0, b)
    assert b.turn.finished_at is None                            # still speaking
    b.speaking(False)
    clock.wait(0.6, b)
    assert b.turn.finished_at is not None
    assert bar(b, "done") == a.COLOURS["done"] and bar(b, "tts") == a.COLOURS["tts"]
    assert bar(b, "rules") == a.COLOURS["rules"]
    assert bar(b, "tools") == "grey" and bar(b, "dgx") == "grey"   # not used: grey
    clock.wait(2.1, b)
    assert b.turn is not None                                    # held 3 s, not 2
    clock.wait(1.0, b)
    assert b.turn is None and all(c is None for c in b.strip())  # cleared after 3 s


def test_a_text_turn_greys_vad_stt_tts():
    b, clock = board()
    b.llm_start()
    clock.wait(0.3, b)
    b.llm_end()
    clock.wait(0.6, b)
    assert b.turn.finished_at is not None
    assert [bar(b, s) for s in ("vad", "stt", "tts")] == ["grey"] * 3
    assert bar(b, "llm") == a.COLOURS["llm"]


def test_a_turn_dropped_on_the_way_still_finishes():
    """"Thank you very much." from 0.26 s of noise, dropped after STT with no
    LLM and nothing marking it answered, kept the turn open — the music never came back."""
    b, clock = board()
    b.vad_start()
    clock.wait(0.3, b)
    b.vad_stop()
    b.transcribed()
    b.begin("rules", mark=False)
    clock.wait(a.ORPHAN_S + 1, b)
    assert b.turn.finished_at is None                     # a rule still working: open
    b.end("rules")
    clock.wait(a.ORPHAN_S - 0.5, b)
    assert b.turn.finished_at is None                     # the LLM may yet start
    clock.wait(0.6, b)
    assert b.turn.finished_at is not None                 # nobody took it: done


def test_noise_clears_quietly():
    b, clock = board()
    b.vad_start()
    clock.wait(0.3, b)
    b.vad_stop()
    clock.wait(a.FALSE_START_S + 0.1, b)
    assert b.turn is None and all(c is None for c in b.strip())   # no greys, no green


def test_live_indicators_flash_between_turns():
    b, clock = board()
    b.begin("dgx")                                       # a Spark job, no turn at all
    assert b.turn is None and bar(b, "dgx") == "flash"
    assert bar(b, "llm") is None
    b.begin("outside")
    b.end("outside")
    assert bar(b, "outside") == "flash"                  # briefly, still visible
    clock.wait(a.PULSE_S + 0.1, b)
    assert bar(b, "outside") is None
    b.llm_start()                                        # a turn while the Spark works
    clock.wait(0.2, b)
    b.llm_end()
    clock.wait(0.6, b)
    assert bar(b, "dgx") == "flash"                      # still working, turn finished
    b.end("dgx")
    clock.wait(a.PULSE_S + 0.1, b)
    assert bar(b, "dgx") == a.COLOURS["dgx"]             # used in this turn: solid


def test_barge_in_starts_a_new_turn():
    b, clock = board()
    b.vad_start()
    b.vad_stop()
    b.transcribed()
    b.llm_start()
    b.begin("tools")
    b.end("tools")
    b.speaking(True)
    clock.wait(0.5, b)
    b.vad_start()                                        # the person talks over Mowca
    assert b.turn.used == {"vad"} and b.turn.finished_at is None


def test_the_tools_bar_has_two_halves():
    assert set(a.SLOTS["rules"]).isdisjoint(a.SLOTS["tools"])
    assert min(a.SLOTS["rules"]) == 24 and max(a.SLOTS["tools"]) == 30
    lit = {x for s in a.STAGES for x in a.SLOTS[s]}
    assert len(lit) == 55 and max(lit) == 62               # 1-px gaps between bars
