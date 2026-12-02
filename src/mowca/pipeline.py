"""
Mowca voice loop — edge client (all heavy inference on the GPU backend).

Runs on the Raspberry Pi 5. Audio I/O, VAD, end-of-turn, presence and Pipecat
orchestration are local; STT, LLM, and TTS are OpenAI-compatible HTTP endpoints,
each placed by its own base_url in config.toml ([stt], [llm], [tts]) — today
all three on gpubox, the GPU machine on the same LAN. The display is the
pluggable StatusDisplay (the HUB75 LED matrix: Hub75Display, docs/DISPLAY.md).

    mic -> presence gate -> MicGate (bargein.py) -> STT ([stt] speaches :8000,
        faster-whisper) -> NoiseFilter (replies.py: Whisper's "You", and its "Thank
        you." from under 0.65 s, are a noise)
        [-> VoiceListener, who is speaking, in parallel with STT (voices.py)]
        [-> LanguageRouter, when auto-detecting the language]
        -> user aggregator (Silero VAD + Smart Turn, mowca/turns.py)
        -> ReplyMender (replies.py: a cut-off reply put back as heard)
        -> TimeStamper (clock.py; time and voice) -> rules answered in code (counting,
           Irish: irish.py, Japanese: voicevox.py) -> context injectors (inject.py:
           calculations, LAN jobs, exploring, house facts, deep answers,
           battery, itself, the weather, writing and colours, the news, corrections —
           notes appended)
        -> HistoryKeeper (history.py: the conversation fits the LLM's window)
        -> LLM ([llm] llama-server :8091, Qwen3-30B-A3B-Instruct-2507, MoE; bench/llm/RESULTS.md)
        -> StampScrubber, ReplyRecorder, the keepers (promises, the Spark,
           screen claims), Pacer (pacer.py: news line by line), ScreenWriter (screen.py)
        -> TTS ([tts] engine: speaches :8000, Kokoro bm_george; one service per
           engine in use, switched per turn)
        -> speakers (reSpeaker XVF3800 audio out -> HW-576 mono amp -> two speakers in series)
    beside it: the presence monitor (sessions, greeting), the house collector, the
    news reader (newsarchive.py: feeds every 15 min, indexed on the Spark),
    the battery follower (display gauge) and the announcer, which tells job and
    house problems, battery warnings and deep answers at the next pause.

Language and TTS come from config.toml, overridable per run (mowca/speech.py,
docs/VOICES.md):
    python -m mowca                                # config: English, Kokoro
    python -m mowca --language pl                  # Polish everywhere
    python -m mowca --tts piper-pl_PL-gosia-medium --language pl
    python -m mowca --auto-language en,pl          # detect; Kokoro en, Piper pl

Setup (see README.md):
    # Pi/Debian: sudo apt install portaudio19-dev
    python3 -m venv venv && source venv/bin/activate
    pip install -e ".[dev]"
    cp config.sample.toml config.toml   # then edit: backend host, audio
    python -m mowca

Notes:
    - TTS playback goes out the ReSpeaker's line-out so its hardware AEC has
      its reference signal — that's what makes barge-in work near the speaker.
    - VAD params and MicGateProcessor threshold depend on the room and the box's
      placement; re-tune them for yours ([vad], [audio]).
"""

import argparse
import asyncio
import contextlib
import functools
import json
import math
import os
import re
import sys
import textwrap
import threading
import time
import tomllib
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import numpy as np
import pipecat.services.openai.tts as _openai_tts_module
from loguru import logger
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    AudioRawFrame,
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InterruptionFrame,
    LLMMessagesAppendFrame,
    LLMMessagesUpdateFrame,
    LLMUpdateSettingsFrame,
    OutputAudioRawFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.service_switcher import ServiceSwitcher, ServiceSwitcherStrategyManual
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.openai.stt import OpenAISTTService
from pipecat.services.openai.tts import OpenAITTSService
from pipecat.transcriptions.language import Language
from pipecat.transports.base_output import BaseOutputTransport
from pipecat.transports.local.audio import (
    LocalAudioOutputTransport,
    LocalAudioTransport,
    LocalAudioTransportParams,
)

from mowca import activity as status_strip
from mowca import (
    address,
    announce,
    bargein,
    board,
    brightness,
    busy,
    calc,
    catalog,
    clock,
    colours,
    control,
    counting,
    currency,
    deep,
    doubt,
    encyclopedia,
    explore,
    external,
    gaeilge,
    glyphs,
    headlines,
    history,
    house,
    i2cbus,
    images,
    inject,
    introspect,
    inventory,
    irish,
    japanese,
    journal,
    lan_jobs,
    legend,
    memory,
    mouth,
    music,
    newsarchive,
    options,
    pacer,
    playback,
    power,
    presence,
    provenance,
    replies,
    saver,
    screen,
    sounds,
    spoken,
    sttbench,
    sun,
    textchat,
    timers,
    tools,
    translate,
    trivia,
    turns,
    voices,
    voicevox,
    weather,
    web,
)
from mowca.display import DisplayState, StatusDisplay, build_display
from mowca.speech import EXTRAS as speech_extras
from mowca.speech import (
    LANGUAGE_NAMES,
    AutoLanguageSTTService,
    LanguageRouter,
    SpeechConfig,
    WordlessFilter,
    answer_language,
    apply_overrides,
    current_instruction,
    reply_instruction,
    sound_filter,
    sounds_instruction,
    speech_config,
)
from mowca.speech import TRANSLATED as speech_translated


# --------------------------------------------------------------------------
# Configuration — private config.toml (gitignored), template: config.sample.toml
# Search order: --config (repeatable: later files override earlier ones, key by
# key — e.g. a two-line file moving speaches to another host), $MOWCA_CONFIG,
# ./config.toml. Every setting also has a command-line flag (mowca/options.py —
# keep the two in parity).
# --------------------------------------------------------------------------
def _config_paths(paths: list[str] | None = None) -> list[Path]:
    if paths:
        return [Path(p) for p in paths]
    env = os.environ.get("MOWCA_CONFIG")
    return [Path(env) if env else Path.cwd() / "config.toml"]


def _describe(paths: list[Path]) -> str:
    return " + ".join(str(p) for p in paths)


def overlay(base: dict, top: dict) -> dict:
    """top over base: tables merge key by key, anything else is replaced."""
    merged = dict(base)
    for key, value in top.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = overlay(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(paths: list[str] | None = None) -> dict:
    config: dict = {}
    for config_path in _config_paths(paths):
        if not config_path.exists():
            raise SystemExit(
                f"Config file not found: {config_path}\n"
                "Copy config.sample.toml to config.toml and edit it "
                "(backend endpoints, audio device). Or use --config / $MOWCA_CONFIG."
            )
        with config_path.open("rb") as f:
            config = overlay(config, tomllib.load(f))
    return config


def build_speech(config: dict, args: argparse.Namespace) -> SpeechConfig:
    """[stt]/[tts] with this run's speech flags folded in, validated."""
    stt, tts = apply_overrides(
        config["stt"], config["tts"],
        language=args.language,
        auto_languages=args.auto_language,
        engine=args.tts,
        voices=args.voice,
        sample_rate=args.tts_sample_rate,
        sounds=args.tts_sounds,
        sounds_rate=args.tts_sounds_rate,
        tts_url=args.tts_url,
    )
    speech = speech_config(stt, tts)
    # what this run speaks with, for whoever reads the config after — "are you using
    # Chatterbox?" got "no, Kokoro", read from the file under --tts chatterbox
    config["stt"], config["tts"] = stt, tts
    # speaches voices aren't in pipecat's OpenAI allowlist:
    for engine in speech.engines:
        for voice in engine.voices.values():
            _openai_tts_module.VALID_VOICES[voice] = voice
    return speech


VOICE_LOG = announce.MOWCA_DIR / "logs" / "voice.log"


class Teller(NamedTuple):
    """Something with news to tell unprompted — at the next pause, or with the
    arrival greeting: anything with unannounced(now) and mark_announced(keys)."""

    store: object
    about: str
    prompt: Callable[[list[str], str], str]
    addendum: Callable[[list[str], str], str]
    greeting_only: bool = False      # told with the arrival greeting, never at a pause
    at_greeting: bool = True         # False: never told to whoever walks up next
    answers: bool = False            # an answer someone asked for: the conversation goes on


class MicGateProcessor(FrameProcessor):
    """
    While the bot is speaking, drops mic audio whose RMS is below the threshold —
    the residual echo that survives the XVF3800's echo cancellation — but a frame
    over it opens the gate for `hold_ms`, so the whole word reaches the VAD, and so does
    a steady voice under it, with the frames just dropped going first (bargein.py: why,
    and the per-reply log line that tunes the threshold).

    Tune via `[audio] interrupt_rms_threshold` and `barge_in_hold_ms` (the steady voice:
    `barge_in_steady_rms`, `barge_in_steady_frames`):
      raise the threshold → harder to barge in, less self-interruption
      lower it → easier to barge in, more risk of self-interruption
    """

    def __init__(self, threshold: int, hold_ms: int = 300,
                 log: Callable[[str], None] | None = None,
                 steady_rms: int = 0, steady_frames: int = 5) -> None:
        super().__init__()
        self.gate = bargein.Gate(threshold, hold_ms / 1000, steady_rms=steady_rms,
                                 steady_frames=steady_frames)
        self._log = log or (lambda m: None)
        # the pre-roll: frames dropped in the last window
        self._dropped: deque[Frame] = deque(maxlen=bargein.PREROLL_FRAMES)

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, BotStartedSpeakingFrame):
            if not self.gate.speaking:
                self.gate.start()
        elif isinstance(frame, BotStoppedSpeakingFrame):
            line = self.gate.stop()
            if line:
                self._log(line)
        elif isinstance(frame, InterruptionFrame):
            self.gate.interrupted()
        elif isinstance(frame, EndFrame | CancelFrame):   # stopped mid-reply: still said
            line = self.gate.stop()
            if line:
                self._log(line + " (the voice loop stopped)")
        elif isinstance(frame, AudioRawFrame) and direction == FrameDirection.DOWNSTREAM:
            if not self.gate.admit(bargein.rms(frame.audio)):
                if self.gate.speaking:
                    self._dropped.append(frame)
                return
            if self.gate.opened:                  # the word's start, dropped a moment ago
                for held in self._dropped:
                    await self.push_frame(held, direction)
            self._dropped.clear()
        await self.push_frame(frame, direction)


