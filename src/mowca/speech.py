"""Language and voice routing across the STT -> LLM -> TTS stages.

Two modes, switched by [stt] auto_language in config.toml (or --language /
--auto-language on the command line):

- off (default): one fixed language in every stage — [stt] language, "en"
  unless set. STT is told it, the LLM is told to reply in it, TTS speaks a
  voice for it. No detection cost.
- on: Whisper detects each utterance's language, restricted to the [stt]
  languages allow-list (anything else is re-transcribed as the first entry),
  and LanguageRouter points the LLM's reply language and the TTS voice at it.

TTS engines are OpenAI-compatible speech endpoints (speaches today), one
[tts.<engine>] table each. [tts] engine (or --tts) names the preferred one;
a language it has no voice for is spoken by the next engine table that has
one — so Kokoro can speak English while Piper speaks Polish. When more than
one engine is in use the pipeline switches between them per turn. How to try
other voices, languages and engines: docs/VOICES.md.
"""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from dataclasses import dataclass

from loguru import logger
from pipecat.frames.frames import (
    Frame,
    LLMUpdateSettingsFrame,
    ManuallySwitchServiceFrame,
    TranscriptionFrame,
    TTSUpdateSettingsFrame,
    UninterruptibleFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.openai.llm import OpenAILLMService
from pipecat.services.openai.stt import OpenAISTTService
from pipecat.services.openai.tts import OpenAITTSService
from pipecat.transcriptions.language import Language

DEFAULT_LANGUAGE = "en"

# ISO 639-1 code -> the name the LLM is told to reply in. Codes missing here are
# still usable; the LLM then gets the bare code.
LANGUAGE_NAMES = {
    "en": "English", "pl": "Polish", "de": "German", "fr": "French",
    "es": "Spanish", "it": "Italian", "pt": "Portuguese", "nl": "Dutch",
    "uk": "Ukrainian", "ru": "Russian", "cs": "Czech", "ga": "Irish",
    "ja": "Japanese", "zh": "Chinese", "hi": "Hindi", "vi": "Vietnamese",
}
_CODES_BY_NAME = {name.lower(): code for code, name in LANGUAGE_NAMES.items()}


def normalize_language(value: str | None) -> str:
    """Whisper servers report a code ("pl", speaches) or a name ("polish", OpenAI)."""
    value = (value or "").strip().lower()
    return _CODES_BY_NAME.get(value, value)


# what else goes in the system prompt, read each time it is built: the pinned facts
# (memory.block) — built at start, on a language switch, and when a conversation starts
EXTRAS: list = []
LAST: dict = {}
# languages said through a translator (translate.py, [translate]): the LLM answers in
# English and the voice gets the translation — its own Polish was poor
TRANSLATED: set[str] = set()


def answer_language(language: str) -> str:
    """The language the LLM (and the Spark) should answer in, by name: English for a
    language that is translated on its way to the voice."""
    return "English" if language in TRANSLATED else LANGUAGE_NAMES.get(language, language)


def current_instruction() -> str | None:
    """The system prompt again, as last built (persona, language), with today's extras."""
    return reply_instruction(LAST["persona"], LAST["language"]) if LAST else None


def reply_instruction(persona: str, language: str) -> str:
    """The LLM's system_instruction: persona, how to read the time stamps on each
    message (mowca/clock.py), and which language to answer in. Static within a
    conversation, so the llama.cpp prefix cache keeps it."""
    from mowca.clock import TIME_INSTRUCTION
    from mowca.screen import SCREEN_INSTRUCTION
    from mowca.voices import VOICE_INSTRUCTION

    LAST.update(persona=persona, language=language)
    name = LANGUAGE_NAMES.get(language, language)
    extras = "".join(f"\n\n{x}" for x in (extra() for extra in EXTRAS) if x)
    reply = (f"Reply in English: each sentence is translated into {name} before it is "
             f"said, so write plain, whole sentences, and keep {name} names and words as "
             f"they are." if language in TRANSLATED else f"Reply in {name}.")
    return (f"{persona}\n\n{TIME_INSTRUCTION} {VOICE_INSTRUCTION}\n\n{SCREEN_INSTRUCTION}"
            f"{extras}\n\nThe person is speaking {name}. {reply}")


# ------------------------------------------------------------------ sounds ----
# A voice that laughs, sighs, clears its throat — Chatterbox Turbo (deploy/chatterbox/):
# the LLM writes "[chuckle]" where the sound goes. Every other voice would read it out
# ("chuckle"), and the screen's summary could show it: there it is taken out.
# Chatterbox Turbo's own tags (its tokenizer's added tokens): ten sounds,
# and nine styles that colour the words after them; [breath] is no token of its. Heard
# mid-sentence (the gap Whisper's word times leave, its loudness against the speech's;
# a plain pause 0.23): laugh 1.12, sigh 1.08, cough 1.07, clear throat 0.79, chuckle 0.78
# — made; crying 0.21, shush 0.20, sniff 0.16, groan 0.16, breath 0.10, gasp 0.08 — a
# pause at most. AUDIBLE are the ones to use; the rest, the styles and a few the LLM
# might invent are only taken out.
SOUNDS = ("laugh", "chuckle", "sigh", "gasp", "cough", "clear throat", "groan", "sniff",
          "shush", "crying", "breath")
AUDIBLE = ("laugh", "chuckle", "sigh", "cough", "clear throat")
STYLES = ("whispering", "sarcastic", "happy", "angry", "surprised", "fear", "dramatic",
          "narration", "advertisement")
_SOUND = re.compile(r"(\s*)\[(" + "|".join(SOUNDS + STYLES + ("yawn", "sniffle"))
                    + r")s?\]", re.I)


# the stamp of a message, copied by the LLM into a reply ("Good morning [voice:
# unknown].", spoken aloud) — clock.StampScrubber takes it off a reply's
# start only
_LABEL = re.compile(r"\s*\[(?:voice: [^\[\]]*|[^\[\]]*\b\d{1,2}:\d{2}\b[^\[\]]*)\]")


def unlabelled(text: str) -> str:
    """The text without a copied "[voice: Alex]" or "[18:29, voice: Alex]"."""
    return _LABEL.sub("", text) if "[" in text else text


def without_sounds(text: str, keep: tuple[str, ...] = ()) -> str:
    """The text with the sound tags taken out — but those in `keep` (the voice makes
    them), written as the voice knows them ("[Laughs]" → "[laugh]"); "Ha [laugh], good
    one." → "Ha, good one." """
    def cut(m: re.Match) -> str:
        name = m.group(2).lower()
        return f"{m.group(1)}[{name}]" if name in keep else ""
    return _SOUND.sub(cut, text).strip() if _SOUND.search(text) else text


# when each sound fits, for the system prompt — only those the voice makes are named
_USES = (("laugh", "laugh or chuckle at something funny"),
         ("sigh", "sigh at a small letdown (rain again, a delay)"),
         ("gasp", "gasp at real surprise"),
         ("groan", "groan at something tedious"),
         ("clear throat", "clear your throat before a longer answer"),
         ("breath", "take a breath before a longer answer"),
         ("sniff", "sniff or cough now and then, as a person would"),
         ("shush", "[shush] is a long \"shhh\": only to ask for quiet, never for \"oh\" or "
                   "\"sorry\""),
         ("crying", "cry only at something truly moving"))
_HOW_OFTEN = {"rare": "Rarely: at most one in a reply.",
              "normal": "Now and then, when the moment calls for it: most replies have "
                        "none, and at most two in one.",
              "lively": "Often — most replies can have one: at most three in a reply."}
SOUNDS_RATES = tuple(_HOW_OFTEN)


def _rate(rate: str, engine: str) -> str:
    if rate not in _HOW_OFTEN:
        raise ValueError(f"[tts.{engine}] sounds_rate {rate!r}: one of {', '.join(_HOW_OFTEN)}")
    return rate


def sounds_instruction(sounds: tuple[str, ...], rate: str = "normal") -> str:
    """For the system prompt, when the voice makes sounds; how often by `rate`
    (sounds.Governor holds the reply to it)."""
    tags = ", ".join(f"[{s}]" for s in sounds)
    uses = "; ".join(use for name, use in _USES if name in sounds)
    return (f"Your voice can make these sounds: {tags}. Write one inline exactly where a "
            f"person would make it (\"Ha [laugh], that's a good one.\", \"Hmm [sigh], "
            f"drizzle again.\")" + (f" — {uses}." if uses else ".") + f" {_HOW_OFTEN[rate]} "
            f"Never laugh about death, crime, illness or anyone's misfortune; never inside "
            f"facts, numbers or lists. No other square brackets.")


def sound_filter(keep: tuple[str, ...]):
    """without_sounds(), as a text transformer for a TTS service (add_text_transformer)."""
    async def transform(text: str, aggregation_type) -> str:
        return without_sounds(unlabelled(text), keep)
    return transform


def wordless(text: str) -> bool:
    """A piece of a reply with nothing to say but sounds: "[sigh]" after its last
    sentence. Chatterbox, given a tag and no words, makes something up — "attack hold",
    after "And I still have no idea where the coffee is." (51 lone tags in
    the logs)."""
    return not re.search(r"[^\W_]", without_sounds(unlabelled(text)))


try:
    from pipecat.utils.text.base_text_filter import BaseTextFilter

    class WordlessFilter(BaseTextFilter):
        """Drops a wordless piece before the voice is asked for it (a filter, not a
        transformer: Pipecat skips text a filter empties, but sends a transformer's
        empty text to the voice)."""

        async def update_settings(self, settings) -> None:
            pass

        async def filter(self, text: str) -> str:
            return "" if text.strip() and wordless(text) else text

        async def handle_interruption(self) -> None:
            pass

        async def reset_interruption(self) -> None:
            pass
except ModuleNotFoundError:  # pragma: no cover
    WordlessFilter = None  # type: ignore[assignment,misc]


# ------------------------------------------------------------------ config ----


@dataclass(frozen=True)
class TTSEngine:
    """One [tts.<engine>] table: an OpenAI-compatible speech model."""

    name: str
    model: str
    base_url: str
    sample_rate: int | None  # native PCM rate; None = Pipecat's 24 kHz
    voices: Mapping[str, str]  # language -> voice, only the languages this run uses
    sounds: tuple[str, ...] = ()  # what it makes of "[laugh]" etc. (`sounds` in the table)
    sounds_rate: str = "normal"   # how often (`sounds_rate`): rare, normal or lively


@dataclass(frozen=True)
class SpeechConfig:
    auto_language: bool
    languages: tuple[str, ...]  # in use; languages[0] is the fallback (the fixed one when off)
    engines: tuple[TTSEngine, ...]  # in use; the one speaking languages[0] first
    routes: Mapping[str, str]  # language -> engine name

    def voice(self, language: str) -> tuple[TTSEngine, str]:
        engine = next(e for e in self.engines if e.name == self.routes[language])
        return engine, engine.voices[language]


def speech_config(stt: Mapping, tts: Mapping) -> SpeechConfig:
    """Validate [stt] language keys and resolve a TTS engine + voice per language.

    Raises ValueError naming the key to fix, so a bad config fails at startup
    rather than on the first turn in an unconfigured language.
    """
    auto = bool(stt.get("auto_language", False))
    if auto:
        key, languages = "languages", tuple(stt.get("languages", [DEFAULT_LANGUAGE]))
    else:
        key, languages = "language", (stt.get("language", DEFAULT_LANGUAGE),)
    if not languages:
        raise ValueError("[stt] languages is empty — list at least one, e.g. [\"en\"]")
    for code in languages:
        try:
            Language(code)
        except ValueError:
            raise ValueError(
                f"[stt] {key}: {code!r} is not a language code Pipecat knows "
                "(use ISO 639-1, e.g. \"en\", \"pl\")"
            ) from None

    tables = {k: v for k, v in tts.items() if isinstance(v, Mapping)}
    preferred = tts.get("engine")
    if preferred not in tables:
        raise ValueError(f"[tts] engine = {preferred!r}, but there is no [tts.{preferred}] table")
    for name, table in tables.items():
        if "model" not in table:
            raise ValueError(f"[tts.{name}] needs a model")
    search = [preferred, *(name for name in tables if name != preferred)]

    routes: dict[str, str] = {}
    for code in languages:
        name = next((n for n in search if code in tables[n].get("voices", {})), None)
        if name is None:
            raise ValueError(
                f"no [tts.<engine>] table has a voice for {code!r} "
                f"(preferred engine: [tts.{preferred}]) — add one to its `voices`"
            )
        routes[code] = name

    used = list(dict.fromkeys(routes[code] for code in languages))  # languages[0]'s first
    engines = tuple(
        TTSEngine(
            name=name,
            model=tables[name]["model"],
            base_url=tables[name].get("base_url", tts.get("base_url")),
            sample_rate=tables[name].get("sample_rate"),
            voices={c: tables[name]["voices"][c] for c in languages if routes[c] == name},
            sounds=tuple(tables[name].get("sounds", ())),
            sounds_rate=_rate(tables[name].get("sounds_rate", "normal"), name),
        )
        for name in used
    )
    # One language to choose from: nothing to detect. On, it cost a detection pass per
    # utterance, and 2 of 17 were heard as Japanese or Dutch and transcribed twice.
    auto = auto and len(languages) > 1
    return SpeechConfig(auto_language=auto, languages=languages, engines=engines, routes=routes)


# ------------------------------------------------------- command-line overrides ----

CLI_ENGINE = "cli"  # name of the engine table built from speaches for --tts <model>


def fetch_speaches_models(base_url: str) -> list[dict]:
    """GET /v1/models from speaches: installed models, with voices and sample rate."""
    with urllib.request.urlopen(f"{base_url.rstrip('/')}/models", timeout=5) as response:
        return json.load(response)["data"]


def _match_model(query: str, model_ids: Sequence[str]) -> str | None:
    """Exact id, or the short form without the owner ("piper-pl_PL-gosia-medium")."""
    if query in model_ids:
        return query
    return next((m for m in model_ids if m.split("/")[-1] == query), None)


def apply_overrides(
    stt: Mapping,
    tts: Mapping,
    *,
    language: str | None = None,
    auto_languages: Sequence[str] | None = None,
    engine: str | None = None,
    voices: Sequence[str] | None = None,
    sample_rate: int | None = None,
    tts_url: str | None = None,
    sounds: Sequence[str] | None = None,
    sounds_rate: str | None = None,
    fetch_models: Callable[[str], list[dict]] = fetch_speaches_models,
) -> tuple[dict, dict]:
    """Fold the speech flags into copies of [stt]/[tts].

    auto_languages: None = flag absent; [] = auto-detect over [stt] languages.
    engine: a [tts.<engine>] table name, or a model id (full or short) — a
    configured table using that model is picked; otherwise speaches is asked
    for the model's voices and sample rate.
    voices, sample_rate, tts_url, sounds, sounds_rate: applied to the preferred engine
    once chosen;
    a voice is "NAME" (the fixed / first language) or "LANG=NAME". tts_url is
    also the new [tts] base_url, so it is in place before any speaches lookup.
    """
    stt, tts = dict(stt), {k: dict(v) if isinstance(v, Mapping) else v for k, v in tts.items()}
    if tts_url is not None:
        tts["base_url"] = tts_url
    if language is not None:
        stt.update(auto_language=False, language=language)
    if auto_languages is not None:
        stt["auto_language"] = True
        if auto_languages:
            stt["languages"] = list(auto_languages)

    if engine is not None:
        tables = {k: v for k, v in tts.items() if isinstance(v, dict)}
        by_model = {t["model"]: k for k, t in tables.items() if "model" in t}
        if engine in tables:
            tts["engine"] = engine
        elif (model := _match_model(engine, list(by_model))) is not None:
            tts["engine"] = by_model[model]
        else:
            tts[CLI_ENGINE] = _table_from_speaches(engine, tts["base_url"], fetch_models)
            tts["engine"] = CLI_ENGINE

    table = tts.get(tts.get("engine"))
    if isinstance(table, dict):
        first = (stt.get("languages") or [DEFAULT_LANGUAGE])[0] if stt.get(
            "auto_language") else stt.get("language", DEFAULT_LANGUAGE)
        for voice in voices or []:
            language, _, name = voice.rpartition("=")
            table["voices"] = {**table.get("voices", {}), (language or first): name}
        if sample_rate is not None:
            table["sample_rate"] = sample_rate
        if sounds is not None:
            table["sounds"] = list(sounds)
        if sounds_rate is not None:
            table["sounds_rate"] = sounds_rate
        if tts_url is not None:
            table["base_url"] = tts_url
    elif voices or sample_rate is not None or sounds is not None or sounds_rate is not None:
        raise ValueError(f"--voice/--tts-sample-rate/--tts-sounds/--tts-sounds-rate: no "
                         f"[tts.{tts.get('engine')}] table")
    return stt, tts


def _table_from_speaches(
    query: str, base_url: str, fetch_models: Callable[[str], list[dict]]
) -> dict:
    try:
        models = [m for m in fetch_models(base_url) if m.get("task") == "text-to-speech"]
    except OSError as exc:
        raise ValueError(f"--tts {query}: cannot list models at {base_url} ({exc})") from None
    model = _match_model(query, [m["id"] for m in models])
    if model is None:
        installed = ", ".join(m["id"] for m in models) or "none"
        raise ValueError(
            f"--tts {query}: not a [tts.<engine>] table and not an installed speaches "
            f"model (installed: {installed}). Install it with: "
            f"curl -X POST {base_url.rstrip('/')}/models/<model id>"
        )
    meta = next(m for m in models if m["id"] == model)
    voices: dict[str, str] = {}
    for v in meta.get("voices") or []:  # first voice per language, e.g. "en-gb" -> "en"
        voices.setdefault(str(v.get("language", "")).split("-")[0], v["name"])
    table = {"model": model, "voices": voices}
    if meta.get("sample_rate") and meta["sample_rate"] != 24000:
        table["sample_rate"] = meta["sample_rate"]
    return table


# -------------------------------------------------------------- processors ----


class AutoLanguageSTTService(OpenAISTTService):
    """Whisper picks the language of each utterance, within an allow-list.

    Sends no `language` (so the server detects it) and asks for verbose_json,
    which carries the detected language. A language outside the allow-list is
    usually a misdetection of a short phrase, and its transcript is garbage,
    so that utterance is transcribed again as the first allowed language —
    a second STT request, logged, and the reason to keep the list short.
    The result is stamped on TranscriptionFrame.language for LanguageRouter.
    """

    def __init__(self, *, languages: Sequence[str], **kwargs) -> None:
        super().__init__(**kwargs)
        self._languages = tuple(languages)
        self._detected = self._languages[0]

    async def _transcribe(self, audio: bytes):
        request = {"file": ("audio.wav", audio, "audio/wav"), "model": self._settings.model}
        if isinstance(self._settings.prompt, str) and self._settings.prompt:
            request["prompt"] = self._settings.prompt      # address.HINT: the name spelled
        result = await self._client.audio.transcriptions.create(
            **request, response_format="verbose_json"
        )
        detected = normalize_language(getattr(result, "language", None))
        if detected in self._languages:
            self._detected = detected
            return result
        fallback = self._languages[0]
        logger.info(
            f"{self}: heard {detected or 'unknown'!r}, not in {list(self._languages)} — "
            f"transcribing again as {fallback!r}"
        )
        self._detected = fallback
        return await self._client.audio.transcriptions.create(**request, language=fallback)

    async def run_stt(self, audio: bytes) -> AsyncGenerator[Frame, None]:
        async for frame in super().run_stt(audio):
            if isinstance(frame, TranscriptionFrame):
                frame.language = Language(self._detected)
            yield frame


class SwitchTTSFrame(ManuallySwitchServiceFrame, UninterruptibleFrame):
    """Activate another TTS service in the ServiceSwitcher; barge-in cannot drop it."""


class LanguageRouter(FrameProcessor):
    """Follows the detected language: LLM reply language, TTS service and voice.

    Sits between STT and the user context aggregator, so the updates travel
    ahead of this turn's context. All of them are uninterruptible frames.

    routes: language -> (the TTS service that speaks it, its voice). With one
    engine every route shares a service and only the voice changes; with
    several, a SwitchTTSFrame first makes the right one active.
    """

    def __init__(
        self,
        persona: str,
        routes: Mapping[str, tuple[FrameProcessor, str]],
        language: str,
    ) -> None:
        super().__init__()
        self._persona = persona
        self._routes = routes
        self._language = language

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame) and frame.language:
            language = str(frame.language)
            if language != self._language and language in self._routes:
                service, voice = self._routes[language]
                switch = service is not self._routes[self._language][0]
                self._language = language
                logger.info(f"{self}: reply language -> {language} ({voice})")
                await self.push_frame(
                    LLMUpdateSettingsFrame(
                        delta=OpenAILLMService.Settings(
                            system_instruction=reply_instruction(self._persona, language)
                        )
                    ),
                    direction,
                )
                if switch:
                    await self.push_frame(SwitchTTSFrame(service=service), direction)
                await self.push_frame(
                    TTSUpdateSettingsFrame(
                        delta=OpenAITTSService.Settings(voice=voice), service=service
                    ),
                    direction,
                )
        await self.push_frame(frame, direction)
