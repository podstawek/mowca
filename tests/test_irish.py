"""Irish said by an Irish voice (mowca/irish.py): the request found, the Irish worked
out (a place's Irish name from the gazetteer), the lead-in, abair.ie's audio played."""

from __future__ import annotations

import asyncio
import base64
import io
import wave

import pytest
from pipecat.frames.frames import (
    LLMContextFrame,
    OutputAudioRawFrame,
    SpeechOutputAudioRawFrame,
    TTSSpeakFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.frame_processor import FrameDirection
from pipecat.tests.utils import SleepFrame, run_test

from mowca import irish, places
from mowca.external import Unavailable

STAMP = "[Sunday 4 October 2026, 19:40 IST (UTC+01:00), voice: Alex] "


@pytest.mark.parametrize("text,expected", [
    ("How do you say thank you in Irish?", ("thank you", False)),
    ("What's good morning in Irish?", ("good morning", False)),
    ("what is the Irish for Kinsale?", ("Kinsale", False)),
    ("What's the Irish word for water?", ("water", False)),
    ("Say happy birthday as Gaeilge.", ("happy birthday", False)),
    ("How is Dingle said in Irish?", ("Dingle", False)),
    ("the Irish pronunciation of Kinsale please", ("Kinsale", False)),
    ("how do you pronounce the Irish word sláinte", ("sláinte", False)),
    ("How do you pronounce Cionn tSáile?", ("Cionn tSáile", False)),
    ("How would I say 'the word cat' in Gaelic?", ("cat", False)),
    ("Jak się mówi dziękuję po irlandzku?", ("dziękuję", True)),
    ("powiedz dzień dobry po irlandzku", ("dzień dobry", True)),
    # the language first (missed, so the LLM answered and Kokoro read the Irish)
    ("How do you say in Irish thank you?", ("thank you", False)),
    ("Can you translate \"I am hungry\" into Irish", ("I am hungry", False)),
    ("How do you say in Irish, this is my home?", ("this is my home", False)),
    ("Jak powiedzieć po irlandzku dzień dobry?", ("dzień dobry", True)),
    # "the name of" is the ask's, not the words' ("of the place" -> "den áit")
    ("What's the name of the place in Irish?", ("the place", False)),
    ("What's the Irish name for water?", ("water", False)),
])
def test_requests(text, expected):
    assert irish.asked_for(text) == expected


@pytest.mark.parametrize("text,referring", [
    ("the place", True), ("the place where you're situated", True), ("where you are", True),
    ("that town", True), ("it", True), ("there", True), ("to miejsce", True),
    ("thank you", False), ("the town Clonakilty", False), ("Kinsale", False),
])
def test_references_are_not_words_to_translate(text, referring):
    assert irish.refers(text) == referring


def test_the_place_last_spoken_of_and_the_llms_claim(gazetteer):
    texts = ["And do you know where you are situated?",
             "I'm on a shelf in Kinsale, at 4 Pier Road, P17AB12 — right in the "
             "middle of Alex's chaos."]
    assert irish.place_in(texts, gazetteer) == "Kinsale"
    assert irish.place_in(["Cross the road.", "Rock on."], gazetteer) == ""   # sentence starts
    assert irish.place_in(["I was in Kinsale, then Cork."], gazetteer) == "Cork"  # the town
    assert irish.corrected("No, the place where you're situated") == \
        "the place where you're situated"
    assert irish.corrected("I meant the name of the town") == "the town"
    assert irish.corrected("What's the weather?") == ""
    assert irish.claimed('Kinsale in Irish is "Cionn tSáile".') == \
        ("Kinsale", "Cionn tSáile")
    assert irish.claimed("The Irish name for Kinsale is Cionn tSáile.") == \
        ("Kinsale", "Cionn tSáile")
    assert irish.claimed("I'm on a shelf in Kinsale.") is None


@pytest.mark.parametrize("text", [
    "How do the Irish pronounce Cork?", "What's the time in Irish time?",
    "What's the weather in Dingle?", "how do you pronounce Worcestershire?",
    "Tell me the Irish news", "Show water in Japanese",
    # grammar and meaning: the dictionaries' (gaeilge.py), not something to hear said
    "What's the plural of madra in Irish?", "what is the genitive of bean in Irish",
    "what does bhfuil mean in Irish?", "conjugate ith in Irish",
    "is 'tá mé go maith' correct Irish?", "is teach masculine or feminine in Irish?",
    "an example sentence with madra in Irish",
])
def test_not_requests(text):
    assert irish.asked_for(text) is None
    assert not irish.mentions_irish(text) or "Dingle" in text


@pytest.mark.parametrize("text,kind", [
    ("again", "again"), ("say it again please", "again"), ("jeszcze raz", "again"),
    ("slower", "slower"), ("can you say it more slowly", "slower"),
    ("that's not right", "spark"), ("check that with the Spark", "spark"),
    ("Are you sure?", "spark"), ("Is that correct?", "spark"), ("czy to dobrze?", "spark"),
    ("that is not right", "spark"),
    ("what time is it again in Tokyo?", None), ("tell me a joke", None),
    ("Can you repeat that one more time?", "again"), ("Repeat that.", "again"),
    ("Could you please repeat that one more time for me?", "again"), ("Repeat.", "again"),
    ("Sorry, can you say that again?", "again"), ("Would you repeat it?", "again"),
    ("Come again?", "again"), ("Repeat after me: dia duit", None),
])
def test_follow_ups(text, kind):
    assert irish.follow_up(text) == kind


@pytest.mark.parametrize("text,mentioned", [
    ("No, say it in Irish.", True), ("Translate good luck into Irish", True),
    ("Can you pronounce it as Gaeilge?", True), ("What's the weather in Irish towns like?", True),
    ("Do you speak Irish?", False), ("How do the Irish say it?", False),
    ("Tell me the Irish news", False),
])
def test_any_mention_of_irish_goes_to_the_extractor(text, mentioned):
    assert irish.mentions_irish(text) == mentioned


def test_the_extracted_words_must_have_been_said():
    said = ['No, say it in Irish.', 'Thank you in Irish is "Go raibh maith agat."']
    assert irish.said_in("Go raibh maith agat", said)
    assert irish.said_in("go raibh maith agat", said)              # case aside
    assert not irish.said_in("Go raibh míle maith agat", said)     # made up
    assert not irish.said_in("agat", ["Go raibh maith agatsa"])    # whole words only


def test_recent_drops_stamps_and_notes():
    msgs = [{"role": "user", "content": "[19:47] How do you say in Irish thank you?"},
            {"role": "user", "content": "[19:47] [Someone has just walked up to you.]"},
            {"role": "assistant", "content": 'Thank you in Irish is "Go raibh maith agat."'},
            {"role": "user", "content": "[19:48] No, say it in Irish.\n[a note]"}]
    assert irish.recent(msgs) == [
        {"role": "user", "content": "How do you say in Irish thank you?"},
        {"role": "assistant", "content": 'Thank you in Irish is "Go raibh maith agat."'}]


def test_lead_ins():
    assert irish.lead_in(irish.Said("thank you", "Go raibh maith agat")) == \
        "In Irish, thank you is:"
    assert irish.lead_in(irish.Said("sláinte", "sláinte", "as given")) == \
        "The Irish pronunciation is:"
    assert irish.lead_in(irish.Said("x", "y"), "again") == ""
    assert irish.lead_in(irish.Said("x", "y"), "spark") == "Let me check with the Spark."
    assert irish.verdict(irish.Said("x", "Tá ocras orm"), irish.Said("x", "tá ocras orm")) == \
        "It agrees:"
    assert irish.lead_in(irish.Said("dziękuję", "Go raibh maith agat", polish=True)) == \
        "Po irlandzku „dziękuję” to:"


def test_clean_reply():
    assert irish.clean('"Go raibh maith agat."\nThat means thank you.') == "Go raibh maith agat"
    assert irish.clean("<think>hmm</think> Dia duit") == "Dia duit"


@pytest.fixture(scope="module")
def gazetteer():
    return places.Gazetteer()


def test_place_names_and_the_spelling_on_record(gazetteer):
    note = irish.place_names("Kinsale", gazetteer)
    assert "County Cork" in note and "Cionn tSáile" in note
    assert irish.on_record("Cionn tSaile", "Kinsale", gazetteer) == "Cionn tSáile"  # fadas
    assert irish.on_record("Ceann Mhizen", "Mizen Head", gazetteer) == "Ceann Mhizen"
    assert irish.place_names("thank you", gazetteer) == ""        # not a place (lower case)


def _wav(seconds=0.1, rate=22050) -> str:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * int(seconds * rate))
    return base64.b64encode(out.getvalue()).decode()


