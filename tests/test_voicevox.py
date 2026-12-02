"""Japanese said by a Japanese voice (mowca/voicevox.py): the request, the word, the
reading checked against the dictionary, the VOICEVOX Engine's API."""

from __future__ import annotations

import asyncio
import io
import json
import threading
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar
from urllib.parse import parse_qs, urlparse

import pytest
from pipecat.frames.frames import (
    LLMContextFrame,
    OutputAudioRawFrame,
    SpeechOutputAudioRawFrame,
    TTSSpeakFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import SleepFrame, run_test

from mowca import glyphs, irish, japanese, voicevox

STAMP = "[Monday 26 October 2026, 10:30 GMT (UTC+00:00), voice: Alex] "


@pytest.mark.parametrize(("text", "expected"), [
    ("How do you say coffee in Japanese?", ("coffee", False)),
    ("Hey Mowca, how do you say coffee in Japanese?", ("coffee", False)),
    ("Say good morning in Japanese", ("good morning", False)),
    ("How is thank you said in Japanese?", ("thank you", False)),
    ("How do you pronounce 雲?", ("雲", False)),
    ("Can you read 今日は for me?", ("今日は for me", False)),
    ("Pronounciation of this.", ("it", False)),           # Whisper's spelling
    ("pronounce it", ("it", False)),
    ("How do you pronounce this kanji?", ("it", False)),
    ("How do you say that in Japanese?", ("that", False)),
    ("Jak się mówi dziękuję po japońsku?", ("dziękuję", True)),
    ("Jak się to wymawia?", ("it", True)),
    # from the log: the LLM answered each of these, in romaji
    ("Yet, pronounce it in Japanese.", ("it", False)),
    ("Yes, but pronounce it in Japanese.", ("it", False)),
    ("Hey, can you... how do you say... Good weather in Japanese.", ("Good weather", False)),
    ("How do you say... A car in Japanese. How do you say 6x7 in Japanese?", ("6x7", False)),
    ("Say in Japanese the following phrase. One coffee and two biscuits, please.",
     ("One coffee and two biscuits, please", False)),
    ("No, how do you say it in Japanese? One coffee and two biscuits please.",
     ("One coffee and two biscuits please", False)),
    ("Can you say six, seven in Japanese, please?", ("six, seven", False)),
    ("a child in Japanese.", ("a child", False)),
    ("What's a gift in Japanese?", ("a gift", False)),
    ("Translate good luck into Japanese", ("good luck", False)),
    # the second session: a request in pieces, and "that" said twice
    ("It's working. How do you say... In Japanese. My dog Rex is not so quick.",
     ("My dog Rex is not so quick", False)),
    ("How do you say in Japanese? The fastest train on earth.",
     ("The fastest train on earth", False)),
    ("Say that, say that in Japanese.", ("that", False)),
    ("No, no, you need to say that in Japanese.", ("that", False)),
    # the third session: "the following sentence" said as 後文; the words in the next
    # sentence or the one before; "the correct Japanese pronunciation"; "Japanese voice"
    ("Please translate the following sentence into Japanese.", ("", False)),   # wait
    ("Please translate the following sentence into Japanese. It's been a while since I "
     "saw you.", ("It's been a while since I saw you", False)),
    ("The following phrase, it's been a while since I saw you. Please translate it to "
     "Japanese.", ("it's been a while since I saw you", False)),
    ("I want to. To translate into Japanese the following phrase. It's been a while since "
     "I saw you.", ("It's been a while since I saw you", False)),
    ("How would you translate it into Japanese? I haven't heard this music in a while.",
     ("I haven't heard this music in a while", False)),
    ("Hey Mowca. How would you translate into Japanese? There's nobody here, but I can "
     "still hear voices.", ("There's nobody here, but I can still hear voices", False)),
    ("I love sushi. Translate it into Japanese.", ("I love sushi", False)),
    ("Hey Mowca. Translate it into Japanese.", ("it", False)),
    ("No, that's wrong. Translate it into Japanese.", ("it", False)),
    ("Translate this sentence into Japanese.", ("this sentence", False)),
    ("Please give me the correct... Uh... Japanese pronunciation.", ("it", False)),
    ("What's the Japanese pronunciation?", ("it", False)),
    ("Give me the pronunciation of that in Japanese.", ("it", False)),
    ("No, no, please say that in Japanese voice.", ("it", False)),
    ("Can you tell me the result in Japanese?", ("the result", False)),
    # after the weather forecast: "it all" was said すべて, "all of that" すべてそれそれ;
    # "Translating to…" was missed
    ("Can you now translate it all into Japanese?", ("what you said", False)),
    ("I mean the weather forecast which you just said. Can you translate all of that into "
     "Japanese?", ("what you said", False)),
    ("Translating to Japanese the following phrase. There is rain. and wind and the "
     "temperature is low.", ("There is rain. and wind and the temperature is low", False)),
])
def test_requests(text, expected):
    assert voicevox.asked_for(text) == expected


@pytest.mark.parametrize("text", [
    "How do you say thank you in Irish?",                 # irish.py's
    "how do you pronounce it in Irish",
    "What's the kanji for cloud?",                        # the dictionary rule's
    "What does 石炭 mean?",
    "What's the weather like?",
    "Say something nice",
    "Japanese kanji for water",
    "What's the meaning of the characters in the word Tokyo in Japanese?",
    "Do you know the concept of Fukubukuro in Japanese?",
    "How do you write cloud in Japanese?",
    "I can't pronounce it",
    "Tell me a joke in Japanese.",                        # the LLM's
])
def test_not_requests(text):
    assert voicevox.asked_for(text) is None


def test_follow_ups_and_lead_ins():
    assert voicevox.follow_up("again") == "again"
    assert voicevox.follow_up("Can you say it slower?") == "slower"
    assert voicevox.follow_up("What time is it?") is None
    said = voicevox.Said("coffee", "コーヒー", "", "dictionary")
    assert voicevox.lead_in(said) == "In Japanese, coffee is:"
    assert voicevox.lead_in(said, "again") == ""
    assert voicevox.lead_in(said, "slower") == "More slowly:"
    assert voicevox.lead_in(voicevox.Said("雲", "雲", "くも", "as given")) == "It's pronounced:"
    polish = voicevox.Said("dziękuję", "ありがとう", "", "fast", polish=True)
    assert voicevox.lead_in(polish) == "Po japońsku „dziękuję” to:"


def test_the_engines_reading_against_the_dictionarys():
    assert voicevox.sounds("アリ'ガトオ/ゴザイマ'_ス") == voicevox.sounds("ありがとうございます")
    assert voicevox.reads_as("コオヒ'イ", "コーヒー")
    assert voicevox.reads_as("キョ'オ", "きょう")
    assert not voicevox.reads_as("セ'エ", "なま")           # 生 read sei, not nama
    assert voicevox.reads_as("セ'エ", "")                   # no reading: nothing to check


def test_romaji_for_the_conversation():
    said = voicevox.Said("thank you", "ありがとうございます", "", "dictionary")
    assert voicevox.romaji_of(said, "アリ'ガトオ/ゴザイマ'_ス") == "arigatoo gozaimasu"
    assert voicevox.romaji_of(voicevox.Said("cloud", "雲", "くも")) == "kumo"
    assert voicevox.romaji_of(voicevox.Said("x", "雲")) == ""      # kanji, nothing known


def test_the_written_form_is_the_usual_one():
    """JMdict's first kanji form is often not how it is written: 珈琲, お早う."""
    kana = {"kanji": ["珈琲"], "readings": ["コーヒー"],
            "senses": [{"misc": [voicevox.KANA_ALONE], "gloss": ["coffee"]}]}
    kanji = {"kanji": ["雲"], "readings": ["くも"], "senses": [{"misc": [], "gloss": ["cloud"]}]}
    assert voicevox.written(kana) == "コーヒー" and voicevox.written(kanji) == "雲"
    assert voicevox.written({"kanji": [], "readings": ["すし"], "senses": []}) == "すし"


# ------------------------------------------------------------- the engine API ----

def _wav(seconds=0.1, rate=24000) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * int(seconds * rate))
    return out.getvalue()


