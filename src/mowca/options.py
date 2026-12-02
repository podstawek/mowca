"""Every setting of the voice loop (`python -m mowca`), declared once.

Parity rule: each voice-loop setting can be given in config.toml AND on the
command line; a flag wins over the file, and both fall back to the same
default. OPTIONS is the one place a setting is added or removed — the flags,
their --help text and the defaults are generated from it — and
tests/test_options.py fails if config.sample.toml, OPTIONS and the parser
disagree, or if an entry of EXAMPLES (the --help examples) no longer parses. The battery CLI and
bench/llm/llm_bench.py are not covered yet.
"""

from __future__ import annotations

import argparse
import copy
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from mowca import address

REQUIRED = object()  # no default: must come from config.toml or the flag
ENGINE = "tts.*"  # section name standing for every [tts.<engine>] table


@dataclass(frozen=True)
class Option:
    section: str  # config table, or ENGINE
    key: str
    flag: str
    default: Any = None  # None = unset has a meaning (e.g. the ALSA default device)
    help: str = ""
    type: Callable | None = str
    metavar: str | None = None
    speech: bool = False  # applied by speech.apply_overrides, not by merge()


def _languages(value: str) -> list[str]:
    return [code.strip() for code in value.split(",") if code.strip()]


def _sounds(value: str) -> list[str]:
    return [] if value.strip().lower() == "none" else _languages(value)


SOUNDS_RATES = ("rare", "normal", "lively")   # speech.SOUNDS_RATES, without importing pipecat


def _sounds_rate(value: str) -> str:
    rate = value.strip().lower()
    if rate not in SOUNDS_RATES:
        raise argparse.ArgumentTypeError(f"one of {', '.join(SOUNDS_RATES)}")
    return rate


def on_off(value: str) -> bool:
    """A boolean flag value: on/off, true/false, yes/no, 1/0."""
    lowered = value.strip().lower()
    if lowered in ("on", "true", "yes", "1"):
        return True
    if lowered in ("off", "false", "no", "0"):
        return False
    raise argparse.ArgumentTypeError(f"expected on/off, got {value!r}")


