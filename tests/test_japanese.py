# ruff: noqa: E501
"""Japanese from the dictionaries (japanese.py): built from small copies of the four
files, looked up, and put before the LLM — never the fast LLM's own kanji
(煤, soot, for coal; a kanji from the day before explained when asked about the screen's)."""

from __future__ import annotations

import asyncio
import gzip
import time

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import glyphs, japanese

STAMP = "[Tuesday 13 October 2026, 07:07 IST (UTC+01:00)] "

KANJIDIC = """<?xml version="1.0" encoding="UTF-8"?>
<kanjidic2><header><file_version>4</file_version></header>
<character><literal>雲</literal><radical><rad_value rad_type="classical">173</rad_value></radical>
<misc><grade>2</grade><stroke_count>12</stroke_count><freq>1256</freq><jlpt>2</jlpt></misc>
<reading_meaning><rmgroup><reading r_type="pinyin">yun2</reading>
<reading r_type="ja_on">ウン</reading><reading r_type="ja_kun">くも</reading>
<reading r_type="ja_kun">-ぐも</reading><meaning>cloud</meaning><meaning m_lang="fr">nuage</meaning>
</rmgroup><nanori>き</nanori><nanori>ずも</nanori></reading_meaning></character>
<character><literal>雨</literal><misc><grade>1</grade><stroke_count>8</stroke_count><freq>950</freq>
<jlpt>4</jlpt></misc><reading_meaning><rmgroup><reading r_type="ja_on">ウ</reading>
<reading r_type="ja_kun">あめ</reading><meaning>rain</meaning></rmgroup></reading_meaning></character>
<character><literal>云</literal><misc><stroke_count>4</stroke_count></misc><reading_meaning><rmgroup>
<reading r_type="ja_on">ウン</reading><reading r_type="ja_kun">い.う</reading><meaning>say</meaning>
</rmgroup></reading_meaning></character>
<character><literal>二</literal><misc><grade>1</grade><stroke_count>2</stroke_count></misc>
<reading_meaning><rmgroup><reading r_type="ja_on">ニ</reading><meaning>two</meaning></rmgroup>
</reading_meaning></character>
<character><literal>石</literal><misc><grade>1</grade><stroke_count>5</stroke_count></misc>
<reading_meaning><rmgroup><reading r_type="ja_on">セキ</reading><reading r_type="ja_kun">いし</reading>
<meaning>stone</meaning></rmgroup></reading_meaning></character>
<character><literal>炭</literal><misc><grade>3</grade><stroke_count>9</stroke_count></misc>
<reading_meaning><rmgroup><reading r_type="ja_on">タン</reading><reading r_type="ja_kun">すみ</reading>
<meaning>charcoal</meaning><meaning>coal</meaning></rmgroup></reading_meaning></character>
</kanjidic2>"""

KANJIVG = """<?xml version="1.0" encoding="UTF-8"?>
<kanjivg xmlns:kvg="http://kanjivg.tagaini.net">
<kanji id="kvg:kanji_096f2">
<g id="kvg:096f2" kvg:element="雲">
 <g id="kvg:096f2-g1" kvg:element="雨" kvg:position="top" kvg:radical="general">
  <path id="kvg:096f2-s1" d="M0,0"/>
 </g>
 <g id="kvg:096f2-g2" kvg:element="云" kvg:position="bottom" kvg:phon="云">
  <g id="kvg:096f2-g3" kvg:element="二"><path id="kvg:096f2-s9" d="M0,0"/></g>
  <g id="kvg:096f2-g4" kvg:element="厶"><path id="kvg:096f2-s11" d="M0,0"/></g>
 </g>
</g>
</kanji>
<kanji id="kvg:kanji_05ca9">
<g id="kvg:05ca9" kvg:element="岩">
 <g id="kvg:05ca9-g1" kvg:element="山" kvg:position="top" kvg:radical="general"><path d="M0,0"/></g>
 <g id="kvg:05ca9-g2" kvg:element="石" kvg:position="bottom"><path d="M0,0"/></g>
</g>
</kanji>
</kanjivg>"""