class FakeExt:
    def __init__(self, fail=False):
        self.bodies, self.fail = [], fail

    async def apost_json(self, sid, endpoint, body):
        assert (sid, endpoint) == ("abair", "synthesis")
        self.bodies.append(body)
        if self.fail:
            raise Unavailable("abair: timed out")
        return {"audioContent": _wav()}


def test_abair_body_and_cache():
    ext = FakeExt()
    abair = irish.Abair(ext)
    pcm, rate = asyncio.run(abair.say("Dia duit"))
    assert rate == 22050 and len(pcm) == 2 * 2205
    asyncio.run(abair.say("Dia duit"))
    assert len(ext.bodies) == 1                              # kept
    asyncio.run(abair.say("Dia duit", irish.SLOW_RATE))
    body = ext.bodies[-1]
    assert body["voiceparams"] == {"languageCode": "ga-IE", "name": "ga_MU_nnc_piper"}
    assert body["audioconfig"]["speakingRate"] == 1.5
    assert "speakingRate" not in ext.bodies[0]["audioconfig"]


def test_resample():
    pcm = b"\x00\x10" * 22050
    assert abs(len(irish.resample(pcm, 22050, 16000)) - 2 * 16000) <= 4
    assert irish.resample(pcm, 16000, 16000) is pcm