OPTIONS: tuple[Option, ...] = (
    # --- STT
    Option("stt", "base_url", "--stt-url", REQUIRED, "STT server (speaches)", metavar="URL"),
    Option("stt", "model", "--stt-model", REQUIRED, "Whisper model id", metavar="MODEL"),
    Option("stt", "pl_url", "--stt-pl-url", "",
           "Under --language pl only: another recogniser's server (\"\": --stt-url)",
           metavar="URL"),
    Option("stt", "pl_model", "--stt-pl-model", "",
           "Under --language pl only: another recogniser (\"\": --stt-model); the "
           "candidates: python -m mowca.sttbench", metavar="MODEL"),
    Option("stt", "record_in", "--record-in", "",
           "Under --language pl only: keep each turn heard (WAV, and heard.tsv) in DIR, to "
           "compare recognisers (python -m mowca.sttbench)", metavar="DIR"),
    Option("stt", "auto_language", "--auto-language", False,
           "Detect the language per utterance", speech=True),
    Option("stt", "language", "--language", "en",
           "One fixed language in every stage", metavar="CODE", speech=True),
    Option("stt", "languages", "--auto-language", ["en"],
           "Auto-detect allow-list; first = fallback", metavar="CODES", speech=True),
    # --- LLM
    Option("llm", "base_url", "--llm-url", REQUIRED, "LLM server (llama-server)", metavar="URL"),
    Option("llm", "model", "--llm-model", REQUIRED, "LLM model name", metavar="MODEL"),
    Option("llm", "persona", "--personality", "mowca.txt",
           "Persona file: a path, or a name in personas/", metavar="FILE"),
    Option("llm", "context_tokens", "--llm-context-tokens", 0,
           "The LLM's window per conversation, in tokens; the conversation is trimmed to "
           "fit (mowca/history.py). 0 = ask llama-server (/props), else 8192",
           type=int, metavar="N"),
    # --- TTS
    Option("tts", "base_url", "--tts-url", REQUIRED,
           "TTS server; also overrides the preferred engine's own base_url",
           metavar="URL", speech=True),
    Option("tts", "engine", "--tts", REQUIRED,
           "Preferred TTS: a [tts.<engine>] table name, or a speaches model id "
           "(full or short, e.g. piper-pl_PL-gosia-medium)", metavar="ENGINE|MODEL", speech=True),
    Option(ENGINE, "model", "--tts", None, "Model of an engine (--tts MODEL)", speech=True),
    Option(ENGINE, "voices", "--voice", None,
           "Voice of the preferred engine: NAME (fixed / first language) or LANG=NAME; "
           "repeatable", metavar="[LANG=]NAME", speech=True),
    Option(ENGINE, "sample_rate", "--tts-sample-rate", None,
           "Native PCM rate of the preferred engine (unset = 24000)", type=int, metavar="HZ",
           speech=True),
    Option(ENGINE, "base_url", "--tts-url", None, "Server of an engine", speech=True),
    Option(ENGINE, "sounds", "--tts-sounds", None,
           "Sounds the preferred engine makes from tags the LLM writes ([laugh], [sigh] …): "
           "a comma list, or none", type=_sounds, metavar="SOUND,…|none", speech=True),
    Option(ENGINE, "sounds_rate", "--tts-sounds-rate", None,
           "How often the preferred engine makes them: rare (at most one in a reply), "
           "normal (two, every other reply at most, now and then a cleared throat added), "
           "lively (three, any reply)",
           type=_sounds_rate, metavar="rare|normal|lively", speech=True),
    # --- audio
    Option("audio", "input_device_index", "--input-device", None,
           "PyAudio mic index (unset = ALSA default, which ~/.asoundrc routes)",
           type=int, metavar="N"),
    Option("audio", "interrupt_rms_threshold", "--interrupt-rms", 1000,
           "Barge-in gate in 16-bit PCM RMS; raise = harder to interrupt", type=int, metavar="N"),
    Option("audio", "barge_in_hold_ms", "--barge-in-hold-ms", 300,
           "While Mowca speaks, a mic frame over the barge-in gate lets the next N ms "
           "through too, so whole words reach the VAD (0 = frame by frame)", type=int,
           metavar="MS"),
    Option("audio", "barge_in_steady_rms", "--barge-in-steady-rms", 1500,
           "While Mowca speaks, a steady voice opens the barge-in gate too: this many "
           "frames (--barge-in-steady-frames) over this RMS within 300 ms (0 = peaks only)",
           type=int, metavar="N"),
    Option("audio", "barge_in_steady_frames", "--barge-in-steady-frames", 5,
           "Frames over --barge-in-steady-rms within 300 ms that open the barge-in gate",
           type=int, metavar="N"),
    Option("audio", "board_output", "--board-output", "asr",
           "Which of the XVF3800's outputs Mowca hears, set at every start: asr (the ASR "
           "beam: a voice gets through while Mowca speaks), processed (the board's default: "
           "suppresses the room during playback), or empty to leave it", metavar="KIND"),
    Option("audio", "board_dtsensitive", "--board-dtsensitive", 13,
           "The XVF3800's double-talk setting, set at every start: 0-5, or 10-15 with a "
           "near-end speech detector; -1 leaves it", type=int, metavar="N"),
    Option("audio", "volume", "--volume", 10,
           "Mowca's voice, 0-10 (the amp knob is primary); gain = N / 10. Changed by voice, it "
           "is remembered in ~/.mowca/voice.json, which wins over the file; this flag wins "
           "over both for its run", type=int, metavar="N"),
    Option("audio", "record_out", "--record-out", "",
           "Keep each speech run as played, a WAV in this folder (playback.py; empty = "
           "none) — every run's glitches are logged either way", metavar="DIR"),
    # --- VAD (Silero; its pauses are when Smart Turn is asked)
    Option("vad", "confidence", "--vad-confidence", 0.5, "Silero speech confidence",
           type=float, metavar="X"),
    Option("vad", "start_secs", "--vad-start-secs", 0.1, "Speech needed to start a turn",
           type=float, metavar="S"),
    Option("vad", "stop_secs", "--vad-stop-secs", 0.2,
           "Pause that triggers a Smart Turn check", type=float, metavar="S"),
    Option("vad", "min_volume", "--vad-min-volume", 0.0, "Minimum volume counted as speech",
           type=float, metavar="X"),
    # --- end of turn (mowca/turns.py)
    Option("turn", "detector", "--turn-detector", "smart_turn",
           "End-of-turn detector: smart_turn (Smart Turn v3.2 decides at each pause) or "
           "silence (a fixed pause ends the turn)", metavar="smart_turn|silence"),
    Option("turn", "silence_s", "--turn-silence-secs", 0.6,
           "silence detector: wait this long after the VAD pause before ending the turn",
           type=float, metavar="S"),
    Option("turn", "max_silence_s", "--turn-max-silence-secs", 3.0,
           "smart_turn detector: this much silence ends the turn even if Smart Turn says "
           "\"not finished\"", type=float, metavar="S"),
    # --- LAN jobs (mowca/lan_jobs.py)
    Option("lan_jobs", "backend", "--lan-jobs", "null",
           "LAN jobs: null (off) or mqtt (the house broker's home/jobs reports)",
           metavar="null|mqtt"),
    Option("lan_jobs", "broker", "--lan-jobs-broker", "localhost", "MQTT broker host",
           metavar="HOST"),
    Option("lan_jobs", "port", "--lan-jobs-port", 1883, "MQTT broker port", type=int, metavar="N"),
    Option("lan_jobs", "username", "--lan-jobs-user", "mowca", "MQTT user (read-only)",
           metavar="USER"),
    Option("lan_jobs", "password_file", "--lan-jobs-password-file", "~/.config/mowca/mqtt.password",
           "File holding the MQTT password", metavar="FILE"),
    Option("lan_jobs", "prefix", "--lan-jobs-prefix", "home/jobs",
           "Topic prefix of the job reports", metavar="TOPIC"),
    Option("lan_jobs", "announce", "--lan-jobs-announce", True,
           "Report job problems unprompted: in the arrival greeting or at the next pause "
           "(on/off)", type=on_off, metavar="on|off"),
    # --- the announcer (mowca/announce.py): unprompted jobs, house, battery, deep answers
    Option("announce", "pause_s", "--announce-pause-secs", 3.0,
           "Anything told unprompted mid-session waits for this much silence",
           type=float, metavar="S"),
    # --- house facts (mowca/house.py, allow-list in tools.toml)
    Option("house", "enabled", "--house", False,
           "House facts: answer about the Pi and LAN machines (disk, pool, GPU, up/down) "
           "from the tools.toml allow-list (on/off)", type=on_off, metavar="on|off"),
    Option("house", "tools", "--house-tools", "tools.toml",
           "The allow-list of hosts and fact commands (relative = the repo)", metavar="FILE"),
    Option("house", "budget_ms", "--house-budget-ms", 80.0,
           "A question waits at most this long for a stale reading to refresh",
           type=float, metavar="MS"),
    Option("house", "fresh_s", "--house-fresh-secs", 90.0,
           "Readings younger than this are used as they are", type=float, metavar="S"),
    Option("house", "announce", "--house-announce", True,
           "Report house problems unprompted (disk/pool nearly full, pool not healthy, hot "
           "GPU or Pi, a watched host down), like LAN job problems (on/off)",
           type=on_off, metavar="on|off"),
    Option("house", "inventory", "--house-inventory", "",
           "A folder with a machine registry (machines.yaml, optional fleet/facts.json): "
           "every machine on the network, new ones told of once (\"\" = off)",
           metavar="DIR"),
    # --- external sources (mowca/external.py; the allow-list is external.toml)
    Option("external", "enabled", "--external", False,
           "Allow the curated external sources in external.toml (the only traffic that "
           "leaves the LAN; Wikipedia news first) (on/off)", type=on_off, metavar="on|off"),
    Option("external", "sources", "--external-sources", "external.toml",
           "The allow-list of external sources (relative = the repo)", metavar="FILE"),
    Option("external", "wikipedia_contact", "--external-wikipedia-contact", "",
           "Contact (email or URL) sent in the User-Agent of Wikipedia requests only — "
           "Wikimedia's API policy asks for it; no other source gets it", metavar="EMAIL|URL"),
    # --- timers and alarms (mowca/timers.py)
    Option("timers", "enabled", "--timers", True,
           "Timers and alarms by voice: \"set a timer for 10 minutes\", \"wake me at 7\", "
           "\"every Tuesday at 8:32\" — up to 8 of each, kept across restarts (on/off)",
           type=on_off, metavar="on|off"),
    Option("timers", "ring_times", "--timers-ring-times", 4,
           "How many times the chime and the sentence repeat while nobody answers",
           type=int, metavar="N"),
    Option("timers", "ring_every_s", "--timers-ring-every", 15.0,
           "Seconds between the repeats", type=float, metavar="SECS"),
    # --- music while idle (mowca/music.py)
    Option("music", "enabled", "--music", False,
           "Music while idle: tracks from a folder on a LAN machine, fading in when the "
           "screensaver has come on and out when someone speaks; \"play some music\", "
           "\"stop the music\", \"skip\", \"what's playing?\" (on/off)",
           type=on_off, metavar="on|off"),
    Option("music", "host", "--music-host", "fileserver",
           "The machine that holds and decodes the music (ssh, as this user; ffmpeg there)",
           metavar="HOST"),
    Option("control", "poweroff_cmd", "--poweroff-cmd", "",
           "What \"Mowca, please shut down now\" runs; must not ask for anything (a sudoers "
           "rule); empty: refused aloud", metavar="CMD"),
    Option("control", "reboot_cmd", "--reboot-cmd", "",
           "What \"Mowca, please reboot now\" runs; empty: refused aloud", metavar="CMD"),
    Option("music", "folder", "--music-folder", "/srv/music",
           "The folder of MP3s on that machine", metavar="DIR"),
    Option("music", "hot_folder", "--music-hot-folder", "",
           "A copy of that folder on a disk that does not sleep, played instead while it has "
           "tracks (deploy/hotcache/); empty: none", metavar="DIR"),
    Option("music", "volume", "--music-volume", 75.0,
           "The music's level to start with, 0-100 (100 is full scale; 75 is -12.5 dB; half "
           "a decibel a point) — by voice it changes and is remembered in ~/.mowca/music.json",
           type=float, metavar="LEVEL"),
    Option("music", "fade_in_s", "--music-fade-in", 8.0,
           "Seconds the music takes to come up", type=float, metavar="SECS"),
    Option("music", "fade_out_s", "--music-fade-out", 0.7,
           "Seconds it takes to go when someone speaks", type=float, metavar="SECS"),
    # --- currency conversion (mowca/currency.py; the source is in external.toml)
    Option("currency", "enabled", "--currency", False,
           "Currency conversion at the ECB's reference rates (frankfurter.app): \"how much is "
           "37 złoty in euro?\" — read every 3 hours (needs [external]) (on/off)",
           type=on_off, metavar="on|off"),
    # --- Japanese from the dictionaries (mowca/japanese.py; the sources are in external.toml)
    Option("japanese", "enabled", "--japanese", False,
           "Japanese from the EDRDG dictionaries and KanjiVG, kept on the Pi: \"the kanji for "
           "cloud\", \"how is this kanji built?\", \"what does 石炭 mean?\", example sentences "
           "(needs [external]) (on/off)",
           type=on_off, metavar="on|off"),
    # --- Wikipedia's articles (mowca/encyclopedia.py; [sources.kiwix], [sources.wikipedia])
    Option("encyclopedia", "enabled", "--encyclopedia", False,
           "Wikipedia's articles, the house's own copy on gpubox first (kiwix-serve), "
           "Wikipedia online as fallback: \"check in Wikipedia what synesthesia is\"; the "
           "Spark looks there first for anything an encyclopedia covers (on/off)",
           type=on_off, metavar="on|off"),
    # --- Irish from the dictionaries (mowca/gaeilge.py; the sources are in external.toml)
    Option("gaeilge", "enabled", "--gaeilge", False,
           "Irish grammar and words from Foras na Gaeilge's BuNaMo, Wiktionary and Tatoeba, "
           "kept on the Pi: \"the plural of madra\", \"conjugate ith in the past\", \"what does "
           "bhfuil mean?\", example sentences; \"is this correct Irish?\" asks An Gramadóir "
           "(needs [external]) (on/off)",
           type=on_off, metavar="on|off"),
    # --- the weather (mowca/weather.py; the source is in external.toml)
    Option("weather", "enabled", "--weather", False,
           "The weather from Met Éireann (weather.apis.ie): \"what's the weather?\", \"will it "
           "rain tomorrow?\" — read every 30 minutes (needs [external]) (on/off)",
           type=on_off, metavar="on|off"),
    Option("weather", "county", "--weather-county", "CORK",
           "The county forecast (four days)", metavar="COUNTY"),
    Option("weather", "region", "--weather-region", "MUNSTER",
           "The regional forecast in words: CONNAUGHT, ULSTER, LEINSTER, MUNSTER, DUBLIN",
           metavar="REGION"),
    Option("weather", "station", "--weather-station", "Cork_Airport",
           "The station whose hourly observation is 'now' (e.g. Cork_Airport, Roches_Point)",
           metavar="NAME"),
    # --- the sun (mowca/sun.py): sunrise and sunset worked out here, no network
    Option("sun", "latitude", "--sun-latitude", 51.8413,
           "The house's latitude, for sunrise and sunset (default: Cork Airport)",
           type=float, metavar="DEG"),
    Option("sun", "longitude", "--sun-longitude", -8.4911,
           "The house's longitude, east positive (default: Cork Airport)",
           type=float, metavar="DEG"),
    # --- speaker recognition (mowca/voices.py; enrol: python -m mowca.voices enroll NAME)
    Option("voices", "enabled", "--voices", False,
           "Recognise who is speaking (voiceprints of the people enrolled, on the Pi's CPU, "
           "in parallel with STT) and add 'voice: NAME' or 'voice: unknown' to the time "
           "stamp (on/off)", type=on_off, metavar="on|off"),
    Option("voices", "model", "--voices-model", "~/.mowca/models/nemo_en_titanet_small.onnx",
           "The speaker-embedding model (ONNX, sherpa-onnx); enrol again after changing it",
           metavar="FILE"),
    Option("voices", "threshold", "--voices-threshold", 0.5,
           "Cosine similarity a voice must reach to be named; lower names more often and "
           "wrongly more often", type=float, metavar="0-1"),
    Option("voices", "learn", "--voices-learn", True,
           "\"Learn my voice\": a new voice enrolled from the talk heard this session (about "
           "20 s of it), read back and saved on yes; \"forget my voice\" (on/off)",
           type=on_off, metavar="on|off"),
    Option("voices", "ask_new", "--voices-ask-new", True,
           "A new voice that has talked to Mowca a while is asked its name, once a session, "
           "and offered to be remembered (on/off)", type=on_off, metavar="on|off"),
    Option("voices", "min_seconds", "--voices-min-seconds", 0.8,
           "Shorter turns are too short to tell: they keep the last speaker's name (2 min) "
           "or say 'can't tell'",
           type=float, metavar="S"),
    # --- the news archive (mowca/newsarchive.py; the sources are in external.toml)
    Option("news", "enabled", "--news", False,
           "Read the news sources in external.toml (CorkBeo, RTÉ, …) into a "
           "news archive kept for good, and answer about it: \"what's the Cork news?\", "
           "\"what's on this weekend?\", \"was there anything about bus accidents in Cork "
           "in the past few days?\" (needs [external]) (on/off)", type=on_off,
           metavar="on|off"),
    Option("news", "archive", "--news-archive", "~/.mowca/news.db",
           "The archive (SQLite)", metavar="FILE"),
    Option("news", "index_with", "--news-index-with", "deep",
           "Which LLM indexes new items (gist, places, topics, when, importance, summary): "
           "deep = the Spark ([deep]), llm = the voice LLM ([llm]), off = none",
           metavar="deep|llm|off"),
    Option("news", "greeting", "--news-greeting", False,
           "One sentence of the most important new news with the arrival greeting (on/off)",
           type=on_off, metavar="on|off"),
    Option("news", "headline_pause_s", "--news-headline-pause", 1.2,
           "Silence between headlines when several are read, each one's key words on the "
           "matrix (mowca/pacer.py)", type=float, metavar="S"),
    # --- exact calculations (mowca/calc.py) and LLM tool calling (mowca/tools.py)
    Option("calc", "enabled", "--calc", True,
           "Exact calculations: arithmetic, units, world time and dates are computed and the "
           "result added to the question, instead of the LLM guessing (on/off)",
           type=on_off, metavar="on|off"),
    Option("tools", "enabled", "--tools", False,
           "Let the LLM call tools: calculations and the house's live facts (machines, jobs, "
           "battery). Needs a tool-capable LLM, e.g. Qwen3-30B-A3B (on/off)",
           type=on_off, metavar="on|off"),
    Option("tools", "timeout_s", "--tools-timeout-secs", 5.0,
           "Give up on a tool call after this long (the LLM then says it couldn't)",
           type=float, metavar="S"),
    # --- deep answers (mowca/deep.py)
    # --- Irish said in an Irish voice (mowca/irish.py; abair.ie, [sources.abair])
    Option("irish", "enabled", "--irish", True,
           "\"How do you say thank you in Irish?\": the Irish (the fast LLM, place names "
           "checked against the gazetteer) said by abair.ie's Irish voice; \"again\", "
           "\"slower\", \"check that with the Spark\" (needs [external]) (on/off)",
           type=on_off, metavar="on|off"),
    Option("irish", "translate_with", "--irish-translate-with", "deep",
           "Who works out the Irish: llm (the fast LLM, ~0.1 s) or deep (the Spark, thinking "
           "off: 0.4-1.0 s idle, ~0.9 s median and up to 1.3 s while it answers other "
           "questions — much better Irish; needs [deep]). Either way the lead-in is said "
           "while it works", metavar="llm|deep"),
    Option("irish", "voice", "--irish-voice", "ga_MU_nnc_piper",
           "abair.ie's voice: ga_MU_nnc_piper (Neasa, Munster), ga_UL_anb_piper (Ulster), "
           "ga_CO_snc_piper (Connacht), ga_MU_dms_piper (Munster, male)", metavar="NAME"),
    # --- Japanese said in a Japanese voice (mowca/voicevox.py; VOICEVOX on macbox)
    Option("voicevox", "enabled", "--voicevox", False,
           "\"How do you say coffee in Japanese?\", \"how do you pronounce 雲?\", "
           "\"pronounce it\": the Japanese (the dictionary's word, else the fast LLM's) said "
           "by the VOICEVOX Engine's Japanese voice; \"again\", \"slower\" (on/off)",
           type=on_off, metavar="on|off"),
    Option("voicevox", "base_url", "--voicevox-url", "http://localhost:50021",
           "The VOICEVOX Engine (deploy/voicevox/README.md)", metavar="URL"),
    Option("voicevox", "speaker", "--voicevox-speaker", 14,
           "The voice: a VOICEVOX style id — 14 冥鳴ひまり, 29 No.7 (announcer), 13 青山龍星 "
           "(male), 11 玄野武宏 (male), 2 四国めたん; all of them: curl URL/speakers",
           type=int, metavar="ID"),
    Option("voicevox", "slow_speed", "--voicevox-slow", 0.7,
           "The speed for \"slower\" (the engine's speedScale; 1 is normal)",
           type=float, metavar="X"),
    # --- background research (mowca/doubt.py)
    Option("background", "mode", "--background", "shadow",
           "Research nobody asked for, when the fast LLM's answer may be wrong (out of date, a "
           "specific fact) and the Spark is free: off | shadow (only logged, for review: python "
           "-m mowca.doubt report) | on (the Spark checks while free, a correction is told at the "
           "next pause)", metavar="off|shadow|on"),
    Option("background", "web", "--background-web", True,
           "Background research may search the web (on/off)", type=on_off, metavar="on|off"),
    # --- remembering (mowca/memory.py)
    Option("memory", "enabled", "--memory", True,
           "\"Remember that Sam is my son\": facts the household tells Mowca, asked back "
           "(\"right?\") and kept for good, each its teller's (on/off)",
           type=on_off, metavar="on|off"),
    Option("memory", "path", "--memory-path", "~/.mowca/memory.db",
           "Where the facts are kept (SQLite, mode 600)", metavar="FILE"),
    Option("memory", "typed_owner", "--memory-typed-owner", "",
           "Whose facts typed ones are (--text, or no voice recognition)", metavar="NAME"),
    # --- Polish said through a translator (mowca/translate.py)
    Option("translate", "enabled", "--translate", True,
           "Under --language pl: the LLM answers in English and Bielik (macbox) says it in "
           "Polish; off: the LLM's own Polish, as before (on/off)",
           type=on_off, metavar="on|off"),
    Option("translate", "languages", "--translate-languages", ["pl"],
           "The fixed --language values translated", type=_languages, metavar="CODES"),
    Option("translate", "base_url", "--translate-url", "http://localhost:8006/v1",
           "The translator (mlx_lm.server, deploy/bielik/)", metavar="URL"),
    Option("translate", "model", "--translate-model",
           "speakleash/Bielik-11B-v3.0-Instruct-MLX-4bit", "The translator's model",
           metavar="MODEL"),
    Option("translate", "timeout_s", "--translate-timeout", 4.0,
           "A sentence not translated by then is said in English", type=float,
           metavar="SECONDS"),
    # --- heard in passing (mowca/journal.py)
    Option("journal", "enabled", "--journal", False,
           "Keep what is said near Mowca without being asked — to it, overheard while quiet, "
           "talk in the room — and have the Spark summarise it when free: who said what, "
           "when, and facts heard, less reliable than remembered ones (on/off)",
           type=on_off, metavar="on|off"),
    Option("journal", "path", "--journal-path", "~/.mowca/journal.db",
           "Where it is kept (SQLite, mode 600)", metavar="FILE"),
    Option("journal", "quiet_s", "--journal-quiet", 600.0,
           "A stretch of talk is summarised after this many seconds with nothing said",
           type=float, metavar="SECONDS"),
    Option("journal", "max_span_s", "--journal-max-span", 3600.0,
           "A longer stretch is summarised in parts of at most this many seconds",
           type=float, metavar="SECONDS"),
    Option("journal", "unaddressed", "--journal-unaddressed", True,
           "Keep talk not said to Mowca too (the address gate's; nobody in view) (on/off)",
           type=on_off, metavar="on|off"),
    Option("deep", "enabled", "--deep", False,
           "Deep answers: \"think it through: …\" / \"ask the Spark …\" (or yes to the LLM's "
           "offer) sends the question to a slower, stronger LLM in the background; the answer "
           "is told at the next pause (on/off)", type=on_off, metavar="on|off"),
    Option("deep", "base_url", "--deep-url", "http://localhost:8001/v1",
           "OpenAI-compatible endpoint of the deep LLM", metavar="URL"),
    Option("deep", "model", "--deep-model", "", "Model name at that endpoint", metavar="MODEL"),
    Option("deep", "thinking", "--deep-thinking", True,
           "Let the deep LLM reason before answering (Qwen3 thinking mode; better, ~3x slower) "
           "(on/off)", type=on_off, metavar="on|off"),
    Option("deep", "web", "--deep-web", True,
           "\"Think this through\" may search the web and read pages (DuckDuckGo, "
           "[sources.duckduckgo]): the Spark decides when — what may have changed since it was "
           "trained (on/off)", type=on_off, metavar="on|off"),
    Option("deep", "offer", "--deep-offer", True,
           "The LLM may offer to think it through (rarely); a yes sends the question (on/off)",
           type=on_off, metavar="on|off"),
    Option("deep", "context_turns", "--deep-context-turns", 10,
           "Recent exchanges sent along, so \"think that through\" knows what \"that\" is",
           type=int, metavar="N"),
    Option("deep", "max_jobs", "--deep-max-jobs", 3,
           "Questions thought about at the same time", type=int, metavar="N"),
    Option("deep", "timeout_s", "--deep-timeout-secs", 300.0,
           "Give up on a deep answer after this long (and say so)", type=float, metavar="S"),
    # --- exploring the machines (mowca/explore.py, deploy/hosts)
    Option("explore", "enabled", "--explore", False,
           "Explore the machines through Mowca's read-only account on each (deploy/hosts): "
           "folder sizes, busiest processes, ping times as tools, and open questions "
           "(\"which folder grew?\") investigated on the Spark with checked commands. Needs "
           "[house] and [tools]; investigating needs [deep] (on/off)",
           type=on_off, metavar="on|off"),
    Option("explore", "max_steps", "--explore-max-steps", 8,
           "Tool calls (commands) the investigator may make for one question",
           type=int, metavar="N"),
    # --- Mowca's own battery in the voice loop (mowca/power.py; the gauge daemon and
    # its thresholds are [battery], read by python -m mowca.battery)
    Option("power", "enabled", "--battery", True,
           "Answer about Mowca's own battery, warn when low, confirm full charge, show the "
           "gauge on the display — from the battery daemon's estimate (on/off)",
           type=on_off, metavar="on|off"),
    Option("power", "announce", "--battery-announce", True,
           "Say battery low / almost empty / fully charged unprompted (on/off)",
           type=on_off, metavar="on|off"),
    # --- display
    Option("display", "backend", "--display", "null",
           "Status display: null, console, hub75 (the LED matrix, docs/DISPLAY.md), terminal "
           "(the matrix drawn in the terminal), or several: hub75,terminal",
           metavar="BACKEND"),
    Option("display", "brightness", "--display-brightness", 40,
           "LED matrix brightness, percent", type=int, metavar="PERCENT"),
    Option("display", "slowdown", "--display-slowdown", 1,
           "LED matrix GPIO slowdown: raise (2-4) if the image flickers or shows noise",
           type=int, metavar="N"),
    Option("display", "rgb_order", "--display-rgb-order", "RGB",
           "LED matrix colour line order: RGB, or e.g. RBG when green and blue come out "
           "swapped (python -m mowca.activity palette shows it)", metavar="ORDER"),
    Option("display", "pio", "--display-pio", False,
           "Drive the LED matrix with the Pi 5's PIO block (less CPU) instead of RIO (on/off)",
           type=on_off, metavar="on|off"),
    Option("display", "text_panel", "--display-text-panel", True,
           "With --text: the 64x32 screen drawn at the top of the terminal (24-bit colour), "
           "the chat scrolling below — what the box would show (on/off)",
           type=on_off, metavar="on|off"),
    Option("display", "saver", "--display-saver", True,
           "The screensaver: idle, the screen shows the time on one half and the weather "
           "outside — temperature and an icon for the sky — on the other (on/off)",
           type=on_off, metavar="on|off"),
    Option("display", "saver_after_s", "--display-saver-after", 60.0,
           "Quiet seconds before the screensaver comes on", type=float, metavar="SECS"),
    Option("display", "mouth", "--display-mouth", True,
           "The face's mouth: with nothing else to show, the screen shows a mouth — grin, "
           "flat, angry, sad or cunning, from the conversation's mood or at random — and "
           "now and then over the screensaver (on/off)",
           type=on_off, metavar="on|off"),
    # --- presence (VL53L1X; mowca/presence.py)
    Option("presence", "backend", "--presence", "null",
           "Presence sensor: null (always present), vl53l1x, sim", metavar="BACKEND"),
    Option("presence", "distance_m", "--presence-distance", 3.0,
           "Someone nearer than this (and than the learned background) is present",
           type=float, metavar="M"),
    Option("presence", "margin_m", "--presence-margin", 0.3,
           "How much nearer than the background (wall, furniture) a person must be",
           type=float, metavar="M"),
    Option("presence", "enter_s", "--presence-enter-secs", 0.4,
           "Seconds someone must stay in range before they count as arrived",
           type=float, metavar="S"),
    Option("presence", "leave_s", "--presence-leave-secs", 30.0,
           "Seconds out of range before they count as gone", type=float, metavar="S"),
    Option("presence", "quiet_s", "--presence-quiet-secs", 60.0,
           "The session also needs this many seconds without anyone speaking before it "
           "ends (talking from outside the sensor's view keeps it going)",
           type=float, metavar="S"),
    Option("presence", "gate_listening", "--presence-gate", True,
           "Listen only while someone is present (on/off)", type=on_off, metavar="on|off"),
    Option("presence", "greeting", "--presence-greeting", True,
           "Greet arrivals with an AI-written line (on/off)", type=on_off, metavar="on|off"),
    Option("presence", "opener", "--presence-opener", "engage",
           "On arrival: engage (start a conversation: a question, a challenge) or greet "
           "(a greeting with the news held for it)", metavar="engage|greet"),
    Option("presence", "greet_cooldown_s", "--presence-greet-cooldown", 600.0,
           "At most one greeting per this many seconds", type=float, metavar="S"),
    Option("presence", "i2c_bus", "--presence-i2c-bus", 1, "I2C bus of the sensor",
           type=int, metavar="N"),
    Option("presence", "i2c_address", "--presence-address", 0x29, "I2C address of the sensor",
           type=lambda v: int(v, 0), metavar="ADDR"),
    Option("presence", "xshut_gpio", "--presence-xshut-gpio", 5,
           "BCM pin wired to XSHUT, used to reset the sensor (-1 = not wired)",
           type=int, metavar="BCM"),
    Option("address", "enabled", "--address", False,
           "Answer only what is said to Mowca: its name, or within a conversation (on/off)",
           type=on_off, metavar="on|off"),
    Option("address", "window_s", "--address-window", 30.0,
           "A conversation goes on this many seconds after Mowca last spoke: no name needed",
           type=float, metavar="S"),
    Option("address", "stt_hint", "--address-hint", address.HINT,
           "Whisper's prompt, so it spells the name (empty: none)", metavar="TEXT"),
)

