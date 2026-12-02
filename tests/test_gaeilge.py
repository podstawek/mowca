# ruff: noqa: E501, RUF001
"""Irish from the dictionaries (gaeilge.py): built from small copies of BuNaMo, the
Wiktionary extract and Tatoeba, looked up, the Standard's mutations computed, and put
before the LLM — never the LLM's own Irish grammar."""

from __future__ import annotations

import asyncio
import bz2
import io
import json
import time
import zipfile

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import gaeilge

STAMP = "[Tuesday 13 October 2026, 07:07 IST (UTC+01:00)] "

BUNAMO = {
    "noun/madra_masc4.xml": """<noun default="madra" declension="4" disambig="" isProper="0" isDefinite="0" allowArticledGenitive="0">
  <sgNom default="madra" gender="masc" /><sgGen default="madra" gender="masc" />
  <plNom default="madraí" /><plGen default="madraí" strength="strong" /></noun>""",
    "noun/bean_fem.xml": """﻿<?xml version='1.0' encoding='utf-8'?>
<noun default="bean" declension="0" disambig="" isProper="0" isDefinite="0" allowArticledGenitive="0">
  <sgNom default="bean" gender="fem" /><sgGen default="mná" gender="fem" />
  <plNom default="mná" /><plGen default="ban" strength="weak" /></noun>""",
    "noun/úll_masc1.xml": """<noun default="úll" declension="1" disambig="" isProper="0" isDefinite="0" allowArticledGenitive="0">
  <sgNom default="úll" gender="masc" /><sgGen default="úill" gender="masc" />
  <plNom default="úlla" /><plGen default="úll" strength="weak" /></noun>""",
    "noun/sráid_fem2.xml": """<noun default="sráid" declension="2" disambig="" isProper="0" isDefinite="0" allowArticledGenitive="0">
  <sgNom default="sráid" gender="fem" /><sgGen default="sráide" gender="fem" />
  <plNom default="sráideanna" /><plGen default="sráideanna" strength="strong" /></noun>""",
    "noun/teach_masc.xml": """<noun default="teach" declension="0" disambig="" isProper="0" isDefinite="0" allowArticledGenitive="0">
  <sgNom default="teach" gender="masc" /><sgGen default="tí" gender="masc" />
  <plNom default="tithe" /><plGen default="tithe" strength="strong" /></noun>""",
    "noun/Corcaigh_fem.xml": """<noun default="Corcaigh" declension="0" disambig="logainm" isProper="1" isDefinite="1" allowArticledGenitive="0">
  <sgNom default="Corcaigh" gender="fem" /><sgGen default="Corcaí" gender="fem" /></noun>""",
    "noun/bí_fem.xml": """<noun default="bí" declension="0" disambig="" isProper="0" isDefinite="0" allowArticledGenitive="0">
  <sgNom default="bí" gender="fem" /><sgGen default="bí" gender="fem" /></noun>""",
    "adjective/mór_adj1.xml": """<adjective default="mór" declension="1" disambig="">
  <sgNom default="mór" /><sgGenMasc default="móir" /><sgGenFem default="móire" />
  <plNom default="móra" /><graded default="mó" /><abstractNoun default="méad" /></adjective>""",
    "verb/ith_verb.xml": """<verb default="ith" disambig="">
  <verbalNoun default="ithe" /><verbalAdjective default="ite" />
  <tenseForm default="ith" tense="Past" dependency="Indep" person="Base" />
  <tenseForm default="itheamar" tense="Past" dependency="Indep" person="Pl1" />
  <tenseForm default="itheadar" tense="Past" dependency="Indep" person="Pl3" />
  <tenseForm default="itheadh" tense="Past" dependency="Indep" person="Auto" />
  <tenseForm default="ith" tense="Past" dependency="Dep" person="Base" />
  <tenseForm default="itheamar" tense="Past" dependency="Dep" person="Pl1" />
  <tenseForm default="itheadh" tense="Past" dependency="Dep" person="Auto" />
  <tenseForm default="itheann" tense="PresCont" dependency="Indep" person="Base" />
  <tenseForm default="ithim" tense="PresCont" dependency="Indep" person="Sg1" />
  <tenseForm default="ithimid" tense="PresCont" dependency="Indep" person="Pl1" />
  <tenseForm default="itear" tense="PresCont" dependency="Indep" person="Auto" />
  <tenseForm default="itheann" tense="PresCont" dependency="Dep" person="Base" />
  <tenseForm default="ithim" tense="PresCont" dependency="Dep" person="Sg1" />
  <tenseForm default="ithimid" tense="PresCont" dependency="Dep" person="Pl1" />
  <tenseForm default="íosfaidh" tense="Fut" dependency="Indep" person="Base" />
  <tenseForm default="íosfaimid" tense="Fut" dependency="Indep" person="Pl1" />
  <tenseForm default="íosfaidh" tense="Fut" dependency="Dep" person="Base" />
  <tenseForm default="íosfadh" tense="Cond" dependency="Indep" person="Base" />
  <tenseForm default="íosfainn" tense="Cond" dependency="Indep" person="Sg1" />
  <tenseForm default="íosfá" tense="Cond" dependency="Indep" person="Sg2" />
  <tenseForm default="íosfaí" tense="Cond" dependency="Indep" person="Auto" />
  <tenseForm default="íosfadh" tense="Cond" dependency="Dep" person="Base" />
  <tenseForm default="íosfainn" tense="Cond" dependency="Dep" person="Sg1" />
  <tenseForm default="íosfá" tense="Cond" dependency="Dep" person="Sg2" />
  <moodForm default="itheadh" mood="Imper" person="Base" />
  <moodForm default="ith" mood="Imper" person="Sg2" />
  <moodForm default="ithigí" mood="Imper" person="Pl2" /></verb>""",
    "verb/bí_verb.xml": """<verb default="bí" disambig="">
  <verbalNoun default="bheith" />
  <tenseForm default="tá" tense="Pres" dependency="Indep" person="Base" />
  <tenseForm default="táim" tense="Pres" dependency="Indep" person="Sg1" />
  <tenseForm default="táimid" tense="Pres" dependency="Indep" person="Pl1" />
  <tenseForm default="táthar" tense="Pres" dependency="Indep" person="Auto" />
  <tenseForm default="fuil" tense="Pres" dependency="Dep" person="Base" />
  <tenseForm default="fuilim" tense="Pres" dependency="Dep" person="Sg1" />
  <tenseForm default="bíonn" tense="PresCont" dependency="Indep" person="Base" />
  <tenseForm default="bím" tense="PresCont" dependency="Indep" person="Sg1" />
  <tenseForm default="bíonn" tense="PresCont" dependency="Dep" person="Base" />
  <tenseForm default="bí" tense="Past" dependency="Indep" person="Base" />
  <tenseForm default="bíomar" tense="Past" dependency="Indep" person="Pl1" />
  <tenseForm default="bíothas" tense="Past" dependency="Indep" person="Auto" />
  <tenseForm default="raibh" tense="Past" dependency="Dep" person="Base" />
  <tenseForm default="rabhamar" tense="Past" dependency="Dep" person="Pl1" />
  <tenseForm default="beidh" tense="Fut" dependency="Indep" person="Base" />
  <tenseForm default="beimid" tense="Fut" dependency="Indep" person="Pl1" />
  <tenseForm default="beidh" tense="Fut" dependency="Dep" person="Base" />
  <moodForm default="bí" mood="Imper" person="Sg2" /></verb>""",
    "verb/faigh_verb.xml": """<verb default="faigh" disambig="">
  <verbalNoun default="fáil" /><verbalAdjective default="faighte" />
  <tenseForm default="fuair" tense="Past" dependency="Indep" person="Base" />
  <tenseForm default="fuaireamar" tense="Past" dependency="Indep" person="Pl1" />
  <tenseForm default="fuarthas" tense="Past" dependency="Indep" person="Auto" />
  <tenseForm default="fuair" tense="Past" dependency="Dep" person="Base" />
  <tenseForm default="geobhaidh" tense="Fut" dependency="Indep" person="Base" />
  <tenseForm default="faighidh" tense="Fut" dependency="Dep" person="Base" /></verb>""",
    "verb/fan_verb.xml": """<verb default="fan" disambig="">
  <verbalNoun default="fanacht" />
  <tenseForm default="fan" tense="Past" dependency="Indep" person="Base" />
  <tenseForm default="fanamar" tense="Past" dependency="Indep" person="Pl1" />
  <tenseForm default="fanadh" tense="Past" dependency="Indep" person="Auto" />
  <tenseForm default="fan" tense="Past" dependency="Dep" person="Base" />
  <tenseForm default="fanann" tense="PresCont" dependency="Indep" person="Base" />
  <tenseForm default="fanaim" tense="PresCont" dependency="Indep" person="Sg1" />
  <tenseForm default="fanann" tense="PresCont" dependency="Dep" person="Base" />
  <tenseForm default="fanaim" tense="PresCont" dependency="Dep" person="Sg1" /></verb>""",
    "preposition/ag_prep.xml": """<preposition default="ag" disambig="">
  <sg1 default="agam" /><sg2 default="agat" /><sg3Masc default="aige" /><sg3Fem default="aici" />
  <pl1 default="againn" /><pl2 default="agaibh" /><pl3 default="acu" /></preposition>""",
    "nounPhrase/fadhb_mhór_NP.xml": """<nounPhrase default="fadhb mhór" disambig="" isDefinite="0" forceNominative="1">
  <sgNom default="fadhb mhór" gender="fem" /><sgGen default="faidhbe móire" gender="fem" />
  <plNom default="fadhbanna móra" /><plGen default="fadhbanna móra" /></nounPhrase>""",
    "README.md": "not an entry",
}


