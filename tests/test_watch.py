"""Watching Mowca work from its log (mowca/watch.py)."""

from __future__ import annotations

import os
import threading
from datetime import datetime

import pytest

from mowca import watch
from mowca.activity import COLOURS


def line(t: str, src: str, msg: str, level: str = "DEBUG") -> str:
    return f"2026-11-27 {t} | {level:<8} | {src} - {msg}\n"


PIPE = "pipecat.processors.aggregators.llm_response_universal:_on_user_turn_started:1318"
STT = "pipecat.services.whisper.base_stt:run_stt:287"
MET = "pipecat.processors.metrics.frame_processor_metrics:stop_ttfb_metrics:175"
LLM = "pipecat.services.openai.base_llm:get_chat_completions:324"
TTS = "pipecat.services.tts_service:_push_tts_frames:1309"
OUT = "pipecat.transports.base_output:_bot_started_speaking:712"

CONTEXT = ("[{'role': 'user', 'content': \"[16:03, voice: unknown] How much? In kilograms would "
           "that weigh.\\n[This asks for an exact figure: call the convert_units tool first.]\"}]")
TOOL_CONTEXT = ("[{'role': 'user', 'content': 'x'}, {'role': 'tool', 'content': "
                "'{\"error\": \"cannot convert\"}', 'tool_call_id': 'a'}]")

TURN = [
    line("16:03:28.647", PIPE, "LLMUserAggregator#0: User started speaking (strategy: "
                               "VADUserTurnStartStrategy#0)"),
    line("16:03:31.021", STT, "Transcription: [In kilograms would that weigh.]"),
    line("16:03:31.022", MET, "OpenAISTTService#0 TTFB: 0.405s"),
    line("16:03:31.077", PIPE, "LLMUserAggregator#0: User stopped speaking (strategy: "
                               "TurnAnalyzerUserTurnStopStrategy#0)"),
    line("16:03:31.080", "mowca.address:process_frame:358", "address: for Mowca — in the "
         "conversation (2 s after it spoke): 'How much? In kilograms would that weigh.'"),
    line("16:03:31.083", "mowca.voices:who:655", "voices: unknown (Alex 0.39, Sam 0.02)",
         "INFO"),
    line("16:03:31.099", "mowca.inject:_timed:118", "rules: CurrencyInjector 0.2 ms"),
    line("16:03:31.101", "mowca.calc:note:1784", "calc: no rule — the LLM told to call "
         "convert_units or calculate", "INFO"),
    line("16:03:31.101", "mowca.inject:_timed:118", "rules: CalcInjector 1.0 ms (answered)"),
    line("16:03:31.121", LLM, f"OpenAILLMService#0: Generating chat from context {CONTEXT}"),
    line("16:03:31.212", MET, "OpenAILLMService#0 TTFB: 0.091s"),
    line("16:03:31.433", "mowca.tools:handler:268", "tools: convert_units(value=1, "
         "from_unit='liter', to_unit='kilograms') -> {'error': 'cannot convert'}", "INFO"),
    line("16:03:31.462", LLM, f"OpenAILLMService#0: Generating chat from context {TOOL_CONTEXT}"),
    line("16:03:31.627", TTS, "OpenAITTSService#0: Generating TTS [Cannot convert liters to "
                              "kilograms.]"),
    line("16:03:31.887", "pipecat.processors.metrics.frame_processor_metrics:process_ttfa_"
                         "metrics:228", "OpenAITTSService#0 TTFA: 0.400s (0.141s leading)"),
    line("16:03:31.895", OUT, "Bot started speaking"),
    line("16:03:35.817", OUT, "Bot stopped speaking"),
    line("16:03:35.838", "mowca.pipeline:process_frame:309", "barge-in: 3.9 s spoken, "
         "interrupted 0.08 s after the first loud frame", "INFO"),
]


def render(lines, verbose=False, colour=False, width=110, background=True) -> str:
    out: list[str] = []
    watch.run(lines, watch.Printer(watch.Ink(colour), width=width, write=out.append),
              watch.Reader(verbose=verbose, background=background))
    return "".join(out)