@pytest.fixture
def engine():
    """A fake VOICEVOX Engine: audio_query reads 生 as セエ, everything else as given."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def _send(self, data: bytes, kind="application/json"):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/version":
                self._send(b'"0.25.2"')
            elif self.path == "/speakers":
                self._send(json.dumps([{"name": "冥鳴ひまり", "styles": [
                    {"name": "ノーマル", "id": 14}]}]).encode())

        def do_POST(self):
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((url.path, q, json.loads(body) if body else None))
            if url.path == "/audio_query":
                kana = "セ'エ" if q["text"] == "生" else q["text"]
                self._send(json.dumps({"kana": kana, "speedScale": 1.0}).encode())
            else:
                self._send(_wav(), "audio/wav")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()


def test_the_engine_says_it_with_the_dictionarys_reading(engine):
    url, seen = engine
    logs = []
    voice = voicevox.Voicevox(url, 14, log=logs.append)
    assert voice.about() == ("0.25.2", "冥鳴ひまり (ノーマル)")
    pcm, rate, kana = asyncio.run(voice.say("生", 1.0, "なま"))
    assert rate == 24000 and len(pcm) == 2 * 2400
    assert kana == "なま" and [s[1]["text"] for s in seen if s[0] == "/audio_query"] == \
        ["生", "なま"]                                       # misread: the dictionary's kana
    assert any("the dictionary says なま" in m for m in logs)
    synth = [s for s in seen if s[0] == "/synthesis"]
    assert synth[-1][1] == {"speaker": "14"} and synth[-1][2]["speedScale"] == 1.0
    asyncio.run(voice.say("生", 1.0, "なま"))
    assert len([s for s in seen if s[0] == "/synthesis"]) == 1     # kept
    asyncio.run(voice.say("雲", 0.7, "くも"))
    assert seen[-1][2]["speedScale"] == 0.7


def test_an_engine_that_is_not_there():
    voice = voicevox.Voicevox("http://127.0.0.1:9", timeout=0.5)
    with pytest.raises(voicevox.VoicevoxError):
        voice.about()
    with pytest.raises(voicevox.VoicevoxError):
        asyncio.run(voice.say("雲"))


# ---------------------------------------------------------------- the speaker ----

class FakeVoice:
    def __init__(self, fail=False):
        self.said, self.fail = [], fail

    async def query(self, text):
        return {"kana": text}

    async def say(self, text, speed=1.0, reading=""):
        self.said.append((text, speed, reading))
        if self.fail:
            raise voicevox.VoicevoxError("the engine at http://macbox: timed out")
        return b"\x01\x00" * 2400, 24000, "コ'オヒイ" if text == "コーヒー" else reading or text


class FakeDesk:
    """JMdict, a few words of it."""

    WORDS: ClassVar[dict] = {"coffee": {"kanji": ["珈琲"], "readings": ["コーヒー"],
                        "senses": [{"misc": [voicevox.KANA_ALONE], "gloss": ["coffee"]}]},
             "cloud": {"kanji": ["雲"], "readings": ["くも"],
                       "senses": [{"misc": [], "gloss": ["cloud"]}]},
             "thank you": {"kanji": ["有難う"], "readings": ["ありがとう"],
                           "senses": [{"misc": [voicevox.KANA_ALONE], "gloss": ["thank you"]}]}}

    def ready(self):
        return True

    def words_for(self, english, limit=3, kanji_first=False):
        e = self.WORDS.get(english.lower())
        return [e] if e else []

    def word(self, text, limit=4):
        return [e for e in self.WORDS.values() if text in e["kanji"] or text in e["readings"]]

    def components(self, ch):
        return None

    def kanji(self, ch):
        return None


class Talk:
    """A JapaneseSpeaker fed one message at a time (a fresh one each run, the last
    answer carried over)."""

    def __init__(self, paced=False, fail=False, desk=None, translations=None, extracted=None,
                 wanted=None):
        self.context = LLMContext(messages=[])
        self.voice, self.desk = FakeVoice(fail), desk
        self.shown, self.logs, self.last = [], [], None
        self.translations, self.translated = translations or {}, []
        self.extracted, self.extract_calls = extracted, []
        self.wanted, self.want_calls = wanted, []

    async def _want(self, said, recent):
        self.want_calls.append(said)
        return self.wanted or ""

    async def _translate(self, asked):
        self.translated.append(asked)
        return self.translations.get(asked, "")

    async def _extract(self, reply):
        self.extract_calls.append(reply)
        return self.extracted or ""

    def say(self, text, paced=False):
        s = voicevox.JapaneseSpeaker(self.voice, self._translate, desk=self.desk,
                                     show=lambda t, about: self.shown.append(t), paced=paced,
                                     log=self.logs.append,
                                     extract=self._extract if self.extracted is not None
                                     else None,
                                     want=self._want if self.wanted is not None else None)
        s.last, s._last_at, s._clock = self.last, (0 if self.last else -1e9), lambda: 1.0
        self.context.add_message({"role": "user", "content": STAMP + text})
        down, _ = asyncio.run(run_test(s, frames_to_send=[
            LLMContextFrame(context=self.context), SleepFrame(0.3)]))
        self.last = s.last
        return ([f.text for f in down if isinstance(f, TTSSpeakFrame)],
                [f for f in down if isinstance(f, OutputAudioRawFrame)],
                any(isinstance(f, LLMContextFrame) for f in down))


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(irish, "STOP_WAIT_S", 0.01)
    monkeypatch.setattr(japanese, "LAST", japanese.Talk())
    monkeypatch.setattr(glyphs, "LAST_SHOWN", [""])       # nothing on the screen
    monkeypatch.setattr(glyphs, "LAST_TEXT", [""])


def test_text_mode_prints_the_dictionarys_word_and_never_reaches_the_llm():
    t = Talk(desk=FakeDesk())
    spoken, audio, llm = t.say("How do you say coffee in Japanese?")
    assert spoken == ["In Japanese, coffee is: コーヒー (koohii)"]
    assert not audio and not llm and not t.voice.said           # text mode: nothing said
    assert t.shown == ["コーヒー"]
    assert t.context.get_messages()[-1]["role"] == "assistant"
    assert japanese.LAST.subject == "コーヒー"                 # "what does it mean?" next


def test_spoken_the_lead_in_then_the_japanese():
    t = Talk(desk=FakeDesk())
    spoken, audio, _ = t.say("How do you say cloud in Japanese?", paced=True)
    assert spoken == ["In Japanese, cloud is:"]
    assert audio and all(isinstance(f, SpeechOutputAudioRawFrame) for f in audio)
    assert t.voice.said == [("雲", 1.0, "くも")]                 # with the dictionary's reading
    assert t.context.get_messages()[-1]["content"] == "In Japanese, cloud is: 雲 (kumo)"
    spoken, audio, _ = t.say("again", paced=True)
    assert spoken == [] and audio
    t.say("slower", paced=True)
    assert t.voice.said[-1] == ("雲", voicevox.SLOW_SPEED, "くも")


def test_pronounce_it_says_the_japanese_just_spoken_of():
    t = Talk(desk=FakeDesk())
    t.context.add_message({"role": "user", "content": STAMP + "What's the kanji for cloud?"})
    t.context.add_message({"role": "assistant", "content": "The kanji for cloud is 雲, read kumo."})
    spoken, audio, llm = t.say("Pronounciation of this.", paced=True)
    assert spoken == ["It's pronounced:"] and audio and not llm
    assert t.voice.said == [("雲", 1.0, "くも")]


def test_pronounce_it_with_nothing_japanese_goes_to_the_llm():
    t = Talk(desk=FakeDesk())
    t.context.add_message({"role": "assistant", "content": "It's about forty kilometres."})
    spoken, _, llm = t.say("How do you pronounce that?")
    assert llm and not spoken


def test_written_in_japanese_is_said_as_written():
    t = Talk(desk=FakeDesk())
    spoken, _, _ = t.say("How do you pronounce 雲?", paced=True)
    assert spoken == ["It's pronounced:"] and t.voice.said == [("雲", 1.0, "くも")]


def test_a_phrase_the_dictionary_lacks_goes_to_the_translator():
    t = Talk(desk=FakeDesk(), translations={"see you tomorrow": "また明日"})
    spoken, _, llm = t.say("How do you say see you tomorrow in Japanese?")
    assert spoken == ["In Japanese, see you tomorrow is: また明日"] and not llm
    t = Talk(desk=FakeDesk())                                  # no translation: the LLM's
    _, _, llm = t.say("How do you say see you tomorrow in Japanese?")
    assert llm


def test_the_engine_down_says_so_and_spells_it():
    t = Talk(fail=True, desk=FakeDesk())
    spoken, audio, _ = t.say("How do you say thank you in Japanese?", paced=True)
    assert not audio
    assert spoken[-1] == ("I couldn't reach the Japanese voice just now (timed out) — it's "
                          "read arigatou.")


def test_other_talk_goes_to_the_llm():
    _, _, llm = Talk(desk=FakeDesk()).say("What's the weather like?")
    assert llm


def test_pronounce_that_says_the_japanese_on_the_screen(monkeypatch):
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["雲"])
    monkeypatch.setattr(glyphs, "shown_recently", lambda now=None: True)
    t = Talk(desk=FakeDesk())
    _, _, llm = t.say("How do you pronounce that?", paced=True)
    assert not llm and t.voice.said == [("雲", 1.0, "くも")]


def test_pronounce_it_after_romaji_gets_the_japanese_written_out():
    """"Six is roku, seven is shichi." — "pronounce it" said an older 六七."""
    t = Talk(desk=FakeDesk(), extracted="ろく、しち")
    t.context.add_message({"role": "user", "content": STAMP + "6 and 7 in Japanese, separately"})
    t.context.add_message({"role": "assistant", "content": "Six is roku, seven is shichi."})
    spoken, _, llm = t.say("Yes, but pronounce it in Japanese.", paced=True)
    assert not llm and spoken == ["It's pronounced:"]
    assert t.extract_calls == ["Six is roku, seven is shichi."]
    assert t.voice.said == [("ろく、しち", 1.0, "")]


def test_say_that_in_japanese_is_what_the_person_said_before():
    """"I'd like two coffees and a biscuit, please." — chit-chat — "How do
    you say that in Japanese?" got 快晴, the word of an older answer."""
    t = Talk(desk=FakeDesk(), extracted="",
             translations={"I'd like two coffees and a biscuit, please":
                           "コーヒー二つとビスケット一つください"})
    t.context.add_message({"role": "user", "content": STAMP +
                           "I'd like two coffees and a biscuit, please."})
    t.context.add_message({"role": "assistant", "content": "Ah, the classic morning demand."})
    spoken, _, llm = t.say("How do you say that in Japanese, please?")
    assert not llm
    assert spoken == ["In Japanese, I'd like two coffees and a biscuit, please is: "
                      "コーヒー二つとビスケット一つください"]