def _entry(word, pos, glosses, gender="", forms=(), ipa=(), examples=(), extra=None):
    senses = [{"glosses": [g], "tags": (["masculine"] if gender == "m" else ["feminine"] if gender == "f" else []),
               "examples": [{"text": ga, "english": en, "type": "example"} for ga, en in examples]}
              for g in glosses]
    d = {"word": word, "pos": pos, "lang": "Irish", "lang_code": "ga", "senses": senses,
         "forms": [{"form": f, "tags": t.split()} for f, t in forms]
         + [{"form": "no-table-tags", "source": "declension", "tags": ["table-tags"]}],
         "sounds": [{"ipa": i, "tags": t.split()} for i, t in ipa]}
    if gender:
        d["head_templates"] = [{"name": "ga-noun", "args": {"1": gender}}]
    d.update(extra or {})
    return json.dumps(d, ensure_ascii=False)


WIKTIONARY = "\n".join([
    _entry("madra", "noun", ["dog"], "m", [("madra", "genitive singular"), ("madraí", "nominative plural")],
           [("/ˈmˠɑd̪ˠ(ə)ɾˠə/", "Munster"), ("/ˈmˠɑd̪ˠɾˠə/", "Connacht")],
           [("Is teann gach madra ag a dhoras féin.", "Every dog is bold at his own door.")],
           {"etymology_text": "From Old Irish madrad."}),
    _entry("gadhar", "noun", ["dog", "hound"], "m", ipa=[("/ɡəiɾˠ/", "")]),
    _entry("pónaire", "noun", ["bean"], "f"),               # bean: an English word too
    _entry("bean", "noun", ["woman", "wife"], "f", [("mná", "genitive singular"), ("mná", "nominative plural")],
           [("/bʲan̪ˠ/", "Munster")]),
    _entry("teach", "noun", ["house"], "m", [("tí", "genitive singular"), ("tithe", "nominative plural")]),
    _entry("tigh", "noun", ["alternative form of teach (“house”)"], "m"),   # a form by gloss
    _entry("úll", "noun", ["apple"], "m"),
    _entry("sráid", "noun", ["street"], "f"),
    _entry("mór", "adj", ["big, large, great"], forms=[("móir", "genitive masculine singular"), ("mó", "comparative")]),
    _entry("ith", "verb", ["to eat"], forms=[("itheann", "analytic present"), ("ithe", "noun-from-verb")],
           ipa=[("/i(h)/", "")]),
    _entry("bí", "verb", ["to be"]),
    _entry("bí", "noun", ["pitch, resin"], "f"),
    _entry("faigh", "verb", ["to get, obtain"]),
    _entry("fan", "verb", ["to wait, stay"]),
    _entry("ag", "prep", ["at"], ipa=[("/eɟ/", "")]),
    _entry("go raibh maith agat", "phrase", ["thank you (to one person)"], ipa=[("/ɡo ɾˠeː ˈmˠah əɡɑt̪ˠ/", "Munster")]),
    _entry("oíche mhaith", "phrase", ["good night"]),
    _entry("Corcaigh", "name", ["Cork (a city in County Cork, Ireland)"], "f", ipa=[("/ˈkoɾˠkɪɟ/", "Munster")]),
    # a form-of entry: a form, not a word of its own
    json.dumps({"word": "mná", "pos": "noun", "lang_code": "ga", "senses": [
        {"glosses": ["inflection of bean:", "genitive singular"], "tags": ["form-of", "genitive", "singular"],
         "form_of": [{"word": "bean"}]}]}),
    # an "eclipsed form of" entry is a form too
    json.dumps({"word": "mban", "pos": "noun", "lang_code": "ga", "senses": [
        {"glosses": ["eclipsed form of ban"], "tags": ["alt-of", "eclipsis"], "alt_of": [{"word": "ban"}]}]}),
    # a "form of" pointing at a note, not a word: dropped
    json.dumps({"word": "madraí", "pos": "noun", "lang_code": "ga", "senses": [
        {"glosses": ["plural of madra"], "tags": ["form-of", "plural"], "form_of": [{"word": "in some dialects"}]}]}),
    # another language: skipped
    json.dumps({"word": "dog", "pos": "noun", "lang_code": "en", "senses": [{"glosses": ["a dog"]}]}),
])