JMDICT = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE JMdict [
<!ENTITY n "noun (common) (futsuumeishi)">
<!ENTITY rare "rare term">
]>
<JMdict>
<entry><ent_seq>1172470</ent_seq><k_ele><keb>雲</keb><ke_pri>ichi1</ke_pri><ke_pri>nf06</ke_pri></k_ele>
<r_ele><reb>くも</reb><re_pri>ichi1</re_pri></r_ele><sense><pos>&n;</pos><gloss>cloud</gloss></sense></entry>
<entry><ent_seq>1382700</ent_seq><k_ele><keb>石炭</keb><ke_pri>ichi1</ke_pri><ke_pri>nf09</ke_pri></k_ele>
<r_ele><reb>せきたん</reb><re_pri>ichi1</re_pri></r_ele><sense><pos>&n;</pos><gloss>coal</gloss></sense></entry>
<entry><ent_seq>1418480</ent_seq><k_ele><keb>炭</keb><ke_pri>ichi1</ke_pri><ke_pri>nf13</ke_pri></k_ele>
<r_ele><reb>すみ</reb><re_pri>ichi1</re_pri></r_ele><sense><pos>&n;</pos><gloss>charcoal</gloss></sense>
<sense><pos>&n;</pos><misc>&rare;</misc><gloss>coal</gloss></sense></entry>
<entry><ent_seq>1601880</ent_seq><k_ele><keb>煤</keb></k_ele><r_ele><reb>すす</reb></r_ele>
<sense><pos>&n;</pos><gloss>soot</gloss></sense></entry>
<entry><ent_seq>1587040</ent_seq><k_ele><keb>言う</keb><ke_pri>ichi1</ke_pri></k_ele><r_ele><reb>いう</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>to say</gloss><gloss>to utter</gloss></sense></entry>
<entry><ent_seq>1171120</ent_seq><k_ele><keb>雨</keb><ke_pri>ichi1</ke_pri></k_ele><r_ele><reb>あめ</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>rain</gloss></sense></entry>
<entry><ent_seq>1243580</ent_seq><k_ele><keb>結ぶ</keb><ke_pri>ichi1</ke_pri><ke_pri>nf04</ke_pri></k_ele><r_ele><reb>むすぶ</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>to tie</gloss><gloss>to bind</gloss></sense><sense><pos>&n;</pos><gloss>to bear (fruit)</gloss></sense></entry>
<entry><ent_seq>1246630</ent_seq><k_ele><keb>熊</keb><ke_pri>ichi1</ke_pri><ke_pri>nf12</ke_pri></k_ele><r_ele><reb>くま</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>bear (any mammal of family Ursidae)</gloss></sense></entry>
<entry><ent_seq>1079520</ent_seq><r_ele><reb>テーブル</reb><re_pri>ichi1</re_pri><re_pri>nf05</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>table</gloss></sense></entry>
<entry><ent_seq>1415510</ent_seq><k_ele><keb>卓</keb><ke_pri>news2</ke_pri><ke_pri>nf30</ke_pri></k_ele><r_ele><reb>たく</reb></r_ele>
<sense><pos>&n;</pos><gloss>table</gloss><gloss>desk</gloss></sense></entry>
<entry><ent_seq>1258330</ent_seq><k_ele><keb>犬</keb><ke_pri>ichi1</ke_pri><ke_pri>nf03</ke_pri></k_ele><r_ele><reb>いぬ</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>dog (Canis (lupus) familiaris)</gloss><gloss>canine</gloss></sense></entry>
<entry><ent_seq>1568070</ent_seq><k_ele><keb>戌</keb><ke_pri>ichi1</ke_pri></k_ele><r_ele><reb>いぬ</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>the Dog (eleventh sign of the Chinese zodiac)</gloss></sense></entry>
<entry><ent_seq>1225060</ent_seq><k_ele><keb>喫する</keb><ke_pri>news1</ke_pri><ke_pri>nf18</ke_pri></k_ele><r_ele><reb>きっする</reb><re_pri>news1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>to eat</gloss><gloss>to drink</gloss><gloss>to smoke</gloss></sense></entry>
<entry><ent_seq>1358280</ent_seq><k_ele><keb>食べる</keb><ke_pri>ichi1</ke_pri><ke_pri>nf25</ke_pri></k_ele><r_ele><reb>たべる</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>to eat</gloss></sense></entry>
<entry><ent_seq>2000001</ent_seq><k_ele><keb>凸凹</keb></k_ele><r_ele><reb>でこぼこ</reb></r_ele>
<sense><pos>&n;</pos><gloss>unevenness</gloss><gloss>roughness</gloss><gloss>ruggedness</gloss></sense></entry>
<entry><ent_seq>1500600</ent_seq><k_ele><keb>福袋</keb></k_ele><r_ele><reb>ふくぶくろ</reb></r_ele>
<sense><pos>&n;</pos><gloss>lucky-dip bag</gloss><gloss>grab bag</gloss></sense></entry>
</JMdict>"""

EXAMPLES = """A: 空に雲が現れた。\tClouds formed in the sky.#ID=43222_205975
B: 空(そら) に 雲 が(#2028930) 現れる[01]{現れた}
A: 燃料としては石油が石炭に代わりつつあった。\tPetroleum was replacing coal as fuel.#ID=282243_121762
B: 燃料 としては 石油 が(#2028930) 石炭~ に 代わる{代わり} つつある{つつあった}
A: 月が雲の後ろから現れた。\tThe moon emerged from behind the clouds.#ID=238781_175684
B: 月(つき)[01] が(#2028930) 雲~ の 後ろ から 現れる[01]{現れた}
A: 犬は骨を食べる。\tDogs eat bones.#ID=1_1
B: 犬 は 骨 を 食べる
"""

FIXTURES = {("edrdg", "kanjidic2"): KANJIDIC, ("kanjivg", "xml"): KANJIVG,
            ("edrdg", "jmdict"): JMDICT, ("edrdg", "examples"): EXAMPLES}


def fetch(source, endpoint):
    return gzip.compress(FIXTURES[(source, endpoint)].encode())


@pytest.fixture
def desk(tmp_path):
    d = japanese.Desk(path=tmp_path / "japanese.db", log=lambda m: None, fetch=fetch,
                      clock=lambda: 1_000_000.0)
    assert not d.ready() and d.due()
    counts = d.build()
    assert counts == {"kanjidic2": 6, "kanjivg": 2, "jmdict": 16, "examples": 4}
    assert d.ready() and d.counts() == counts and d.built_at() == 1_000_000.0
    return d


def test_romaji():
    assert japanese.romaji("せきたん") == "sekitan"
    assert japanese.romaji("くも") == "kumo" and japanese.romaji("ウン") == "un"
    assert japanese.romaji("トウキョウ") == "toukyou" and japanese.romaji("きって") == "kitte"
    assert japanese.romaji("しゃしん") == "shashin" and japanese.romaji("ちょっと") == "chotto"
    assert japanese.romaji("でこぼこ") == "dekoboko" and japanese.romaji("コーヒー") == "koohii"
    assert japanese.romaji("きんえん") == "kin'en" and japanese.romaji("ぎゅうにゅう") == "gyuunyuu"
    assert japanese.romaji("まっちゃ") == "matcha" and japanese.romaji("マッチ") == "matchi"


def test_kanji_facts_and_components(desk):
    k = desk.kanji("雲")
    assert k["meanings"] == ["cloud"] and k["on"] == ["ウン"] and k["grade"] == "2"
    tree = desk.components("雲")
    assert tree["e"] == "雲" and [p["e"] for p in tree["parts"]] == ["雨", "云"]
    assert tree["parts"][0]["radical"] == "general" and tree["parts"][1]["phon"]
    assert [p["e"] for p in tree["parts"][1]["parts"]] == ["二", "厶"]
    facts = japanese.kanji_facts(desk, "雲")
    assert facts.startswith("雲 — cloud; on-reading un (ウン); kun-reading kumo (くも), gumo (-ぐも); "
                            "in names ki, zumo; 12 strokes; school grade 2; JLPT N2; "
                            "frequency rank 1256 of 2,500; built of 雨 (rain) on top, the "
                            "radical and 云 (say) below, the phonetic part, which gives the "
                            "on-reading; 云 itself is 二 (two) and 厶.")
    assert japanese.components_words(desk, "岩") == "built of 山 on top, the radical and 石 (stone) below"
    assert desk.kanji("龍") is None and japanese.kanji_facts(desk, "龍") == ""


def test_the_word_the_translations_use_beats_a_rarer_first_meaning(tmp_path):
    """"What's a gift in Japanese?" gave 景品 (gift, premium — its first
    meaning) before 贈り物 (present, gift), which the sentences say "gift" with."""
    gifts = """<entry><ent_seq>1250900</ent_seq><k_ele><keb>景品</keb><ke_pri>ichi1</ke_pri></k_ele><r_ele><reb>けいひん</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>gift</gloss><gloss>premium</gloss></sense></entry>
<entry><ent_seq>1394850</ent_seq><k_ele><keb>贈り物</keb><ke_pri>ichi1</ke_pri></k_ele><r_ele><reb>おくりもの</reb><re_pri>ichi1</re_pri></r_ele>
<sense><pos>&n;</pos><gloss>present</gloss><gloss>gift</gloss></sense></entry>
</JMdict>"""
    for n, first in ((4, "景品"), (5, "贈り物")):           # five sentences: clearly the one
        sentences = "".join(f"A: 贈り物{i}。\tA gift for {i}.#ID={i}_{i}\nB: 贈り物 {i}\n"
                            for i in range(n))
        files = {**FIXTURES, ("edrdg", "jmdict"): JMDICT.replace("</JMdict>", gifts),
                 ("edrdg", "examples"): EXAMPLES + sentences}
        d = japanese.Desk(path=tmp_path / f"{n}.db", log=lambda m: None, clock=lambda: 1.0,
                          fetch=lambda source, endpoint, files=files: gzip.compress(files[(source, endpoint)].encode()))
        d.build()
        assert d.translating("贈り物", "gift") == n and d.translating("景品", "gift") == 0
        assert d.translating("贈り物", "present") == 0
        assert d.words_for("gift")[0]["kanji"] == [first]
        assert d.words_for("present")[0]["kanji"] == ["贈り物"]
    # 犬 is in a sentence with "dogs", not "dog": the order stays the dictionary's
    assert d.translating("犬", "dogs") == 1 and d.words_for("dog")[0]["kanji"] == ["犬"]


def test_words_by_gloss_common_first_and_by_form(desk):
    coal = desk.words_for("coal")
    assert [e["kanji"][0] for e in coal] == ["石炭", "炭"]       # both common; 石炭 ranks higher
    assert japanese.word_facts(coal) == ("石炭 (せきたん, sekitan) — coal [noun] — common. Other "
                                         "words with that meaning, each its own: 炭 (すみ, sumi) "
                                         "— charcoal [noun] | coal [noun, rare term] — common")
    assert desk.words_for("the coal") == coal and desk.words_for("soot")[0]["kanji"] == ["煤"]
    assert desk.words_for("dragon") == []
    # what a word mainly means comes first: 熊 before 結ぶ ("to bear (fruit)") for bear
    assert [e["kanji"][0] for e in desk.words_for("bear")] == ["熊", "結ぶ"]
    # asked for kanji, a word written with kanji before a kana-only one; else the common one
    assert desk.words_for("table", kanji_first=True)[0]["kanji"] == ["卓"]
    assert desk.words_for("table")[0]["readings"] == ["テーブル"]
    assert desk.ready() and desk._meta("schema") == japanese.SCHEMA_VERSION
    # nested brackets in a gloss, and the word the example sentences use
    assert desk.words_for("dog")[0]["kanji"] == ["犬"] and japanese._gloss_key(
        "dog (Canis (lupus) familiaris)") == "dog"
    assert [e["kanji"][0] for e in desk.words_for("eat")] == ["食べる", "喫する"]
    assert desk.uses("食べる") == 1 and desk.uses("喫する") == 0
    assert desk.word("くも")[0]["kanji"] == ["雲"] and desk.word("雲")[0]["readings"] == ["くも"]
    assert desk.examples("雲") == [("月が雲の後ろから現れた。", "The moon emerged from behind the clouds."),
                                  ("空に雲が現れた。", "Clouds formed in the sky.")]   # the ~ one first
    assert desk.examples("石炭", 1) == [("燃料としては石油が石炭に代わりつつあった。",
                                        "Petroleum was replacing coal as fuel.")]


def test_the_picker_is_checked_against_the_dictionary(desk):
    # 煤 (soot) was drawn for coal: the dictionary's word instead
    assert desk.check_pick("show me the kanji for coal", "煤", "the kanji for coal") == \
        ("石炭", "the Japanese for coal: 石炭, read sekitan")
    assert desk.check_pick("the kanji for coal", "炭", "the kanji for coal, read sumi") is None
    assert desk.check_pick("coal in hiragana", "すみ", "") is None       # a reading of one
    assert desk.check_pick("coal in hiragana", "こーる", "") == \
        ("せきたん", "the Japanese for coal: せきたん, sekitan")
    assert desk.check_pick("show me the kanji for dragon", "龍", "") is None   # not in it
    assert desk.check_pick("show me a cat", "🐱", "a cat") is None
    assert desk.check_pick("how do you say cloud in japanese", "曇", "") == \
        ("雲", "the Japanese for cloud: 雲, read kumo")
    # 能 for ability was replaced by 実力: a kanji KANJIDIC glosses with the
    # word is a right answer, though no word with that gloss is written with it alone
    assert desk.check_pick("show me the kanji for say", "云", "") is None
    assert desk.check_pick("show me the kanji for say", "煤", "") == \
        ("言う", "the Japanese for say: 言う, read iu")
    # "show me the kanji" names no word: the picker's own label is checked
    # (女儿 "the kanji for daughter, read as jōshi" — Chinese, with an invented reading)
    assert desk.check_pick("show me the correct kanji", "曇", "the kanji for cloud, read kumo") \
        == ("雲", "the Japanese for cloud: 雲, read kumo")
    assert desk.check_pick("show me the kanji", "雲", "the kanji for cloud, read kumo") is None
    text, about = desk.check_pick("show me the correct kanji", "女儿",
                                  "the kanji for daughter, read as jōshi")
    assert text == "女儿" and about.startswith("not a word the Japanese dictionary knows")
    assert desk.knows("雲") and desk.knows("くも") and not desk.knows("女儿")
    # asked for a word the dictionary lacks, the pick stands (as before)
    assert desk.check_pick("show me the kanji for dragon", "龍", "the kanji for dragon") is None


@pytest.mark.parametrize("said,on_screen,contains", [
    ("What's the kanji for cloud?", "", "雲 (くも, kumo) — cloud [noun] — common"),
    ("How do you say coal in Japanese?", "", "石炭 (せきたん, sekitan) — coal"),
    ("Can you tell me more about how this kanji is built? What parts does it consist of?",
     "雲", "built of 雨 (rain) on top, the radical and 云 (say) below"),
    ("what does it mean?", "雲", "雲 — cloud"),
    ("how is that read?", "石炭", "石炭 (せきたん, sekitan)"),
    ("what does 石炭 mean?", "", "coal [noun] — common"),
    ("give me an example sentence with 雲", "", "Example: 月が雲の後ろから現れた。 — The moon"),
    ("use this in a sentence", "石炭", "Example: 燃料としては石油が石炭に代わりつつあった。"),
    ("what's the kanji for dragon?", "", '"dragon" is not in it'),
    ("what does 龍 mean?", "", '"龍" is not in it'),
    ("is 雲 a common kanji?", "", "frequency rank 1256"),
])
def test_the_note_for_a_question(desk, said, on_screen, contains):
    note = japanese.note_for(desk, said, on_screen, talk=japanese.Talk())
    assert note is not None and contains in note, note
    assert note.startswith("[Japanese, from the dictionary")


@pytest.mark.parametrize("said,on_screen", [
    ("what's in the news?", "雲"),
    ("show this in kana", "雲"),                 # glyphs.py's
    ("show me the kanji for rock", "雲"),        # a drawing request with an English word:
    ("it is raining", "雲"),                     # "this/it" with no question about it
    ("thanks", ""),
    ("set a timer for 5 minutes", ""),
])
def test_not_a_question_about_japanese(desk, said, on_screen):
    assert japanese.note_for(desk, said, on_screen, talk=japanese.Talk()) is None \
        or said.startswith("show me the kanji")


def test_the_rule_and_the_tools(desk, monkeypatch):
    monkeypatch.setattr(glyphs, "SHOWN_AT", [time.monotonic()])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", ["text"])
    monkeypatch.setattr(glyphs, "LAST_TEXT", ["雲"])
    monkeypatch.setattr(glyphs, "LAST_ABOUT", ["the kanji for cloud"])

    def injected(said):
        context = LLMContext(messages=[{"role": "user", "content": STAMP + said}])
        asyncio.run(run_test(japanese.JapaneseInjector(desk),
                             frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"]

    assert "built of 雨 (rain)" in injected("how is this kanji built?")
    assert "sekitan" in injected("what's the kanji for coal?")
    assert injected("what time is it?") == STAMP + "what time is it?"
    lookup, examples = japanese.tools(desk)
    assert lookup.name == "japanese_lookup" and examples.name == "japanese_examples"
    assert lookup.run("coal").startswith("石炭 (せきたん, sekitan) — coal")
    assert lookup.run("雲").startswith("雲 — cloud; on-reading un")
    assert lookup.run("dragon") == 'no Japanese word glossed "dragon" in the dictionary'
    assert examples.run("石炭").startswith("Example: 燃料としては")
    assert examples.run("龍") == "no example sentence with 龍 in the dictionary"


def test_the_glyph_rule_draws_the_dictionarys_word(desk, monkeypatch):
    """"Show me the kanji for coal": the fast LLM offered 煤; the dictionary's 石炭 is
    drawn, with its reading."""
    import io
    import json

    def reply(request, timeout):
        return io.BytesIO(json.dumps({"choices": [{"message": {
            "content": "煤 | the kanji for coal, read susu"}}]}).encode())

    monkeypatch.setattr("urllib.request.urlopen", reply)
    monkeypatch.setattr(glyphs, "SHOWN_AT", [-1e9])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", [""])
    monkeypatch.setattr(glyphs, "LAST_TEXT", [""])
    shown = []
    writer = glyphs.Writer(lambda t, p, rgb: shown.append(t),
                           llm={"base_url": "http://x", "model": "m"})
    context = LLMContext(messages=[{"role": "user",
                                    "content": STAMP + "show me the kanji for coal"}])
    asyncio.run(run_test(glyphs.GlyphInjector(writer, check=desk.check_pick),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert shown == ["石炭"]
    assert 'Showing on the screen now: "石炭" — the Japanese for coal: 石炭, read sekitan' \
        in context.get_messages()[-1]["content"]


def test_due_weekly_at_night_only(desk):
    built = desk.built_at()
    import datetime
    night = datetime.datetime.fromtimestamp(built + 8 * 86400).replace(hour=3).timestamp()
    day = datetime.datetime.fromtimestamp(built + 8 * 86400).replace(hour=15).timestamp()
    assert not desk.due(built + 86400) and desk.due(night) and not desk.due(day)


class Shown:
    """A stand-in for glyphs.Writer.put."""

    def __init__(self):
        self.calls = []

    def __call__(self, text, about="", colour="", quiz=False, pixels=None):
        self.calls.append((text, about, pixels is not None))
        return "[Showing on the screen now: …]"


def test_the_word_is_drawn_with_its_kana_and_it_is_remembered(desk):
    """"the kanji for whale" showed 鯨 with romaji (the caption's doing), and
    "what does it compose of?" had no subject — the word is drawn with its kana, and
    the rule remembers what it spoke of."""
    shown, talk = Shown(), japanese.Talk()
    note = japanese.note_for(desk, "What's the kanji for a cloud?", show=shown, now=100.0,
                             talk=talk)
    assert "雲 (くも, kumo) — cloud" in note and "say each reading aloud in romaji" in note
    assert shown.calls == [("雲", "the Japanese for cloud: 雲, read kumo", True)]
    assert '[Showing on the screen now: "雲", and in turn its reading くも' in note
    assert talk.subject == "雲" and talk.reading == "くも"
    assert talk.parts["rain"] == "雨" and talk.parts["say"] == "云" and talk.parts["two"] == "二"
    # "what does it compose of?": the parts, drawn side by side
    note = japanese.note_for(desk, "and what does it compose of?", show=shown, now=130.0,
                             talk=talk)
    assert "built of 雨 (rain) on top, the radical and 云 (say) below" in note
    assert shown.calls[-1] == ("雨 云", "the parts of 雲", True)
    assert "[Showing on the screen now: the parts of 雲 side by side, 雨 and 云." in note
    # "show me the rain one": that part, with its kana
    note = japanese.note_for(desk, "Show me the rain one", show=shown, now=160.0, talk=talk)
    assert note.startswith("[Japanese, from the dictionary") and "雨 — rain" in note
    assert shown.calls[-1] == ("雨", "雨, a part of 雲", True)
    assert talk.subject == "雨"
    note = japanese.note_for(desk, "the say kanji", show=shown, now=170.0, talk=talk)
    assert "云 — say" in note and shown.calls[-1][0] == "云" and talk.subject == "云"
    assert shown.calls[-1] == ("云", "云, a part of 雨", True)
    # five minutes on, "it" is nobody's
    assert japanese.note_for(desk, "what does it mean?", show=shown, now=170.0 + 400,
                             talk=talk) is None
    # the parts are told without "it": "components?"
    talk.remember("雲", "くも", japanese.parts_map(desk, "雲"), 1000.0)
    assert "built of 雨" in japanese.note_for(desk, "components?", now=1001.0, talk=talk)


def test_the_kanji_for_table_is_a_kanji_and_bear_is_the_animal(desk):
    shown, talk = Shown(), japanese.Talk()
    note = japanese.note_for(desk, "What's the kanji for table?", show=shown, now=1.0, talk=talk)
    assert note.index("卓 (たく, taku)") < note.index("テーブル") and shown.calls[-1][0] == "卓"
    note = japanese.note_for(desk, "What is the kanji for bear?", show=shown, now=2.0, talk=talk)
    assert "熊 (くま, kuma) — bear" in note and shown.calls[-1][0] == "熊"
    note = japanese.note_for(desk, "how do you say table in Japanese?", show=shown, now=3.0,
                             talk=talk)
    assert note.index("テーブル") < note.index("卓") and shown.calls[-1][0] == "テーブル"


def test_subject_and_parts_helpers(desk):
    assert japanese.subject_of("what does it mean?", "鯨 kujira", "") == "鯨"
    assert japanese.subject_of("what does it mean?", "鯨", "熊") == "熊"     # the talk wins
    assert japanese.subject_of("thanks", "鯨", "熊") is None
    assert japanese.reading_of(desk, "雲") == "くも" and japanese.reading_of(desk, "云") == "いう"
    assert japanese.reading_of(desk, "石炭") == "せきたん" and japanese.reading_of(desk, "龍") == ""
    parts = japanese.parts_map(desk, "雲")
    assert japanese.part_asked("show me the ability one", parts) is None
    assert japanese.part_asked("Show me the rain one", parts) == "雨"
    assert japanese.part_asked("show me 云", parts) == "云"
    assert japanese.part_asked("the rain kanji", parts) == "雨"
    assert japanese.part_asked("it rained", parts) is None
    assert japanese._BUILT.search("what does it compose of?")


def test_the_rule_draws_through_the_writer(desk, monkeypatch):
    import time

    monkeypatch.setattr(glyphs, "SHOWN_AT", [-1e9])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", [""])
    monkeypatch.setattr(glyphs, "LAST_TEXT", [""])
    monkeypatch.setattr(glyphs, "LAST_ABOUT", [""])
    monkeypatch.setattr(japanese, "LAST", japanese.Talk())
    drawn = []
    writer = glyphs.Writer(lambda t, p, rgb: drawn.append((t, len(p))))

    def injected(said):
        context = LLMContext(messages=[{"role": "user", "content": STAMP + said}])
        asyncio.run(run_test(japanese.JapaneseInjector(desk, show=writer.put),
                             frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"]

    note = injected("What's the kanji for cloud?")
    assert "雲 (くも, kumo)" in note and "[Showing on the screen now" in note
    assert drawn and drawn[-1][0] == "雲" and glyphs.LAST_TEXT[0] == "雲"
    assert glyphs.SHOWN_AT[0] > time.monotonic() - 5
    note = injected("what does it consist of?")
    assert "built of 雨 (rain)" in note and drawn[-1][0] == "雨 云"
    note = injected("show me the rain one")
    assert "雨 — rain" in note and drawn[-1][0] == "雨"


def test_a_word_with_its_reading_fits_the_screen():
    pixels = glyphs.render_with_reading("雲", "くも")
    if pixels is None:
        pytest.skip("Unifont is not installed here")
    xs, ys = {x for x, _ in pixels}, {y for _, y in pixels}
    assert max(xs) < 64 and max(ys) < 30 and min(ys) >= 0
    assert len({y for _, y in pixels if y < 15}) > 8 and len({y for _, y in pixels if y > 16}) > 6
    assert glyphs.render_with_reading("雲", "") is None
    assert glyphs.render_with_reading("雲", "くもくもくも") is None      # too wide: the word alone


def test_a_word_drawn_by_the_tool_or_the_rule_gets_its_kana_too(desk):
    """"Show me the second option for Europe" went through the show_text tool and 欧州
    stood alone, no kana: the Writer dresses any Japanese word it draws."""
    if glyphs.render("犬") is None:
        pytest.skip("Unifont is not installed here")
    shown = []
    writer = glyphs.Writer(lambda text, pixels, rgb: shown.append((text, pixels)),
                           dress=japanese.dress(desk))
    glyphs.tool(writer).run(text="犬", about="the kanji for dog, read inu")
    assert shown[0][0] == "犬" and isinstance(shown[0][1], glyphs.Alternating)
    assert shown[0][1].at(4.5) == glyphs.render("いぬ")
    writer.put("π", "pi")                                  # not Japanese: drawn as it is
    assert isinstance(shown[1][1], list)
    writer.put("男 女", "man and woman")                    # several at once: as they are
    assert isinstance(shown[2][1], list)
    assert japanese.dress(desk)("ねこ") is None               # kana only: nothing to alternate


def test_the_kanji_and_its_kana_take_turns_on_the_panel():
    """Too small for both at once — the kanji full size for 4 s, the
    kana for 2 s, round and round for 40 s instead of the usual 30."""
    from mowca import panel
    from mowca.activity import StageBoard

    alt = japanese.word_pixels("雲", "くも")
    if alt is None:
        pytest.skip("Unifont is not installed here")
    kanji, kana = glyphs.render("雲"), glyphs.render("くも")
    assert isinstance(alt, glyphs.Alternating) and alt.total_s == 40.0 and alt.period == 6.0
    assert alt.at(0.0) == kanji and alt.at(3.9) == kanji and alt.at(4.5) == kana
    assert alt.at(6.0) == kanji and alt.at(11.0) == kana and len(alt) == len(kanji)
    assert japanese.word_pixels("雲", "") is None and japanese.word_pixels("くも", "くも") is None
    t = [100.0]
    clock = lambda: t[0]  # noqa: E731
    p = panel.Painter(StageBoard(clock=clock), clock=clock)
    p.show_text(alt)

    def lit():
        return {(x, y) for y in range(30) for x in range(64) if p.paint().get(x, y)}

    assert lit() == set(kanji)
    t[0] = 104.5
    assert lit() == set(kana)
    t[0] = 106.5
    assert lit() == set(kanji)
    t[0] = 139.0
    assert lit() in (set(kanji), set(kana))             # still up past the usual 30 s
    t[0] = 141.5
    assert lit() == set() and p.text is None            # gone after 40 s


def test_a_caption_drawn_as_writing_is_writing(monkeypatch):
    from mowca import screen

    monkeypatch.setattr(glyphs, "LAST_SHOWN", [""])
    monkeypatch.setattr(glyphs, "LAST_TEXT", [""])
    monkeypatch.setattr(glyphs, "SHOWN_AT", [-1e9])
    monkeypatch.setattr(glyphs, "LAST_ABOUT", ["x"])
    screen.writing_drawn("鯨 kujira")
    assert glyphs.LAST_SHOWN[0] == "text" and glyphs.LAST_TEXT[0] == "鯨 kujira"
    assert glyphs.LAST_ABOUT[0] == "" and glyphs.shown_recently()


def test_an_example_sentence_scrolls_across(desk):
    """"give me a sample sentence" right after 夏 got the caption "Summer sea
    trip" — the sentence itself now, in Japanese, scrolling across three times."""
    shown, talk = Shown(), japanese.Talk()
    japanese.note_for(desk, "What's the kanji for cloud?", show=shown, now=1.0, talk=talk)
    note = japanese.note_for(desk, "give me a sammple sentence", show=shown, now=5.0, talk=talk)
    assert note is not None and "Example: 月が雲の後ろから現れた。 — The moon" in note
    assert shown.calls[-1] == ("月が雲の後ろから現れた。", "an example sentence with 雲", True)
    assert '[Showing on the screen now: the sentence "月が雲の後ろから現れた。" scrolling across' in note
    assert talk.subject == "雲"                              # the word, not the sentence
    # the sentence on the screen, asked about
    note = japanese.note_for(desk, "what does it mean?", on_screen="月が雲の後ろから現れた。",
                             show=shown, now=9.0, talk=talk, screen_newer=True)
    assert 'the sentence "月が雲の後ろから現れた。" means: The moon emerged' in note
    strip = glyphs.render_scrolling("月が雲の後ろから現れた。", 20.0, 3)
    if strip is None:
        pytest.skip("Unifont is not installed here")
    assert strip.width > 64 and strip.total_s == pytest.approx((strip.width + 64) / 20.0 * 3)
    assert strip.at(0.0) == []                                 # not yet in from the right
    first = strip.at(1.0)
    assert first and all(x >= 44 for x, _ in first)             # 20 px in, at the right edge
    assert all(0 <= x < 64 and 0 <= y < 30 for x, y in strip.at(7.0))
    assert strip.at(strip.period + 1.0) == first                # the second pass, the same
    from mowca import panel
    from mowca.activity import StageBoard

    t = [50.0]
    clock = lambda: t[0]  # noqa: E731
    p = panel.Painter(StageBoard(clock=clock), clock=clock)
    p.show_text(strip)
    t[0] = 51.0
    assert {(x, y) for y in range(30) for x in range(64) if p.paint().get(x, y)} == set(first)
    t[0] = 50.0 + strip.total_s + 2
    assert p.paint() is not None and p.text is None


@pytest.mark.parametrize("said,word", [
    ("What's the character for autumn in Japanese?", "autumn"),    # not "autumn in Japanese"
    ("What's the kanji for winter in Japanese?", "winter"),
    ("the Japanese word for autumn", "autumn"),
    ("how do you say autumn in Japanese?", "autumn"),
    ("no kanji for autumn?", "autumn"),
])
def test_the_english_word_asked_for(said, word):
    """"the character for autumn in Japanese" looked up "autumn in Japanese",
    and the dictionary said it had no such word."""
    assert japanese.asked_english(said) == word


@pytest.mark.parametrize("said,word", [
    ("and for winter?", "winter"),
    ("And for winter", "winter"),
    ("now for winter", "winter"),
    ("ok, and for the winter?", "winter"),
    ("for winter", "winter"),
    ("and of winter?", "winter"),
    ("and for this one?", None),
    ("and for example?", None),
    ("and in romaji", None),
    ("and now the weather?", None),            # no "for": the weather's
    ("and for me", None),
    # a bare word after the rule's own note is the next word ("now daughter"
    # went to the LLM — Chinese 女儿, an invented reading, and "mac sí" for Irish)
    ("winter", "winter"),
    ("now daughter", "daughter"),
    ("and star", "star"),
    ("next, the moon", "moon"),
    ("what about winter?", "winter"),
    ("thanks", None),
    ("no", None),
    ("ok cool", None),
    ("and the time?", None),
    ("set a timer for 5 minutes", None),
    ("show me", None),
    ("what does it mean?", None),
])
def test_the_next_word_after_one_was_answered(said, word):
    assert japanese.next_english(said) == word


def test_and_for_rain_after_the_kanji_for_cloud_is_the_kanji_for_rain(desk):
    """"no kanji for autumn?" drew 秋 with あき in turn; "and for winter?" was
    nobody's in this rule, so the fast LLM's pick "冬 (fuyu)" was drawn as one small line
    with no kana. The follow-up asks for the next word — when the message before was
    answered here."""
    shown, talk = Shown(), japanese.Talk()
    note = japanese.note_for(desk, "What's the kanji for cloud?", show=shown, now=100.0,
                             talk=talk)
    assert "雲 (くも, kumo)" in note
    note = japanese.note_for(desk, "and for rain?", show=shown, now=110.0, talk=talk,
                             followed=True)
    assert note is not None and "雨 (あめ, ame) — rain" in note
    assert shown.calls[-1] == ("雨", "the Japanese for rain: 雨, read ame", True)
    assert '[Showing on the screen now: "雨", and in turn its reading あめ' in note
    assert talk.subject == "雨" and talk.reading == "あめ"
    # not answered here the turn before: not this rule's
    assert japanese.note_for(desk, "and for rain?", show=shown, now=120.0, talk=talk) is None
    # a word the dictionary lacks: nothing said (glyphs.py asks the fast LLM)
    assert japanese.note_for(desk, "and for dragon?", show=shown, now=130.0, talk=talk,
                             followed=True) is None


def test_the_rule_takes_the_follow_up_only_after_its_own_note(desk, monkeypatch):
    monkeypatch.setattr(glyphs, "SHOWN_AT", [-1e9])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", [""])
    monkeypatch.setattr(glyphs, "LAST_TEXT", [""])
    monkeypatch.setattr(glyphs, "LAST_ABOUT", [""])
    monkeypatch.setattr(japanese, "LAST", japanese.Talk())
    drawn = []
    writer = glyphs.Writer(lambda t, p, rgb: drawn.append(t))

    def injected(messages):
        context = LLMContext(messages=messages)
        asyncio.run(run_test(japanese.JapaneseInjector(desk, show=writer.put),
                             frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"]

    first = injected([{"role": "user", "content": STAMP + "What's the kanji for cloud?"}])
    assert "雲 (くも, kumo)" in first and drawn == ["雲"]
    note = injected([{"role": "user", "content": first},
                     {"role": "assistant", "content": "雲 (kumo) — cloud."},
                     {"role": "user", "content": STAMP + "and for rain?"}])
    assert "雨 (あめ, ame)" in note and "[Showing on the screen now" in note
    assert drawn == ["雲", "雨"]
    # after an answer that was not the dictionary's, "and for rain?" is left alone
    note = injected([{"role": "user", "content": STAMP + "what's the weather in Cork?"},
                     {"role": "assistant", "content": "Mild and cloudy."},
                     {"role": "user", "content": STAMP + "and for rain?"}])
    assert "[Japanese" not in note and drawn == ["雲", "雨"]


def test_a_random_common_word_for_a_quiz_leads_back_to_itself(desk):
    """trivia.py: a common word written with kanji whose one-word main gloss finds it
    first, so "what is the Japanese for X?" has that word as its answer."""
    seen = set()
    for _ in range(12):
        w = desk.random_common()
        assert w is not None and w["common"] and w["kanji"]
        assert desk.words_for(w["english"], 1, kanji_first=True)[0]["id"] == w["id"]
        seen.add((w["kanji"][0], w["english"]))
    assert seen <= {("雲", "cloud"), ("石炭", "coal"), ("炭", "charcoal"), ("雨", "rain"),
                    ("熊", "bear"), ("犬", "dog"), ("結ぶ", "tie"), ("言う", "say"),
                    ("食べる", "eat"), ("喫する", "eat")}
    assert not any(k in ("卓", "凸凹", "戌") for k, _ in seen)     # not common, or many words


def test_a_random_kanji_by_jlpt_level(desk):
    assert desk.random_kanji(2)["literal"] == "雲" and desk.random_kanji(4)["literal"] == "雨"
    assert desk.random_kanji()["literal"] in ("雲", "雨")
    assert desk.random_kanji(5) is None


@pytest.mark.parametrize("word,kana", [
    ("Fukubukuro", "ふくぶくろ"), ("matcha", "まっちゃ"), ("kitte", "きって"),
    ("gakkou", "がっこう"), ("Tōkyō", "とうきょう"), ("shashin", "しゃしん"),
    ("onsen", "おんせん"), ("concept", None), ("during", None), ("sold", None),
])
def test_kana_of_romaji(word, kana):
    assert japanese.kana_of(word) == kana


def test_say_that_in_japanese_is_the_word_just_talked_about(desk):
    """"What's a gift in Japanese?" (this rule: 景品), then "Do you know the
    concept of Fukubukuro?" (the LLM's), then "How do you say that in Japanese?" drew 景品
    again — the rule's own word. "That" is what was said since: 福袋."""
    shown, talk = Shown(), japanese.Talk()
    assert "雲" in japanese.note_for(desk, "What's the kanji for cloud?", show=shown,
                                     now=100.0, talk=talk)
    since = ["Do you know the concept of Fukubukuro in Japanese?",
             "Fukubukuro is a lucky bag sold in Japan during New Year."]
    note = japanese.note_for(desk, "How do you say that in Japanese?", show=shown,
                             now=110.0, talk=talk, before=since)
    assert note is not None and "福袋" in note and "雲" not in note
    assert shown.calls[-1][0] == "福袋" and talk.subject == "福袋"
    # nothing Japanese said since: not the rule's to answer — never its older word
    talk = japanese.Talk()
    japanese.note_for(desk, "What's the kanji for cloud?", show=shown, now=100.0, talk=talk)
    assert japanese.note_for(desk, "How do you say that in Japanese?", show=shown, now=110.0,
                             talk=talk, before=["What's a present?", "A present is a gift."]) \
        is None
    # written in Japanese in the reply: that word
    note = japanese.note_for(desk, "What's that in kanji?", show=shown, now=120.0, talk=talk,
                             before=["Tell me about grab bags", "That's a 福袋, a lucky bag."])
    assert note is not None and "福袋" in note


def test_an_english_voice_is_given_romaji_not_kana(desk):
    """the LLM wrote けいひん in its reply, for the English voice to read."""
    assert japanese.spoken("It's けいひん.") == "It's keihin."
    assert japanese.spoken("Coal is 石炭 (せきたん, sekitan).", desk) == "Coal is sekitan."
    assert japanese.spoken("Coal is 石炭 (せきたん), sekitan.", desk) == "Coal is sekitan, sekitan."
    assert japanese.spoken("Clouds: 雲が。", desk) == "Clouds: kumo ga."
    assert japanese.spoken("Clouds: 雲.") == "Clouds:."             # no dictionary: left out
    assert japanese.spoken("A bracket (stays), kumo (a cloud).") == "A bracket (stays), kumo (a cloud)."
    assert asyncio.run(japanese.for_voice(desk)("雲", "sentence")) == "kumo"


def test_a_word_problem_is_no_question_about_the_word_shown(desk, monkeypatch):
    """"75 apples… divide each apple into three pieces. How many pieces will you have?"
    got the railway's dictionary entry, shown 80 s before: "pieces" read as a kanji's
    parts."""
    monkeypatch.setattr(glyphs, "SHOWN_AT", [-1e9])
    monkeypatch.setattr(glyphs, "LAST_SHOWN", [""])
    monkeypatch.setattr(glyphs, "LAST_TEXT", [""])
    monkeypatch.setattr(glyphs, "LAST_ABOUT", [""])
    monkeypatch.setattr(japanese, "LAST", japanese.Talk())

    def injected(messages):
        context = LLMContext(messages=messages)
        asyncio.run(run_test(japanese.JapaneseInjector(desk),
                             frames_to_send=[LLMContextFrame(context=context)]))
        return context.get_messages()[-1]["content"]

    first = injected([{"role": "user", "content": STAMP + "What's the kanji for cloud?"}])
    assert "雲" in first
    note = injected([{"role": "user", "content": first},
                     {"role": "assistant", "content": "雲 (kumo) — cloud."},
                     {"role": "user", "content": STAMP + "If you have seventy-five apples "
                                                         "and divide each apple into three"},
                     {"role": "user", "content": STAMP + "How many pieces will you have?"}])
    assert "[Japanese" not in note
    note = injected([{"role": "user", "content": first},
                     {"role": "assistant", "content": "雲 (kumo) — cloud."},
                     {"role": "user", "content": STAMP + "How many strokes does it have?"}])
    assert "[Japanese" in note                   # a question about it is still answered
