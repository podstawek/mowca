"""Mowca about itself (mowca/introspect.py, self.toml): its hardware, its software, and
live readings — when asked how it is made or works, and only then."""

from __future__ import annotations

import asyncio

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import introspect

STAMP = "[Friday 2 October 2026, 18:00 IST (UTC+01:00)] "
CONFIG = {"llm": {"model": "/home/x/models/Qwen3-30B-A3B-Instruct-2507-UD-Q4_K_XL.gguf"},
          "stt": {"model": "deepdml/faster-whisper-large-v3-turbo-ct2", "language": "en"},
          "tts": {"engine": "kokoro", "kokoro": {"voices": {"en": "bm_george"}}},
          "turn": {"detector": "smart_turn"},
          "deep": {"enabled": True, "model": "Qwen3.8-Flash-Next"},
          "display": {"backend": "hub75", "brightness": 40},
          "presence": {"backend": "vl53l1x", "distance_m": 3.0},
          "news": {"enabled": True}}


def me():
    return introspect.Self(CONFIG, battery=lambda: "86 percent, on battery, 6 W")


def test_self_toml_knows_every_main_part():
    facts = " ".join(" ".join(t["facts"]) for t in introspect.load().values()).lower()
    for part in ("matrix", "amplifier", "raspberry pi 5", "lifepo4", "two 5-volt buck",
                 "four microphones", "pipecat", "time-of-flight"):
        assert part in facts, part
    assert set(introspect.load()) == set(introspect.TOPICS)


@pytest.mark.parametrize("question,topics", [
    ("What's inside you?", ["overview"]),
    ("Who are you?", ["overview"]),
    ("Can you tell me what you are made of?", ["overview"]),     # the second "you" counts
    ("What parts are you built from?", ["overview"]),
    ("How do you hear me?", ["audio"]),
    ("What's your amplifier?", ["audio"]),
    ("Tell me about your screen", ["display"]),
    ("How hot is your processor?", ["computer"]),
    ("What battery do you have?", ["power"]),
    ("How many buck converters do you have?", ["power"]),
    ("How do you know I'm here?", ["sensors"]),
    ("What model are you?", ["software"]),
    ("What software do you run on?", ["software", "architecture"]),
    ("What can you do?", ["abilities"]),
    ("What else can you do?", ["abilities"]),
    ("What are your capabilities?", ["abilities"]),
    ("Mowca, what's your architecture?", ["architecture"]),
    ("Tell me about your setup", ["architecture"]),
    ("What libraries do you use?", ["libraries"]),
    ("Which model do you use for speech recognition, and where does it run?",
     ["software", "architecture"]),
])
def test_questions_about_mowca(question, topics):
    assert introspect.topics_in(question, me().topics) == topics


@pytest.mark.parametrize("question", [
    "How's your battery?",                 # its state: power.py's
    "Are you running low on battery?",
    "Can you hear me?",                    # a check, not about how it hears
    "What do you think about AI?",
    "What time is it?",
    "How big is the screen on gpubox?",  # not about Mowca
    # the kanji on the screen, not Mowca's own parts
    "Can you tell me more about how this kanji is built? What parts does it consist of?",
    "How is that character built?",
    "Could you explain what parts it is made of?",
])
def test_not_about_how_mowca_is_made(question):
    assert introspect.topics_in(question, me().topics) == []


def test_what_runs_where_comes_from_the_config():
    """"What runs where?": each stage, its model and machine, live."""
    config = {"stt": {"base_url": "http://192.168.1.10:8000/v1",
                      "model": "deepdml/faster-whisper-large-v3-turbo-ct2"},
              "llm": {"base_url": "http://192.168.1.10:8091/v1",
                      "model": "/m/Qwen3-30B-A3B-Instruct-2507-UD-Q4_K_XL.gguf"},
              "tts": {"engine": "chatterbox", "base_url": "http://192.168.1.10:8000/v1",
                      "kokoro": {"model": "speaches-ai/Kokoro-82M-v1.0-ONNX-fp16",
                                 "voices": {"en": "bm_george"}},
                      "piper": {"model": "speaches-ai/piper-pl_PL-gosia-medium",
                                "voices": {"pl": "gosia"}},
                      "chatterbox": {"model": "chatterbox-turbo", "voices": {"en": "hynes"},
                                     "base_url": "http://192.168.1.20:8004/v1"}},
              "deep": {"enabled": True, "model": "Qwen3.8-Flash-Next",
                       "base_url": "http://192.168.1.30:8001/v1"},
              "music": {"enabled": True, "host": "gpubox"}}
    text = introspect.architecture_now(config, introspect.Self(config).machines)
    assert "speech recognition: faster-whisper-large-v3-turbo in speaches, on gpubox, a PC " \
           "with an RTX 4090" in text
    assert "Qwen3-30B-A3B-Instruct-2507 (4-bit) in llama.cpp's llama-server, on gpubox;" \
        in text                                                   # described once
    assert text.startswith("in this run my voice is Chatterbox (model chatterbox-turbo), voice "
                           "hynes (en), on macbox, a Mac with an M3 Max — not Kokoro or Piper")
    assert "my voice: Chatterbox (chatterbox-turbo), hynes (en), on macbox;" in text
    assert "the voice for a language mine lacks: Piper (piper-pl_PL-gosia-medium), gosia (pl)" \
        in text
    assert "Qwen3.8-Flash-Next on the DGX Spark" in text