SENTENCES = "100\tgle\tTá madra agam.\n101\tgle\tD'ith sé an t-úll.\n102\tgle\tTáim i ngrá leat.\n103\tgle\tGan Béarla.\n"
LINKS = "100\t900\n101\t901\n102\t902\n103\t999\n"
ENGLISH = "900\teng\tI have a dog.\n901\teng\tHe ate the apple.\n902\teng\tI love you.\n903\teng\tUnused.\n"


def _zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in BUNAMO.items():
            zf.writestr("BuNaMo-master/" + name, text.encode("utf-8"))
    return buf.getvalue()


FIXTURES = {("bunamo", "zip"): _zip(), ("wiktionary_ga", "irish"): WIKTIONARY.encode(),
            ("tatoeba", "sentences"): bz2.compress(SENTENCES.encode()),
            ("tatoeba", "links"): bz2.compress(LINKS.encode()),
            ("tatoeba", "english"): bz2.compress(ENGLISH.encode())}


def fetch(source, endpoint):
    return FIXTURES[(source, endpoint)]


class FakeExt:
    """An External that answers An Gramadóir's API."""

    def __init__(self, findings=None, fail=False, enabled=True):
        from mowca.external import Source
        self.sources = {gaeilge.SOURCE_CHECK: Source(
            "gramadoir", "An Gramadóir", "", "", "", ("cadhan.com",),
            {"check": "https://cadhan.com/api/gramadoir/1.0"}, enabled=enabled,
            meta={"client": "test-client"})}
        self.findings, self.fail, self.posted = findings or [], fail, []

    def post_form(self, sid, endpoint, form):
        from mowca.external import Unavailable
        self.posted.append((sid, endpoint, form))
        if self.fail:
            raise Unavailable("An Gramadóir is not reachable right now")
        return json.dumps(self.findings)