class Talk:
    """An IrishSpeaker fed one message at a time (a fresh processor per run_test, the
    last answer carried over)."""

    def __init__(self, paced=False, fail=False, translations=None, spark=None,
                 extracted=None, glossary=None):
        self.glossary, self.remembered = glossary, []
        self.context = LLMContext(messages=[])
        self.shown, self.logs, self.last = [], [], None
        self.paced, self.ext = paced, FakeExt(fail)
        self.translations = translations or {"thank you": "Go raibh maith agat"}
        self.spark_said = spark
        self.asked = []
        self.delay, self.events = 0.0, []
        self.extracted, self.extract_calls = extracted, []

    async def _translate(self, asked, note=""):
        await asyncio.sleep(self.delay)
        self.events.append("translated")
        self.asked.append(("fast", asked, note))
        return self.translations.get(asked, asked)

    async def _spark(self, asked, note=""):
        self.asked.append(("spark", asked, note))
        return self.spark_said

    async def _extract(self, said, recent):
        self.extract_calls.append((said, recent))
        return self.extracted

    def say(self, text):
        events = self.events

        class Spy(irish.IrishSpeaker):
            async def push_frame(self, frame, direction=FrameDirection.DOWNSTREAM):
                if isinstance(frame, TTSSpeakFrame):
                    events.append(f"said: {frame.text}")
                await super().push_frame(frame, direction)

        s = Spy(irish.Abair(self.ext), self._translate,
                               spark=self._spark if self.spark_said else None,
                               gazetteer=places.Gazetteer() if text[:1] != "#" else None,
                               show=self.shown.append, paced=self.paced,
                               log=self.logs.append,
                               extract=self._extract if self.extracted is not None else None,
                               glossary=self.glossary, remember=self.remembered.append)
        s.last, s._last_at = self.last, (0 if self.last else -1e9)
        s._clock = lambda: 1.0
        self.context.add_message({"role": "user", "content": STAMP + text})
        down, _ = asyncio.run(run_test(s, frames_to_send=[
            LLMContextFrame(context=self.context), SleepFrame(0.3)]))
        self.last = s.last
        return ([f.text for f in down if isinstance(f, TTSSpeakFrame)],
                [f for f in down if isinstance(f, OutputAudioRawFrame)],
                any(isinstance(f, LLMContextFrame) for f in down))