def test_pronounce_it_after_an_unanswered_request_says_that_request():
    t = Talk(desk=FakeDesk(), extracted="")
    t.context.add_message({"role": "user", "content": STAMP + "How do you say cloud in Japanese?"})
    t.context.add_message({"role": "assistant", "content": "Sorry, say that again?"})
    _, _, llm = t.say("Pronounce it, please.", paced=True)
    assert not llm and t.voice.said == [("雲", 1.0, "くも")]


def test_a_phrase_is_the_dictionarys_only_when_it_is_what_the_entry_means():
    class Desk(FakeDesk):
        WORDS: ClassVar[dict] = {**FakeDesk.WORDS, "good weather": {
            "kanji": ["快晴"], "readings": ["かいせい"],
            "senses": [{"misc": [], "gloss": ["clear weather", "good weather"]}]}}

    t = Talk(desk=Desk(), translations={"good weather": "いい天気"})
    spoken, _, _ = t.say("How do you say good weather in Japanese?")
    assert spoken == ["In Japanese, good weather is: いい天気"]
    assert t.translated == ["good weather"]


def test_the_good_weather_in_japanese_is_not_a_forecast():
    from mowca import weather

    assert not weather.asks("Good weather in Japanese.")
    assert not weather.asks("Jaka będzie pogoda po japońsku?")
    assert weather.asks("What's the weather in Kinsale?")