@pytest.fixture
def desk(tmp_path):
    d = gaeilge.Desk(path=tmp_path / "gaeilge.db", log=lambda m: None, fetch=fetch,
                     clock=lambda: 1_000_000.0)
    assert not d.ready() and d.due()
    counts = d.build()
    assert counts == {"bunamo": 14, "wiktionary": 18, "tatoeba": 3}
    assert d.ready() and d.counts() == counts and d.built_at() == 1_000_000.0
    return d


# ------------------------------------------------------------------ the rules ----

@pytest.mark.parametrize("word,lenited,eclipsed", [
    ("bris", "bhris", "mbris"), ("fan", "fhan", "bhfan"), ("sráid", "shráid", "sráid"),
    ("scoil", "scoil", "scoil"), ("úll", "úll", "n-úll"), ("bhí", "bhí", "bhí"),
    ("teach", "theach", "dteach"), ("gairdín", "ghairdín", "ngairdín"), ("rud", "rud", "rud"),
])
def test_lenition_and_eclipsis(word, lenited, eclipsed):
    assert gaeilge.lenite(word) == lenited
    assert gaeilge.eclipse(word) == eclipsed


def test_prefixes_and_the_past_mark():
    assert gaeilge.h_prefix("úlla") == "húlla" and gaeilge.h_prefix("mná") == "mná"
    assert gaeilge.t_prefix("úll") == "t-úll" and gaeilge.t_prefix("sráid") == "tsráid"
    assert gaeilge.t_prefix("scoil") == "scoil" and gaeilge.t_prefix("sráid", s_too=False) == "sráid"
    assert gaeilge.d_prefix("ith") == "d'ith" and gaeilge.d_prefix("fan") == "d'fhan"
    assert gaeilge.d_prefix("bris") == "bhris" and gaeilge.d_prefix("ól") == "d'ól"
    assert gaeilge.eclipse("itheann", vowels=False) == "itheann"      # an itheann tú?
    # the article never lenites d or t
    assert gaeilge.after_an("deoch") == "deoch" and gaeilge.after_an("tine") == "tine"
    assert gaeilge.after_an("bean") == "bhean" and gaeilge.after_an("sráid") == "tsráid"


def test_the_article(desk):
    madra, bean, ull = (desk.lemmas(w, "noun")[0] for w in ("madra", "bean", "úll"))
    assert gaeilge.articled(madra) == {"sgNom": "an madra", "sgGen": "an mhadra",
                                       "plNom": "na madraí", "plGen": "na madraí"}
    assert gaeilge.articled(bean) == {"sgNom": "an bhean", "sgGen": "na mná",
                                      "plNom": "na mná", "plGen": "na mban"}
    assert gaeilge.articled(ull) == {"sgNom": "an t-úll", "sgGen": "an úill",
                                     "plNom": "na húlla", "plGen": "na n-úll"}
    sraid, teach = desk.lemmas("sráid", "noun")[0], desk.lemmas("teach", "noun")[0]
    assert gaeilge.articled(sraid)["sgNom"] == "an tsráid"
    assert gaeilge.articled(teach)["sgGen"] == "an tí"            # not "an thí"