def test_text_mode_prints_the_irish_and_never_reaches_the_llm():
    t = Talk()
    spoken, audio, llm = t.say("How do you say thank you in Irish?")
    assert spoken == ["In Irish, thank you is: Go raibh maith agat"]
    assert not audio and not llm
    assert t.shown == ["Go raibh maith agat"]
    assert t.context.get_messages()[-1]["role"] == "assistant"
    assert not t.ext.bodies                                   # nothing sent to abair.ie


def test_the_dictionaries_word_goes_to_the_translator_and_what_was_said_is_remembered():
    """gaeilge.py's glossary: the translator hears the dictionaries' Irish for the word
    asked (never for a place, whose names are on record); what Neasa said is remembered
    for "and what's its plural?"."""
    def glossary(asked):
        return ' The dictionary gives for "dog": madra (noun, masculine).' if asked == "dog" else ""

    t = Talk(translations={"dog": "madra"}, glossary=glossary)
    spoken, _, llm = t.say("How do you say dog in Irish?")
    assert spoken == ["In Irish, dog is: madra"] and not llm
    assert t.asked == [("fast", "dog", ' The dictionary gives for "dog": madra (noun, masculine).')]
    assert t.remembered == ["madra"]
    t = Talk(translations={"Kinsale": "Cionn tSáile"}, glossary=lambda asked: " GLOSSARY")
    t.say("How do you say Kinsale in Irish?")
    assert "GLOSSARY" not in t.asked[-1][2] and "Cionn tSáile" in t.asked[-1][2]


def test_other_talk_goes_to_the_llm():
    spoken, _, llm = Talk().say("What's the weather like?")
    assert llm and not spoken


def test_spoken_the_lead_in_then_the_irish_audio(monkeypatch):
    monkeypatch.setattr(irish, "STOP_WAIT_S", 0.01)
    t = Talk(paced=True)
    spoken, audio, _ = t.say("How do you say thank you in Irish?")
    assert spoken == ["In Irish, thank you is:"]
    assert audio and all(f.sample_rate == 24000 for f in audio)
    # speech frames: the transport counts them as Mowca speaking, so the mic gate closes
    assert all(isinstance(f, SpeechOutputAudioRawFrame) for f in audio)
    assert sum(len(f.audio) for f in audio) == pytest.approx(2 * 2400, abs=8)
    spoken, audio, _ = t.say("again")                         # no lead-in, the same audio
    assert spoken == [] and audio
    t.say("slower")
    assert t.ext.bodies[-1]["audioconfig"]["speakingRate"] == irish.SLOW_RATE


def test_abair_down_says_so_and_spells_it(monkeypatch):
    monkeypatch.setattr(irish, "STOP_WAIT_S", 0.01)
    spoken, audio, _ = Talk(paced=True, fail=True).say("How do you say thank you in Irish?")
    assert not audio
    assert "Go raibh maith agat" in spoken[-1] and "couldn't reach" in spoken[-1]


def test_the_spark_on_request():
    t = Talk(spark="Go raibh míle maith agat")
    t.say("How do you say thank you in Irish?")
    spoken, _, llm = t.say("that's not right")
    assert not llm
    assert spoken == ["Let me check with the Spark. The Spark would say it like this: "
                      "Go raibh míle maith agat"]
    assert "Go raibh maith agat" in t.asked[-1][2]           # the Spark hears the doubt