# `python -m mowca --help` ends with these, basic to involved. Each must parse
# against the real flags — tests/test_options.py checks, so keep them current
# whenever a flag changes.
EXAMPLES: tuple[tuple[str, str], ...] = (
    ("", "everything from config.toml (English, Kokoro)"),
    ("--list-models", "what the backends can run: models, voices, sample rates"),
    ("--text", "type instead of speaking: the same Mowca, replies printed (/help)"),
    ("--display console", "print listening / thinking / speaking states"),
    ("--display hub75 --display-rgb-order RBG",
     "the LED matrix: status strip + the answer, very short (docs/DISPLAY.md)"),
    ("--list-models all --language en", "every English voice speaches has or can download"),
    ("--install-model piper-en_US-bryce-medium", "download a voice into speaches, then:"),
    ("--tts piper-en_US-bryce-medium", "…speak with it (voice and sample rate looked up)"),
    ("--remove-model piper-en_US-bryce-medium", "delete it again from speaches"),
    ("--language pl", "Polish everywhere; Kokoro has none, so a Piper voice speaks"),
    ("--tts piper-pl_PL-darkman-medium --language pl",
     "a specific speaches model, even one with no [tts.*] table"),
    ("--auto-language en,pl --voice en=bf_emma",
     "detect English/Polish per utterance; a different English voice"),
    ("--interrupt-rms 1200 --vad-stop-secs 0.4 --volume 7",
     "tuning: easier barge-in, more patient with pauses, quieter"),
    ("--presence vl53l1x --presence-distance 2 --presence-greeting off",
     "listen only to someone within 2 m of the sensor, without greeting them"),
    ("--presence null", "ignore the presence sensor: always listening"),
    ("--lan-jobs mqtt --lan-jobs-broker 192.168.1.10",
     "LAN jobs from the house MQTT broker: answers and unprompted failure reports"),
    ("--news on --news-index-with deep",
     "the news archive, kept for good: \"what's on this weekend?\" (needs --external on)"),
    ("--deep on --deep-url http://192.168.1.30:8001/v1 --deep-model Qwen3.8-Flash-Next",
     "deep answers from the DGX Spark: \"think it through: …\""),
    ("--external on --external-wikipedia-contact you@example.com",
     "curated external sources: \"What's in Wikipedia news?\""),
    ("--tools on", "let the LLM call tools (calculations, house facts, jobs, battery)"),
    ("--house on", "house facts: \"how full is the NAS?\", \"is the server up?\" (tools.toml)"),
    ("--explore on", "folder sizes, busiest processes, pings; open questions about the "
     "machines investigated on the Spark (deploy/hosts)"),
    ("--turn-detector silence --turn-silence-secs 0.4",
     "compare: end turns on a fixed pause instead of Smart Turn"),
    ("--config config.toml --config config.mac.toml",
     "config.toml, with speaches (STT+TTS) moved by a two-line overlay file"),
    ("--stt-url http://192.168.1.20:8000/v1 --tts-url http://192.168.1.20:8000/v1",
     "the same switch without a file, for one run"),
    ("--auto-language en,pl,fr --tts kokoro --voice fr=ff_siwis "
     "--personality tech_assistant.txt --interrupt-rms 1200 --display console",
     "three languages (French added on Kokoro), another persona, tuned barge-in"),
)


