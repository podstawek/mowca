"""--list-models rendering — the servers are faked."""

from __future__ import annotations

import pytest

from mowca import catalog

CONFIG = {
    "stt": {"base_url": "http://gpu:8000/v1", "model": "whisper-turbo"},
    "llm": {"base_url": "http://gpu:8091/v1", "model": "ignored"},
    "tts": {
        "base_url": "http://gpu:8000/v1",
        "engine": "kokoro",
        "kokoro": {"model": "speaches-ai/kokoro", "voices": {"en": "bm_george"}},
        "piper": {"model": "speaches-ai/piper-pl_PL-gosia-medium", "voices": {"pl": "gosia"}},
        "gone": {"model": "speaches-ai/piper-de_DE-thorsten-high", "voices": {"de": "thorsten"}},
    },
}
KOKORO = {"id": "speaches-ai/kokoro", "task": "text-to-speech", "sample_rate": 24000,
          "voices": [{"name": f"bf_{i}", "language": "en-gb"} for i in range(10)]
          + [{"name": "ff_siwis", "language": "fr-fr"}]}
GOSIA = {"id": "speaches-ai/piper-pl_PL-gosia-medium", "task": "text-to-speech",
         "sample_rate": 22050, "voices": [{"name": "gosia", "language": "pl"}]}
WHISPER = {"id": "whisper-turbo", "task": "automatic-speech-recognition", "language": ["en", "pl"]}
REGISTRY = [KOKORO, GOSIA,
            {"id": "speaches-ai/piper-pl_PL-darkman-medium", "task": "text-to-speech",
             "sample_rate": 22050, "voices": [{"name": "darkman", "language": "pl"}]}]


def render(**kwargs):
    kwargs.setdefault("fetch_speaches", lambda url: [KOKORO, GOSIA, WHISPER])
    kwargs.setdefault("fetch_llm", lambda url: [{"id": "dolphin.gguf"}])
    kwargs.setdefault("fetch_registry", lambda url: REGISTRY)
    return catalog.render(CONFIG, **kwargs)


def test_lists_every_stage_and_marks_the_config():
    text = render()
    assert "whisper-turbo   <- [stt] model" in text
    assert "dolphin.gguf" in text
    assert "speaches-ai/kokoro" in text and "[kokoro]*" in text  # * = preferred engine
    assert "[piper] " in text and "22050 Hz" in text
    assert "[gone] speaches-ai/piper-de_DE-thorsten-high   (in config.toml, NOT installed)" in text
    assert "--list-models all" in text  # hint, downloadables not fetched
    assert "darkman" not in text


def test_long_voice_lists_are_truncated_unless_filtered():
    assert "bf_7 … (+2)" in render()
    text = render(language="en")
    assert "bf_9" in text and "…" not in text
    assert "ff_siwis" not in text and "gosia" not in text  # other languages filtered out


def test_all_adds_downloadables_only_once():
    text = render(scope="all", language="pl")
    downloadable = text.split("downloadable")[1]
    assert "piper-pl_PL-darkman-medium" in downloadable
    assert "gosia" not in downloadable  # already installed, listed above


def test_unreachable_server_is_reported_not_raised():
    def down(url):
        raise OSError("connection refused")
    text = render(fetch_speaches=down)
    assert text.count("unreachable: connection refused") == 2  # STT and TTS sections
    assert "dolphin.gguf" in text  # the LLM section still prints


# ------------------------------------------------------------ install / remove ----


BRYCE = {"id": "speaches-ai/piper-en_US-bryce-medium", "task": "text-to-speech",
         "sample_rate": 22050, "voices": [{"name": "bryce", "language": "en"}]}
LESSAC = [{"id": f"{owner}/piper-en_US-lessac-medium", "task": "text-to-speech",
           "voices": [{"name": "lessac", "language": "en"}]} for owner in ("speaches-ai", "abbirq")]


class FakeSpeaches:
    def __init__(self, installed, registry):
        self.installed, self.registry, self.calls = list(installed), registry, []

    def models(self, url):
        return self.installed

    def reg(self, url, task):
        return [m for m in self.registry if m["task"] == task]

    def call(self, method, url):
        self.calls.append((method, url))
        return 201, ""


def test_install_resolves_short_name_on_the_tts_server():
    fake = FakeSpeaches([KOKORO], [BRYCE, KOKORO])
    out = catalog.install_model(CONFIG, "piper-en_US-bryce-medium", fetch_speaches=fake.models,
                                fetch_task_registry=fake.reg, call=fake.call)
    assert fake.calls == [("POST", "http://gpu:8000/v1/models/speaches-ai/piper-en_US-bryce-medium")]
    assert "22050 Hz" in out and "bryce" in out and "--tts piper-en_US-bryce-medium" in out


def test_install_already_installed_does_not_post():  # speaches 0.1.0 answers 500 to that
    fake = FakeSpeaches([GOSIA], [GOSIA])
    out = catalog.install_model(CONFIG, "piper-pl_PL-gosia-medium", fetch_speaches=fake.models,
                                fetch_task_registry=fake.reg, call=fake.call)
    assert "already installed" in out and fake.calls == []


def test_install_prefers_speaches_ai_among_same_named_models():
    fake = FakeSpeaches([], LESSAC)
    catalog.install_model(CONFIG, "piper-en_US-lessac-medium", fetch_speaches=fake.models,
                          fetch_task_registry=fake.reg, call=fake.call)
    assert fake.calls[0][1].endswith("/speaches-ai/piper-en_US-lessac-medium")


def test_install_unknown_model_and_server_error():
    fake = FakeSpeaches([], [BRYCE])
    with pytest.raises(ValueError, match="not in the speaches registry"):
        catalog.install_model(CONFIG, "piper-xx_XX-nobody", fetch_speaches=fake.models,
                              fetch_task_registry=fake.reg, call=fake.call)
    with pytest.raises(ValueError, match="HTTP 500"):
        catalog.install_model(CONFIG, "piper-en_US-bryce-medium", fetch_speaches=fake.models,
                              fetch_task_registry=fake.reg, call=lambda m, u: (500, "boom"))


def test_remove_deletes_but_never_a_model_the_config_uses():
    fake = FakeSpeaches([BRYCE, GOSIA], [])
    out = catalog.remove_model(CONFIG, "piper-en_US-bryce-medium", fetch_speaches=fake.models,
                               call=fake.call)
    assert "removed speaches-ai/piper-en_US-bryce-medium" in out
    assert fake.calls == [("DELETE", "http://gpu:8000/v1/models/speaches-ai/piper-en_US-bryce-medium")]
    with pytest.raises(ValueError, match=r"used by \[tts.piper\]"):
        catalog.remove_model(CONFIG, "piper-pl_PL-gosia-medium", fetch_speaches=fake.models,
                             call=fake.call)
    with pytest.raises(ValueError, match="not installed"):
        catalog.remove_model(CONFIG, "piper-de_DE-thorsten-high", fetch_speaches=fake.models,
                             call=fake.call)
