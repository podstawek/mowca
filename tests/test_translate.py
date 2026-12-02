"""Polish said through a translator (mowca/translate.py)."""

import asyncio
import json

import pytest

from mowca import pipeline, speech, translate


@pytest.fixture(autouse=True)
def _nothing_translated(monkeypatch):
    monkeypatch.setattr(speech, "TRANSLATED", set())
    monkeypatch.setattr(pipeline, "speech_translated", speech.TRANSLATED)


@pytest.mark.parametrize(("text", "needed"), [
    ("Still no coffee, though.", True),
    ("It's four forty-seven in the afternoon.", True),
    ("Dobrze, nie.", False),                       # a rule's own Polish
    ("Ja i ty to jest zespół.", False),            # "i", "to": Polish words too
    ("Po irlandzku „dziękuję” to:", False),
    ("12:30", False),
    ("—", False),
])
def test_what_is_translated(text, needed):
    assert translate.needs(text, "pl") is needed


@pytest.mark.parametrize(("reply", "source", "expected"), [
    ('"Ale kawy dalej nie ma."', "Still no coffee, though.", "Ale kawy dalej nie ma."),
    ("Tłumaczenie: Muzyka włączona.", "Music on.", "Muzyka włączona."),
    ("Ale kawy nie ma.\n\nTo zdanie jest sarkastyczne.", "No coffee.", "Ale kawy nie ma."),
    # the Irish rule's lead-in: what Bielik adds after the colon is made-up Irish
    ("Po irlandzku „thank you” to: déanamh go leor.", "In Irish, thank you is:",
     "Po irlandzku „thank you” to:"),
    ("x " * 200, "Okay.", ""),                     # a lecture, not a translation
])
def test_the_answer_cleaned(reply, source, expected):
    assert translate.clean(reply, source) == expected


class Answers:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def __call__(self, request, timeout=None):
        body = json.loads(request.data)
        self.asked.append(body["messages"][-1]["content"])
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return json.dumps({"choices": [{"message": {"content": answer}}]}).encode()
        return Response()


def test_translated_once_and_said_in_english_when_it_fails(monkeypatch):
    answers = Answers("Ale kawy dalej nie ma.", TimeoutError(), TimeoutError())
    monkeypatch.setattr(translate.urllib.request, "urlopen", answers)
    logs = []
    t = translate.Translator("http://bielik/v1", "m", log=logs.append, clock=lambda: 0.0)
    assert asyncio.run(t("Still no coffee, though. ", "sentence")) == "Ale kawy dalej nie ma. "
    assert asyncio.run(t("Still no coffee, though. ")) == "Ale kawy dalej nie ma. "
    assert len(answers.asked) == 1                         # remembered
    assert asyncio.run(t("Dobrze, nie.")) == "Dobrze, nie."   # already Polish: not asked
    assert asyncio.run(t("Okay.")) == "Okay."              # down: the English, not silence
    assert asyncio.run(t("Okay then.")) == "Okay then."
    assert sum("failed" in m for m in logs) == 1            # said once a minute, not each time
    assert answers.asked[0] == "Still no coffee, though."


def test_the_llm_answers_in_english_for_a_translated_language():
    assert speech.reply_instruction("P", "pl").endswith("Reply in Polish.")
    assert speech.answer_language("pl") == "Polish"
    speech.TRANSLATED.add("pl")
    said = speech.reply_instruction("P", "pl")
    assert "The person is speaking Polish. Reply in English" in said
    assert "translated into Polish" in said and speech.answer_language("pl") == "English"
    assert speech.reply_instruction("P", "en").endswith("Reply in English.")


def _speech(language):
    return speech.speech_config({"language": language},
                                {"engine": "x", "x": {"model": "m", "voices": {language: "v"}}})


CFG = {"enabled": True, "languages": ["pl"], "base_url": "http://bielik/v1", "model": "m",
       "timeout_s": 4.0}


def test_only_under_language_pl(monkeypatch):
    monkeypatch.setattr(translate.Translator, "about", lambda self: "fine")
    assert asyncio.run(pipeline._translator(CFG, _speech("en"), "en")) is None
    assert asyncio.run(pipeline._translator({**CFG, "enabled": False}, _speech("pl"), "pl")) \
        is None
    assert set() == speech.TRANSLATED                       # English untouched
    t = asyncio.run(pipeline._translator(CFG, _speech("pl"), "pl"))
    assert isinstance(t, translate.Translator) and {"pl"} == speech.TRANSLATED


def test_down_at_start_the_llm_speaks_polish_itself(monkeypatch):
    def down(self):
        raise OSError("refused")
    monkeypatch.setattr(translate.Translator, "about", down)
    assert asyncio.run(pipeline._translator(CFG, _speech("pl"), "pl")) is None
    assert set() == speech.TRANSLATED