def test_the_verb_tables(desk):
    ith = desk.lemmas("ith", "verb")[0]
    past = gaeilge.conjugation_words(ith, "Past")
    assert past.startswith("the past of ith: I d'ith mé, you d'ith tú, he / she d'ith sé / sí, "
                           "we d'itheamar, you (plural) d'ith sibh, they d'ith siad (or d'itheadar), "
                           "autonomous (one, people) itheadh")
    assert past.endswith("negative níor ith mé; question ar ith tú?")
    present = gaeilge.conjugation_words(ith, "PresCont")
    assert "I ithim" in present and "we ithimid" in present and "autonomous (one, people) itear" in present
    assert present.endswith("negative ní ithim; question an itheann tú?")
    cond = gaeilge.conjugation_words(ith, "Cond")
    assert "I d'íosfainn, you d'íosfá" in cond and "autonomous (one, people) d'íosfaí" in cond
    assert cond.endswith("negative ní íosfainn; question an íosfá?")
    assert gaeilge.conjugation_words(ith, "Imper").startswith(
        "the imperative of ith: I ithim, you ith, he / she itheadh sé / sí") or \
        "you ith," in gaeilge.conjugation_words(ith, "Imper")
    # bí: the present is tá, its negative níl and question an bhfuil; the past bhí / ní raibh
    bi = desk.lemmas("bí", "verb")[0]
    pres = gaeilge.conjugation_words(bi, "PresCont")
    assert pres.startswith("the present of bí: I táim, you tá tú") and pres.endswith(
        "negative níl mé; question an bhfuil tú?")
    assert gaeilge.conjugation_words(bi, "PresHab").startswith("the present habitual of bí: I bím")
    assert gaeilge.conjugation_words(bi, "Past").endswith("negative ní raibh mé; question an raibh tú?")
    assert "I bhí mé" in gaeilge.conjugation_words(bi, "Past")
    assert gaeilge.conjugation_words(bi, "Fut").endswith("negative ní bheidh mé; question an mbeidh tú?")
    # faigh: the Standard's fuair is never lenited, its future negative is eclipsed
    faigh = desk.lemmas("faigh", "verb")[0]
    assert "I fuair mé" in gaeilge.conjugation_words(faigh, "Past")
    assert gaeilge.conjugation_words(faigh, "Past").endswith("negative ní fhuair mé; question an bhfuair tú?")
    assert gaeilge.conjugation_words(faigh, "Fut").endswith("negative ní bhfaighidh mé; question an bhfaighidh tú?")
    fan = desk.lemmas("fan", "verb")[0]
    assert "I d'fhan mé" in gaeilge.conjugation_words(fan, "Past")
    assert gaeilge.conjugation_words(fan, "Past").endswith("negative níor fhan mé; question ar fhan tú?")
    assert gaeilge.conjugation_words(fan, "PresCont").endswith("negative ní fhanaim; question an bhfanann tú?")
    summary = gaeilge.verb_summary(ith)
    assert summary.startswith("verbal noun ithe (ag ithe); verbal adjective ite; present itheann (ithim = I, ithimid = we); past d'ith (d'itheamar = we); future íosfaidh")
    assert "imperative ith / ithigí (plural); autonomous itear, itheadh" in summary
    assert "present tá (táim = I, táimid = we); present habitual bíonn (bím = I)" in gaeilge.verb_summary(bi)


def test_demutations():
    assert gaeilge.demutations("bhfuil") == {"bhfuil": "", "bfuil": "lenited", "fuil": "eclipsed"}
    assert gaeilge.demutations("d'ith")["ith"] == "with d', the past tense mark"
    assert gaeilge.demutations("mhadra")["madra"] == "lenited"
    assert gaeilge.demutations("n-úll")["úll"] == "eclipsed" and gaeilge.demutations("húlla")["úlla"].startswith("with h-")
    assert "sráid" in gaeilge.demutations("tsráid")
    assert gaeilge.tokens("D'ith sé an t-úll.") >= {"d'ith", "ith", "sé", "an", "t-úll", "úll"}


# --------------------------------------------------------------- the lookups ----

def test_headwords_and_descriptions(desk):
    assert desk.headwords("madra")[0] == ("madra", "self", "b", "")
    assert desk.headwords("madraí")[0] == ("madra", "the nominative plural and the genitive plural", "b", "")
    assert desk.headwords("mná")[0] == ("bean", "the genitive singular and the nominative plural", "b", "")
    assert [h[:2] for h in desk.headwords("bhfuil")] == [
        ("bí", "the present tense, with a pronoun — the dependent form, after ní, an, go, nach")]
    assert desk.headwords("bhfuil")[0][3] == "eclipsed"
    assert desk.headwords("mban") == [("ban", "the eclipsed form", "f", ""), ("bean", "the genitive plural", "b", "eclipsed")]
    assert desk.headwords("agat") == [("ag", "the with you", "b", "")]
    assert desk.headwords("chonaic") == [] and not desk.known("sheep")
    assert desk.known("madra") and desk.is_english("bean") and not desk.is_english("madra")
    facts, lemmas = gaeilge.describe(desk, "madra")
    assert facts == ("madra — dog [masculine, 4th declension]; genitive singular madra; plural madraí; "
                     "genitive plural madraí; with the article: an madra, an mhadra (of the), na madraí, "
                     "na madraí (of the); pronounced /ˈmˠɑd̪ˠ(ə)ɾˠə/ (Munster)")
    assert [x["pos"] for x in lemmas] == ["noun"]
    facts, _ = gaeilge.describe(desk, "mná")
    assert facts.startswith("mná is the genitive singular and the nominative plural of bean. bean — woman | wife "
                            "[feminine]; genitive singular mná; plural mná; genitive plural ban (weak plural); "
                            "with the article: an bhean, na mná (of the), na mná, na mban (of the)")
    facts, _ = gaeilge.describe(desk, "bhfuil")
    assert facts.startswith("bhfuil is the present tense, with a pronoun — the dependent form, after ní, an, go, "
                            "nach of bí, eclipsed. bí — to be [verb] verbal noun bheith (ag bheith); present tá")
    facts, _ = gaeilge.describe(desk, "mór")
    assert facts == ("mór — big, large, great [adjective, 1st declension]; after a feminine noun mhór; genitive "
                     "masculine móir; genitive feminine móire; plural móra; comparative níos mó, superlative is mó; "
                     "abstract noun méad")
    assert gaeilge.describe(desk, "ag")[0].startswith("ag — at [preposition] with the pronouns: agam (with me), agat (with you)")
    assert "proper noun, feminine" in gaeilge.describe(desk, "Corcaigh")[0] and "article" not in gaeilge.describe(desk, "Corcaigh")[0]
    assert gaeilge.describe(desk, "fadhb mhór")[0].startswith("fadhb mhór [noun phrase] the nominative singular fadhb mhór; the genitive singular faidhbe móire")
    assert gaeilge.describe(desk, "gadhar")[0] == "gadhar — dog | hound [noun, masculine]; pronounced /ɡəiɾˠ/"


