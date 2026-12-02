"""Voice-loop parity: every config.toml setting has a flag and vice versa.

The rule (CONTRIBUTING.md):
adding a key to config.sample.toml, or a flag to `python -m mowca`, without
declaring it in mowca/options.py OPTIONS fails here.
"""

from __future__ import annotations

import argparse
import re
import shlex
import tomllib
from pathlib import Path

import pytest

from mowca import options

SAMPLE = Path(__file__).resolve().parents[1] / "config.sample.toml"


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mowca")
    options.add_arguments(p)
    return p


def sample_keys() -> set[tuple[str, str]]:
    """(section, key) for every voice-loop key in the sample, including the
    commented-out ones (`# key = …` directly under a section)."""
    keys, section = set(), None
    for line in SAMPLE.read_text().splitlines():
        if m := re.match(r"\[([\w.]+)\]", line):
            section = m.group(1)
            section = options.ENGINE if section.startswith("tts.") else section
        elif m := re.match(r"#?\s?([a-z0-9_]+) = ", line):
            if section in (*options.SECTIONS, options.ENGINE):
                keys.add((section, m.group(1)))
    return keys


def test_every_sample_key_is_an_option():
    declared = {(o.section, o.key) for o in options.OPTIONS}
    missing = sample_keys() - declared
    assert not missing, f"config.sample.toml keys with no Option (and so no flag): {missing}"


def test_every_option_is_documented_in_the_sample():
    undocumented = {(o.section, o.key) for o in options.OPTIONS} - sample_keys()
    assert not undocumented, f"Options missing from config.sample.toml: {undocumented}"


def test_every_flag_is_an_option_or_exempt():
    flags = {s for a in parser()._actions for s in a.option_strings if s.startswith("--")}
    declared = {o.flag for o in options.OPTIONS}
    stray = flags - declared - set(options.EXEMPT_FLAGS) - {"--help"}
    assert not stray, f"flags with no config.toml key: {stray}"
    assert declared <= flags, f"Options with no flag: {declared - flags}"


def test_sample_parses_and_merges_cleanly():
    config = tomllib.loads(SAMPLE.read_text())
    merged = options.merge(config, parser().parse_args([]))
    assert merged["audio"]["volume"] == 10
    assert merged["llm"]["persona"] == "mowca.txt"


def test_flags_win_over_config_and_defaults_fill_gaps():
    config = {"stt": {"base_url": "s", "model": "m"}, "llm": {"base_url": "l", "model": "m"},
              "tts": {"base_url": "t", "engine": "kokoro"}, "vad": {"stop_secs": 0.4}}
    args = parser().parse_args(["--vad-stop-secs", "0.3", "--interrupt-rms", "1200",
                                "--personality", "tech_assistant.txt"])
    merged = options.merge(config, args)
    assert merged["vad"] == {"stop_secs": 0.3, "confidence": 0.5, "start_secs": 0.1,
                             "min_volume": 0.0}  # [vad] missing keys no longer crash
    assert merged["audio"] == {"interrupt_rms_threshold": 1200, "barge_in_hold_ms": 300,
                                   "barge_in_steady_rms": 1500, "barge_in_steady_frames": 5,
                               "board_output": "asr", "board_dtsensitive": 13, "volume": 10,
                               "record_out": ""}
    assert merged["llm"]["persona"] == "tech_assistant.txt"
    assert merged["display"]["backend"] == "null"


def test_required_setting_names_key_and_flag():
    with pytest.raises(ValueError, match=r"\[stt\] base_url is required .* --stt-url"):
        options.merge({}, parser().parse_args([]))


def test_unknown_key_is_rejected():
    config = tomllib.loads(SAMPLE.read_text())
    config["vad"]["stopsecs"] = 0.3
    with pytest.raises(ValueError, match=r"\[vad\] stopsecs is not a voice-loop setting"):
        options.merge(config, parser().parse_args([]))
    config = tomllib.loads(SAMPLE.read_text())
    config["tts"]["kokoro"]["speed"] = 1.2
    with pytest.raises(ValueError, match=r"\[tts.kokoro\] speed is not a setting"):
        options.merge(config, parser().parse_args([]))


def test_speech_flags_can_supply_required_tts_settings():
    config = {"stt": {"base_url": "s", "model": "m"}, "llm": {"base_url": "l", "model": "m"}}
    merged = options.merge(config, parser().parse_args(["--tts", "x", "--tts-url", "http://t"]))
    assert "engine" not in merged["tts"]  # left for speech.apply_overrides


@pytest.mark.parametrize(("args", "what"), options.EXAMPLES)
def test_every_help_example_still_parses(args, what):
    parser().parse_args(shlex.split(args))  # argparse exits (SystemExit) on a stale flag


def test_help_lists_every_flag_and_the_examples():
    p = argparse.ArgumentParser(prog="mowca", epilog=options.examples_epilog(),
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_arguments(p)
    text = p.format_help()
    for flag in {o.flag for o in options.OPTIONS} | set(options.EXEMPT_FLAGS):
        assert flag in text, flag
    assert "examples:" in text
    unwrapped = re.sub(r" \\\n +", " ", text)  # undo the shell line continuations
    for args, what in options.EXAMPLES:
        assert f"python -m mowca {args}".rstrip() in unwrapped and what in text


def test_help_shows_what_applies_now():
    config = {"stt": {"base_url": "http://s", "language": "pl"}, "audio": {"volume": 7},
              "tts": {"engine": "piper", "piper": {"voices": {"pl": "gosia"}}}}
    p = argparse.ArgumentParser(prog="mowca")
    options.add_arguments(p, config)
    text = " ".join(p.format_help().split())  # undo argparse's line wrapping
    assert "Now: [stt] language = 'pl'" in text  # from the config file
    assert "Now: [audio] volume = 7" in text
    assert "Now: [audio] interrupt_rms_threshold = 1000 (built-in)" in text  # not in the file
    assert "Now: [stt] model not set — required" in text
    assert "Now: [tts.piper] voices = {'pl': 'gosia'}" in text  # preferred engine's table


def test_help_without_a_config_shows_built_ins():
    text = " ".join(parser().format_help().split())
    assert "Now: [stt] language = 'en' (built-in)" in text
    assert "Now: [vad] stop_secs = 0.2 (built-in)" in text


def test_stacked_config_files_override_key_by_key(tmp_path):
    from mowca.pipeline import load_config
    base = tmp_path / "config.toml"
    base.write_text('[stt]\nbase_url = "http://49:8000/v1"\nmodel = "whisper"\n'
                    '[tts]\nbase_url = "http://49:8000/v1"\nengine = "kokoro"\n'
                    '[tts.kokoro]\nmodel = "k"\nvoices = { en = "bm_george" }\n')
    top = tmp_path / "config.macbox.toml"
    top.write_text('[stt]\nbase_url = "http://99:8000/v1"\n[tts]\nbase_url = "http://99:8000/v1"\n')
    config = load_config([str(base), str(top)])
    assert config["stt"] == {"base_url": "http://99:8000/v1", "model": "whisper"}  # model kept
    assert config["tts"]["base_url"] == "http://99:8000/v1"
    assert config["tts"]["kokoro"]["voices"] == {"en": "bm_george"}  # nested table kept
    assert load_config([str(base)])["stt"]["base_url"] == "http://49:8000/v1"