class VolumeProcessor(FrameProcessor):
    """Scales outgoing TTS audio. gain = level / 10 (0 = mute, 10 = full PCM), read for each
    chunk: changed by voice (control.py), it applies from the next one."""

    def __init__(self, volume: control.VoiceVolume) -> None:
        super().__init__()
        self._volume = volume

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        gain = self._volume.gain
        if isinstance(frame, OutputAudioRawFrame) and gain != 1.0:
            # numpy: ~14 µs a 40 ms chunk on the Pi, against ~420 µs sample by sample
            samples = np.frombuffer(frame.audio, np.int16, len(frame.audio) // 2)
            frame.audio = np.clip(samples * gain, -32768, 32767).astype(np.int16).tobytes()
        await self.push_frame(frame, direction)


# The speaker's period: PortAudio's default for the reSpeaker is 8 ms, which ALSA made a
# 475-frame (9.9 ms) buffer, so after each of Pipecat's 40 ms writes the event loop had
# 10 ms to come back with the next one — a busy turn (the news) missed it and the speaker
# ran dry mid-word: pops and crackles from clean audio. Two 20 ms periods
# leave 20-40 ms, for at most 30 ms more before speech starts.
OUT_PERIOD_S = 0.02
DRY_LOG_S = 10.0             # running dry is logged at most this often


class _RoomyOutput(LocalAudioOutputTransport):
    """Pipecat's PyAudio output with a period of OUT_PERIOD_S, a word in the log when the
    speaker runs dry while there is something to say, and every chunk watched for cuts
    and jumps (playback.Watch; record_out keeps each run as played)."""

    record_out = ""                                        # set by RoomyAudioTransport

    async def setup(self, setup) -> None:
        await BaseOutputTransport.setup(self, setup)       # the stream opened here instead
        self._period = int(self.sample_rate * OUT_PERIOD_S)
        self._out_stream = self._py_audio.open(
            format=self._py_audio.get_format_from_width(2),
            channels=self._params.audio_out_channels,
            rate=self.sample_rate,
            output=True,
            output_device_index=self._params.output_device_index,
            frames_per_buffer=self._period,
        )
        self._dry, self._dry_said, self._wrote = 0, time.monotonic(), False
        self._watch = playback.Watch(self.sample_rate, self._params.audio_out_channels,
                                     record=self.record_out or None, log=logger.info,
                                     warn=logger.warning)

    def _write(self, audio: bytes) -> None:
        stream = self._out_stream
        dry = self._wrote and stream.get_write_available() >= 2 * self._period
        stream.write(audio)
        self._wrote = True
        self._watch.feed(audio)
        if dry and audio.strip(b"\0"):                     # unheard in silence
            self._dry += 1
            if time.monotonic() - self._dry_said > DRY_LOG_S:
                logger.warning(f"audio out: the speaker ran dry {self._dry} time(s) in "
                               f"speech — the event loop was late with the next chunk")
                self._dry, self._dry_said = 0, time.monotonic()

    async def process_frame(self, frame, direction) -> None:
        if isinstance(frame, InterruptionFrame) and getattr(self, "_watch", None) is not None:
            self._watch.interrupted()           # cut short on purpose: no glitch
        await super().process_frame(frame, direction)

    async def cleanup(self) -> None:
        if getattr(self, "_watch", None) is not None:
            self._watch.end()                   # stopped mid-run: its line and WAV still
        await super().cleanup()

    async def write_audio_frame(self, frame) -> bool:
        if self._out_stream:
            await self.get_event_loop().run_in_executor(self._executor, self._write,
                                                        frame.audio)
            return True
        return False


class RoomyAudioTransport(LocalAudioTransport):
    """LocalAudioTransport with _RoomyOutput."""

    def __init__(self, *args, record_out: str = "", **kw) -> None:
        super().__init__(*args, **kw)
        self._record_out = record_out

    def output(self) -> FrameProcessor:
        if not self._output:
            self._output = _RoomyOutput(self._pyaudio, self._params)
            self._output.record_out = self._record_out
        return self._output


class DisplayFrameProcessor(FrameProcessor):
    """Maps pipeline events onto StatusDisplay states.

    The coarse turn states for the pluggable display (null/console/hub75). The
    matrix's status strip comes from activity.StageObserver instead; drawing these
    states on the matrix's screen (rows 0–29) is still to do (docs/DISPLAY.md).
    """

    def __init__(self, display: StatusDisplay) -> None:
        super().__init__()
        self._display = display

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)

        match frame:
            case UserStartedSpeakingFrame():
                await self._display.set_state(DisplayState.LISTENING)
            case UserStoppedSpeakingFrame():
                await self._display.set_state(DisplayState.TRANSCRIBING)
            case BotStartedSpeakingFrame():
                await self._display.set_state(DisplayState.SPEAKING)
            case BotStoppedSpeakingFrame():
                await self._display.set_state(DisplayState.IDLE)

        await self.push_frame(frame, direction)


def _place_weather(ext, weather_cfg: dict, llm_cfg: dict):
    """ "The weather in Dingle": the gazetteer, the fast LLM to say which place is meant,
    Met Éireann's point forecast ([sources.metpoint]); None when that source is off."""
    from mowca import places

    src = ext.sources.get(weather.POINT)
    if src is None or not src.enabled:
        logger.info("weather: places by name off — needs [sources.metpoint] in external.toml")
        return None
    gazetteer = places.Gazetteer()
    home = weather_cfg["county"].title()
    names = sum(map(len, gazetteer.by_name.values()))
    logger.info(f"weather: any place in Ireland by name ({names} names), Met Éireann's "
                f"point forecast")
    return weather.PlaceWeather(
        ext, gazetteer,
        lambda said: places.ask_which(llm_cfg["base_url"], llm_cfg["model"], said, home),
        home=home, log=logger.info)


def _irish(cfg: dict, ext, llm_cfg: dict, deep_cfg: dict, place_weather, show, text: bool,
           gaeilge_desk=None, loudness=None):
    """ "How do you say thank you in Irish?" — abair.ie's voice ([irish], [sources.abair]);
    None when off. With the Irish dictionaries (gaeilge.py) the translator gets their
    word for what was asked, and what was said is remembered for "and its plural?"."""
    if not cfg["enabled"]:
        logger.info("irish: off")
        return None
    src = ext.sources.get(irish.SOURCE) if ext is not None else None
    if src is None or not src.enabled:
        logger.info("irish: off — needs [external] and [sources.abair] on in external.toml")
        return None
    from mowca import places

    gazetteer = place_weather.gazetteer if place_weather is not None else places.Gazetteer()
    spark = (irish.llm_translator(deep_cfg["base_url"], deep_cfg["model"], timeout=40,
                                  thinking_off=True) if deep_cfg["enabled"] else None)
    by_spark = cfg["translate_with"] == "deep" and spark is not None
    if cfg["translate_with"] == "deep" and spark is None:
        logger.info("irish: [deep] is off — translating with the fast LLM instead")
    translate = spark if by_spark else irish.llm_translator(llm_cfg["base_url"],
                                                            llm_cfg["model"])
    logger.info(f"irish: abair.ie, voice {cfg['voice']}; translated by "
                f"{'the Spark' if by_spark else 'the fast LLM'}, place names checked; "
                f"the Spark {'on request' if spark else 'off'}")
    return irish.IrishSpeaker(
        irish.Abair(ext, cfg["voice"], log=logger.info), translate, spark=spark,
        gazetteer=gazetteer, show=show, paced=not text, log=logger.info,
        extract=irish.llm_extractor(llm_cfg["base_url"], llm_cfg["model"]),
        glossary=gaeilge_desk.glossary if gaeilge_desk is not None else None,
        remember=(lambda said: gaeilge.LAST.remember(said, time.monotonic()))
        if gaeilge_desk is not None else None, loudness=loudness)


def _voicevox(cfg: dict, llm_cfg: dict, japanese_desk, show, text: bool, loudness=None):
    """ "How do you say coffee in Japanese?" — the VOICEVOX Engine's voice ([voicevox]);
    None when off. Unreachable at start, it is still used: the engine may come up later,
    and until then the Japanese is spelt out."""
    if not cfg["enabled"]:
        logger.info("voicevox: off")
        return None
    voice = voicevox.Voicevox(cfg["base_url"], cfg["speaker"], log=logger.info)
    try:
        version, name = voice.about()
        provenance.VOICEVOX = (f"the VOICEVOX engine on the LAN ({cfg['base_url']}), "
                               f"VOICEVOX:{name.split(' (')[0]}'s voice, to say the Japanese")
        logger.info(f"voicevox: {version} at {cfg['base_url']}, voice {name} "
                    f"({cfg['speaker']}); words from "
                    f"{'the dictionary' if japanese_desk is not None else 'the fast LLM'}")
    except voicevox.VoicevoxError as exc:
        logger.warning(f"voicevox: not reachable — {exc}; Japanese is spelt out until it is "
                       "(deploy/voicevox/README.md)")
    return voicevox.JapaneseSpeaker(
        voice, voicevox.llm_translator(llm_cfg["base_url"], llm_cfg["model"]),
        desk=japanese_desk, show=show, paced=not text, log=logger.info, loudness=loudness,
        slow_speed=cfg["slow_speed"],
        extract=voicevox.llm_extractor(llm_cfg["base_url"], llm_cfg["model"]),
        want=voicevox.llm_wanted(llm_cfg["base_url"], llm_cfg["model"]))


async def _translator(cfg: dict, speech: SpeechConfig, language: str):
    """[translate]: the fixed language's voice gets Mowca's English translated — under
    `--language pl` only (cfg languages); none for English, auto_language, or when the
    translator can't be reached at start (then the LLM speaks the language itself)."""
    if not cfg["enabled"] or speech.auto_language or language not in cfg["languages"]:
        return None
    name = LANGUAGE_NAMES.get(language, language)
    translator = translate.Translator(cfg["base_url"], cfg["model"], language,
                                      cfg["timeout_s"], log=logger.info)
    try:
        about = await asyncio.to_thread(translator.about)
    except Exception as exc:  # down: as before, the LLM answers in the language itself
        logger.warning(f"translate: {cfg['base_url']} not reachable ({exc!r}) — the LLM "
                       f"answers in {name} itself")
        return None
    speech_translated.add(language)
    logger.info(f"translate: {name} — the LLM answers in English, said in {name}: {about}")
    return translator