def test_english_to_irish_the_standards_words_first(desk):
    assert [e["word"] for e in desk.words_for("dog")] == ["madra", "gadhar"]   # madra: in BuNaMo, used
    assert [e["word"] for e in desk.words_for("the house")] == ["teach"]
    assert [e["word"] for e in desk.words_for("eat")] == ["ith"]               # "to eat" answers "eat"
    assert desk.words_for("dragon") == []
    assert desk.glossary("dog") == (' The dictionary (Wiktionary; Foras na Gaeilge\'s BuNaMo) gives for "dog": '
                                    "madra (noun, masculine), gadhar (noun, masculine) — use the first unless the "
                                    "sense needs another.")
    assert desk.glossary("thank you").startswith(' The dictionary (Wiktionary; Foras na Gaeilge\'s BuNaMo) gives for "thank you": go raibh maith agat (phrase)')
    assert desk.glossary("I live in Cork") == "" and desk.glossary("dragon") == ""


def test_examples_find_every_form(desk):
    assert desk.examples("madra") == [("Tá madra agam.", "I have a dog."),
                                      ("Is teann gach madra ag a dhoras féin.", "Every dog is bold at his own door.")]
    assert desk.examples("ith") == [("D'ith sé an t-úll.", "He ate the apple.")]      # d'ith, a form
    assert desk.examples("úll") == [("D'ith sé an t-úll.", "He ate the apple.")]      # t-úll
    assert desk.examples("sráid") == []
    assert desk.example_pair("Táim i ngrá leat") == ("Táim i ngrá leat.", "I love you.")
    assert desk.uses("madra") == 2


# ------------------------------------------------------------------ the notes ----

@pytest.mark.parametrize("said,contains", [
    ("What's the plural of madra?", "the plural of madra is madraí, with the article na madraí. madra — dog"),
    ("what is the genitive of bean in Irish", "the genitive singular of bean is mná (na mná = of the); genitive plural ban (na mban)"),
    ("is teach masculine or feminine?", "teach is masculine. teach — house"),
    ("what gender is sráid in Irish?", "sráid is feminine, 2nd declension"),
    ("conjugate ith in the past tense", "the past of ith: I d'ith mé"),
    ("how do you conjugate bí in the present?", "the present of bí: I táim"),
    ("what's the future tense of ith", "the future of ith: I íosfaidh mé"),
    ("what does bhfuil mean?", "bhfuil is the present tense, with a pronoun — the dependent form"),
    ("what does 'go raibh maith agat' mean?", "go raibh maith agat — thank you (to one person) [phrase]"),
    ("what does 'tá an madra mór' mean?", "madra — dog [masculine"),     # word by word
    ("an example sentence with madra in Irish", "Example: Tá madra agam. — I have a dog."),
    ("what's the plural of dog in Irish?", "the plural of madra is madraí"),
    ("the Irish for the word house", "teach — house [masculine]"),
    ("what's the plural of 'bean'?", "the plural of bean is mná, with the article na mná"),
    ("what's the genitive of Corcaigh?", "the genitive singular of Corcaigh is Corcaí. Corcaigh — Cork"),
    ("is madra a noun?", "madra — dog [masculine, 4th declension]"),
    ("what does mná mean", "mná is the genitive singular and the nominative plural of bean"),
    ("conjugate ith", "the past of ith: I d'ith mé"),
    ("what's the Irish plural of sheep?", '[Irish, from the dictionaries: "sheep" is not in them.'),
])
def test_the_note_for_a_question(desk, said, contains):
    note = gaeilge.note_for(desk, said, now=0.0, talk=gaeilge.Talk())
    assert note is not None and contains in note, note
    if "not in them" not in contains:
        assert note.startswith("[Irish, from the dictionaries — BuNaMo")


@pytest.mark.parametrize("said", [
    "what's the plural of bean?",            # the English bean, no Irish about
    "what's the plural of sheep?", "what does 石炭 mean?", "I saw a madra today",
    "what time is it?", "how do you say thank you in Irish?",   # irish.py's, no grammar asked
    "what does chat mean in French?", "give me an example sentence with cloud",
])
def test_not_a_question_for_the_dictionaries(desk, said):
    assert gaeilge.note_for(desk, said, now=0.0, talk=gaeilge.Talk()) is None


