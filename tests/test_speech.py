"""Language/voice routing tests — no network: the Whisper client is faked."""

from __future__ import annotations

import asyncio
import contextlib
import re
from types import SimpleNamespace

import pytest
from pipecat.frames.frames import (
    LLMUpdateSettingsFrame,
    TranscriptionFrame,
    TTSUpdateSettingsFrame,
    UninterruptibleFrame,
)
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.tests.utils import run_test
from pipecat.transcriptions.language import Language

from mowca import speech

TTS = {
    "base_url": "http://gpu:8000/v1",
    "engine": "kokoro",
    "kokoro": {"model": "speaches-ai/kokoro", "voices": {"en": "bm_george", "fr": "ff_siwis"}},
    "piper": {"model": "speaches-ai/piper-pl_PL-gosia-medium", "voices": {"pl": "gosia"},
              "sample_rate": 22050},
    "other": {"model": "other-model", "voices": {"en": "x"}, "base_url": "http://elsewhere/v1"},
}


def routes(cfg):
    return {code: (cfg.voice(code)[0].name, cfg.voice(code)[1]) for code in cfg.languages}


# ------------------------------------------------------------------ config ----


def test_auto_language_off_is_english_everywhere():
    cfg = speech.speech_config({"languages": ["fr", "en"]}, TTS)
    assert not cfg.auto_language
    assert cfg.languages == ("en",)  # allow-list ignored while off
    assert routes(cfg) == {"en": ("kokoro", "bm_george")}
    assert [e.name for e in cfg.engines] == ["kokoro"]  # only engines in use


def test_fixed_language_can_be_changed():
    cfg = speech.speech_config({"language": "fr"}, TTS)
    assert not cfg.auto_language
    assert cfg.languages == ("fr",)
    assert routes(cfg) == {"fr": ("kokoro", "ff_siwis")}


def test_language_missing_from_preferred_engine_falls_back_to_another():
    cfg = speech.speech_config({"language": "pl"}, TTS)  # Kokoro has no Polish
    assert routes(cfg) == {"pl": ("piper", "gosia")}
    assert cfg.engines[0].sample_rate == 22050


def test_auto_language_mixes_engines_first_language_first():
    cfg = speech.speech_config({"auto_language": True, "languages": ["pl", "en"]}, TTS)
    assert cfg.languages == ("pl", "en")  # first entry = fallback
    assert routes(cfg) == {"pl": ("piper", "gosia"), "en": ("kokoro", "bm_george")}
    assert [e.name for e in cfg.engines] == ["piper", "kokoro"]  # speaks languages[0] first
    assert cfg.engines[0].voices == {"pl": "gosia"}  # only this run's languages


def test_preferred_engine_wins_and_base_url_override():
    cfg = speech.speech_config({}, dict(TTS, engine="other"))
    engine = cfg.engines[0]
    assert (engine.name, engine.model, engine.base_url, engine.sample_rate) == (
        "other", "other-model", "http://elsewhere/v1", None)  # None = Pipecat's 24 kHz
    assert speech.speech_config({}, TTS).engines[0].base_url == "http://gpu:8000/v1"


@pytest.mark.parametrize(("stt", "tts", "message"), [
    ({}, dict(TTS, engine="magpie"), "no [tts.magpie] table"),
    ({}, dict(TTS, kokoro={"voices": {"en": "v"}}), "[tts.kokoro] needs a model"),
    ({"auto_language": True, "languages": ["en", "de"]}, TTS, "has a voice for 'de'"),
    ({"auto_language": True, "languages": []}, TTS, "languages is empty"),
    ({"auto_language": True, "languages": ["english"]}, TTS, "not a language code"),
    ({"language": "polish"}, TTS, "[stt] language: 'polish' is not"),
    ({"language": "de"}, TTS, "has a voice for 'de'"),
])
def test_bad_config_names_the_key(stt, tts, message):
    with pytest.raises(ValueError, match=re.escape(message)):
        speech.speech_config(stt, tts)


# --------------------------------------------------------- command line ----

