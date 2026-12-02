"""The rules' time budget: every rule runs before the LLM on every message, so its time
is the reply's delay. Each sentence of a typical set must clear all of them in a few
milliseconds (python -m mowca.latency bench measures the live path too)."""

from __future__ import annotations

import asyncio
import re
import time
from pathlib import Path
from types import SimpleNamespace

from mowca import (
    calc,
    colours,
    glyphs,
    headlines,
    inject,
    introspect,
    latency,
    newsarchive,
    voices,
    weather,
)
from mowca.counting import Counter
from mowca.external import External, load_sources

REPO = Path(__file__).parents[1]
STAMP = "[Saturday 3 October 2026, 09:00 IST (UTC+01:00)] "
PER_SENTENCE_P95_MS = 10.0     # all the rules together, for nineteen sentences in twenty
PER_SENTENCE_MAX_MS = 50.0


def injectors():
    """The rules with no network to decide: archives in memory, desks without fetching."""
    ext = External(load_sources(REPO / "external.toml"), log=lambda m: None)

    async def no_fetch():
        return [], 0.0

    async def no_detail(title):
        return ""

    wiki = headlines.HeadlineDesk(headlines.NewsSource(
        "Wikipedia", re.compile(r"\bwiki\w*", re.I), no_fetch, no_detail), log=lambda m: None)
    wiki.refresh = _nothing
    weather_desk = weather.WeatherDesk(ext, log=lambda m: None)
    weather_desk.refresh = _nothing
    return [
        calc.CalcInjector(log=lambda m: None),
        newsarchive.NewsInjector(newsarchive.NewsDesk(ext, newsarchive.Archive(":memory:"),
                                                      None, log=lambda m: None)),
        weather.WeatherInjector(weather_desk),
        introspect.SelfInjector(introspect.Self({})),
        glyphs.GlyphInjector(glyphs.Writer(lambda t, px: None)),
        colours.ColourInjector(colours.Palette(lambda n, rgb: None)),
        headlines.HeadlinesInjector(wiki),
        inject.CorrectionInjector(),
        voices.VoiceInjector(SimpleNamespace(speakers=voices.Speakers(voices.Voices(
            "titanet", directory=Path("/nonexistent"), log=lambda m: None))),
            log=lambda m: None),
    ]


async def _nothing() -> bool:
    return False


def test_every_rule_together_stays_within_a_few_milliseconds():
    calc.warm_up()                               # as the voice loop does at startup
    rules = injectors()
    counter = Counter(paced=False)
    totals = []

    async def run():
        for said in latency.SENTENCES:
            messages = [{"role": "assistant", "content": "Earlier answer."},
                        {"role": "user", "content": STAMP + said}]
            start = time.perf_counter()
            for rule in rules:
                await rule.note(STAMP + said, messages)
            counter._answer(said)
            counter.count = counter.pending = None
            totals.append(((time.perf_counter() - start) * 1000, said))

    asyncio.run(run())
    totals.sort(reverse=True)
    p95 = totals[len(totals) // 20][0]
    assert p95 < PER_SENTENCE_P95_MS, f"rules p95 {p95:.1f} ms; slowest: {totals[:3]}"
    assert totals[0][0] < PER_SENTENCE_MAX_MS, f"slowest: {totals[:3]}"


def test_the_report_reads_a_voice_turn_from_the_log(tmp_path):
    log = tmp_path / "voice.log"
    log.write_text("""\
2026-10-02 16:36:00.446 | DEBUG | x - LLMUserAggregator#0: User stopped speaking (strategy: T)
2026-10-02 16:36:00.448 | DEBUG | x - rules: CalcInjector 1.2 ms (answered)
2026-10-02 16:36:00.453 | DEBUG | x - OpenAILLMService#0: Generating chat from context [...]
2026-10-02 16:36:00.528 | DEBUG | x - OpenAILLMService#0 TTFB: 0.075s
2026-10-02 16:36:00.751 | DEBUG | x - OpenAITTSService#0 TTFB: 0.149s
2026-10-02 16:36:00.752 | DEBUG | x - OpenAITTSService#0 TTFA: 0.250s (0.101s leading silence)
2026-10-02 16:36:00.758 | DEBUG | x - Bot started speaking
2026-10-02 16:36:06.824 | DEBUG | x - OpenAISTTService#0 TTFB: 0.368s
""")
    m = latency.parse(log)
    assert round(m["turn_to_voice"][0]) == 312 and round(m["rules"][0]) == 7
    assert m["llm_ttfb"] == [75.0] and m["tts_ttfb"] == [149.0] and m["stt_ttfb"] == [368.0]
    assert m["rule_ms"] == [1.2]
    assert "end of turn -> first sound" in latency.table(m)