def test_it_refers_to_what_was_last_spoken_of(desk):
    talk = gaeilge.Talk()
    talk.remember("madra", 10.0)                       # irish.py said "madra" for dog
    note = gaeilge.note_for(desk, "and what's its genitive?", now=20.0, talk=talk)
    assert note and "the genitive singular of madra is madra (an mhadra = of the)" in note
    assert gaeilge.note_for(desk, "and what's its genitive?", now=20.0 + gaeilge.RECENT_S + 1,
                            talk=gaeilge.Talk()) is None
    talk.remember("madra", 10.0)
    assert "the plural of madra is madraí" in gaeilge.note_for(desk, "what's the plural?", now=11.0, talk=talk)


def test_the_form_asked_for_goes_on_the_screen(desk):
    shown = []
    note = gaeilge.note_for(desk, "what's the plural of madra?", show=lambda *a: shown.append(a),
                            now=0.0, talk=gaeilge.Talk())
    assert shown == [("madraí", "the madra form asked for", "", False, None)]
    assert note.endswith('[Showing on the screen now: "madraí"; do not describe the screen.]')
    shown.clear()
    gaeilge.note_for(desk, "what does bean mean in Irish?", show=lambda *a: shown.append(a),
                     now=0.0, talk=gaeilge.Talk())
    assert shown == [("bean", "Irish: bean", "", False, None)]


def test_subjects_tenses_and_check_text():
    assert gaeilge.subject_of("what's the plural of madra?") == "madra"
    assert gaeilge.subject_of("What does 'go raibh maith agat' mean?") == "go raibh maith agat"
    assert gaeilge.subject_of("conjugate the verb ith in the past") == "ith"
    assert gaeilge.subject_of("is the word teach masculine?") == "teach"
    assert gaeilge.subject_of("is sráid feminine?") == "sráid"
    assert gaeilge.subject_of("what gender is teach") == "teach"
    assert gaeilge.subject_of("an example sentence with madra") == "madra"
    assert gaeilge.subject_of("what's the Irish word for cat") == "cat"
    assert gaeilge.subject_of("and what's its genitive?", recent="madra") == "madra"
    assert gaeilge.subject_of("what's the genitive?", recent="") == ""
    assert gaeilge.tense_of("conjugate ith in the past habitual") == "PastCont"
    assert gaeilge.tense_of("the conditional of ith") == "Cond" and gaeilge.tense_of("the plural of madra") == ""
    assert gaeilge.check_text("is 'tá mé go maith' correct Irish?") == "tá mé go maith"
    assert gaeilge.check_text("check my Irish: tá mé go maith") == "tá mé go maith"
    assert gaeilge.check_text("is tá sé go maith correct Irish?") == "tá sé go maith"
    assert gaeilge.check_text("is this correct Irish?") == ""
    assert gaeilge.findings_words([]) == "nothing wrong found"
    assert gaeilge.findings_words([{"text": "mé", "msg": "Unnecessary use of the pronoun", "rule": "X"}]) == \
        '1 issue(s): "mé" — Unnecessary use of the pronoun'


# ---------------------------------------------------------- the rule and tools ----

def injected(make, said):
    """A fresh injector (a processor runs once) fed one message."""
    context = LLMContext(messages=[{"role": "user", "content": STAMP + said}])
    asyncio.run(run_test(make(), frames_to_send=[LLMContextFrame(context=context)]))
    return context.get_messages()[-1]["content"]


def test_the_rule_and_the_tools(desk, monkeypatch):
    monkeypatch.setattr(gaeilge, "LAST", gaeilge.Talk())

    def rule():
        return gaeilge.GaeilgeInjector(desk)

    assert "the plural of madra is madraí" in injected(rule, "what's the plural of madra?")
    assert gaeilge.LAST.subject == "madra"
    assert "the genitive singular of madra is madra" in injected(rule, "and its genitive?")
    assert injected(rule, "what time is it?") == STAMP + "what time is it?"
    assert injected(rule, "is 'tá mé go maith' correct Irish?").endswith(   # no ext: off
        '[An Gramadóir, the Irish grammar checker, is switched off, so "tá mé go maith" cannot be '
        "checked; say so, and do not judge the Irish yourself.]")
    tools = {t.name: t for t in gaeilge.tools(desk)}
    assert set(tools) == {"irish_lookup", "irish_conjugate", "irish_examples"}
    assert tools["irish_lookup"].run("madra").startswith("madra — dog [masculine, 4th declension]")
    assert tools["irish_lookup"].run("dog").startswith("madra — dog [masculine, 4th declension]")
    assert tools["irish_lookup"].run("dragon") == '"dragon" is not in the Irish dictionaries'
    assert tools["irish_conjugate"].run("ith", "past").startswith("the past of ith: I d'ith mé")
    assert tools["irish_conjugate"].run("ith", "past tense").startswith("the past of ith")
    assert tools["irish_conjugate"].run("ith").startswith("ith: verbal noun ithe")
    assert tools["irish_conjugate"].run("d'ith", "conditional").startswith("the conditional of ith")
    assert tools["irish_conjugate"].run("madra") == '"madra" is not a verb in the Irish dictionaries'
    assert tools["irish_examples"].run("madra").startswith("Example: Tá madra agam. — I have a dog.")
    assert tools["irish_examples"].run("sráid") == "no example sentence with sráid in the dictionaries"