def examples_epilog() -> str:
    lines = ["examples:"]
    for args, what in EXAMPLES:
        command, rows = "  python -m mowca", []
        pairs = re.findall(r"--\S+(?: [^-\s]\S*)?", args)  # a flag and its value stay together
        for word in pairs:  # wrap long ones with shell continuations
            if len(command) + len(word) > 76:
                rows.append(command + " \\")
                command = "      "
            command += " " + word
        lines += [*rows, command, f"      # {what}"]
    lines += ["", "Every flag overrides the config.toml key named in its help, for this run "
              "only.", "Languages, voices and TTS models: docs/VOICES.md."]
    return "\n".join(lines)


# Flags that are deliberately not settings.
EXEMPT_FLAGS = {
    "--config": "selects the config file(s) themselves (same as $MOWCA_CONFIG)",
    "--list-models": "an action that prints and exits",
    "--install-model": "an action on the speaches server, then exits",
    "--remove-model": "an action on the speaches server, then exits",
    "--text": "a way to run (typed, no audio), not a setting",
    "--quiet": "part of --text: how much it prints",
}

SECTIONS = tuple(dict.fromkeys(o.section for o in OPTIONS if o.section != ENGINE))


def dest(flag: str) -> str:
    return flag.lstrip("-").replace("-", "_")