def test_a_turn_from_the_voice_heard_to_the_reply():
    text = render(TURN)
    order = ["━━ Friday 27 November 2026 ━━", "── 16:03:28", "HEAR   ● a voice",
             "STT    ◀ “In kilograms would that weigh.”", "transcribed in 0.41 s",
             "ADDR   ✔ for Mowca — in the conversation (2 s after it spoke)\n",
             "VOICE    unknown (Alex 0.39", "RULE   ✚ calc: no rule",
             "RULES  ∑ 2 rules in 1.2 ms · added: Calc (1.0 ms)",
             "LLM    ▶ “How much? In kilograms would that weigh.”",
             "+ [This asks for an exact figure", "first token 0.09 s",
             "TOOL   ⚙ convert_units(value=1, from_unit='liter', to_unit='kilograms')",
             "↳ {'error': 'cannot convert'}", "again, with the tool's result",
             "TTS    ♪ “Cannot convert liters to kilograms.”", "first audio 0.40 s",
             "SPEAK  ▶ speaking — 0.82 s after the person stopped",
             "DONE   ✓ 3.9 s spoken — talked over"]
    at = 0
    for piece in order:
        found = text.find(piece, at)
        assert found >= 0, f"{piece!r} not after {text[at - 80:at]!r}"
        at = found
    assert text.count("cannot convert") == 1                # the result once, under TOOL


def test_overheard_talk_is_one_dim_line():
    lines = [
        line("12:57:08.100", PIPE, "User started speaking (strategy: VADUserTurnStartStrategy#0)"),
        line("12:57:09.000", STT, "Transcription: [Why?]"),
        line("12:57:09.001", MET, "OpenAISTTService#0 TTFB: 0.400s"),
        line("12:57:09.010", "mowca.address:process_frame:358",
             "address: keeping quiet — heard 'In the top. Why?'"),
        line("12:57:09.012", "mowca.voices:who:655", "voices: Alex (Alex 0.6)", "INFO"),
    ]
    text = render(lines)
    assert "ADDR   ◌ overheard “Why?” — keeping quiet\n" in text
    assert "HEAR" not in text and "VOICE" not in text and "──" not in text.split("━━")[-1]
    assert "HEAR" in render(lines, verbose=True)


def test_a_hush_is_a_turn_of_its_own():
    lines = [
        line("12:57:40.000", STT, "Transcription: [Mowca don't speak.]"),
        line("12:57:40.010", "mowca.address:process_frame:358", 'address: told to keep quiet — '
             '"Mowca don\'t speak."; answering nothing until called by name'),
        line("12:57:41.000", TTS, "OpenAITTSService#0: Generating TTS [Okay.]"),
    ]
    text = render(lines)
    assert "ADDR   ✔ told to keep quiet" in text and "TTS    ♪ “Okay.”" in text


def test_routine_work_between_turns_only_with_verbose_but_the_internet_always():
    lines = [line("16:35:58.000", "mowca.external:_get:231",
                  "external: corkbeo.news 200 in 116 ms (29 KB)", "INFO"),
             line("16:35:59.000", "mowca.deep:start:100", "deep: #3 sent to the Spark — why?",
                  "INFO"),
             line("16:36:00.000", "mowca.pipeline:x:1", "something odd", "WARNING")]
    text = render(lines)
    assert "NET    ⇅ external: corkbeo.news 200" in text   # it lit the red bar
    assert "corkbeo" not in render(lines, background=False)
    assert "SPARK  ◆ deep: #3 sent to the Spark" in text and "WARN   ⚠ something odd" in text
    assert "NET    ⇅ external: corkbeo.news" in render(lines, verbose=True)


def test_colours_are_the_strips():
    text = render(TURN, colour=True)
    for stage, label in (("stt", "STT"), ("llm", "LLM"), ("tts", "TTS"), ("done", "DONE")):
        r, g, b = COLOURS[stage]
        assert f"38;2;{r};{g};{b}m{label}" in text
    assert "\x1b[3m“In kilograms would that weigh.”" in text   # what was said: italics
    assert "\x1b[" not in render(TURN)                          # plain without colour


def test_since():
    now = datetime(2026, 11, 27, 17, 0)
    assert watch._since("10m", now) == datetime(2026, 11, 27, 16, 50)
    assert watch._since("16:05", now) == datetime(2026, 11, 27, 16, 5)
    assert watch._since(None, now) is None
    with pytest.raises(ValueError):
        watch._since("yesterday", now)