def test_only_the_japanese_the_reply_gave_is_kept():
    """The extractor translated "It's about forty kilometres." when told to copy."""
    assert voicevox.in_reply("ろく、しち", "Six is roku, seven is shichi.") == "ろく、しち"
    assert voicevox.in_reply("コーヒー", "The coffee is pronounced: koohii.") == "コーヒー"
    assert voicevox.in_reply("やく、よんじゅう", "It's about forty kilometres.") == ""
    assert voicevox.in_reply("約四十キロメートル", "It's about forty kilometres.") == ""
    assert voicevox.in_reply("オクリモノ、ろく", "Gift is okurimono.") == "オクリモノ"


def test_say_that_after_the_llm_answered_a_request_in_pieces_says_the_request():
    """"How do you say in Japanese?" / "The fastest train on earth." got the
    LLM's "chikyuu de ichiban…" in the English voice; "Say that, say that in Japanese."
    then said それ、それと言う."""
    t = Talk(desk=FakeDesk(), extracted="ちきゅう",
             translations={"The fastest train on earth": "世界一速い電車"})
    t.context.add_message({"role": "user", "content": STAMP + "How do you say in Japanese?"})
    t.context.add_message({"role": "user", "content": STAMP + "The fastest train on earth."})
    t.context.add_message({"role": "assistant", "content": "The fastest train on earth in "
                           "Japanese is: chikyuu de ichiban hayai densha"})
    spoken, _, llm = t.say("Say that, say that in Japanese.")
    assert not llm and spoken == ["In Japanese, The fastest train on earth is: 世界一速い電車"]
    assert t.extract_calls == []                  # the request first, not the LLM's romaji


