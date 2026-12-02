"""How fast Mowca answers — measured, compared, reported (docs/LATENCY.md).

The fluid conversation comes first: no feature may slow speech recognition, the fast
LLM or speech. Two tools, to run after any change that could touch the voice path:

  python -m mowca.latency report [--log voice.log] [--since "2026-10-03 08:00"]
      Real conversations, from the voice loop's log: for every turn, the end of the
      person's turn ("User stopped speaking") to Mowca's first sound ("Bot started
      speaking") — the delay a person feels — and its parts: the rules before the LLM,
      the LLM's first token, TTS's first audio; and STT's time to first byte.

  python -m mowca.latency bench [--save]
      A repeatable check that needs nobody to talk: every rule timed on 40 typical
      sentences (in-process), TTS and STT against speaches, and the LLM through the
      real text-mode pipeline (rules, history, the whole tool list). Compared with the
      saved baseline (~/.mowca/latency-baseline.json); --save makes this run the new one.

The contract (README, docs/LATENCY.md): STT first byte <= 280 ms, LLM first token <=
850 ms, TTS first audio <= 300 ms; the rules a few milliseconds at most.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
import statistics
import sys
import time
import tomllib
import urllib.request
from datetime import datetime
from pathlib import Path

from mowca.announce import MOWCA_DIR

REPO = Path(__file__).resolve().parents[2]
BASELINE = MOWCA_DIR / "latency-baseline.json"
GATES = {"stt_ttfb": 280.0, "llm_ttfb": 850.0, "tts_ttfb": 300.0, "rules": 20.0}
WORSE = 1.2                       # 20 % slower than the baseline: flagged

_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3})")
_METRIC = re.compile(r"(OpenAI(?:STT|LLM|TTS)Service)#\d+ (TTFB|TTFA): ([0-9.]+)s")


def _ts(line: str) -> float | None:
    m = _TS.match(line)
    return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S.%f").timestamp() if m else None


def parse(path: Path, since: float = 0.0, until: float = float("inf")) -> dict[str, list[float]]:
    """Milliseconds per measure, from a Mowca log."""
    out: dict[str, list[float]] = {k: [] for k in (
        "turn_to_voice", "rules", "stt_ttfb", "llm_ttfb", "tts_ttfb", "tts_ttfa", "rule_ms")}
    stopped: float | None = None
    asked = False
    names = {("OpenAISTTService", "TTFB"): "stt_ttfb", ("OpenAILLMService", "TTFB"): "llm_ttfb",
             ("OpenAITTSService", "TTFB"): "tts_ttfb", ("OpenAITTSService", "TTFA"): "tts_ttfa"}
    with open(path, errors="replace") as fh:
        for line in fh:
            t = _ts(line)
            if t is None or not since <= t <= until:
                continue
            if "User stopped speaking" in line:
                stopped, asked = t, False
            elif "User started speaking" in line:
                stopped = None
            elif "Generating chat from context" in line and stopped is not None and not asked:
                out["rules"].append((t - stopped) * 1000)
                asked = True
            elif "Bot started speaking" in line and stopped is not None:
                if t - stopped < 15:
                    out["turn_to_voice"].append((t - stopped) * 1000)
                stopped = None
            elif m := _METRIC.search(line):
                key = names.get((m.group(1), m.group(2)))
                if key:
                    out[key].append(float(m.group(3)) * 1000)
            elif m := re.search(r"rules: \w+ ([0-9.]+) ms|rules: \w+ took ([0-9]+) ms", line):
                out["rule_ms"].append(float(m.group(1) or m.group(2)))
    return out


def stats(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    v = sorted(values)
    return {"n": len(v), "p50": statistics.median(v), "p90": v[min(len(v) - 1,
                                                               int(0.9 * len(v)))],
            "max": v[-1]}


LABELS = {"turn_to_voice": "end of turn -> first sound", "rules": "  rules before the LLM",
          "llm_ttfb": "  LLM first token", "tts_ttfb": "  TTS first byte",
          "tts_ttfa": "  TTS first audio", "stt_ttfb": "STT first byte",
          "rule_ms": "one rule (each)"}


def table(measures: dict[str, list[float]], baseline: dict | None = None) -> str:
    lines = [f"{'':30} {'n':>5} {'median':>9} {'p90':>9} {'max':>9}   gate / baseline"]
    for key, label in LABELS.items():
        s = stats(measures.get(key, []))
        if s is None:
            continue
        gate = GATES.get(key)
        flag = ""
        if gate is not None:
            flag = f"<= {gate:.0f} ms " + ("ok" if s["p50"] <= gate else "OVER")
        if baseline and key in baseline:
            was = baseline[key]["p50"]
            change = (s["p50"] - was) / was * 100 if was else 0.0
            flag += f"   was {was:.0f} ms ({change:+.0f}%)" + (
                "  SLOWER" if was and s["p50"] > was * WORSE and s["p50"] - was > 5 else "")
        lines.append(f"{label:30} {s['n']:>5} {s['p50']:>7.0f}ms {s['p90']:>7.0f}ms "
                     f"{s['max']:>7.0f}ms   {flag}")
    return "\n".join(lines)


# ------------------------------------------------------------------ the bench ----

SENTENCES = [
    "What time is it?", "Hello", "How are you?", "Tell me a joke", "What's 17 times 23?",
    "How many minutes until Halloween?", "What's the weather like?", "Will it rain tomorrow?",
    "What's the Cork news?", "Any traffic news?", "What's on in Cork this weekend?",
    "When was the flood on Main Street?", "Show me coral", "Show me the kanji for water",
    "even darker", "What's inside you?", "How hot is your processor?", "Count to ten",
    "What's in Wikipedia news?", "Tell me more about the second one", "that's wrong",
    "Is gpubox up?", "How full is bigpool?", "What's 5 miles in kilometres?",
    "Can you think this through: should I buy a heat pump?", "Thank you", "Good morning",
    "What's the Japanese for water?", "Do I need an umbrella on Monday?",
    "Was there anything about bus accidents in Cork in the past few days in the news?",
    "How's your battery?", "Record this moment", "What did I ask you earlier?",
    "Jaka jest pogoda?", "Która godzina?", "Policz do pięciu", "Show me something like the sea",
    "Okay", "No, I mean the other one", "What's the darkest blue you can show?",
]


def rules_bench(config: dict) -> dict[str, list[float]]:
    """Every rule that runs on every message (the ones that need no network to decide),
    timed on SENTENCES; per sentence, their sum."""
    from types import SimpleNamespace

    from mowca import (
        calc,
        colours,
        glyphs,
        headlines,
        inject,
        introspect,
        newsarchive,
        voices,
        weather,
    )
    from mowca.counting import Counter
    from mowca.external import External, load_sources
    from mowca.wikipedia import Headline  # noqa: F401 — the Wikipedia desk's items

    stamp = "[Saturday 3 October 2026, 09:00 IST (UTC+01:00)] "
    ext = External(load_sources(REPO / "external.toml"), log=lambda m: None)
    archive = newsarchive.Archive(Path(config.get("news", {}).get("archive",
                                                                  "~/.mowca/news.db")))
    injectors = [
        calc.CalcInjector(log=lambda m: None),
        newsarchive.NewsInjector(newsarchive.NewsDesk(ext, archive, None, log=lambda m: None)),
        weather.WeatherInjector(weather.WeatherDesk(ext, log=lambda m: None)),
        introspect.SelfInjector(introspect.Self(config)),
        glyphs.GlyphInjector(glyphs.Writer(lambda t, px: None)),
        colours.ColourInjector(colours.Palette(lambda n, rgb: None)),
        headlines.HeadlinesInjector(headlines.HeadlineDesk(headlines.wikipedia_source(ext),
                                                           log=lambda m: None)),
        inject.CorrectionInjector(),
        voices.VoiceInjector(SimpleNamespace(speakers=voices.Speakers(voices.Voices(
            "titanet", log=lambda m: None))), log=lambda m: None),
    ]
    calc.warm_up()                          # as the voice loop does at startup
    counter = Counter(paced=False)
    # the weather desk must not reach out: a question with nothing kept is answered
    # "can't be reached" — the decision is what is timed here
    injectors[2]._desk.refresh = _no_refresh
    per_sentence, per_rule, slowest = [], [], []

    async def run() -> None:
        # one event loop, as in the voice loop: background work (article prefetches)
        # runs alongside, never waited for — a fresh loop per call had waited for it
        await injectors[6]._desk.refresh()   # the headlines: fetched in the background
        for said in SENTENCES:
            messages = [{"role": "assistant", "content": "Earlier answer."},
                        {"role": "user", "content": stamp + said}]
            total = 0.0
            for inj in injectors:
                t = time.perf_counter()
                await inj.note(stamp + said, messages)
                ms = (time.perf_counter() - t) * 1000
                per_rule.append(ms)
                slowest.append((ms, type(inj).__name__, said))
                total += ms
            t = time.perf_counter()
            counter._answer(said)
            counter.count = counter.pending = None
            total += (time.perf_counter() - t) * 1000
            per_sentence.append(total)
            await asyncio.sleep(0.05)        # a little time between turns, as in life

    asyncio.run(run())
    archive.close()
    SLOWEST[:] = sorted(slowest, reverse=True)[:3]
    return {"rules": per_sentence, "rule_ms": per_rule}


SLOWEST: list[tuple[float, str, str]] = []   # the bench's slowest rule calls, with why


async def _no_refresh() -> bool:
    return False


def _post(url: str, body: bytes, headers: dict, timeout: float = 30.0) -> tuple[float, float,
                                                                                    bytes]:
    """(ms to the first byte, ms to the end, the body)."""
    start = time.perf_counter()
    request = urllib.request.Request(url, body, headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        first = response.read(1)
        ttfb = (time.perf_counter() - start) * 1000
        rest = response.read()
    return ttfb, (time.perf_counter() - start) * 1000, first + rest


def speech_bench(config: dict, reps: int = 5,
                 engine: str | None = None) -> dict[str, list[float]]:
    """TTS (first byte) and STT (the TTS audio transcribed) against speaches — or TTS
    against another engine's server ([tts.<engine>] base_url: --tts chatterbox). Raw PCM,
    as the voice loop asks for it: a streaming server's first byte is its first sound
    (a WAV, as asked for before, is one whole sentence from such a server)."""
    import io
    import wave

    tts, stt = config["tts"], config["stt"]
    engine = engine or tts.get("engine", "kokoro")
    table_ = tts.get(engine, {})
    voice = next(iter((table_.get("voices") or {"en": "bm_george"}).values()))
    base = (table_.get("base_url") or tts["base_url"]).rstrip("/")
    sentence = "It's twenty past eight in the evening, and the weather is mild."
    out: dict[str, list[float]] = {"tts_ttfb": [], "stt_ttfb": []}
    pcm = b""
    for i in range(reps + 1):                # the first one wakes the model up: not counted
        body = json.dumps({"model": table_.get("model"), "voice": voice, "input": sentence,
                           "response_format": "pcm"}).encode()
        ttfb, _total, pcm = _post(base + "/audio/speech", body,
                                  {"Content-Type": "application/json"})
        if i:
            out["tts_ttfb"].append(ttfb)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:                 # for STT: the audio as a file
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(table_.get("sample_rate") or 24000)
        w.writeframes(pcm)
    audio = buf.getvalue()
    boundary = "----mowca-latency"
    for _ in range(reps):
        parts = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n"
                 f"{stt['model']}\r\n--{boundary}\r\nContent-Disposition: form-data; "
                 f"name=\"language\"\r\n\r\n{stt.get('language', 'en')}\r\n--{boundary}\r\n"
                 f"Content-Disposition: form-data; name=\"file\"; filename=\"s.wav\"\r\n"
                 f"Content-Type: audio/wav\r\n\r\n").encode() + audio + \
            f"\r\n--{boundary}--\r\n".encode()
        _ttfb, total, _ = _post(stt["base_url"].rstrip("/") + "/audio/transcriptions", parts,
                                {"Content-Type": f"multipart/form-data; boundary={boundary}"})
        out["stt_ttfb"].append(total)        # a whole transcription: its first byte is its end
    return out


def llm_bench(lines: list[str], wait_s: float = 7.0) -> dict[str, list[float]]:
    """The LLM through the real text-mode pipeline (rules, history, the tool list): the
    session's own log, read back."""
    import fcntl
    import os
    import pty
    import select
    import struct
    import termios

    log = MOWCA_DIR / "logs" / "text.log"
    since = time.time()
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(sys.executable, [sys.executable, "-m", "mowca", "--text", "--display",
                                   "null", "--display-text-panel", "off"])
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))

    def pump(seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end:
            ready, _, _ = select.select([fd], [], [], 0.1)
            if ready:
                try:
                    os.read(fd, 65536)
                except OSError:
                    return
    pump(25)
    for line in lines:
        os.write(fd, (line + "\r").encode())
        pump(wait_s)
    os.write(fd, b"/quit\r")
    pump(4)
    measures = parse(log, since)
    fixed = []
    with open(log, errors="replace") as fh:
        for row in fh:
            t = _ts(row)
            if t and t >= since and (m := re.search(r"history: a \d+-token window, (\d+) fixed",
                                                    row)):
                fixed.append(float(m.group(1)))
    return {"llm_ttfb": measures["llm_ttfb"], "prompt_tokens": fixed}


def load_config() -> dict:
    try:
        return tomllib.loads((REPO / "config.toml").read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m mowca.latency")
    sub = parser.add_subparsers(dest="what", required=True)
    p = sub.add_parser("report", help="real conversations, from the voice loop's log")
    p.add_argument("--log", default=str(MOWCA_DIR / "logs" / "voice.log"))
    p.add_argument("--since", help='"2026-10-03 08:00"')
    p.add_argument("--until")
    b = sub.add_parser("bench", help="a repeatable check: rules, TTS, STT, the LLM")
    b.add_argument("--save", action="store_true", help="make this run the baseline")
    b.add_argument("--no-llm", action="store_true", help="skip the text-mode LLM run")
    b.add_argument("--tts", metavar="ENGINE",
                   help="time this [tts.<engine>] (default: [tts] engine)")
    args = parser.parse_args(argv)
    if args.what == "report":
        def when(s):
            return datetime.strptime(s, "%Y-%m-%d %H:%M").timestamp() if s else None
        measures = parse(Path(args.log), when(args.since) or 0.0,
                         when(args.until) or float("inf"))
        print(f"{args.log}" + (f", since {args.since}" if args.since else ""))
        print(table(measures))
        return
    config = load_config()
    measures: dict[str, list[float]] = {}
    print("rules (in-process, 40 sentences)…", flush=True)
    measures.update(rules_bench(config))
    print("TTS and STT against speaches…", flush=True)
    try:
        measures.update(speech_bench(config, engine=args.tts))
    except OSError as exc:
        print(f"  speaches not reachable: {exc}")
    prompt = []
    if not args.no_llm:
        print("the LLM through the text-mode pipeline…", flush=True)
        got = llm_bench(["What time is it?", "Tell me a joke", "What's the weather like?",
                         "What's the Cork news?", "How are you?", "Show me coral"])
        prompt = got.pop("prompt_tokens")
        measures.update(got)
    baseline = None
    with contextlib.suppress(OSError, ValueError):
        baseline = json.loads(BASELINE.read_text())
    print()
    print(table(measures, baseline))
    if SLOWEST:
        print("slowest rule calls: " + "; ".join(f"{name} {ms:.0f} ms on {said!r}"
                                                 for ms, name, said in SLOWEST))
    if prompt:
        was = (baseline or {}).get("prompt_tokens")
        print(f"{'fixed prompt (system + tools)':30} {prompt[-1]:>7.0f} tokens"
              + (f"   was {was:.0f}" if was else ""))
    if args.save:
        saved = {k: stats(v) for k, v in measures.items() if v}
        saved["prompt_tokens"] = prompt[-1] if prompt else None
        saved["at"] = time.strftime("%Y-%m-%d %H:%M")
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps(saved, indent=1))
        print(f"\nsaved as the baseline: {BASELINE}")


if __name__ == "__main__":
    main()