SPEACHES_MODELS = [
    {"id": "speaches-ai/piper-pl_PL-darkman-medium", "task": "text-to-speech",
     "sample_rate": 22050, "voices": [{"name": "darkman", "language": "pl"}]},
    {"id": "speaches-ai/kokoro-other", "task": "text-to-speech", "sample_rate": 24000,
     "voices": [{"name": "bf_emma", "language": "en-gb"}, {"name": "bm_lewis", "language": "en-gb"},
                {"name": "ff_siwis", "language": "fr-fr"}]},
    {"id": "deepdml/whisper", "task": "automatic-speech-recognition"},
]


def override(stt=None, **kwargs):
    kwargs.setdefault("fetch_models", lambda url: SPEACHES_MODELS)
    stt_out, tts_out = speech.apply_overrides(stt or {}, TTS, **kwargs)
    return speech.speech_config(stt_out, tts_out)


def test_cli_language_and_auto_language():
    assert override(language="pl").languages == ("pl",)
    cfg = override({"language": "pl"}, auto_languages=["en", "pl"])
    assert cfg.auto_language and cfg.languages == ("en", "pl")
    cfg = override({"languages": ["fr", "en"]}, auto_languages=[])  # bare --auto-language
    assert cfg.auto_language and cfg.languages == ("fr", "en")


def test_cli_tts_by_table_name_full_or_short_model_id():
    for choice in ("piper", "speaches-ai/piper-pl_PL-gosia-medium", "piper-pl_PL-gosia-medium"):
        cfg = override(language="pl", engine=choice)
        assert routes(cfg) == {"pl": ("piper", "gosia")}, choice


def test_cli_tts_unconfigured_model_comes_from_speaches():
    cfg = override(language="pl", engine="piper-pl_PL-darkman-medium")
    engine = cfg.engines[0]
    assert (engine.name, engine.model, engine.sample_rate) == (
        speech.CLI_ENGINE, "speaches-ai/piper-pl_PL-darkman-medium", 22050)
    assert engine.voices == {"pl": "darkman"}
    cfg = override(engine="kokoro-other")  # 24 kHz: no sample_rate; first voice per language
    assert (cfg.engines[0].sample_rate, cfg.engines[0].voices) == (None, {"en": "bf_emma"})


def test_cli_voice_overrides_the_first_language():
    assert routes(override(voices=["bf_emma"])) == {"en": ("kokoro", "bf_emma")}
    cfg = override(engine="kokoro-other", voices=["bm_lewis"])
    assert routes(cfg) == {"en": (speech.CLI_ENGINE, "bm_lewis")}
    cfg = override(auto_languages=["pl", "en"], voices=["darkman"])
    assert routes(cfg)["pl"] == ("kokoro", "darkman")  # voice pins the preferred engine


def test_cli_voice_per_language_sample_rate_and_url():
    cfg = override(auto_languages=["en", "fr"], voices=["fr=ff_other", "bf_emma"])
    assert routes(cfg) == {"en": ("kokoro", "bf_emma"), "fr": ("kokoro", "ff_other")}
    cfg = override(engine="piper", language="pl", sample_rate=16000, tts_url="http://x/v1")
    assert (cfg.engines[0].sample_rate, cfg.engines[0].base_url) == (16000, "http://x/v1")
    seen = []
    override(engine="piper-pl_PL-darkman-medium", language="pl", tts_url="http://y/v1",
             fetch_models=lambda url: seen.append(url) or SPEACHES_MODELS)
    assert seen == ["http://y/v1"]  # the lookup already uses the new server


def test_cli_tts_unknown_model_explains_how_to_install():
    with pytest.raises(ValueError, match=r"not an installed speaches model.*curl -X POST"):
        override(engine="piper-de_DE-thorsten-high")


def test_cli_tts_speaches_unreachable():
    def down(url):
        raise OSError("connection refused")
    with pytest.raises(ValueError, match="cannot list models"):
        override(engine="piper-pl_PL-darkman-medium", fetch_models=down)