def _now(option: Option, config: Mapping | None) -> str:
    """This setting as a run without the flag would get it: from config.toml,
    else the built-in default. [tts.*] keys are read from the preferred engine."""
    label, table = f"[{option.section}] {option.key}", {}
    if config is not None:
        table = config.get(option.section, {})
        if option.section == ENGINE:
            engine = config.get("tts", {}).get("engine")
            label = f"[tts.{engine}] {option.key}"
            table = config.get("tts", {}).get(engine, {})
    if isinstance(table, Mapping) and option.key in table:
        return f"{label} = {table[option.key]!r}"
    if option.default is REQUIRED:
        return f"{label} not set — required"
    if option.default is None:
        return f"{label} unset"
    return f"{label} = {option.default!r} (built-in)"


def given(args: argparse.Namespace, config: Mapping | None) -> list[str]:
    """This run's flags, each with what the config file would have given instead:
    "--tts chatterbox (instead of [tts] engine = 'kokoro')" — for "how were you started?"."""
    out, seen = [], set()
    tts, chosen = (config or {}).get("tts", {}), config
    if isinstance(tts.get(args.tts), Mapping):       # --voice: of the engine this run uses
        chosen = {**config, "tts": {**tts, "engine": args.tts}}
    for option in OPTIONS:
        value = getattr(args, dest(option.flag), None)
        if value is None or option.flag in seen:
            continue
        seen.add(option.flag)
        if isinstance(value, (list, tuple)):
            value = ",".join(map(str, value)) or "(the configured languages)"
        out.append(f"{option.flag} {value} (instead of "
                   f"{_now(option, chosen if option.section == ENGINE else config)})")
    return out + [f"--{flag}" for flag in ("text", "quiet") if getattr(args, flag, False)]