def test_history_and_following_a_rotated_log(tmp_path):
    log = tmp_path / "voice.log"
    log.write_text("".join(TURN[:2]))
    got = list(watch.history(log, datetime(2026, 11, 27, 16, 3, 30)))
    assert got == TURN[1:2]                                 # from the time asked

    lines, done = [], threading.Event()

    def reader():
        for got_line in watch.follow(log, start_at_end=True, poll_s=0.01,
                                     stop=lambda: len(lines) >= 2):
            lines.append(got_line)
        done.set()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    import time
    time.sleep(0.1)
    with log.open("a") as f:
        f.write(TURN[2])
    time.sleep(0.1)
    os.rename(log, tmp_path / "voice.2026-11-27.log")       # loguru's rotation
    log.write_text(TURN[3])
    assert done.wait(3)
    assert lines == [TURN[2], TURN[3]]


def test_noise_is_one_line_and_mowcas_own_prompt_a_block_of_its_own():
    greeting = ("[{'role': 'user', 'content': '[Your sensor has just noticed someone near you "
                "after a quiet spell.]'}]")
    lines = [
        line("09:50:57.000", PIPE, "User started speaking (strategy: VADUserTurnStartStrategy#0)"),
        line("09:50:58.000", STT, "Transcription: [Thank you.]"),
        line("09:50:59.000", LLM, f"OpenAILLMService#0: Generating chat from context {greeting}"),
        line("09:50:59.500", "mowca.replies:process_frame:286",
             "replies: 'Thank you.' dropped — Whisper's word for a noise from 0.31 s", "INFO"),
        line("09:51:00.000", TTS, "OpenAITTSService#0: Generating TTS [Coffee, finally?]"),
        line("09:51:00.100", OUT, "Bot started speaking"),
    ]
    text = render(lines)
    assert "STT    ✘ 'Thank you.' dropped — Whisper's word for a noise" in text
    assert "HEAR" not in text and "◀" not in text
    assert "LLM    ▶ Mowca's own prompt: Your sensor has just noticed someone" in text
    assert text.index("── 09:50:59") < text.index("Mowca's own prompt")
    assert "SPEAK  ▶ speaking\n" in text                   # not timed from the noise


def test_every_fetch_that_lights_the_red_bar_is_shown():
    """the Spark's two web searches at 13:07:57 and the 13:08:28 refreshes lit
    the strip's red bar, and the watcher showed none of them."""
    ext, web = "mowca.external:_get:231", "mowca.web:search_web:314"
    lines = [
        line("13:07:57.727", ext, "external: duckduckgo.html 200 in 615 ms (28 KB)", "INFO"),
        line("13:07:57.727", web, "web: search 'Cork airport routes 2026' -> 6 result(s) "
                                  "(615 ms)", "INFO"),
        line("13:08:28.282", ext, "external: wikipedia.in_the_news 200 in 228 ms (2 KB)", "INFO"),
        line("13:08:28.284", ext, "external: wikipedia.current_events 200 in 230 ms (9 KB)",
             "INFO"),
        line("13:08:28.293", ext, "external: wikipedia.current_events 200 in 239 ms (2 KB)",
             "INFO"),
        line("13:08:28.348", "mowca.headlines:_fetch:138", "headlines: Wikipedia: 33 "
                                                           "headline(s)", "INFO"),
        line("13:08:30.000", ext, "external: kiwix.search 200 in 20 ms (3 KB) — on the LAN",
             "INFO"),
        line("13:09:00.000", ext, "external: rte.news failed after 5000 ms (timed out)", "INFO"),
        line("13:10:00.000", ext, "external: met.forecast 200 in 300 ms (4 KB)", "INFO"),
    ]
    text = render(lines, width=200)
    assert "NET    ⇅ web: search 'Cork airport routes 2026' -> 6 result(s)" in text
    assert "duckduckgo" not in text                          # the search says it: once
    assert ("NET    ⇅ headlines: Wikipedia: 33 headline(s) — 3 fetches (0.2 s): "
            "wikipedia.in_the_news, wikipedia.current_events ×2") in text
    assert "kiwix" not in text                               # the house's copy: not red
    assert "NET    ✘ external: rte.news failed" in text
    assert "NET    ⇅ external: met.forecast 200 in 300 ms" in text   # the last, at the end
    assert "NET" not in render(lines, background=False)
    assert text.count("NET") == 4


def test_following_says_when_the_log_goes_quiet(tmp_path):
    log = tmp_path / "voice.log"
    log.write_text(TURN[0])
    got: list[str] = []
    for got_line in watch.follow(log, start_at_end=False, poll_s=0.01, quiet=True,
                                 stop=lambda: len(got) >= 2):
        got.append(got_line)
    assert got == [TURN[0], ""]                 # a line, then: quiet (once)