def test_normalize_language_accepts_codes_and_names():
    assert speech.normalize_language("pl") == "pl"
    assert speech.normalize_language("Polish") == "pl"
    assert speech.normalize_language(None) == ""


def test_reply_instruction_appends_language():
    text = speech.reply_instruction("You are Mowca.", "pl")
    assert text.startswith("You are Mowca.")
    assert text.endswith("Reply in Polish.")


# --------------------------------------------------------------------- STT ----


class FakeTranscriptions:
    def __init__(self, detected: str):
        self.detected, self.calls = detected, []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        language = kwargs.get("language", self.detected)
        return SimpleNamespace(text=f"said in {language}", language=language)


def make_stt(detected: str, languages=("en", "fr")):
    stt = speech.AutoLanguageSTTService(
        languages=languages, api_key="k", base_url="http://gpu:8000/v1",
        settings=speech.AutoLanguageSTTService.Settings(model="whisper"),
    )
    fake = FakeTranscriptions(detected)
    stt._client = SimpleNamespace(audio=SimpleNamespace(transcriptions=fake))
    return stt, fake


async def _transcribe(stt):
    return [f async for f in stt.run_stt(b"\0" * 32) if isinstance(f, TranscriptionFrame)]


def test_stt_detects_allowed_language_in_one_request():
    stt, fake = make_stt("fr")
    (frame,) = asyncio.run(_transcribe(stt))
    assert frame.language == Language.FR
    assert len(fake.calls) == 1
    assert "language" not in fake.calls[0]  # the server detects
    assert fake.calls[0]["response_format"] == "verbose_json"


def test_stt_retranscribes_outside_allow_list_as_first_language():
    stt, fake = make_stt("nn")  # a classic short-phrase misdetection
    (frame,) = asyncio.run(_transcribe(stt))
    assert frame.language == Language.EN
    assert frame.text == "said in en"
    assert [c.get("language") for c in fake.calls] == [None, "en"]


# ------------------------------------------------------------------ router ----


KOKORO, PIPER = FrameProcessor(name="kokoro"), FrameProcessor(name="piper")


def _route(frames, routes):
    router = speech.LanguageRouter("persona", routes, "en")
    down, _ = asyncio.run(run_test(router, frames_to_send=frames))
    return down


def _said(text, language):
    return TranscriptionFrame(text, "user", "2026-01-01T00:00:00", language=language)


def test_router_one_engine_changes_prompt_and_voice_only():
    down = _route([_said("bonjour", Language.FR)],
                  {"en": (KOKORO, "bm_george"), "fr": (KOKORO, "ff_siwis")})
    assert [type(f) for f in down] == [
        LLMUpdateSettingsFrame, TTSUpdateSettingsFrame, TranscriptionFrame]
    assert down[0].delta.system_instruction.endswith("Reply in French.")
    assert (down[1].delta.voice, down[1].service) == ("ff_siwis", KOKORO)


def test_router_two_engines_switches_service_before_voice():
    down = _route([_said("cześć", Language.PL)],
                  {"en": (KOKORO, "bm_george"), "pl": (PIPER, "gosia")})
    assert [type(f) for f in down] == [
        LLMUpdateSettingsFrame, speech.SwitchTTSFrame, TTSUpdateSettingsFrame, TranscriptionFrame]
    assert down[1].service is PIPER
    assert isinstance(down[1], UninterruptibleFrame)  # barge-in cannot drop the switch
    assert (down[2].delta.voice, down[2].service) == ("gosia", PIPER)


def test_router_stays_quiet_when_language_unchanged():
    down = _route([_said("hello", Language.EN), _said("again", Language.EN)],
                  {"en": (KOKORO, "bm_george"), "pl": (PIPER, "gosia")})
    assert [type(f) for f in down] == [TranscriptionFrame, TranscriptionFrame]


def test_auto_language_with_one_language_is_off():
    from mowca.speech import speech_config

    tts = {"engine": "kokoro", "kokoro": {"model": "k", "voices": {"en": "bm_george"}}}
    speech = speech_config({"auto_language": True, "languages": ["en"]}, tts)
    assert not speech.auto_language and speech.languages == ("en",)