def _voices(cfg: dict):
    """Speaker recognition ([voices]): the listener, or None when off or not installed —
    Mowca still talks, it just doesn't know who to."""
    if not cfg["enabled"]:
        logger.info("voices: off")
        return None
    try:
        embedder = voices.Embedder(cfg["model"])
    except (ImportError, FileNotFoundError, RuntimeError) as exc:
        logger.warning(f"voices: off — {exc}")
        return None
    known = voices.Voices(embedder.name, cfg["threshold"], log=logger.warning)
    if not known.prints:      # every turn "unknown" would only be noise
        logger.info("voices: off — nobody enrolled yet (python -m mowca.voices enroll NAME)")
        return None
    logger.info(f"voices: {embedder.name}; enrolled: {', '.join(known.prints)}"
                f"; threshold {cfg['threshold']}, turns under {cfg['min_seconds']:g} s keep "
                f"the last speaker")
    return voices.VoiceListener(embedder, voices.Speakers(known, cfg["min_seconds"]),
                                log=logger.info)


def _music(cfg: dict, after_s: float):
    """The music player (mowca/music.py), or None when off: tracks from a folder on a
    LAN machine, played while the house is idle."""
    if not cfg["enabled"]:
        logger.info("music: off")
        return None
    library = music.Library(cfg["host"], cfg["folder"], log=logger.info,
                            hot_folder=cfg["hot_folder"])
    player = music.Player(library, volume=cfg["volume"], after_s=after_s,
                          fade_in_s=cfg["fade_in_s"], fade_out_s=cfg["fade_out_s"],
                          log=logger.info, path=music.VOLUME_PATH)
    logger.info(f"music: on — {len(library.tracks) or 'no'} tracks indexed from "
                f"{cfg['host']}:{cfg['hot_folder'] or cfg['folder']} (refreshed daily); volume "
                f"{player.level} % (remembered in {music.VOLUME_PATH.name}), playing after "
                f"{after_s:g} s idle, "
                f"fading in over {cfg['fade_in_s']:g} s and out in {cfg['fade_out_s']:g} s; "
                "\"play some music\", \"stop the music\", \"skip\", \"what's playing?\"")
    return player


def address_hint(config: dict) -> str:
    """Whisper's prompt with [address] on (address.HINT), else none."""
    cfg = config["address"]
    return cfg["stt_hint"].strip() if cfg["enabled"] else ""


def _voice(config: dict, speech: SpeechConfig, persona_path: Path, mixer=None) -> tuple:
    """The voice parts — audio transport, STT, TTS (one service per engine, or a
    switcher) and the language routes: everything text mode leaves out. `mixer` is the
    music player (mowca/music.py): with it the output runs at music.RATE (speech is
    resampled) and the music goes down the same path as the voice — the AEC reference."""
    stt_cfg, llm_cfg, audio, vad = (config[k] for k in ("stt", "llm", "audio", "vad"))
    transport = RoomyAudioTransport(
        LocalAudioTransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            # Both directions default to the ALSA default device, which ~/.asoundrc
            # routes through plug layers to the reSpeaker XVF3800 (docs/CLIENT.md).
            input_device_index=audio.get("input_device_index"),
            **({"audio_out_mixer": mixer, "audio_out_sample_rate": music.RATE}
               if mixer is not None else {}),
        ),
        record_out=audio.get("record_out", ""),
    )

    language = speech.languages[0]
    mode = f"on {list(speech.languages)}" if speech.auto_language else f"off ({language})"
    logger.info(
        f"stages: stt {stt_cfg['base_url']} | llm {llm_cfg['base_url']} | "
        f"tts {', '.join(sorted({e.base_url for e in speech.engines}))}"
    )
    logger.info(f"speech: auto_language {mode}")
    logger.info(f"turn: {turns.describe(config['turn'])}")
    logger.info(
        f"audio: volume {audio['volume']}, barge-in RMS {audio['interrupt_rms_threshold']}, "
        f"mic {audio.get('input_device_index', 'ALSA default')}; vad: {vad}; "
        f"persona {persona_path.name}; display {config['display']['backend']}"
    )
    for engine in speech.engines:
        logger.info(
            f"speech: tts {engine.name!r} = {engine.model} {dict(engine.voices)} "
            f"@ {engine.sample_rate or 24000} Hz"
        )
    hint = address_hint(config)                  # "Talking to Mowca.": the name spelled
    if speech.auto_language:
        stt = AutoLanguageSTTService(
            languages=speech.languages,
            base_url=stt_cfg["base_url"],
            api_key="speaches",                  # any non-empty value
            settings=AutoLanguageSTTService.Settings(model=stt_cfg["model"],
                                                     prompt=hint or None),
        )
    else:
        # Polish only: its own recogniser when one is chosen ([stt] pl_url, pl_model)
        polish = language == "pl"
        stt_url = stt_cfg["pl_url"] if polish and stt_cfg["pl_url"] else stt_cfg["base_url"]
        stt_model = stt_cfg["pl_model"] if polish and stt_cfg["pl_model"] else stt_cfg["model"]
        if (stt_url, stt_model) != (stt_cfg["base_url"], stt_cfg["model"]):
            logger.info(f"speech: Polish heard by {stt_model} at {stt_url}")
        stt = OpenAISTTService(
            base_url=stt_url,
            api_key="speaches",
            settings=OpenAISTTService.Settings(model=stt_model, language=Language(language),
                                               prompt=hint or None),
        )
        if stt_cfg["record_in"]:               # to compare recognisers (sttbench.py)
            if polish:
                sttbench.record(stt, stt_cfg["record_in"], stt_model, log=logger.info)
            else:
                logger.info("sttbench: --record-in is for --language pl only; not recording")

    # One TTS service per engine in use, each with its own model and sample rate
    # (Piper's 22050 Hz labelled truthfully); several are wrapped in a switcher
    # that LanguageRouter flips per turn. The first speaks `language`.
    services = {
        engine.name: OpenAITTSService(
            base_url=engine.base_url,
            api_key="speaches",
            sample_rate=engine.sample_rate,
            text_filters=[WordlessFilter()],   # a lone "[sigh]": not sent
            settings=OpenAITTSService.Settings(
                model=engine.model, voice=next(iter(engine.voices.values()))
            ),
        )
        for engine in speech.engines
    }
    tts = (
        next(iter(services.values())) if len(services) == 1
        else ServiceSwitcher(
            services=list(services.values()), strategy_type=ServiceSwitcherStrategyManual
        )
    )
    routes = {code: (services[speech.routes[code]], speech.voice(code)[1])
              for code in speech.languages}
    return transport, stt, tts, routes