def test_the_libraries_are_the_ones_the_code_imports():
    text = introspect.libraries_now()
    assert "pipecat-ai 1.11" in text and "(my voice pipeline)" in text
    assert "loguru" in text and "tomllib" not in text and "mowca" not in text


def test_the_note_has_facts_and_live_readings():
    note = me().note(["power", "software", "display"])
    assert note.startswith("[About Mowca itself") and "first person" in note
    assert "Two 5-volt buck converters" in note and "battery now: 86 percent" in note
    assert "language model Qwen3-30B-A3B-Instruct-2507 (4-bit)" in note   # said, not a file
    assert "speech recognition faster-whisper-large-v3-turbo (en)" in note
    assert "in this run my voice is Kokoro, voice bm_george (en)" in note and "Pipecat" in note
    assert "at 40 percent brightness" in note
    computer = me().note(["computer"])
    assert "Raspberry Pi 5" in computer and "Right now:" in computer


def test_a_failing_reading_is_left_out_not_guessed():
    broken = introspect.Self(CONFIG, battery=lambda: 1 / 0)
    note = broken.note(["power"])
    assert "battery now" not in note and "LiFePO4" in note


def test_the_tool():
    tool = introspect.about_tool(me())
    assert tool.name == "about_myself" and "audio" in tool.properties["topic"]["enum"]
    assert "four microphones" in tool.run("audio")
    assert "Raspberry Pi 5" in tool.run("nonsense")          # unknown topic: the overview