def test_a_mention_no_pattern_took_goes_to_the_fast_llm_to_pick_the_words():
    t = Talk(desk=FakeDesk(), wanted="my son is tall",
             translations={"my son is tall": "息子は背が高い"})
    spoken, _, llm = t.say("Could you, in Japanese, maybe tell me my son is tall")
    assert not llm and t.want_calls and spoken == ["In Japanese, my son is tall is: 息子は背が高い"]
    t = Talk(desk=FakeDesk(), wanted="")
    _, _, llm = t.say("Is Japanese hard to learn?")         # no mention: not even asked
    assert llm and t.want_calls == []
    t = Talk(desk=FakeDesk(), wanted="")
    _, _, llm = t.say("I watched a film in Japanese yesterday")
    assert llm and t.want_calls                              # asked, nothing wanted


def test_that_after_a_reply_opening_with_a_sound_is_that_replys_japanese():
    """"[clear throat] … 久しぶりに会ったね。" was passed over for an older
    reply, and "Can you translate that into Japanese?" said 後文, left on the screen."""
    t = Talk(desk=FakeDesk(), extracted="")
    t.context.add_message({"role": "assistant", "content": "One thirty-four, Monday."})
    t.context.add_message({"role": "user", "content": STAMP + "Translate it, please."})
    t.context.add_message({"role": "assistant", "content": '[clear throat] "It\'s been a while '
                           'since I saw you" \u2014 久しぶりに会ったね。'})
    spoken, _, llm = t.say("Can you translate that into Japanese?")
    assert not llm and spoken[0].startswith("It's pronounced: 久しぶりに会ったね")