def test_an_gramadoir_checks_the_irish_given(tmp_path, monkeypatch):
    ext = FakeExt(findings=[{"fromy": 0, "fromx": 3, "toy": 0, "tox": 4, "ruleId": "Lingua::GA::Gramadoir/MOLADH",
                             "msg": "Unnecessary use of the subject pronoun", "context": "tá mé go maith",
                             "contextoffset": 3, "errortext": "mé", "errorlength": 2}])
    desk = gaeilge.Desk(ext, path=tmp_path / "gaeilge.db", fetch=fetch, clock=lambda: 1_000_000.0)
    desk.build()
    assert desk.checks()
    assert desk.check("tá mé go maith") == [{"text": "mé", "msg": "Unnecessary use of the subject pronoun",
                                             "rule": "Lingua::GA::Gramadoir/MOLADH"}]
    assert ext.posted == [("gramadoir", "check", {"teacs": "tá mé go maith", "teanga": "en", "cliant": "test-client"})]
    monkeypatch.setattr(gaeilge, "LAST", gaeilge.Talk())
    logs = []

    def rule():
        return gaeilge.GaeilgeInjector(desk, log=logs.append)

    note = injected(rule, "is 'tá mé go maith' correct Irish?")
    assert note.endswith('[An Gramadóir, the Irish grammar checker, on "tá mé go maith": 1 issue(s): "mé" — '
                         "Unnecessary use of the subject pronoun. Report that in English, quoting the Irish "
                         "exactly; do not add corrections of your own.]")
    assert any("An Gramadóir on 'tá mé go maith': 1 issue(s)" in m for m in logs)
    ext.findings = []
    assert 'on "tá sé go maith": nothing wrong found.' in injected(rule, "check my Irish: tá sé go maith")
    ext.fail = True
    assert "could not be reached" in injected(rule, "is 'tá mé go maith' correct Irish?")
    check = {t.name: t for t in gaeilge.tools(desk)}["irish_check"]
    assert check.run("tá mé") .startswith("An Gramadóir could not be reached")
    ext.fail = False
    assert check.run("tá mé go maith") == "nothing wrong found"
    # the question alone, no Irish to check: the dictionaries' rule, which has nothing
    assert injected(rule, "is this correct Irish?") == STAMP + "is this correct Irish?"


def test_due_weekly_at_night_only(desk):
    built = desk.built_at()
    assert not desk.due(built + 3600)
    noon = time.mktime((2026, 10, 21, 12, 0, 0, 0, 0, -1))
    night = time.mktime((2026, 10, 21, 3, 0, 0, 0, 0, -1))
    assert not desk.due(noon)
    assert desk.due(night)
    assert gaeilge.Desk(path=desk.path.with_name("none.db")).due(noon)   # nothing yet: now


def test_a_random_noun_for_a_quiz_leads_back_to_itself(desk):
    """trivia.py: a noun the Standard knows, whose one-word gloss finds it first."""
    seen = set()
    for _ in range(12):
        w = desk.random_noun()
        assert w is not None and w["pos"] == "noun"
        assert desk.words_for(w["english"], 1)[0]["id"] == w["id"]
        assert desk.lemmas(w["word"], "noun")
        seen.add((w["word"], w["english"]))
    assert seen <= {("madra", "dog"), ("bean", "woman"), ("teach", "house"), ("úll", "apple"),
                    ("sráid", "street")}
    assert ("pónaire", "bean") not in seen                 # not in BuNaMo


def test_a_form_or_an_alternative_form_counts_as_the_word(desk):
    """"tigh" for house was marked wrong — the dictionary calls it an
    alternative form of teach."""
    assert desk.variant_of("teach", "teach") and desk.variant_of("Teach.", "teach")
    assert desk.variant_of("tí", "teach") and desk.variant_of("tithe", "teach")
    assert desk.variant_of("tigh", "teach")
    assert not desk.variant_of("madra", "teach") and not desk.variant_of("", "teach")


def test_a_compound_in_its_parts():
    """ "How is drochaimsir built?": droch- before aimsir."""
    class Desk:
        def headwords(self, text):         # as the real one: a lenited form found too
            return {"aimsir": [("aimsir", "aimsir")], "fhear": [("fear", "a form")]}.get(text, [])

    assert gaeilge.parts_of(Desk(), "drochaimsir") == ("droch", "bad", "aimsir")
    made = gaeilge.parts_of(Desk(), "seanfhear")
    assert made == ("sean", "old", "fear")
    assert "written fhear after it (lenited)" in gaeilge.parts_words("seanfhear", made)
    assert gaeilge.parts_of(Desk(), "aimsir") is None
    assert gaeilge.how_made("Can you explain how this word is built?")
    assert not gaeilge.how_made("What's the plural of madra?")