def test_the_rule_adds_the_note_before_the_llm():
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "What's your amplifier?"}])
    asyncio.run(run_test(introspect.SelfInjector(me()),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert "HW-576" in context.get_messages()[-1]["content"]


def test_sources_are_told_when_asked_and_only_then():
    """never said with the news or the weather; asked, Mowca lists them."""
    from mowca.external import External, load_sources

    known = introspect.load()
    assert introspect.topics_in("What are your sources of information for weather?",
                                known) == ["sources"]
    assert introspect.topics_in("Where do you get your news from?", known) == ["sources"]
    assert introspect.topics_in("Can you tell me the news from Ireland?", known) == []
    assert introspect.asks_sources("What are your sources of information for weather and news?")
    assert introspect.asks_sources("Who tells you about the weather?")
    assert not introspect.asks_sources("What's the weather in Cork?")
    assert not introspect.asks_sources("Where was the Bunker Vinyl story from?")
    ext = External(load_sources(introspect.REPO / "external.toml"), log=lambda m: None)
    me = introspect.Self({}, sources=lambda: introspect.outside_sources(ext))
    note = me.note(["sources"])
    assert "from Met Éireann" in note and "from RTÉ" in note and "GeoNames" in note
    assert "switched off: Irish Examiner" in note


def test_the_voice_is_the_one_this_run_speaks_with(monkeypatch):
    """started with --tts chatterbox, Mowca said "no, I'm using Kokoro" —
    read from the config file; the run's flags now reach what it says about itself."""
    import argparse
    import copy

    from mowca import options, pipeline

    config = copy.deepcopy(CONFIG)
    config["tts"] = {"base_url": "http://192.168.1.10:8000/v1", "engine": "kokoro",
                     "kokoro": {"model": "speaches-ai/Kokoro-82M-v1.0-ONNX",
                                "voices": {"en": "bm_george"}},
                     "chatterbox": {"model": "chatterbox-turbo", "voices": {"en": "george"},
                                    "base_url": "http://192.168.1.20:8004/v1"}}
    config["stt"] |= {"base_url": "http://192.168.1.10:8000/v1"}
    config["llm"] |= {"base_url": "http://192.168.1.10:8091/v1"}
    parser = argparse.ArgumentParser()
    options.add_arguments(parser, config)
    args = parser.parse_args(["--tts", "chatterbox", "--voice", "golding"])
    file = copy.deepcopy(config)
    pipeline.build_speech(config, args)
    monkeypatch.setattr(introspect, "LAUNCH", {})
    introspect.launched(["--tts", "chatterbox", "--voice", "golding"],
                        ["/home/a/mowca/config.toml"], options.given(args, file),
                        clock=lambda: 1_000_000.0)
    mine = introspect.Self(config)
    software = mine.note(["software"])
    assert ("in this run my voice is Chatterbox (model chatterbox-turbo), voice golding (en), on "
            "macbox, a Mac with an M3 Max — not Kokoro") in software and "kokoro" not in \
        software.split("Right now")[1]
    assert "my voice: Chatterbox (chatterbox-turbo), golding (en), on macbox" in mine.note(
        ["architecture"])
    assert "my voice is Chatterbox" in mine.note(["overview"])
    known = mine.topics
    assert "architecture" in introspect.topics_in("Are you using Chatterbox?", known)
    assert "architecture" in introspect.topics_in("Is your voice golding?", known)
    asked = mine.note(["architecture"], said="Are you using Chatterbox or Kokoro?")
    assert "Asked by name — Kokoro: NO, not my voice in this run; Chatterbox: YES, it is " \
           "my voice in this run." in asked
    assert "the voice bm_george: NO" in mine.verdicts("Is bm_george speaking?")
    assert "the voice golding: YES" in mine.verdicts("Is that golding?")
    assert mine.verdicts("What voice are you using?") == ""
    launch = introspect.launch_now(clock=lambda: 1_000_000.0 + 600)
    assert "command line: mowca --tts chatterbox --voice golding" in launch
    assert "--tts chatterbox (instead of [tts] engine = 'kokoro'); --voice golding (instead " \
           "of [tts.chatterbox] voices = {'en': 'george'})" in launch
    assert "config read from /home/a/mowca/config.toml" in launch
    assert "voice mode" in launch and "running for 10 minutes" in launch


@pytest.mark.parametrize("question", [
    "How were you launched?", "What flags were you started with?",
    "Mowca, how long have you been running?", "Are you in text mode?",
])
def test_how_this_run_was_started(question):
    assert "launch" in introspect.topics_in(question, introspect.load())


def test_asked_for_detail_the_whole_picture_in_full(monkeypatch):
    monkeypatch.setattr(introspect, "LAUNCH", {})
    introspect.launched([], ["config.toml"], [])
    plain, full = me().note(["software"]), me().note(["software"], detailed=True)
    assert "one to three spoken sentences" in plain and "command line" not in plain
    assert "as many spoken sentences as it takes" in full
    assert "command line: mowca" in full and "no flags" in full     # the launch
    assert "on the Pi: Silero" in full                               # the architecture
    assert introspect._DETAILED.search("Tell me in detail about your software")
    assert not introspect._DETAILED.search("What software do you run on?")


def test_its_body_and_its_exact_age():
    from datetime import date

    known = introspect.load()
    assert introspect.topics_in("How old are you?", known) == ["age"]
    assert introspect.topics_in("When were you born?", known) == ["age"]
    assert introspect.topics_in("What do you look like?", known) == ["body"]
    assert introspect.topics_in("How big are you?", known) == ["body"]
    assert "body" in introspect.topics_in("Why do your LEDs flash?", known)
    assert introspect.topics_in("Can you switch off the music?", known) == []
    body = " ".join(known["body"]["facts"])
    assert all(w in body for w in ("plexiglass", "25 centimetres", "eyes", "no nose", "at the back",
                                   "cables", "mouth", "mole", "left-hand side"))
    assert "big round nose" not in str(known)
    assert introspect.topics_in("Why can I see your cables?", known) == ["body"]
    assert "body" in introspect.topics_in("What is your frame made of?", known)
    # 43,223 BCE is year -43,222: no year 0
    assert "45,248 years and 151 days old" in introspect.age_now(date(2026, 10, 28))
    assert "45,249th, is in 214 days" in introspect.age_now(date(2026, 10, 28))
    assert "it's my birthday today" in introspect.age_now(date(2027, 5, 30))
    assert "45,251st" in introspect.age_now(date(2029, 1, 1))
    assert "Right now: born 30 May 43,223 BCE" in me().note(["age"])


def test_the_mouth_on_the_screen_this_moment(monkeypatch):
    import time

    from mowca import mouth

    me_ = introspect.Self({**CONFIG, "display": {"mouth": True}})
    monkeypatch.setattr(mouth, "SHOWN", ["cunning", time.monotonic()])
    assert "a cunning, lopsided smirk" in me_.note(["body"])
    monkeypatch.setattr(mouth, "SHOWN", ["cunning", time.monotonic() - 5])
    assert "not showing my mouth" in me_.note(["body"])
    monkeypatch.setattr(mouth, "SHOWN", ["sad", time.monotonic()])
    assert "a sad mouth" in me_.note(["body"], said="What's your mouth doing?")
    assert "mouth this moment" not in me_.note(["body"], said="How big are you?")