def test_are_you_sure_is_checked_by_the_spark_never_the_voice_llm(monkeypatch):
    """The voice LLM said "it checks out" from nothing."""
    monkeypatch.setattr(irish, "STOP_WAIT_S", 0.01)
    t = Talk(paced=True, translations={"I am hungry": "Tá ocras orm"}, spark="Tá ocras orm")
    t.say("Can you translate I am hungry into Irish?")
    spoken, audio, llm = t.say("Are you sure?")
    assert not llm and audio
    assert spoken == ["Let me check with the Spark.", "It agrees:"]


def test_a_place_not_on_record_goes_to_the_spark():
    t = Talk(translations={"Kinsale": "Cionn tSaile", "Mizen Head": "An Mhíneach Head"},
             spark="Carn Uí Néid")
    spoken, _, _ = t.say("What's the Irish for Kinsale?")
    assert spoken == ["In Irish, Kinsale is: Cionn tSáile"]   # on record: fadas restored
    assert [a[0] for a in t.asked] == ["fast"]
    spoken, _, _ = t.say("What's the Irish for Mizen Head?")
    assert spoken == ["In Irish, Mizen Head is: Carn Uí Néid"]
    assert [a[0] for a in t.asked][-2:] == ["fast", "spark"]


def test_follow_ups_need_a_recent_irish_answer():
    spoken, _, llm = Talk().say("again")
    assert llm and not spoken


def test_it_and_other_word_orders_are_worked_out_from_the_conversation():
    t = Talk(extracted="Go raibh maith agat")
    t.context.add_message({"role": "assistant",
                           "content": 'Thank you in Irish is "Go raibh maith agat."'})
    spoken, _, llm = t.say("No, say it in Irish.")
    assert not llm
    assert spoken == ["The Irish pronunciation is: Go raibh maith agat"]
    said, recent = t.extract_calls[0]
    assert said == "No, say it in Irish." and recent[-1]["role"] == "assistant"


def test_it_never_goes_to_the_translator_as_it():
    t = Talk(extracted="Tá sé mo bhaile")
    spoken, _, _ = t.say("Can you pronounce it in Irish?")
    assert spoken == ["The Irish pronunciation is: Tá sé mo bhaile"]
    assert len(t.extract_calls) == 1


SHELF = "I'm on a shelf in Kinsale, at 4 Pier Road — right in the middle of chaos."


def test_the_place_spoken_of_is_the_one_named():
    """"What's the name of the place in Irish?" was answered "den áit"."""
    t = Talk(translations={"Kinsale": "Cionn tSáile"}, extracted="")
    t.context.add_message({"role": "assistant", "content": SHELF})
    spoken, _, llm = t.say("What's the name of the place in Irish?")
    assert not llm and spoken == ["In Irish, Kinsale is: Cionn tSáile"]
    assert t.asked[-1][1] == "Kinsale" and "Cionn tSáile" in t.asked[-1][2]
    assert not t.extract_calls
    # no place spoken of: the extractor picks the words out, or the LLM answers
    t = Talk(extracted="")
    spoken, _, llm = t.say("What's the name of the place in Irish?")
    assert llm and not spoken and t.extract_calls


def test_a_correction_right_after_names_what_to_say_instead():
    """"No, the place where you're situated" went to the LLM, which made up "Béal Átha an
    Chóil"."""
    t = Talk(translations={"of the place": "den áit", "Kinsale": "Cionn tSáile"},
             spark="den áit")
    t.context.add_message({"role": "assistant", "content": SHELF})
    t.say("How do you say of the place in Irish?")
    spoken, _, llm = t.say("No, the place where you're situated")
    assert not llm and spoken == ["In Irish, Kinsale is: Cionn tSáile"]
    spoken, _, llm = t.say("No, that's wrong")                 # a doubt, not a correction
    assert not llm and spoken[0].startswith("Let me check with the Spark.")
    spoken, _, llm = Talk().say("No, the place where you're situated")   # nothing to correct
    assert llm and not spoken