def test_the_following_sentence_waits_for_the_sentence():
    t = Talk(desk=FakeDesk(), wanted="")
    _, _, llm = t.say("Please translate the following sentence into Japanese.")
    assert llm and t.want_calls == [] and not t.translated     # the LLM asks for it


def test_japanese_from_the_fast_llm_is_the_replys_or_its_own_translation(monkeypatch):
    """Told to copy, it gave the Japanese: from the reply, that is "that"."""
    import json

    answers = iter(["ここには誰もいないのに、声が聞こえる", "久しぶりです"])

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {"content": next(answers)}}]}).encode()

    monkeypatch.setattr(voicevox.urllib.request, "urlopen", lambda *a, **k: Response())
    want = voicevox.llm_wanted("http://llm", "m")
    recent = [{"role": "assistant", "content": "Here it is: ここには誰もいないのに、声が聞こえる "
               "(koko ni wa dare mo inai no ni, koe ga kikoeru)."}]
    assert asyncio.run(want("Please say it right.", recent)) == "that"
    assert asyncio.run(want("Translate the sentence to Japanese.", recent)) == "久しぶりです"


@pytest.mark.parametrize(("reply", "number"), [
    ("173 times 12 is 2,076.", "2,076"),
    ("5 minus 9 equals -4.", "マイナス4"),
    ("There are 60 days until Christmas Day, 25 December.", "60"),
    ("Ten hours and one minute.", ""),
])
def test_the_number_a_reply_gives(reply, number):
    assert voicevox.number_in(reply) == number