async def run(config: dict, speech: SpeechConfig, text: bool = False,
              quiet: bool = False, volume_flag: bool = False) -> None:
    """config: config.toml merged with this run's flags (options.merge).
    text: typed in, printed out — no microphone, STT, TTS, VAD or presence
    sensor, everything else the same (mowca/textchat.py); quiet: without the
    grey notes of what Mowca does on the way."""
    console = None
    if text:
        console = textchat.Console()
        textchat.setup_logging(console, quiet)
    else:  # the terminal shows everything; this keeps it (rotated), for looking back
        with contextlib.suppress(OSError):
            VOICE_LOG.parent.mkdir(parents=True, exist_ok=True)
            logger.add(VOICE_LOG, level="DEBUG", rotation="20 MB", retention=5)
    if launch := introspect.launch_now():   # how this run was started, for looking back
        logger.info(f"launch: {launch}")
    llm_cfg, audio = config["llm"], config["audio"]
    # a typed test leaves the real voice's level alone; --volume beats what was remembered
    voice_volume = control.VoiceVolume(audio["volume"], None if text else control.VOICE_PATH,
                                       remembered=not volume_flag, log=logger.info)
    audio["volume"] = voice_volume.level     # the start-up log's
    persona_path = Path(llm_cfg["persona"])
    if not persona_path.exists():
        persona_path = Path(__file__).resolve().parents[2] / "personas" / llm_cfg["persona"]
    persona = persona_path.read_text(encoding="utf-8").strip()
    deep_cfg, calc_cfg, tools_cfg = config["deep"], config["calc"], config["tools"]
    # static additions to the system prompt: the prefix cache keeps them
    persona += "\n\n" + inject.NOTES_INSTRUCTION     # never "[Calculated exactly …]" aloud
    if deep_cfg["enabled"] and deep_cfg["offer"]:
        persona += "\n\n" + deep.OFFER_INSTRUCTION
    if calc_cfg["enabled"] or tools_cfg["enabled"]:
        persona += "\n\n" + calc.INSTRUCTION
        calc.warm_up()                               # the unit registry, ~0.2 s, now not mid-turn
    if tools_cfg["enabled"]:
        persona += "\n\n" + tools.INSTRUCTION
    explore_on = config["explore"]["enabled"] and tools_cfg["enabled"] and \
        config["house"]["enabled"]
    if explore_on:
        persona += "\n\n" + explore.EXPLORE_INSTRUCTION
    main_voice = speech.voice(speech.languages[0])[0]
    if main_voice.sounds and not text:                # a voice that laughs: "[chuckle]"
        persona += "\n\n" + sounds_instruction(main_voice.sounds, main_voice.sounds_rate)

    mem = None                                       # facts the household asked to keep
    if config["memory"]["enabled"]:
        mem = memory.Memory(config["memory"]["path"])
        speech_extras.append(lambda: memory.block(mem))   # pinned: in the system prompt
        facts = mem.all()
        logger.info(f"memory: {len(facts)} fact(s) kept ({sum(f.pinned for f in facts)} in "
                    f"the prompt) — {mem.path}")
    else:
        logger.info("memory: off")
    journal_cfg = config["journal"]
    jrn = journal.Journal(journal_cfg["path"]) if journal_cfg["enabled"] else None
    recorder = journal.Recorder(jrn, config["memory"]["typed_owner"] if text else None) \
        if jrn is not None else None
    if jrn is not None:                              # heard in passing: kept, summarised
        logger.info(f"journal: {len(jrn.notes)} fact(s) heard in passing — {jrn.path}; "
                    f"talk not to Mowca {'kept' if journal_cfg['unaddressed'] else 'not kept'}")
    else:
        logger.info("journal: off")
    language = speech.languages[0]  # the whole pipeline starts here (the fixed one when off)
    translator = await _translator(config["translate"], speech, language)
    llm = OpenAILLMService(
        base_url=llm_cfg["base_url"],
        api_key="not-needed",
        function_call_timeout_secs=tools_cfg["timeout_s"],
        settings=OpenAILLMService.Settings(
            model=llm_cfg["model"], system_instruction=reply_instruction(persona, language)
        ),
    )

    context = LLMContext()
    if text:
        logger.info(f"text mode: llm {llm_cfg['base_url']}; replies in "
                    f"{LANGUAGE_NAMES.get(language, language)}; persona {persona_path.name}; "
                    f"full log {textchat.LOG_FILE}")
        context_aggregator = LLMContextAggregatorPair(context)
        listener = None                              # no voice to recognise
        player = None                                # no sound card: no music
        learner = None
    else:
        learner = None
        player = _music(config["music"], config["display"]["saver_after_s"])
        transport, stt, tts, routes = _voice(config, speech, persona_path, mixer=player)
        logger.info(board.apply(config["audio"]["board_output"],    # the XVF3800: what
                                config["audio"]["board_dtsensitive"]))  # Mowca hears
        listener = _voices(config["voices"])
        if listener is not None and config["voices"]["learn"]:   # "learn my voice"
            learner = voices.VoiceLearner(listener, ask_new=config["voices"]["ask_new"],
                                          log=logger.info)
            logger.info("voices: learning new voices from talk — on request"
                        + (", and a new voice asked its name once" if
                           config["voices"]["ask_new"] else ""))
        from pipecat.audio.vad.silero import SileroVADAnalyzer  # onnxruntime: voice only

        context_aggregator = LLMContextAggregatorPair(
            context,
            user_params=LLMUserAggregatorParams(
                vad_analyzer=SileroVADAnalyzer(
                    params=VADParams(**config["vad"])
                ),
                user_turn_strategies=turns.user_turn_strategies(config["turn"]),
            ),
        )

    presence_cfg = config["presence"]

    def reopen_sensor() -> presence.PresenceSensor:
        """A fresh sensor (XSHUT reset in start()), the bus freed first if SDA is stuck
        low (i2cbus.py)."""
        i2cbus.recover(presence_cfg.get("i2c_bus", 1), log=logger.warning)
        return presence.open_sensor(presence_cfg)

    try:  # text mode: /arrive and /leave stand in for the sensor
        sensor = None if text else presence.open_sensor(presence_cfg)
    except presence.SensorError as exc:  # fail open: a missing sensor must not make Mowca deaf
        try:
            if not i2cbus.recover(presence_cfg.get("i2c_bus", 1), log=logger.warning):
                raise exc
            sensor = presence.open_sensor(presence_cfg)
        except presence.SensorError as again:
            logger.warning(f"presence: {again} — listening without the sensor")
            sensor = None
    gate_listening = sensor is not None and presence_cfg["gate_listening"]
    gate = presence.PresenceGate(open_=not gate_listening,      # … but with music on,
                                 also=player.sounding if player is not None else None,
                                 log=logger.info,                # anyone in the room, and
                                 names=config["address"]["enabled"])  # the name: anyone

    gate_said = ("off" if not gate_listening else
                 "on, but the name is heard from anywhere" if gate.names else "on")
    activity = presence.ConversationActivity(log=logger.warning)  # the quiet timer
    here = [True]  # text mode: False after /leave, until the next /arrive or typed line
    logger.info(
        "presence: /arrive and /leave (text mode)" if text else
        f"presence: {sensor.name if sensor else 'off (always listening)'}"
        + (f"; within {presence_cfg['distance_m']} m, gate {gate_said}, "
           f"greeting {'on' if presence_cfg['greeting'] else 'off'}; session ends "
           f"{presence_cfg['leave_s']:g} s out of view + {presence_cfg['quiet_s']:g} s quiet"
           if sensor else "")
    )

    jobs_cfg = config["lan_jobs"]
    job_store, job_sub = lan_jobs.open_lan_jobs(jobs_cfg, log=logger.info)
    logger.info(
        f"jobs: {jobs_cfg['backend']}"
        + (f" ({jobs_cfg['broker']}:{jobs_cfg['port']}, {jobs_cfg['prefix']}/#; "
           f"unprompted {'on' if jobs_cfg['announce'] else 'off'})"
           if jobs_cfg["backend"] == "mqtt" else " (no LAN jobs)")
    )

    house_cfg = config["house"]
    house_store, house_collector = house.open_house(house_cfg, log=logger.info)
    machines = None                                   # the skills' registry (inventory.py)
    if house_cfg["inventory"]:
        machines = inventory.Inventory(house_cfg["inventory"], log=logger.info)
        if not machines.available():
            logger.info(f"inventory: no registry at {machines.path} — off")
            machines = None
        else:
            machines.load()                           # read now, not on the first turn
    logger.info(
        "house: " + (f"{len(house_store.facts)} facts on {', '.join(house_store.hosts)} "
                     f"({house.tools_path(house_cfg).name}); lookup budget "
                     f"{house_cfg['budget_ms']:g} ms; unprompted "
                     f"{'on' if house_cfg['announce'] else 'off'}"
                     if house_store else "off")
    )
    tellers: list[Teller] = []  # unprompted news, told at a pause or on arrival
    if jobs_cfg["backend"] == "mqtt" and jobs_cfg["announce"]:
        tellers.append(Teller(job_store, lan_jobs.ABOUT, announce.announcement_prompt,
                              announce.greeting_addendum))
    if house_store is not None and house_cfg["announce"]:
        tellers.append(Teller(house_store, "the house's machines",
                              announce.announcement_prompt, announce.greeting_addendum))
    if machines is not None and house_cfg["announce"]:     # a computer new to the registry
        tellers.append(Teller(inventory.NewComputers(machines, announce.Announced(
            announce.MOWCA_DIR / "inventory-announced.json")), inventory.ABOUT,
            announce.announcement_prompt, announce.greeting_addendum))

    backend = config["display"]["backend"]
    if text and config["display"]["text_panel"] and not re.search(r"terminal|console", backend):
        # --text: the screen drawn at the top of the terminal, next to the chat
        backend = "terminal" if backend == "null" else f"{backend},terminal"
    display = build_display(backend, config["display"], status_strip.BOARD)
    screen_log = screen.ScreenLog()                   # what the screen showed: in the next
    screen.logging_display(display, screen_log)       # message's stamp, so Mowca knows
    pictures = images.load_all(log=logger.info)       # drawings for the screen (images/)
    logger.info(f"images: {', '.join(p.name for p in pictures) or 'none'}")
    await display.start()
    if player is not None:
        player.idle_s = display.idle_seconds          # the screensaver's clock: music too
        player.show = display.show_ticker             # the title across the screen

    watch = None
    if config["power"]["enabled"]:
        watch = power.BatteryWatch(power.battery_config(config), log=logger.info)
        status = watch.poll()
        logger.info(f"battery: {watch.digest()}; gauge on the display: "
                    f"{watch.cfg['display']}; unprompted "
                    f"{'on' if config['power']['announce'] else 'off'}"
                    if status else "battery: waiting for the daemon's estimate")
        if config["power"]["announce"]:
            tellers.append(Teller(watch, "Mowca's own battery", announce.announcement_prompt,
                                  announce.greeting_addendum))

    ext = external.open_external(config["external"], log=logger.info)
    encyclopedia_desk = None                          # Wikipedia's articles: the house's copy
    if config["encyclopedia"]["enabled"]:             # on gpubox first, online second
        on = {sid for sid in (encyclopedia.SOURCE_LOCAL, encyclopedia.SOURCE_PUBLIC)
              if ext is not None and sid in ext.sources and ext.sources[sid].enabled}
        if not on:
            logger.info("encyclopedia: off — needs [external] and kiwix or wikipedia on in "
                        "external.toml")
        else:
            encyclopedia_desk = encyclopedia.Encyclopedia(ext, log=logger.info)
            logger.info("encyclopedia: " + await asyncio.to_thread(encyclopedia_desk.describe))
    desk = None
    web_ext = None                                    # the web for the Spark's askers
    research_ask = None                               # background research's Spark asker
    if deep_cfg["enabled"]:
        async def deep_hint(pending: int) -> None:
            await display.set_hint(f"thinking on the Spark ({pending})" if pending else None)

        spoken_in = ("the language the person used" if speech.auto_language
                     else answer_language(language))
        ask, ask_full = deep.spark_asker(deep_cfg, spoken_in), \
            deep.spark_asker(deep_cfg, spoken_in, full=True)
        searchable = ext is not None and web.SOURCE in ext.sources \
            and ext.sources[web.SOURCE].enabled
        if deep_cfg["web"] and searchable:            # the Spark searches and reads pages
            web_ext = ext
        if web_ext is not None or encyclopedia_desk is not None:
            ask, ask_full = web.researcher(deep_cfg, web_ext, spoken_in, log=logger.info,
                                           encyclopedia=encyclopedia_desk,   # … and looks in
                                           web=web_ext is not None)   # Wikipedia first (the
            #                                                           house's own copy)
        logger.info("deep: the web " + ("on — search_web (DuckDuckGo) and fetch_url, up to "
                                        f"{web.WEB_STEPS} a question" if deep_cfg["web"]
                                        and searchable else "off" if not deep_cfg["web"]
                                        else "off — needs [external] and [sources.duckduckgo]")
                    + ("; Wikipedia (the house's copy, then online) first for what an "
                       "encyclopedia covers" if encyclopedia_desk is not None else ""))
        research_ask = ask if (deep_cfg["web"] and searchable and config["background"]["web"]) \
            else deep.spark_asker(deep_cfg, spoken_in)
        desk = deep.DeepDesk(
            ask, max_jobs=deep_cfg["max_jobs"], on_change=deep_hint, log=logger.info,
            answers=announce.MOWCA_DIR / deep.ANSWERS,     # full answers, for "know more"
            ask_full=ask_full)
        tellers.append(Teller(desk, "the Spark", deep.delivery_prompt, deep.greeting_addendum,
                              answers=True))
    explorer = None                                   # read-only machine access (deploy/hosts)
    start_investigation = None
    if explore_on and house_store is not None:
        explorer = explore.Explorer(house_store, log=logger.info)
        explorer.inventory = machines                 # names for every address it knows
        explorer.desk = desk                          # slow measurements are told later
        if desk is not None:
            investigate = explore.investigator(
                deep_cfg, explorer, "the language the question is in"
                if speech.auto_language else answer_language(language),
                config["explore"]["max_steps"], log=logger.info,
                ext=web_ext, web_steps=web.WEB_STEPS)   # "can I run ElevenLabs on it?"

            def start_investigation(question: str):
                return desk.start(question, [{"role": "user", "content": question}],
                                  ask=investigate, by=explore.INVESTIGATOR)
    news_desk = None                                  # Wikipedia news (external source)
    if ext is not None and "wikipedia" in ext.sources and ext.sources["wikipedia"].enabled:
        news_desk = headlines.HeadlineDesk(headlines.wikipedia_source(ext), log=logger.info)
    logger.info("external: " + (", ".join(f"{s.id} ({'on' if s.enabled else 'off'})"
                                          for s in ext.sources.values()) if ext else "off"))
    weather_cfg = config["weather"]
    house_sun = sun.Sun(config["sun"]["latitude"], config["sun"]["longitude"],
                        place=weather_cfg["county"].title())   # sunrise, sunset: no network
    logger.info(f"sun: {house_sun.brief()} ({house_sun.lat:.2f}, {house_sun.lon:.2f})")
    weather_desk = None                               # the weather, from Met Éireann
    place_weather = None                              # … and anywhere in Ireland by name
    if weather_cfg["enabled"]:
        if ext is None or "weather" not in ext.sources or not ext.sources["weather"].enabled:
            logger.info("weather: off — needs [external] and weather on in external.toml")
        else:
            try:
                weather_desk = weather.WeatherDesk(ext, weather_cfg["county"],
                                                   weather_cfg["region"],
                                                   weather_cfg["station"], log=logger.info)
                logger.info(f"weather: {weather_cfg['county'].title()}, "
                            f"{weather_cfg['region'].title()}, "
                            f"{weather_cfg['station'].replace('_', ' ')}; every "
                            f"{weather.REFRESH_S / 60:g} min")
                place_weather = _place_weather(ext, weather_cfg, config["llm"])
            except ValueError as exc:
                logger.warning(f"weather: off — {exc}")
    timekeeper = None                                 # timers and alarms (mowca/timers.py)
    if config["timers"]["enabled"]:
        timekeeper = timers.Timekeeper(log=logger.info,
                                       ring_times=config["timers"]["ring_times"],
                                       ring_every_s=config["timers"]["ring_every_s"])
        display.set_timers(timekeeper.view)
        logger.info(f"timers: up to {timers.MAX_TIMERS} timers (a week at most) and "
                    f"{timers.MAX_ALARMS} alarms; {len(timekeeper.timers)} timer(s) and "
                    f"{len(timekeeper.alarms)} alarm(s) kept; the chime "
                    f"{config['timers']['ring_times']} times, every "
                    f"{config['timers']['ring_every_s']:g} s")
    currency_desk = None                              # exchange rates, from the ECB
    if config["currency"]["enabled"]:
        if ext is None or currency.SOURCE not in ext.sources \
                or not ext.sources[currency.SOURCE].enabled:
            logger.info("currency: off — needs [external] and frankfurter on in external.toml")
        else:
            currency_desk = currency.RatesDesk(ext, log=logger.info)
            logger.info(f"currency: the ECB's rates via frankfurter.app, every "
                        f"{currency.REFRESH_S / 3600:g} h")
    japanese_desk = None                              # Japanese from the dictionaries
    if config["japanese"]["enabled"]:
        if ext is None or any(sid not in ext.sources or not ext.sources[sid].enabled
                              for sid in (japanese.SOURCE, japanese.SOURCE_PARTS)):
            logger.info("japanese: off — needs [external] and edrdg + kanjivg on in "
                        "external.toml")
        else:
            japanese_desk = japanese.Desk(ext, log=logger.info)
            if japanese_desk.ready():
                counts = japanese_desk.counts()
                age = (time.time() - japanese_desk.built_at()) / 86400
                logger.info("japanese: the dictionary — "
                            + ", ".join(f"{v:,} {k}" for k, v in counts.items())
                            + f" — built {age:.0f} day(s) ago; refreshed weekly at night")
            else:
                logger.info("japanese: no dictionary yet — building it in the background "
                            "(a few minutes); until then Japanese is the LLM's own")
    gaeilge_desk = None                               # Irish from the dictionaries
    if config["gaeilge"]["enabled"]:
        needed = (gaeilge.SOURCE_FORMS, gaeilge.SOURCE_WORDS, gaeilge.SOURCE_EXAMPLES)
        if ext is None or any(sid not in ext.sources or not ext.sources[sid].enabled
                              for sid in needed):
            logger.info("gaeilge: off — needs [external] and bunamo + wiktionary_ga + tatoeba "
                        "on in external.toml")
        else:
            gaeilge_desk = gaeilge.Desk(ext, log=logger.info)
            checker = "An Gramadóir on request" if gaeilge_desk.checks() else \
                "An Gramadóir off ([sources.gramadoir])"
            if gaeilge_desk.ready():
                counts = gaeilge_desk.counts()
                age = (time.time() - gaeilge_desk.built_at()) / 86400
                logger.info("gaeilge: the dictionaries — "
                            + ", ".join(f"{v:,} {k}" for k, v in counts.items())
                            + f" — built {age:.0f} day(s) ago; refreshed weekly at night; "
                            + checker)
            else:
                logger.info("gaeilge: no dictionaries yet — building them in the background "
                            "(a few minutes); until then Irish grammar is the LLM's own; "
                            + checker)
    news_cfg = config["news"]
    archive_desk = None                               # the news archive, kept for good
    if news_cfg["enabled"]:
        sources = newsarchive.news_sources(ext) if ext is not None else []
        if not sources:
            logger.info("newsarchive: off — needs [external] and a news source on in "
                        "external.toml")
        else:
            index_with = news_cfg["index_with"]
            if index_with == "deep" and not deep_cfg["enabled"]:
                logger.info("newsarchive: [deep] is off — indexing with the voice LLM instead")
                index_with = "llm"
            index = None if index_with == "off" else newsarchive.indexer(
                deep_cfg if index_with == "deep" else llm_cfg, spark=index_with == "deep",
                log=logger.info)
            archive = newsarchive.Archive(news_cfg["archive"])
            archive_desk = newsarchive.NewsDesk(ext, archive, index, log=logger.info)
            logger.info(f"newsarchive: {archive.count()} item(s) in {news_cfg['archive']}; "
                        + "; ".join(f"{s.id}: {', '.join(s.feeds)} every {s.refresh_s:g} s"
                                    for s in sources)
                        + f"; indexing with {index_with}; greeting news "
                        f"{'on' if news_cfg['greeting'] else 'off'}")
            if news_cfg["greeting"]:
                tellers.append(Teller(archive_desk, "the news archive",
                                      announce.announcement_prompt,
                                      newsarchive.greeting_addendum, greeting_only=True))
    voice_loudness = irish.Loudness()       # the Irish and the Japanese as loud as the voice
    irish_speaker = _irish(config["irish"], ext, llm_cfg, deep_cfg, place_weather,
                           display.show_answer, text, gaeilge_desk, voice_loudness)
    me = introspect.Self(config, battery=watch.digest if watch is not None else None,
                         sources=lambda: introspect.outside_sources(ext))
    if archive_desk is not None:                      # the record of what answers used
        provenance.NEWS_FEEDS = ", ".join(s.title for s in archive_desk.sources.values())
    if deep_cfg["enabled"]:
        provenance.SPARK_MODEL = deep_cfg["model"]
    logger.info(f"introspect: {len(me.topics)} topics about itself ({introspect.SELF.name})")
    threading.Thread(target=introspect.libraries_now, daemon=True,   # ~1 s: not mid-turn
                     name="libraries").start()
    fast_llm = {"base_url": llm_cfg["base_url"], "model": llm_cfg["model"]}
    palette = colours.Palette(display.show_colour, log=logger.info,     # the colour shown
                              llm=fast_llm)
    dimmer = brightness.Dimmer(display, config["display"]["brightness"], log=logger.info,
                               cfg=config["display"])       # "make the screen brighter"
    dimmer.start()
    writer = glyphs.Writer(display.show_text, llm=fast_llm, log=logger.info)  # writing
    japanese_speaker = _voicevox(config["voicevox"], llm_cfg, japanese_desk,
                                 lambda text, about: writer.put(text, about), text,
                                 voice_loudness)
    from mowca import places

    trivia_desk = trivia.Desk(                        # "give me a trivia question": from
        encyclopedia=encyclopedia_desk, japanese=japanese_desk,   # the house's resources,
        gaeilge=gaeilge_desk, news=archive_desk,      # the answer kept and judged in code
        gazetteer=place_weather.gazetteer if place_weather is not None else places.Gazetteer(),
        llm=fast_llm, show=display.show_answer, writer=writer, log=logger.info)
    logger.info("trivia: questions from " + (", ".join(trivia_desk.kinds()) or "nothing yet"))
    toolset: list[tools.Tool] = []
    warm_task = None
    if tools_cfg["enabled"]:
        toolset = tools.calc_tools()
        if house_store is not None:
            toolset.append(tools.house_tool(house_store, house_collector, house_cfg["fresh_s"],
                                            house_cfg["budget_ms"] / 1000,
                                            later=explorer.host_names() if explorer else []))
        toolset.append(tools.job_tool(job_store, job_sub is not None))
        if watch is not None:
            toolset.append(tools.battery_tool(watch))
        if news_desk is not None:
            toolset += tools.headline_tools(news_desk)
        if archive_desk is not None:
            toolset += newsarchive.tools(archive_desk)
        toolset.append(introspect.about_tool(me))       # "what's inside you?"
        if weather_desk is not None:
            toolset.append(weather.tool(weather_desk, place_weather))  # never made up
        if currency_desk is not None:
            toolset.append(currency.tool(currency_desk))   # the ECB's rate, never memory
        if japanese_desk is not None:
            toolset += japanese.tools(japanese_desk)   # words, kanji, examples: the dictionary
            writer.dress = japanese.dress(japanese_desk)   # a word drawn: kanji, kana in turn
        if gaeilge_desk is not None:
            toolset += gaeilge.tools(gaeilge_desk)     # Irish words, forms, examples, grammar
        if encyclopedia_desk is not None:
            toolset.append(encyclopedia.tool(encyclopedia_desk))   # a Wikipedia article's lead
        toolset.append(colours.tool(palette))          # a colour the rules missed
        toolset.append(glyphs.tool(writer))            # a character, word or symbol
        if desk is not None:                           # the world: look it up, research
            toolset.append(deep.tool(desk, context.get_messages, deep_cfg["context_turns"],
                                     machines=explorer.about_machines
                                     if explorer is not None and start_investigation is not None
                                     else None))
        if machines is not None:                       # every machine, from the registry
            toolset.append(inventory.tool(machines))
        if explorer is not None:
            toolset += explorer.quick_tools()
            if start_investigation is not None:
                def investigate_tool(question: str) -> str:
                    if not explorer.about_machines(question.lower()):
                        # it once "investigated" a jellyfish by searching the disks
                        return ("not about the house's machines: the investigator only "
                                "looks at them. " + ("Use think_it_through for this instead."
                                                     if desk is not None else
                                                     "Say you can't look that up, invent "
                                                     "nothing."))
                    if start_investigation(question) is None:
                        return ("too much is running on the Spark already: say so and suggest "
                                "asking a bit later")
                    return ("sent to the investigator: say in one short sentence that you'll "
                            "look into it and tell them when you know. Do not answer it.")

                toolset.append(explorer.investigate_tool(investigate_tool))
        context.set_tools(tools.schemas(toolset))
        tools.register(llm, toolset, log=logger.info)

        async def warm_tools() -> None:
            system = reply_instruction(persona, language)
            try:
                took = await asyncio.to_thread(tools.warm_up, llm_cfg["base_url"],
                                               llm_cfg["model"], system, toolset)
                logger.info(f"tools: warm-up tool call took {took:.1f} s")
            except Exception as exc:  # a cold first tool call is slow, not broken
                logger.warning(f"tools: warm-up failed ({exc})")

        warm_task = asyncio.create_task(warm_tools())
    # the window, and what the system prompt and tool list take of it before a word
    window = llm_cfg.get("context_tokens") or await asyncio.to_thread(
        history.server_window, llm_cfg["base_url"]) or 8192
    fixed_text = reply_instruction(persona, language) + json.dumps(tools.openai_specs(toolset))
    fixed = (await asyncio.to_thread(history.server_tokens, llm_cfg["base_url"], fixed_text)
             or int(len(fixed_text) / history.CHARS_PER_TOKEN)) + 300   # + chat template
    keeper = history.HistoryKeeper(llm, window, fixed, log=logger.info)
    logger.info(f"history: a {window}-token window, {fixed} fixed (prompt and tools), "
                f"the conversation trimmed past {keeper.budget}")
    logger.info(f"calc: {'on' if calc_cfg['enabled'] else 'off'}; tools: "
                + (", ".join(t.name for t in toolset) if toolset else "off"))
    logger.info(
        "deep: " + (f"{deep_cfg['model']} at {deep_cfg['base_url']}; thinking "
                    f"{'on' if deep_cfg['thinking'] else 'off'}, LLM offers "
                    f"{'on' if deep_cfg['offer'] else 'off'}, up to {deep_cfg['max_jobs']} at "
                    f"once, {deep_cfg['timeout_s']:g} s timeout" if desk else "off")
    )
    if explorer is None:
        logger.info("explore: off")
    else:
        steps = config["explore"]["max_steps"]
        logger.info(f"explore: accounts on "
                    f"{', '.join(n for n, h in explorer.hosts.items() if h.account)}; "
                    + (f"investigator on the Spark, up to {steps} commands" if desk
                       else "investigator off (needs [deep])"))
    monitor_task = announcer_task = collector_task = battery_task = news_task = None
    explore_task = archive_task = weather_task = currency_task = japanese_task = None
    gaeilge_task = music_task = journal_task = None
    monitor = None
    governor = None                                   # the voice's sounds, if it makes any
    narrator = None                                   # the status strip explained (legend.py)
    if not text:              # Japanese in a reply: romaji for every voice but a Japanese one
        japanese_voices = {id(s) for code, (s, _) in routes.items() if code == "ja"}
        for service in {id(s): s for s, _ in routes.values()}.values():
            if id(service) not in japanese_voices:
                service.add_text_transformer(japanese.for_voice(japanese_desk))
        # "171 GB", "60 km/h": said as words by the English voice — Chatterbox made them
        # "G-bay" and "km slash h" (spoken.py)
        narrator = legend.Narrator()  # the status strip explained: the bar being spoken of
        for service in {id(s): s for code, (s, _) in routes.items() if code == "en"}.values():
            service.add_text_transformer(spoken.for_voice())
            service.add_text_transformer(narrator.for_voice())   # which bar is spoken of
        # "[chuckle]": said by a voice that makes the sound, held to its rate by the
        # Governor (sounds.py), taken out for any other
        engines = {id(s): speech.voice(code)[0] for code, (s, _) in routes.items()}
        for service in {id(s): s for s, _ in routes.values()}.values():
            engine = engines[id(service)]
            if engine.sounds and governor is None:
                governor = sounds.Governor(engine.sounds, engine.sounds_rate,
                                           log=logger.info, debug=logger.debug)
                logger.info(f"sounds: {', '.join(engine.sounds)} — {engine.sounds_rate}")
            service.add_text_transformer(governor.filter() if engine.sounds
                                         else sound_filter(()))
        if translator is not None:                # English in, Polish to the voice: last
            routes[language][0].add_text_transformer(translator)
    try:
        router = (
            [LanguageRouter(persona, routes, language)] if speech.auto_language else []
        )
        injectors = [
            clock.TimeStamper(                       # "[Monday … 21:43 IST (UTC+01:00)] …"
                voice=listener.who if listener else None,   # "…, voice: Alex"
                screen=screen_log.since,             # "…, screen showed: € symbol]"
                log=logger.info),
            *([recorder] if recorder else []),       # heard: each turn and reply, kept
            *([voices.VoiceInjector(listener, log=logger.info)]
              if listener else []),                  # "who am I?": this message's voice
            *([learner] if learner else []),         # "learn my voice": from the talk heard
            control.ControlKeeper(                   # "clear context", "voice louder": ahead
                voice_volume, lambda: forget_conversation(),  # of the music's "louder"
                music_on=lambda: player is not None and player.enabled and bool(player.title),
                log=logger.info, show=display.show_answer),
            *([timers.TimerKeeper(timekeeper, paced=not text, log=logger.info,
                                  show=display.show_answer)]
              if timekeeper else []),                # "set a timer for 10 minutes", "wake me
            #                                          at 7": set, listed, rung — here
            *([music.MusicKeeper(player, log=logger.info, show=display.show_answer)]
              if player is not None else []),        # "play some music", "skip", "what's
            #                                          playing?": done here
            counting.Counter(display.show_answer, paced=not text,
                             log=logger.info),       # "count to 100": here, never the LLM
            *([irish_speaker] if irish_speaker else []),  # "thank you in Irish": abair.ie
            *([japanese_speaker] if japanese_speaker else []),  # "coffee in Japanese",
            #                                          "pronounce 雲": VOICEVOX on macbox
            *([memory.MemoryKeeper(mem, {"base_url": llm_cfg["base_url"],
                                         "model": llm_cfg["model"]},
                                   config["memory"]["typed_owner"], show=display.show_answer,
                                   log=logger.info)]
              if mem else []),                       # "remember that…": asked back, kept
            trivia.TriviaInjector(trivia_desk, log=logger.info),  # "give me a trivia
            #                                          question": from a resource, judged
            #                                          here; its note claims the message, so
            #                                          no rule below reads "Cork" as a request
            *([memory.MemoryInjector(mem, log=logger.info)]
              if mem else []),                       # "do you remember…?"; facts on topic
            *([journal.JournalInjector(jrn, log=logger.info)]
              if jrn else []),                       # heard in passing: "not confirmed"
            *([currency.CurrencyInjector(currency_desk, log=logger.info)]
              if currency_desk else []),             # "37 złoty in euro": the ECB's rate;
            #                                          before calc, so pounds stay money here
            *([calc.CalcInjector(log=logger.info, show=display.show_text)]
              if calc_cfg["enabled"] else []),       # exact sums, units, bases (on the
            #                                          screen), world time, dates
            lan_jobs.JobsInjector(job_store, enabled=job_sub is not None,
                                  log=logger.info),  # job digest when jobs are mentioned
            *([deep.StopInjector([("spark", desk)])]
              if desk else []),                      # "stop thinking it through": before
            #                                          any rule that sends work off
            *([explore.ExploreInjector(explorer, start_investigation, log=logger.info)]
              if explorer else []),                  # sizes, processes, pings; "find out …"
            *([inventory.InventoryInjector(machines, house_store.hosts if house_store
                                           else {}, log=logger.info)]
              if machines else []),                  # "what computers are on my network?"
            *([house.HouseInjector(house_store, house_collector, house_cfg["fresh_s"],
                                   house_cfg["budget_ms"] / 1000, log=logger.info,
                                   hint=explore.READINGS_HINT if explorer else "",
                                   answered_by=explore.MARKS if explorer else ())]
              if house_store else []),               # machine readings when machines are mentioned
            legend.LegendInjector(log=logger.info),  # "what does the red bar mean?": the
            #                                          status strip's legend, and what is lit
            busy.BusyInjector(                       # "what are you thinking about?", "what
                ready=lambda: bool(desk and desk.unannounced(time.time())),  # are you
                log=logger.info),                    # checking the Internet for?": the board
            provenance.ProvenanceInjector(log=logger.info),  # "what resources did you use
            #                                          for that?": the ledger of each answer
            *([encyclopedia.EncyclopediaInjector(encyclopedia_desk, log=logger.info,
                                                 show=writer.put)]
              if encyclopedia_desk else []),         # "check in Wikipedia what X is": the
            #                                          article's lead, the house's copy first
            *([deep.DeepInjector(desk, deep_cfg["context_turns"],
                                 answered_by=(*(explore.MARKS[:2] if explorer else ()),
                                              *busy.MARKS, *legend.MARKS,
                                              *(encyclopedia.MARKS if encyclopedia_desk
                                                else ())))]
              if desk else []),                      # "think it through" -> the Spark
            *([power.BatteryInjector(watch, log=logger.info)]
              if watch else []),                     # "how's your battery?"
            introspect.SelfInjector(me, log=logger.info),  # "what's inside you?"
            *([images.PictureInjector(pictures, display.show_text, log=logger.info)]
              if pictures else []),                  # "what do you look like?": a picture
            sun.SunInjector(house_sun, log=logger.info),  # "when does the sun set?", "is it
            #                                          dark out?": the figures, no guessing
            *([weather.WeatherInjector(weather_desk, log=logger.info, places=place_weather,
                                       sun=house_sun)]
              if weather_desk else []),              # "what's the weather?" (light or dark too)
            *([japanese.JapaneseInjector(japanese_desk, log=logger.info, show=writer.put)]
              if japanese_desk else []),             # "the kanji for cloud", "how is this
            #                                          kanji built?": the dictionary's facts,
            #                                          the word with its kana, the parts drawn
            *([gaeilge.GaeilgeInjector(gaeilge_desk, log=logger.info, show=writer.put)]
              if gaeilge_desk else []),              # "the plural of madra", "conjugate
            #                                          ith": the dictionaries' facts; "is
            #                                          this correct Irish?": An Gramadóir
            glyphs.GlyphInjector(writer,             # "the Japanese for water": 水 — the
                                 check=japanese_desk.check_pick if japanese_desk else None),
            #                                          pick checked against the dictionary
            colours.ColourInjector(palette),         # "show me coral": the matrix
            brightness.BrightnessInjector(dimmer),   # "make the screen brighter"
            *([headlines.HeadlinesInjector(news_desk, log=logger.info)]
              if news_desk else []),                 # "What's in Wikipedia news?"
            *([newsarchive.NewsInjector(archive_desk, log=logger.info)]
              if archive_desk else []),              # news, what's on, the archive
            inject.CorrectionInjector(),             # "that's wrong": "hold on, let me check"
        ]
        promise = ([explore.PromiseKeeper(context, start_investigation, explorer,
                                          log=logger.info)] if start_investigation else [])
        thought = ([deep.ThoughtKeeper(context, desk, deep_cfg["context_turns"],
                                       log=logger.info)] if desk else [])
        written_calls = tools.WrittenCalls(         # '[show_text] {…}' said aloud: run it
            toolset, lambda frames: task.queue_frames(frames), log=logger.info)
        screen_keeper = glyphs.ScreenKeeper(        # "I've shown it on the screen": true
            context, writer, palette, log=logger.info)
        news_pacer = pacer.Pacer(                   # headlines one at a time, a pause
            context, display.show_answer,           # between, each one's key words shown
            pause_s=config["news"]["headline_pause_s"], paced=not text, log=logger.info)
        bg = config["background"]
        doubter = doubt.DoubtWatcher(                # answers that may deserve research:
            context, {"base_url": llm_cfg["base_url"], "model": llm_cfg["model"]},
            spark_free=lambda: bool(desk) and not desk.pending(),
            mode=bg["mode"], log=logger.info,        # checked after the reply, never before
            desk=desk, ask=research_ask)              # on: the Spark checks, corrections told
        logger.info(f"background research: {bg['mode']}"
                    + (" — only logged (python -m mowca.doubt report)" if bg["mode"] == "shadow"
                       else f" — the Spark checks while free, {doubt.PER_HOUR} an hour at most; "
                            "a correction is told at the next pause" if bg["mode"] == "on"
                       else "") + f"; the web {'on' if bg['web'] else 'off'}")
        screen_writer = screen.ScreenWriter(        # the answer, very short, on the matrix
            context, display.show_answer, llm_cfg["base_url"], llm_cfg["model"],
            log=logger.info, draw=display.show_text,   # kanji and such: drawn
            again=lambda: screen_log.again(),          # "what's on your screen?": the same
            mood=display.show_mood if config["display"]["mouth"] else None)  # the mouth's
        said = replies.Replies()                     # Mowca's replies, kept even when cut off
        gate_heard = None
        if jrn is not None:
            hook = journal.gate_hook(jrn, functools.partial(listener.who, collect=False)
                                     if listener else None)   # not said to Mowca: no newcomer

            async def gate_heard(words: str, how: str) -> None:
                if how != journal.NOT_TO_MOWCA or journal_cfg["unaddressed"]:
                    await hook(words, how)

        address.set_hint(address_hint(config))  # the prompt given back is no call
        window = address.Window(config["address"]["window_s"],  # a conversation going on
                                path=Path("~/.mowca/quiet.json"))  # quiet outlasts a restart
        if window.quiet:
            logger.info("address: keeping quiet, as told before the restart — until called "
                        "by name")
        if learner is not None:
            learner.quiet = lambda: window.quiet   # no name asked while keeping quiet

        def music_command(words: str) -> bool:
            """"skip", "louder", "play some music": the music's — and anything said while
            a timer or alarm rings ("snooze", "stop") — no name needed."""
            if timekeeper is not None and timekeeper.ringing:
                return True
            return player is not None and music.request(
                words, player.enabled and bool(player.title),
                heard=player.heard()) is not None
        pipeline = Pipeline([                        # text mode: typed in, printed out
            context_aggregator.user(),
            replies.ReplyMender(said, log=logger.info),
            *injectors,
            keeper,                                  # fits the window; brings the LLM back
            llm,
            written_calls,                           # a tool call written out: run, not said
            clock.StampScrubber(log=logger.info),   # never "[18:29, voice: Alex]" aloud
            replies.ReplyRecorder(context, said),
            *promise, *thought, screen_keeper, news_pacer, doubter,
            screen_writer,
            textchat.ReplyPrinter(console, activity.observe, translate=translator),
            context_aggregator.assistant(),
            DisplayFrameProcessor(display),
            activity,
        ]) if text else Pipeline([
            transport.input(),
            gate,                                    # drops mic audio while nobody is there
            MicGateProcessor(audio["interrupt_rms_threshold"], audio["barge_in_hold_ms"],
                             log=logger.info, steady_rms=audio["barge_in_steady_rms"],
                             steady_frames=audio["barge_in_steady_frames"]),
            stt,
            replies.NoiseFilter(log=logger.info,    # "You", a short "Thank you.": a noise
                                hint=address_hint(config)),
            *([listener] if listener else []),     # who is speaking, while STT runs
            *router,
            context_aggregator.user(),
            control.PowerKeeper(                     # "Mowca, please shut down now": the name
                {"poweroff": config["control"]["poweroff_cmd"],   # still on, whatever the gate
                 "reboot": config["control"]["reboot_cmd"]},      # would do with the turn
                said, log=logger.info, show=display.show_answer),
            address.AddressGate(window, said, command=music_command, log=logger.info,
                                debug=logger.debug, filtering=config["address"]["enabled"],
                                ringing=lambda: timekeeper is not None and timekeeper.ringing,
                                heard=gate_heard, carry_on=news_pacer.carry_on),
                                                     # said to Mowca? else dropped; "be quiet"
            replies.ReplyMender(said, log=logger.info),  # a cut-off reply, kept as heard
            *injectors,
            keeper,                                  # fits the window; brings the LLM back
            llm,
            written_calls,                           # a tool call written out: run, not said
            clock.StampScrubber(log=logger.info),   # never "[18:29, voice: Alex]" aloud
            replies.ReplyRecorder(context, said),   # each reply, and how long it was said
            *promise, *thought,                     # promises kept
            screen_keeper,                           # screen claims too
            news_pacer,                              # headlines one at a time
            doubter,                                 # may it deserve research? (after)
            screen_writer,                           # the answer, short
            *([sounds.ReplyMarks(governor, asked=lambda: next(  # a reply's sounds
                (m["content"] for m in reversed(context.get_messages())
                 if m.get("role") == "user" and isinstance(m.get("content"), str)), ""))]
              if governor else []),
            tts,
            *([irish.VoiceMeter(voice_loudness)]
              if irish_speaker or japanese_speaker else []),
            VolumeProcessor(voice_volume),
            *([music.RateUnifier(music.RATE)]       # every voice at 48 kHz before the
              if player is not None else []),        # transport's single resampler
            transport.output(),
            *([legend.SpokenWatcher(narrator)] if narrator else []),  # each sentence played
            context_aggregator.assistant(),
            DisplayFrameProcessor(display),
            activity,
        ])

        task = PipelineTask(
            pipeline,
            params=PipelineParams(
                allow_interruptions=True,
                enable_metrics=True,                 # logs per-stage latency — read these
            ),
            observers=[status_strip.StageObserver(status_strip.BOARD)],  # the strip
            # Pipecat cancels a pipeline after 300 s without speech or
            # transcription frames — meant for per-call bots. Mowca is an
            # appliance: an empty, quiet room is normal, so never time out.
            idle_timeout_secs=None,
        )

        last_greeting = [-math.inf]

        async def arrived(where: str = "", greet_anyway: bool = False) -> bool:
            """A session starts: the greeting, with the news held for it. True when
            Mowca was asked to speak."""
            gate.open, here[0] = True, True
            logger.info(f"presence: arrived{f' ({where})' if where else ''} — session started")
            now = asyncio.get_running_loop().time()
            window.extend()   # greeted or not, what they say first needs no name
            if not presence_cfg["greeting"]:
                return False
            if window.quiet:
                logger.info("presence: not greeted — keeping quiet until called by name")
                return False
            if not greet_anyway and (
                    ago := now - last_greeting[0]) < presence_cfg["greet_cooldown_s"]:
                logger.info(f"presence: not greeted — the last greeting was {ago:.0f} s "
                            f"ago (cooldown {presence_cfg['greet_cooldown_s']:.0f} s); "
                            f"listening without the name")
                return False
            last_greeting[0] = now
            opener = presence_cfg["opener"] == "engage"   # a conversation, not a report
            prompt = presence.opener_prompt() if opener else presence.greeting_prompt()
            if weather_desk is not None and opener and not presence.opener_weather():
                prompt = prompt[:-1] + " Leave the weather out this time.]"
            elif weather_desk is not None:  # it may mention the weather: the real one
                prompt = prompt[:-1] + " " + weather_desk.greeting_note()[1:-1] + "]"
            prompt = prompt[:-1] + " " + house_sun.greeting_note()[1:-1] + "]"  # light or dark
            for teller in tellers:  # news waiting for someone: with the greeting
                if opener or not teller.at_greeting:  # the opener: at the next pause
                    continue
                items = teller.store.unannounced(time.time())
                if items:
                    prompt = (prompt[:-1] + teller.addendum(
                        [t for _, t in items], teller.about) + "]")
                    teller.store.mark_announced([k for k, _ in items])
                    logger.info(f"announce: told on arrival — {len(items)} item(s) "
                                f"from {teller.about}")
            await task.queue_frames([LLMMessagesAppendFrame(
                messages=[{"role": "user", "content": prompt}], run_llm=True)])
            return True

        async def left() -> None:
            if gate_listening:
                gate.open = False
            here[0] = False
            logger.info("presence: gone and quiet — session ended, conversation cleared"
                        + (", not listening" if gate_listening else ""))
            await forget_conversation()

        async def forget_conversation() -> None:
            """What the conversation leaves behind goes with it — someone left, or "clear
            context". Kept facts and the journal stay."""
            said.last = None                          # no cut-off reply to mend in again
            await task.queue_frames([LLMMessagesUpdateFrame(messages=[], run_llm=False)])
            if mem is not None and (fresh := current_instruction()):
                # the conversation is empty now: the prompt can change for free — the
                # facts kept during it go in (mid-conversation it would be re-read whole)
                await task.queue_frames([LLMUpdateSettingsFrame(
                    delta=OpenAILLMService.Settings(system_instruction=fresh))])
            if recorder is not None:                  # the last replies, before they go
                recorder.catch_up()
                recorder.forget_seen()
            if learner is not None:                   # new voices: gathered anew next time
                learner.reset()
            if news_desk is not None:
                news_desk.reset()            # the next visitor hears the top stories
            if archive_desk is not None:
                archive_desk.reset()

        if sensor is not None:
            async def sensed() -> None:
                await arrived(f"{tracker.distance} m")

            tracker = presence.PresenceTracker(presence.tracker_params(presence_cfg))
            monitor = presence.PresenceMonitor(
                sensor, tracker, sensed, left, session=presence.Session(presence_cfg["quiet_s"]),
                quiet_for=activity.quiet_for, log=logger.warning, note=logger.info,
                reopen=reopen_sensor)               # a stalled sensor is tried again
            monitor_task = asyncio.create_task(monitor.run())

        if house_collector is not None:
            async def collect() -> None:
                if explorer is not None:  # which machines answer as Mowca's account, first
                    await explorer.probe()  # — and registry machines where it does
                    await explorer.adopt()
                await house_collector.run()

            collector_task = asyncio.create_task(collect())

        if news_desk is not None:
            news_task = asyncio.create_task(news_desk.run())

        if archive_desk is not None:
            archive_task = asyncio.create_task(archive_desk.run())

        if weather_desk is not None:
            weather_task = asyncio.create_task(weather_desk.run())
        if currency_desk is not None:
            currency_task = asyncio.create_task(currency_desk.run())
        if japanese_desk is not None:
            japanese_task = asyncio.create_task(japanese_desk.run())
        if gaeilge_desk is not None:
            gaeilge_task = asyncio.create_task(gaeilge_desk.run())
        if player is not None:
            music_task = asyncio.create_task(player.run())
        if jrn is not None:                            # written out; summarised when free
            summariser = journal.Summariser(
                jrn, journal.spark_summariser(deep_cfg) if deep_cfg["enabled"] else None,
                spark_free=lambda: bool(desk) and not desk.pending(),
                log=logger.info, quiet_s=journal_cfg["quiet_s"],
                max_span_s=journal_cfg["max_span_s"])
            journal_task = asyncio.create_task(summariser.run())
            logger.info(f"journal: summarised by the Spark after {journal_cfg['quiet_s']:g} s "
                        f"quiet" if deep_cfg["enabled"] else "journal: kept, not summarised "
                        "([deep] off)")

        if config["display"]["mouth"]:                 # nothing to show: the face's mouth
            display.set_mouth(mouth.Face())
            logger.info("mouth: shown when nothing else is, from the conversation's mood "
                        "or at random")

        if config["display"]["saver"]:                 # idle: the time and the weather
            display.set_saver(saver.provider(weather_desk, house_sun),
                              config["display"]["saver_after_s"])
            logger.info(f"screensaver: the time{' and the weather' if weather_desk else ''} "
                        f"after {config['display']['saver_after_s']:g} s idle")

        if explorer is not None:
            explore_task = asyncio.create_task(explorer.run())

        if watch is not None:
            async def follow_battery() -> None:
                """Poll the daemon's estimate (warnings are told by the announcer)
                and keep the display's battery gauge current."""
                shown = ()
                while True:
                    try:
                        watch.poll()
                        gauge = watch.gauge()
                        key = (round(gauge[0]), gauge[1], gauge[2]) if gauge else None
                        if key != shown:
                            shown = key
                            await display.set_battery(*(gauge or (None,)))
                    except Exception:  # never let the gauge silence the loop
                        logger.exception("battery: follow error")
                    await asyncio.sleep(10)

            battery_task = asyncio.create_task(follow_battery())

        if tellers:
            async def announce_waiting() -> None:
                """Job and house problems and deep answers, unprompted: at the next
                pause of an active session (always 'active' without a presence
                sensor); held for the arrival greeting while nobody is there."""
                await asyncio.sleep(5)  # let the broker's retained statuses arrive first
                last_why = ""
                while True:
                    await asyncio.sleep(1)
                    try:
                        waiting = [(t, t.store.unannounced(time.time())) for t in tellers
                                   if not t.greeting_only]
                        waiting = [(t, items) for t, items in waiting if items]
                        if not waiting:
                            last_why = ""
                            continue
                        quiet = activity.quiet_for()
                        # present = the sensor's session, or someone spoke within the
                        # session's quiet_s (talking from outside the sensor's cone)
                        present = here[0] if text else (
                            monitor is None or monitor.session.active
                            or quiet < presence_cfg["quiet_s"])
                        if window.quiet or not present or quiet < config["announce"]["pause_s"]:
                            why = ("keeping quiet until called by name" if window.quiet
                                   else "nobody present (held for the arrival greeting)"
                                   if not present else
                                   f"waiting for a pause (speaking: {activity.speaking() or '-'})")
                            if why != last_why:
                                last_why = why
                                logger.info(f"announce: {sum(len(i) for _, i in waiting)} item(s) "
                                            f"waiting — {why}")
                            continue
                        last_why = ""
                        teller, items = waiting[0]
                        teller.store.mark_announced([k for k, _ in items])
                        logger.info(f"announce: {len(items)} item(s) from {teller.about}")
                        if teller.answers:  # a late answer about the backup opened
                            window.extend()  # no window: the next question was dropped
                        await task.queue_frames([LLMMessagesAppendFrame(messages=[{
                            "role": "user",
                            "content": teller.prompt([t for _, t in items], teller.about)}],
                            run_llm=True)])  # one at a time: the next waits for the next pause
                    except Exception:  # a bug here must not silence Mowca for good
                        logger.exception("announce: announcer error")

            announcer_task = asyncio.create_task(announce_waiting())

        if not text:
            # SIGTERM too: as a service, every stop and shutdown comes as that, and the
            # default of not handling it would skip the `finally` below
            await PipelineRunner(handle_sigterm=True).run(task)
        else:
            async def typed(line: str) -> None:
                if not here[0]:                  # typing counts as being here
                    here[0] = True
                    logger.info("presence: typing — session started (no greeting)")
                await task.queue_frames([LLMMessagesAppendFrame(
                    messages=[{"role": "user", "content": line}], run_llm=True)])

            runner = asyncio.create_task(PipelineRunner().run(task))  # Ctrl-C ends it
            chat = asyncio.create_task(textchat.chat(
                console, typed, lambda: arrived("typed /arrive", greet_anyway=True), left,
                activity.observe, reply_timeout_s=tools_cfg["timeout_s"] + 120))
            await asyncio.wait({runner, chat}, return_when=asyncio.FIRST_COMPLETED)
            chat.cancel()
            if not runner.done():
                await task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await runner
    finally:
        for background in (monitor_task, announcer_task, collector_task, battery_task,
                           warm_task, news_task, explore_task, archive_task,
                           weather_task, currency_task, japanese_task, gaeilge_task,
                           music_task, journal_task):
            if background is not None:
                background.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await background
        if desk is not None:
            await desk.close()
        if news_desk is not None:
            await news_desk.close()
        if archive_desk is not None:
            await archive_desk.close()
            archive_desk.archive.close()
        if jrn is not None:
            if recorder is not None:
                recorder.catch_up()
            jrn.flush()
        if job_sub is not None:
            job_sub.stop()
        if sensor is not None:
            sensor.close()
        await display.stop()