def test_a_doubt_checks_what_the_llm_said_not_an_older_answer():
    """"Are you sure?" after the LLM's own 'Kinsale in Irish is "Ceann Sáile"'
    re-checked the earlier "den áit" and said "It agrees"."""
    t = Talk(translations={"of the place": "den áit"}, spark="Cionn tSáile")
    t.say("How do you say of the place in Irish?")
    t.context.add_message({"role": "assistant",
                           "content": 'Kinsale in Irish is "Ceann Sáile".'})
    spoken, _, llm = t.say("Are you sure?")
    assert not llm
    assert spoken == ["Let me check with the Spark. The Spark would say it like this: "
                      "Cionn tSáile"]
    assert t.asked[-1][0] == "spark" and t.asked[-1][1] == "Kinsale"
    assert "Ceann Sáile" in t.asked[-1][2] and "Cionn tSáile" in t.asked[-1][2]
    assert t.shown[-1] == "Cionn tSáile"
    # the LLM's reply made no claim: its to answer, and "again" is not ours either
    t.context.add_message({"role": "assistant", "content": "It's a lovely evening."})
    spoken, _, llm = t.say("Are you sure?")
    assert llm and not spoken
    spoken, _, llm = t.say("again")
    assert llm and not spoken


def test_nothing_wanted_in_irish_goes_to_the_llm():
    t = Talk(extracted="")
    spoken, _, llm = t.say("What's the weather in Irish towns like?")
    assert llm and not spoken and t.extract_calls


def test_a_copied_question_is_not_a_request(monkeypatch):
    """The fast LLM copied "What's the weather in Irish towns like?" whole."""
    import json as _json

    said = "What's the weather in Irish towns like?"

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return _json.dumps({"choices": [{"message": {"content": said}}]}).encode()

    monkeypatch.setattr(irish.urllib.request, "urlopen", lambda *a, **k: Reply())
    extract = irish.llm_extractor("http://llm", "m")
    assert asyncio.run(extract(said, [])) == ""


def test_the_lead_in_is_said_while_the_irish_is_worked_out(monkeypatch):
    """The Spark takes 0.5-1.3 s: Mowca says "In Irish, … is:" meanwhile."""
    monkeypatch.setattr(irish, "STOP_WAIT_S", 0.01)
    t = Talk(paced=True)
    t.delay = 0.15
    t.say("How do you say thank you in Irish?")
    assert t.events[:2] == ["said: In Irish, thank you is:", "translated"]


def test_irish_given_is_never_translated():
    t = Talk()
    spoken, _, _ = t.say("How do you pronounce Cionn tSáile?")
    assert spoken == ["The Irish pronunciation is: Cionn tSáile"]
    assert t.asked == []


@pytest.mark.parametrize("text,polish_ask,expected", [
    ("Go raibh maith agat", False, True), ("Cionn tSáile", False, True),
    ("Oíche mhaith", False, True), ("Dia duit", False, True),
    ("Cionn tSáile", False, True), ("sláinte", False, True),
    ("thank you", False, False), ("this is my home", False, False),
    ("Kinsale", False, False), ("high", False, False), ("the bath", False, False),
    ("dziękuję", True, False), ("dobranoc", True, False), ("córka", True, False),
])
def test_looks_irish(text, polish_ask, expected):
    assert irish.looks_irish(text, polish_ask) == expected


def test_the_place_is_found_inside_the_words(gazetteer):
    """"the town Clonakilty" missed the gazetteer, and the Spark said Cluain Meala —
    Clonmel's name; Cloich na Coillte is on record."""
    assert irish.place_name("the town Clonakilty", gazetteer) == "Clonakilty"
    assert irish.place_name("the village of Inch", gazetteer) == "Inch"
    assert irish.only_place("the town Clonakilty", "Clonakilty")
    assert not irish.only_place("my name is Alex and I live in Cork", "Cork")
    assert "Cloich na Coillte" in irish.place_names("the town Clonakilty", gazetteer)
    assert irish.place_name("thank you", gazetteer) == ""