def test_a_voice_that_laughs_gets_the_tags_every_other_voice_loses_them():
    """Chatterbox Turbo makes "[chuckle]" a chuckle; Kokoro would read it."""
    tts = {**TTS, "engine": "chatterbox",
           "chatterbox": {"model": "chatterbox-turbo", "voices": {"en": "george"},
                          "base_url": "http://mac:8004/v1", "sounds": ["laugh", "sigh"]}}
    cfg = speech.speech_config({"languages": ["en", "pl"], "auto_language": True}, tts)
    assert cfg.voice("en")[0].sounds == ("laugh", "sigh") and cfg.voice("pl")[0].sounds == ()
    assert speech.speech_config({"language": "en"}, TTS).voice("en")[0].sounds == ()
    said = "Ha [laugh], that's a good one [chuckle]. Hmm [Sighs]."
    assert speech.without_sounds(said) == "Ha, that's a good one. Hmm."
    assert speech.without_sounds(said, ("laugh", "sigh")) == \
        "Ha [laugh], that's a good one. Hmm [sigh]."
    assert speech.without_sounds("[Laughs] okay") == "okay"
    assert speech.without_sounds(" a list [1] stays ") == " a list [1] stays "   # untouched
    assert asyncio.run(speech.sound_filter(())("Right [clear throat], time's up.", "sentence")) \
        == "Right, time's up."
    note = speech.sounds_instruction(("laugh", "clear throat"))
    assert "[laugh], [clear throat]" in note and "at most two" in note


def test_tts_sounds_flag_sets_or_clears_the_preferred_engines_sounds():
    tts = {**TTS, "chatterbox": {"model": "chatterbox-turbo", "voices": {"en": "george"},
                                 "sounds": ["laugh"]}}
    _, out = speech.apply_overrides({}, tts, engine="chatterbox", sounds=[])
    assert out["chatterbox"]["sounds"] == []                 # --tts-sounds none
    _, out = speech.apply_overrides({}, tts, sounds=["sigh"])
    assert out["kokoro"]["sounds"] == ["sigh"]
    from mowca.options import _sounds
    assert _sounds("none") == [] and _sounds("laugh, clear throat") == ["laugh", "clear throat"]


# "[sigh]" after "And I still have no idea where the coffee is." went to
# Chatterbox on its own, and came out as "attack hold"
@pytest.mark.parametrize(("text", "alone"), [
    ("[sigh]", True),
    (" [chuckle] ", True),
    ("[sigh].", True),
    ("— [laugh]!", True),
    ("[sigh] [clear throat]", True),
    ("[sigh] Fine.", False),
    ("And I still have no idea where the coffee is.", False),
    ("Ha [laugh], 42.", False),
    ("7.", False),
])
def test_a_piece_with_only_sounds_is_wordless(text, alone):
    assert speech.wordless(text) is alone


def test_the_filter_drops_a_lone_sound_and_keeps_the_rest():
    f = speech.WordlessFilter()
    assert asyncio.run(f.filter("[sigh]")) == ""
    assert asyncio.run(f.filter("[sigh] Fine.")) == "[sigh] Fine."
    assert asyncio.run(f.filter(" ")) == " "


def test_a_lone_sound_never_reaches_the_voice():
    from pipecat.frames.frames import AggregatedTextFrame
    from pipecat.services.openai.tts import OpenAITTSService

    sent = []

    class Voice(OpenAITTSService):
        async def run_tts(self, text, context_id):
            sent.append(text)
            return
            yield

    tts = Voice(api_key="x", base_url="http://unused", text_filters=[speech.WordlessFilter()],
                settings=OpenAITTSService.Settings(model="m", voice="v"))

    async def go():
        for text in ("And I still have no idea where the coffee is.", "[sigh]"):
            await tts._push_tts_frames(AggregatedTextFrame(text, "sentence"))
    with contextlib.suppress(Exception):
        asyncio.run(go())
    assert [t.strip() for t in sent] == ["And I still have no idea where the coffee is."]