def main() -> None:
    # Peek at --config first, so --help can show the values this run would use.
    peek = argparse.ArgumentParser(add_help=False)
    peek.add_argument("--config", action="append")
    paths = _config_paths(peek.parse_known_args()[0].config)
    try:
        current, source = load_config([str(p) for p in paths]), f"from {_describe(paths)}"
    except (SystemExit, OSError, tomllib.TOMLDecodeError):
        current, source = None, f"built-in defaults ({_describe(paths)} not readable)"

    description = "\n\n".join(textwrap.fill(paragraph, 79) for paragraph in (
        "Mowca voice loop. Every setting can also be given in config.toml; a flag wins "
        "over the file for this run.",
        f"'Now:' in each flag's help is what a run without that flag gets — {source}.",
    ))
    parser = argparse.ArgumentParser(
        prog="mowca", description=description,
        epilog=options.examples_epilog(), formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_arguments(parser, current)
    args = parser.parse_args()

    try:
        config = options.merge(load_config(args.config), args)
        if args.install_model or args.remove_model:
            if args.install_model:
                print(catalog.install_model(config, args.install_model), end="")
            if args.remove_model:
                print(catalog.remove_model(config, args.remove_model), end="")
            return
        if args.list_models:
            print(catalog.render(config, scope=args.list_models, language=args.language),
                  end="")
            return
        if not 0 <= config["audio"]["volume"] <= 10:
            raise ValueError("[audio] volume / --volume must be between 0 and 10")
        turns.check(config["turn"])
        speech = build_speech(config, args)
    except ValueError as exc:  # a flag's mistake is not the config file's
        where = _describe(_config_paths(args.config))
        message = str(exc) if str(exc).startswith("--") else f"{where}: {exc}"
        raise SystemExit(message) from None

    if args.quiet and not args.text:
        raise SystemExit("--quiet goes with --text")
    introspect.launched(sys.argv[1:], [str(p) for p in _config_paths(args.config)],
                        options.given(args, current), text=args.text)
    asyncio.run(run(config, speech, text=args.text, quiet=args.quiet,
                    volume_flag=args.volume is not None))


if __name__ == "__main__":
    main()