def test_a_place_is_translated_by_its_name_and_checked():
    t = Talk(translations={"Clonakilty": "Cluain Meala"}, spark="Cloich na Coillte")
    spoken, _, _ = t.say("What's the Irish name for the town Clonakilty?")
    assert spoken == ["In Irish, the town Clonakilty is: Cloich na Coillte"]
    assert [(who, asked) for who, asked, _ in t.asked] == [("fast", "Clonakilty"),
                                                           ("spark", "Clonakilty")]
    assert "Cloich na Coillte" in t.asked[0][2]               # the record, in the note


def test_the_english_name_given_back_is_not_an_answer():
    t = Talk(translations={"Clonakilty": "Clonakilty"}, spark="Cloich na Coillte")
    spoken, _, _ = t.say("What's the Irish for Clonakilty?")
    assert spoken == ["In Irish, Clonakilty is: Cloich na Coillte"]


def test_a_sentence_with_a_place_keeps_its_words():
    t = Talk(translations={"I live in Cork": "Tá mé i mo chónaí i gCorcaigh"})
    spoken, _, _ = t.say("How do you say I live in Cork in Irish?")
    assert spoken == ["In Irish, I live in Cork is: Tá mé i mo chónaí i gCorcaigh"]
    assert "It mentions the place Cork" in t.asked[0][2]


@pytest.mark.parametrize("text", ["Is that so, can you check again?",
                                  "Think deeper about this and check again",
                                  "I don't think so"])
def test_doubts_go_to_the_spark(text):
    assert irish.follow_up(text) == "spark"


def test_a_check_never_overrides_the_name_on_record():
    """Asked to check "Cloich na Coillte", the Spark said "Cloich na gCoillte"."""
    t = Talk(translations={"Clonakilty": "Cloich na Coillte"}, spark="Cloich na gCoillte")
    t.say("What's the Irish name for the town Clonakilty?")
    spoken, _, _ = t.say("Is that so, can you check again?")
    assert spoken == ["Let me check with the Spark. That's the name on record for it: "
                      "Cloich na Coillte"]


def test_the_irish_is_no_louder_than_the_voice():
    """abair's Neasa at five times Chatterbox's loudness: her echo crossed the barge-in
    gate and Mowca cut her off."""
    import numpy as np

    t = np.arange(24000) / 24000
    def tone(amp):
        return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.int16).tobytes()
    ear = irish.Loudness()
    assert ear.level == irish.VOICE_P90                     # before the voice has spoken
    ear.hear(tone(3000) + bytes(9600), 24000)               # a second of it, then a pause
    assert abs(ear.level - 3000 / 2 ** 0.5) < 30            # its RMS; the pause left out
    loud = irish.as_loud(tone(20000), 24000, ear.level)
    assert abs(irish._rms(loud, 24000)[5] - ear.level) < 30
    assert irish.as_loud(tone(1000), 24000, ear.level) == tone(1000)   # never louder
    assert irish.as_loud(bytes(4800), 24000, ear.level) == bytes(4800)


def test_the_phrase_just_said_in_japanese_now_in_irish():
    """"How would you say the same phrase in Irish?" after "He is my friend"
    in Japanese was said "an abairt chéanna" (the same phrase); "Into Irish." after
    "These are my scissors" got nothing."""
    irish.remember_phrase("He is my friend", "彼は私の友達です", "japanese")
    t = Talk(translations={"He is my friend": "Is é mo chara é"})
    spoken, _, llm = t.say("How would you say the same phrase in Irish?")
    assert not llm and spoken == ["In Irish, He is my friend is: Is é mo chara é"]
    irish.remember_phrase("These are my scissors", "これらは私のはさみです", "japanese")
    t = Talk(translations={"These are my scissors": "Seo iad mo shiosúr"})
    spoken, _, llm = t.say("Into Irish.")
    assert not llm and spoken == ["In Irish, These are my scissors is: Seo iad mo shiosúr"]