def test_the_result_in_japanese_is_the_number_just_given():
    """"Can you tell me the result in Japanese?" after "173 times 12 is
    2,076." — the LLM said it had no record of it."""
    t = Talk(desk=FakeDesk())
    t.context.add_message({"role": "user", "content": STAMP + "How much is 173 times 12?"})
    t.context.add_message({"role": "assistant", "content": "173 times 12 is 2,076."})
    spoken, _, llm = t.say("Can you tell me the result in Japanese?")
    assert not llm and spoken[0].startswith("In Japanese, 2,076 is: 2,076")
    assert t.shown == ["2,076"] and not t.translated


def test_digits_in_the_japanese_are_kept():
    """"1950年に生まれました" was said 年に生まれました — the year dropped."""
    assert voicevox._JP_TEXT.findall("I was born in 1950: 1950年に生まれました。") == \
        ["1950年に生まれました。"]
    assert voicevox._JP_RUN.findall("12,500円です, in 2024 東京へ") == ["12,500円です", "東京へ"]
    assert voicevox._JP_RUN.findall("ろく、なな") == ["ろく", "なな"]


def test_the_phrase_just_said_in_irish_now_in_japanese():
    irish.remember_phrase("thank you", "Go raibh maith agat", "irish")
    t = Talk(desk=FakeDesk(), translations={"thank you": "ありがとう"})
    spoken, _, llm = t.say("And in Japanese?")
    assert not llm and spoken[0].startswith("In Japanese, thank you is: ありがとう")
    assert irish.PHRASE["lang"] == "japanese"           # and back to Irish from here


def test_and_alone_is_no_word_to_say():
    assert voicevox.asked_for("And in Japanese?") is None


def test_it_all_in_japanese_is_mowca_s_own_reply_not_its_last_japanese():
    forecast = ("Tomorrow in Cork will be blustery with scattered showers. The temperature "
                "will reach 10 to 12 degrees.")
    t = Talk(desk=FakeDesk(),
             translations={forecast: "明日のコークはにわか雨。気温は10度から12度。"})
    t.context.add_message({"role": "user", "content": STAMP + "What's the weather tomorrow?"})
    t.context.add_message({"role": "assistant", "content": "[clear throat] " + forecast})
    spoken, _, llm = t.say("Can you now translate it all into Japanese?")
    assert not llm and spoken[0].startswith("In Japanese: 明日のコーク")   # not read again
    spoken, _, llm = t.say("No. I mean the weather forecast which you just said. Can you "
                           "translate all of that into Japanese?")
    assert not llm and spoken[0].startswith("In Japanese: 明日のコーク")   # past its own answer


def test_a_sentence_after_the_the_is_said_without_it():
    """"In Japanese, the That's a red car is:"."""
    assert voicevox.asked_for("How would you say in Japanese the... Uh... That's a red "
                              "car.") == ("That's a red car", False)
    assert voicevox.asked_for("How do you say the moon in Japanese?") == ("the moon", False)