def add_arguments(parser: argparse.ArgumentParser, config: Mapping | None = None) -> None:
    """One flag per setting; defaults stay None so 'not given' is detectable.

    Each flag's help ends with "now: …" — what this run gets without the flag.
    config: the config.toml the run would use (None: no file, built-ins only).
    """
    parser.add_argument("--config", metavar="FILE", action="append",
                        help="Config file (default: $MOWCA_CONFIG, else ./config.toml). "
                             "Repeatable: later files override earlier ones key by key, so "
                             "a small file can switch e.g. just the speaches server")
    by_flag: dict[str, list[Option]] = {}
    for option in OPTIONS:
        by_flag.setdefault(option.flag, []).append(option)
    language = parser.add_mutually_exclusive_group()
    for flag, options in by_flag.items():
        first = options[0]
        now = "; ".join(_now(o, config) for o in options)
        help_text = f"{first.help}. Now: {now}"
        if flag == "--auto-language":
            language.add_argument(
                flag, nargs="?", const="", type=_languages, metavar="CODES",
                help="Detect the language per utterance, within CODES (e.g. en,pl; first = "
                     f"fallback) or [stt] languages when omitted. Now: {now}")
        elif flag == "--language":
            language.add_argument(flag, metavar=first.metavar, help=help_text)
        elif flag == "--voice":
            parser.add_argument(flag, action="append", metavar=first.metavar, help=help_text)
        else:
            parser.add_argument(flag, type=first.type, metavar=first.metavar, help=help_text)
    parser.add_argument(
        "--list-models", nargs="?", const="installed", choices=["installed", "all"],
        metavar="installed|all",
        help="List the STT, LLM and TTS models the backends can run (with voices), and "
             "exit; 'all' adds downloadable TTS models. Filter with --language CODE")
    parser.add_argument(
        "--install-model", metavar="MODEL",
        help="Download a model into speaches and exit — a TTS model onto the [tts] server, a "
             "Whisper model onto the [stt] server; full id or short (piper-en_US-bryce-medium)")
    parser.add_argument(
        "--remove-model", metavar="MODEL",
        help="Delete a model from speaches and exit; refuses one the config uses")
    parser.add_argument(
        "--text", action="store_true",
        help="Text mode: type to Mowca and read its replies — no microphone, STT, TTS or "
             "presence sensor, everything else as in the voice loop (tools, notes, battery, "
             "external sources, unprompted news). /arrive, /leave, /quit")
    parser.add_argument(
        "--quiet", action="store_true",
        help="With --text: only the conversation, without the grey lines showing notes, "
             "tool calls and external requests (those stay in ~/.mowca/logs/text.log)")