@pytest.mark.parametrize(("said", "x", "wanted"), [
    ("And in Irish?", None, "He is my friend"),
    ("Now in Irish, please.", None, "He is my friend"),
    ("Say it in Irish.", "it", "He is my friend"),          # right after the Japanese
    ("How do you say thank you in Irish?", "thank you", ""),
    ("I speak Irish.", None, ""),
])
def test_what_points_at_the_phrase_said_in_the_other_voice(said, x, wanted):
    irish.remember_phrase("He is my friend", "彼は私の友達です", "japanese")
    reply = "In Japanese, He is my friend is: 彼は私の友達です"
    assert irish.other_phrase(said, x, "irish", reply) == wanted
    assert irish.other_phrase(said, x, "japanese", reply) == ""     # not its own again
    irish.PHRASE["at"] = -1e9                                         # long ago: nothing
    assert irish.other_phrase(said, x, "irish", reply) == ""


@pytest.mark.parametrize(("said", "left"), [
    ("Can you explain how this world in Irish is built? What does it consist of?", True),
    ("Yes, but explain how this word is built in Irish, so please think it through.", True),
    ("Think it through, how do you say it in Irish?", True),
    ("How do you say origin in Irish?", False),                   # new words: said
    ("Think it through: how do you say carburettor in Irish?", False),
    ("Say it in Irish.", False),
])
def test_how_a_word_is_made_and_think_it_through_are_for_other_rules(said, left):
    assert irish.left_to_others(said, irish.asked_for(said)) is left


def test_explaining_the_word_just_said_is_not_saying_it_again():
    """"Can you explain how this word in Irish is built?" after "an
    drochaimsir" was answered "In Irish, an drochaimsir is: …", three times."""
    t = Talk(extracted="an drochaimsir")
    t.context.add_message({"role": "assistant", "content": "In Irish, bad weather is: an "
                                                           "drochaimsir"})
    spoken, _, llm = t.say("Can you explain how this word in Irish is built? What does it "
                           "consist of?")
    assert llm and spoken == [] and t.extract_calls == []


# after an Irish answer, "No, please calculate 27 times 38" was said in Irish
# ("27 uair 38"), then "No. No." and "No, I don't want you to say that in Irish, please"
@pytest.mark.parametrize("said", [
    "No. Can you tell me? How much is 27 times 38.",
    "No, please calculate 27 times 38.",
    "No. No.",
    "No, what time is it?",
])
def test_a_sum_a_request_or_a_bare_no_is_no_correction(said):
    assert irish.corrected(said) == ""


@pytest.mark.parametrize(("said", "no"), [
    ("No, I don't want you to say that in Irish, please.", True),
    ("Not in Irish.", True),
    ("Stop speaking Irish.", True),
    ("Say it in English, please.", True),
    ("How do you say good night in Irish?", False),
    ("Can you say thank you in Irish?", False),
])
def test_irish_declined(said, no):
    assert irish.declined(said) is no


def test_after_an_irish_answer_a_sum_goes_to_the_llm():
    t = Talk(translations={"good morning": "maidin mhaith"}, extracted="27 times 38")
    t.say("How do you say good morning in Irish?")
    for said in ("No. Can you tell me? How much is 27 times 38.",
                 "No, please calculate 27 times 38.", "No. No."):
        spoken, _, llm = t.say(said)
        assert llm and not spoken, said
    spoken, _, llm = t.say("No, I don't want you to say that in Irish, please. Do the "
                           "calculation for 37 by 28.")
    assert llm and not spoken
    assert t.say("again")[2]                    # Irish declined: its follow-ups let go