def check_known_keys(config: Mapping) -> None:
    """A voice-loop key without an Option has no flag — and is usually a typo."""
    for section in SECTIONS:
        table = config.get(section, {})
        known = {o.key for o in OPTIONS if o.section == section}
        for key, value in table.items():
            if section == "tts" and isinstance(value, Mapping):
                engine_keys = {o.key for o in OPTIONS if o.section == ENGINE}
                for engine_key in value:
                    if engine_key not in engine_keys:
                        raise ValueError(f"[tts.{key}] {engine_key} is not a setting "
                                         f"(known: {', '.join(sorted(engine_keys))})")
            elif key not in known:
                raise ValueError(f"[{section}] {key} is not a voice-loop setting "
                                 f"(known: {', '.join(sorted(known))})")


def merge(config: Mapping, args: argparse.Namespace) -> dict:
    """config.toml + this run's plain flags + defaults. Speech flags (language,
    TTS engine/voice/rate/URL) are left to speech.apply_overrides."""
    check_known_keys(config)
    merged = copy.deepcopy(dict(config))
    for option in OPTIONS:
        if option.section == ENGINE:
            continue
        table = merged.setdefault(option.section, {})
        value = getattr(args, dest(option.flag), None)
        if value is not None and not option.speech:
            table[option.key] = value
        if option.key not in table:
            if option.default is REQUIRED:
                if option.speech and getattr(args, dest(option.flag), None) is not None:
                    continue  # e.g. --tts-url supplies [tts] base_url in apply_overrides
                raise ValueError(f"[{option.section}] {option.key} is required — set it in "
                                 f"config.toml or pass {option.flag}")
            if option.default is not None:
                table[option.key] = copy.copy(option.default)
    return merged
