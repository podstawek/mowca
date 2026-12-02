# ruff: noqa: RUF001 — IPA and Irish punctuation are meant
"""Irish from the dictionaries, not from memory — "what's the plural of madra?", "the
genitive of bean", "conjugate ith in the past tense", "what does bhfuil mean?", "is madra
masculine or feminine?", "an example sentence with teach", "is 'tá mé go maith' correct
Irish?" (asked for after the Japanese desk: the voice is irish.py — abair.ie —
and this is the grammar and the words behind it).

The facts are Foras na Gaeilge's and Wiktionary's:

- BuNaMo, the Irish National Morphology Database (Foras na Gaeilge, ODbL): every noun with
  its gender, declension, genitive and plural; every adjective with its agreement forms
  and comparative; every verb with its ~60 forms across five tenses and two moods; the
  prepositions with their pronoun forms — human-verified and compliant with An Caighdeán
  Oifigiúil, the Official Standard (~43,000 entries; the database behind teanglann.ie's
  grammar pages);
- Wiktionary's Irish entries (the kaikki.org extract, CC BY-SA): meanings in English,
  pronunciation in IPA by dialect (Munster first here), example sentences with their
  English, etymology (~39,000 entries);
- the Tatoeba sentences in Irish with their English (CC BY, ~2,500 pairs).

Standard mutations are computed here (lenition, eclipsis, the article's h-, t- and d'
prefixes), as Foras na Gaeilge's own Gramadán does on top of BuNaMo: "the woman" is an
bhean, "of the women" na mban, "I ate" d'ith mé, "did you eat?" ar ith tú?

Everything is downloaded (external.toml [sources.bunamo], [sources.wiktionary_ga],
[sources.tatoeba]) into one SQLite file, ~/.mowca/gaeilge.db, built at first start and
rebuilt weekly at night; lookups are indexed SQLite, a few milliseconds, nothing on a turn
touches the network — with one exception, asked for by name: An Gramadóir, Kevin Scannell's
grammar checker ([sources.gramadoir]), for "is this correct Irish?".

Three ways in: a rule (GaeilgeInjector) that puts a [Irish, from the dictionaries …] note
before the LLM; a glossary note for irish.py's translator ("dog": madra, gadhar — so the
Spark's Irish is the dictionary's); and tools for the rest.
"""

from __future__ import annotations

import asyncio
import bz2
import io
import json
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from mowca.announce import MOWCA_DIR

SOURCE_FORMS = "bunamo"
SOURCE_WORDS = "wiktionary_ga"
SOURCE_EXAMPLES = "tatoeba"
SOURCE_CHECK = "gramadoir"
DB = MOWCA_DIR / "gaeilge.db"
REFRESH_S = 7 * 86400.0           # the files change rarely; a week is plenty
NIGHT = range(2, 6)               # rebuilt only in these hours
CHECK_S = 1800.0
DOWNLOAD_MAX = 256 * 1024 * 1024  # the Wiktionary extract is ~110 MB
SCHEMA_VERSION = "1"              # a dictionary built to an older schema is rebuilt
CHECK_TIMEOUT_S = 8.0             # An Gramadóir, on a turn: this long at most
RECENT_S = 300.0

# ---------------------------------------------------------------- mutations ----

VOWELS = "aeiouáéíóú"
LENITES = "bcdfgmpst"
_ECLIPSIS = {"b": "m", "c": "g", "d": "n", "f": "bh", "g": "n", "p": "b", "t": "d"}


def is_vowel(word: str) -> bool:
    return word[:1].lower() in VOWELS


def lenite(word: str) -> str:
    """Séimhiú: bris → bhris, fan → fhan, sráid → shráid; sp-, st-, sc-, sm- and vowels
    unchanged; a word lenited already (bhí, chuala) stays as it is."""
    if not word:
        return word
    c = word[0].lower()
    if c not in LENITES or (len(word) > 1 and word[1].lower() == "h"):
        return word
    if c == "s" and len(word) > 1 and word[1].lower() not in VOWELS + "lnr":
        return word
    return word[0] + "h" + word[1:]


def eclipse(word: str, vowels: bool = True) -> str:
    """Urú: bris → mbris, fear → bhfear, úll → n-úll (vowels only when `vowels`: after
    the question particle "an" a vowel takes nothing)."""
    if not word:
        return word
    c = word[0].lower()
    if c in VOWELS:
        return "n-" + word if vowels else word
    if c in _ECLIPSIS and not (len(word) > 1 and word[1].lower() == "h" and c != "s"):
        return _ECLIPSIS[c] + word
    return word


def h_prefix(word: str) -> str:
    return "h" + word if is_vowel(word) else word


def t_prefix(word: str, s_too: bool = True) -> str:
    """úll → t-úll (after "an", masculine); sráid → tsráid (after "an", feminine
    nominative or masculine genitive) when `s_too`."""
    if is_vowel(word):
        return "t-" + word
    if s_too and word[:1].lower() == "s" and len(word) > 1 and word[1].lower() in VOWELS + "lnr":
        return "t" + word
    return word


def d_prefix(word: str) -> str:
    """The past-tense mark: ith → d'ith, fan → d'fhan, bris → bhris."""
    if is_vowel(word):
        return "d'" + word
    if word[:1].lower() == "f" and len(word) > 1 and word[1].lower() != "h":
        return "d'" + lenite(word)
    if word[:2].lower() == "fh":
        return "d'" + word
    return lenite(word)


def after_an(word: str) -> str:
    """Lenition after the article "an" (a feminine nominative, a masculine genitive):
    bean → bhean, sráid → tsráid, but d and t stay (an deoch, an tine — the dentals
    are never lenited after the article)."""
    c = word[:1].lower()
    if c in "dt":
        return word
    if c == "s":
        return t_prefix(word)
    return lenite(word)


def articled(noun: dict) -> dict[str, str]:
    """The noun with the definite article, by the Official Standard's rules: {"an madra",
    "an mhadra" (of the), "na madraí", "na madraí" (of the)}; keys sgNom, sgGen, plNom,
    plGen. Needs a BuNaMo noun (gender and forms)."""
    forms = noun["forms"]
    fem = noun.get("gender") == "fem"
    nom = (forms.get("sgNom") or [noun["lemma"]])[0]
    gen = (forms.get("sgGen") or [nom])[0]
    out = {}
    out["sgNom"] = "an " + (after_an(nom) if fem else t_prefix(nom, s_too=False))
    out["sgGen"] = ("na " + h_prefix(gen)) if fem else "an " + after_an(gen)
    if forms.get("plNom"):
        out["plNom"] = "na " + h_prefix(forms["plNom"][0])
    if forms.get("plGen"):
        out["plGen"] = "na " + eclipse(forms["plGen"][0])
    return out


# ------------------------------------------------------------------ verbs ----

TENSES = {"Pres": "present", "PresCont": "present", "Past": "past", "PastCont": "past habitual",
          "Fut": "future", "Cond": "conditional"}     # Pres is bí's alone (tá); its PresCont
#                                                        is the habitual bíonn
MOODS = {"Imper": "imperative", "Subj": "present subjunctive"}
PERSONS = {"Sg1": "I", "Sg2": "you", "Sg3": "he / she", "Pl1": "we", "Pl2": "you (plural)",
           "Pl3": "they", "Auto": "autonomous (one, people)"}
_PRONOUN = {"Sg1": "mé", "Sg2": "tú", "Sg3": "sé / sí", "Pl1": "sinn", "Pl2": "sibh",
            "Pl3": "siad"}
_TENSE_WORDS = {"past habitual": "PastCont", "habitual": "PastCont", "imperfect": "PastCont",
                "past": "Past", "present": "PresCont", "present habitual": "PresHab",
                "future": "Fut", "conditional": "Cond", "imperative": "Imper",
                "subjunctive": "Subj"}
# irregular verbs whose past takes "ní" / "an" (with their dependent form) rather than
# "níor" / "ar"; the Standard's past of faigh and abair is unlenited (fuair, dúirt)
_NI_PAST = {"bí", "déan", "feic", "téigh", "faigh", "abair"}
_UNLENITED_PAST = {"faigh", "abair"}


def tense_key(verb: dict, tense: str) -> str:
    """The verb's own key for a tense asked for: "present" is Pres for bí (tá) and
    PresCont for every other verb; "present habitual" is bí's PresCont (bíonn)."""
    has_pres = "Pres.Indep.Base" in verb["forms"]
    if tense == "PresCont" and has_pres:
        return "Pres"
    if tense == "PresHab":
        return "PresCont"
    return tense


def tense_name(verb: dict, tense: str) -> str:
    if tense == "PresCont" and "Pres.Indep.Base" in verb["forms"]:
        return "present habitual"
    return TENSES.get(tense) or MOODS.get(tense, tense)


def _mark(verb: dict, tense: str, form: str, person: str) -> str:
    """The independent form as said: the past, past habitual and conditional take the
    past mark (d'ith, bhris), the past autonomous does not (briseadh)."""
    if tense in ("Past", "PastCont", "Cond") and not (tense == "Past" and person == "Auto"):
        if tense == "Past" and verb["lemma"] in _UNLENITED_PAST:
            return form
        return d_prefix(form)
    return form


def tense_forms(verb: dict, tense: str) -> list[tuple[str, str]]:
    """[(who, form)] for a tense ("Past") or mood ("Imper") of a BuNaMo verb, with the
    Standard's mutations: the synthetic form where there is one (d'itheamar), else the
    base with its pronoun (d'ith mé); the autonomous form last."""
    forms = verb["forms"]
    key = f"{tense}.Indep" if tense in TENSES else tense
    out: list[tuple[str, str]] = []
    base = (forms.get(f"{key}.Base") or [""])[0]
    for person in PERSONS:
        own = (forms.get(f"{key}.{person}") or [""])[0]
        if person == "Auto":
            if own:
                out.append((PERSONS[person], _mark(verb, tense, own, person)))
            continue
        if own and (person != "Pl3" or tense in MOODS):
            said = _mark(verb, tense, own, person)
        elif base:
            said = _mark(verb, tense, base, person) + " " + _PRONOUN[person]
            if person == "Pl3" and own:
                said += f" (or {_mark(verb, tense, own, person)})"
        else:
            continue
        if tense in MOODS and person == "Sg2" and own:
            said = own                      # the imperative's plain form: ith!
        out.append((PERSONS[person], said))
    return out


def negative_and_question(verb: dict, tense: str) -> tuple[str, str]:
    """("níor ith mé", "ar ith tú?") — the negative and the question in that tense, from
    the dependent form: regular verbs' past takes níor / ar with lenition, the rest ní
    with lenition and an with eclipsis; the irregular past (bí, déan, feic, téigh, faigh,
    abair) ní / an with its dependent form."""
    forms = verb["forms"]
    lemma = verb["lemma"]

    def dep(person: str) -> str:            # the dependent form for the person, with
        own = forms.get(f"{tense}.Dep.{person}") or forms.get(f"{tense}.Indep.{person}")
        if own:                             # its pronoun when it is the base form
            return own[0], ""
        base = forms.get(f"{tense}.Dep.Base") or forms.get(f"{tense}.Indep.Base") or [""]
        return base[0], _PRONOUN[person]

    me, me_pr = dep("Sg1")
    you, you_pr = dep("Sg2")
    if not me:
        return "", ""
    if lemma == "bí" and tense == "Pres":
        return "níl mé", "an bhfuil tú?"
    if tense == "Past" and lemma not in _NI_PAST:
        return (f"níor {lenite(me)} {me_pr}".rstrip(), f"ar {lenite(you)} {you_pr}".rstrip() + "?")
    neg = me if lemma == "abair" else lenite(me)
    if lemma == "faigh" and tense in ("Fut", "Cond"):
        neg = eclipse(me)                   # ní bhfaighidh: the Standard's one eclipsis
    return (f"ní {neg} {me_pr}".rstrip(),
            f"an {eclipse(you, vowels=False)} {you_pr}".rstrip() + "?")


def conjugation_words(verb: dict, tense: str) -> str:
    """"past tense of ith: I d'ith mé, you d'ith tú, … ; negative níor ith mé; question
    ar ith tú?" — one line for a note."""
    tense = tense_key(verb, tense)
    rows = tense_forms(verb, tense)
    if not rows:
        return ""
    text = f"the {tense_name(verb, tense)} of {verb['lemma']}: " + \
        ", ".join(f"{who} {f}" for who, f in rows)
    if tense in TENSES:
        neg, q = negative_and_question(verb, tense)
        if neg:
            text += f"; negative {neg}; question {q}"
    return text


def verb_summary(verb: dict) -> str:
    """The verb in one line: verbal noun and adjective, each tense's base form with its
    first person, the imperative and the autonomous forms."""
    forms = verb["forms"]
    bits = []
    vn = (forms.get("verbalNoun") or [""])[0]
    va = (forms.get("verbalAdjective") or [""])[0]
    if vn:
        bits.append(f"verbal noun {vn} (ag {vn})")
    if va:
        bits.append(f"verbal adjective {va}")
    for tense in ("Pres", "PresCont", "Past", "Fut", "Cond", "PastCont"):
        base = (forms.get(f"{tense}.Indep.Base") or [""])[0]
        if not base:
            continue
        said = _mark(verb, tense, base, "Base")
        sg1 = (forms.get(f"{tense}.Indep.Sg1") or [""])[0]
        pl1 = (forms.get(f"{tense}.Indep.Pl1") or [""])[0]
        firsts = [f"{_mark(verb, tense, f, p)} = {PERSONS[p]}"
                  for f, p in ((sg1, "Sg1"), (pl1, "Pl1")) if f]
        bits.append(f"{tense_name(verb, tense)} {said}"
                    + (f" ({', '.join(firsts)})" if firsts else ""))
    imp = (forms.get("Imper.Sg2") or [""])[0]
    imp_pl = (forms.get("Imper.Pl2") or [""])[0]
    if imp:
        bits.append(f"imperative {imp}" + (f" / {imp_pl} (plural)" if imp_pl else ""))
    autos = [(forms.get(f"{t}.Indep.Auto") or [""])[0] for t in ("Pres", "PresCont", "Past", "Fut")]
    autos = [a for a in autos if a]
    if autos:
        bits.append("autonomous " + ", ".join(autos))
    return "; ".join(bits)


# -------------------------------------------------------------------- build ----

_PAREN = re.compile(r"\([^()]*\)")
_ARTICLE = re.compile(r"^(?:a|an|the) ")
_TO = re.compile(r"^to ")
_TOKEN = re.compile(r"[A-Za-zÁÉÍÓÚáéíóú][\w'’-]*")
_SKIP_FORM = re.compile(r"^(?:-|no-table-tags|l-self|ga-mut|conjugation-\d|declension-\d)$")
_SKIP_TAGS = {"table-tags", "inflection-template"}
_RARE = {"archaic", "obsolete", "dated", "literary", "dialectal", "nonstandard", "rare"}
_POS = {"adj": "adjective", "prep": "preposition", "noun": "noun", "verb": "verb"}
_MUTATED = re.compile(r"^(eclipsed|lenited|h-prothesized|t-prothesized) form of ", re.I)
_WORDISH = re.compile(r"^[A-Za-zÁÉÍÓÚáéíóú][\w'’-]*(?: [\w'’-]+){0,3}$")


def _is_word(text) -> bool:
    """A Wiktionary "form of" target that is a word, not a note ("in some dialects")."""
    return bool(text) and bool(_WORDISH.match(text)) and not re.search(
        r"\b(?:and|or|some|dialects?|also|see)\b", text)
_BUNAMO_KINDS = {"noun", "adjective", "verb", "preposition", "possessive", "nounPhrase"}


def _gloss_key(gloss: str) -> str:
    g = gloss.lower()
    while _PAREN.search(g):
        g = _PAREN.sub("", g)
    g = re.sub(r"\s+", " ", g.strip(" ,;.:"))
    return _ARTICLE.sub("", g)


def demutations(word: str) -> dict[str, str]:
    """The word without its mutation, each reading named — mhadra → {madra: "lenited"},
    bhfear → {fear: "eclipsed"}, n-úll → úll, húlla → úlla, tsráid → sráid, d'ith → ith;
    the word itself first, named ""."""
    w = word.lower().strip("'’-")
    out = {w: ""}
    for sep in ("'", "’"):
        if sep in w and len(w.split(sep, 1)[1]) > 1:
            head, rest = w.split(sep, 1)
            out.setdefault(rest, "with d', the past tense mark" if head == "d" else
                           f"after {head}{sep}")
    for v in list(out):
        if len(v) > 2 and v[0] in LENITES and v[1] == "h":
            out.setdefault(v[0] + v[2:], "lenited")
        if v.startswith(("n-", "t-", "h-")) and len(v) > 2:
            out.setdefault(v[2:], {"n": "eclipsed", "t": "with t- (after the article)",
                                   "h": "with h- prefixed"}[v[0]])
        elif v[:1] in "hn" and len(v) > 2 and v[1] in VOWELS:
            out.setdefault(v[1:], "with h- prefixed" if v[0] == "h" else "eclipsed")
        if v.startswith("ts") and len(v) > 2:
            out.setdefault(v[1:], "with t- (after the article)")
        for mark, plain in (("mb", "b"), ("gc", "c"), ("nd", "d"), ("bhf", "f"), ("ng", "g"),
                            ("bp", "p"), ("dt", "t")):
            if v.startswith(mark) and len(v) > len(mark) + 1:
                out.setdefault(plain + v[len(mark):], "eclipsed")
    return {k: v for k, v in out.items() if len(k) > 1}


def demutate(word: str) -> set[str]:
    return set(demutations(word))


def tokens(text: str) -> set[str]:
    out: set[str] = set()
    for t in _TOKEN.findall(text):
        out |= demutate(t)
    return out


def _build_bunamo(con: sqlite3.Connection, raw: bytes) -> int:
    n = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        for info in zf.infolist():
            parts = info.filename.split("/")
            if len(parts) < 3 or parts[-2] not in _BUNAMO_KINDS or not parts[-1].endswith(".xml"):
                continue
            data = zf.read(info)
            if data.startswith(b"\xef\xbb\xbf"):
                data = data[3:]
            try:
                el = ET.fromstring(data)
            except ET.ParseError:
                continue
            kind = parts[-2]
            lemma = el.get("default") or ""
            if not lemma:
                continue
            forms: dict[str, list[str]] = {}
            gender = ""
            for child in el:
                form = child.get("default") or ""
                if not form:
                    continue
                if child.tag == "tenseForm":
                    label = f"{child.get('tense')}.{child.get('dependency')}.{child.get('person')}"
                elif child.tag == "moodForm":
                    label = f"{child.get('mood')}.{child.get('person')}"
                else:
                    label = child.tag
                forms.setdefault(label, []).append(form)
                if child.tag == "sgNom" and child.get("gender"):
                    gender = child.get("gender") or ""
            strength = next((c.get("strength") for c in el
                             if c.tag == "plGen" and c.get("strength")), "")
            attrs = {k: v for k, v in el.attrib.items() if k not in ("default", "declension")}
            if strength:
                attrs["strength"] = strength
            cur = con.execute("INSERT INTO lemmas (lemma, pos, gender, declension, forms, attrs) "
                              "VALUES (?, ?, ?, ?, ?, ?)",
                              (lemma, kind, gender, el.get("declension") or "",
                               json.dumps(forms, ensure_ascii=False),
                               json.dumps(attrs, ensure_ascii=False)))
            lid = cur.lastrowid
            rows = {(lemma.lower(), "b", lid, lemma, kind)}
            for label, fs in forms.items():
                for f in fs:
                    rows.add((f.lower(), "b", lid, lemma, label))
            con.executemany("INSERT INTO forms VALUES (?, ?, ?, ?, ?)", rows)
            n += 1
    return n


def _build_wiktionary(con: sqlite3.Connection, raw: bytes) -> int:
    n = 0
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("lang_code") != "ga" or not d.get("word"):
            continue
        word, pos = d["word"], d.get("pos") or ""
        senses, form_of = [], set()
        for s in d.get("senses") or []:
            tags = s.get("tags") or []
            if "form-of" in tags or s.get("form_of"):
                for fo in s.get("form_of") or []:
                    if _is_word(fo.get("word")):
                        form_of.add((fo["word"], " ".join(t for t in tags if t != "form-of")
                                     or "a form"))
                continue
            mutated = _MUTATED.match((s.get("glosses") or [""])[0])
            if mutated and s.get("alt_of"):          # "eclipsed form of fuil": a form
                for ao in s["alt_of"]:
                    if _is_word(ao.get("word")):
                        form_of.add((ao["word"], mutated.group(1) + " form"))
                continue
            glosses = [g for g in (s.get("glosses") or []) if g]
            if not glosses:
                continue
            examples = [[e["text"], e.get("english") or e.get("translation") or ""]
                        for e in (s.get("examples") or []) if e.get("text")]
            senses.append({"glosses": glosses[:4], "tags": [t for t in tags if t in
                           _RARE | {"masculine", "feminine", "transitive", "intransitive",
                                    "alternative", "alt-of", "Munster", "Ulster", "Connacht"}],
                           "examples": examples[:3]})
        rows = {(word.lower(), "f", 0, base, label or "a form") for base, label in form_of}
        if not senses:
            if rows:
                con.executemany("INSERT INTO forms VALUES (?, ?, ?, ?, ?)", rows)
            continue
        gender = ""
        for h in d.get("head_templates") or []:
            g = (h.get("args") or {}).get("g") or ((h.get("args") or {}).get("1")
                                                   if h.get("name") == "ga-noun" else "")
            if g in ("m", "f", "m-p", "f-p"):
                gender = {"m": "masc", "f": "fem", "m-p": "masc", "f-p": "fem"}[g]
        if not gender:
            for s in senses:
                if "masculine" in s["tags"]:
                    gender = "masc"
                elif "feminine" in s["tags"]:
                    gender = "fem"
        key_forms, all_forms = [], set()
        for f in d.get("forms") or []:
            form, tags = f.get("form") or "", [t for t in (f.get("tags") or [])]
            if not form or _SKIP_FORM.match(form) or set(tags) & _SKIP_TAGS:
                continue
            all_forms.add(form)
            if not f.get("source") and len(key_forms) < 8:
                key_forms.append([form, " ".join(t for t in tags
                                                 if t != "error-unrecognized-form")])
        ipa = [[s["ipa"], " ".join(s.get("tags") or [])] for s in (d.get("sounds") or [])
               if s.get("ipa")]
        ipa.sort(key=lambda x: (0 if "Munster" in x[1] or "Cork" in x[1] or "Kerry" in x[1]
                                else 1 if not x[1] else 2))
        ety = (d.get("etymology_text") or "").split("\n")[-1].strip()[:240]
        cur = con.execute("INSERT INTO entries (word, pos, gender, senses, forms, ipa, etymology)"
                          " VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (word, pos, gender, json.dumps(senses, ensure_ascii=False),
                           json.dumps(key_forms, ensure_ascii=False),
                           json.dumps(ipa[:4], ensure_ascii=False), ety))
        eid = cur.lastrowid
        rows.add((word.lower(), "w", eid, word, pos))
        for form in list(all_forms)[:80]:
            rows.add((form.lower(), "w", eid, word, "a form"))
        con.executemany("INSERT INTO forms VALUES (?, ?, ?, ?, ?)", rows)
        keys: dict[str, int] = {}
        for si, s in enumerate(senses[:3]):
            rare = bool(set(s["tags"]) & _RARE) or "alt-of" in s["tags"]
            for gi, g in enumerate(s["glosses"]):
                k = _gloss_key(g)
                if not k or len(k) > 60:
                    continue
                prime = (1 if si == 0 and gi == 0 else 2 if si == 0 else 3) + 3 * rare
                keys.setdefault(k, prime)
                if _TO.match(k):
                    keys.setdefault(_TO.sub("", k), prime + 1)
        con.executemany("INSERT INTO glosses VALUES (?, ?, ?)",
                        [(k, eid, p) for k, p in keys.items()])
        for s in senses:
            for ga, en in s["examples"]:
                if en:
                    _add_example(con, ga, en, "wiktionary")
        n += 1
    return n


def _add_example(con: sqlite3.Connection, ga: str, en: str, source: str) -> None:
    cur = con.execute("INSERT INTO examples (ga, en, source) VALUES (?, ?, ?)",
                      (ga.strip(), en.strip(), source))
    con.executemany("INSERT INTO example_words VALUES (?, ?)",
                    [(t, cur.lastrowid) for t in tokens(ga)])


def _build_tatoeba(con: sqlite3.Connection, sentences: bytes, links: bytes, english: bytes) -> int:
    irish: dict[str, str] = {}
    for line in bz2.decompress(sentences).decode("utf-8", errors="replace").splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and parts[1] == "gle":
            irish[parts[0]] = parts[2]
    pairs: dict[str, str] = {}
    for line in bz2.decompress(links).decode("utf-8", errors="replace").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0] in irish and parts[0] not in pairs:
            pairs[parts[0]] = parts[1]
    wanted = set(pairs.values())
    found: dict[str, str] = {}
    with bz2.open(io.BytesIO(english), "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            sid, _, rest = line.partition("\t")
            if sid in wanted:
                found[sid] = rest.partition("\t")[2].rstrip("\n")
    n = 0
    for ga_id, en_id in pairs.items():
        en = found.get(en_id)
        if en:
            _add_example(con, irish[ga_id], en, "tatoeba")
            n += 1
    return n


SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE lemmas (id INTEGER PRIMARY KEY, lemma TEXT, pos TEXT, gender TEXT,
                     declension TEXT, forms TEXT, attrs TEXT);
CREATE TABLE entries (id INTEGER PRIMARY KEY, word TEXT, pos TEXT, gender TEXT, senses TEXT,
                      forms TEXT, ipa TEXT, etymology TEXT);
CREATE TABLE forms (key TEXT, kind TEXT, ref INTEGER, word TEXT, label TEXT);
CREATE TABLE glosses (gloss TEXT, id INTEGER, prime INTEGER);
CREATE TABLE examples (id INTEGER PRIMARY KEY, ga TEXT, en TEXT, source TEXT);
CREATE TABLE example_words (word TEXT, id INTEGER);
"""
INDEXES = """
CREATE INDEX lemmas_lemma ON lemmas (lemma);
CREATE INDEX entries_word ON entries (word);
CREATE INDEX forms_key ON forms (key);
CREATE INDEX glosses_gloss ON glosses (gloss);
CREATE INDEX example_words_word ON example_words (word);
"""

FILES = (("bunamo", ((SOURCE_FORMS, "zip"),), _build_bunamo),
         ("wiktionary", ((SOURCE_WORDS, "irish"),), _build_wiktionary),
         ("tatoeba", ((SOURCE_EXAMPLES, "sentences"), (SOURCE_EXAMPLES, "links"),
                      (SOURCE_EXAMPLES, "english")), _build_tatoeba))


def build(path: Path, fetch: Callable[[str, str], bytes],
          log: Callable[[str], None] = lambda m: None, when: float | None = None) -> dict:
    """Download the files through `fetch(source, endpoint)` and write the database
    beside `path`, then move it into place. Returns the counts."""
    tmp = path.with_suffix(".db.tmp")
    tmp.unlink(missing_ok=True)
    counts: dict[str, int] = {}
    started = time.monotonic()
    con = sqlite3.connect(tmp)
    try:
        con.executescript(SCHEMA)
        for name, files, builder in FILES:
            raws = [fetch(source, endpoint) for source, endpoint in files]
            counts[name] = builder(con, *raws)
            log(f"gaeilge: {name} — {counts[name]:,} entries")
            con.commit()
        con.executescript(INDEXES)
        con.execute("INSERT INTO meta VALUES ('built', ?)", (str(when or time.time()),))
        con.execute("INSERT INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
        con.execute("INSERT INTO meta VALUES ('counts', ?)", (json.dumps(counts),))
        con.commit()
    finally:
        con.close()
    os.replace(tmp, path)
    log(f"gaeilge: dictionaries built in {time.monotonic() - started:.0f} s — "
        + ", ".join(f"{v:,} {k}" for k, v in counts.items()))
    return counts


# ------------------------------------------------------------------- the desk ----

class Desk:
    """The dictionaries on disk: built, refreshed weekly at night, looked up."""

    def __init__(self, ext=None, path: Path | None = None, log: Callable[[str], None] | None = None,
                 clock: Callable[[], float] = time.time,
                 fetch: Callable[[str, str], bytes] | None = None):
        self._ext, self.path = ext, path or DB
        self._log, self._clock = log or (lambda m: None), clock
        self._fetch = fetch or self._download
        self.building = False

    # -- the files -------------------------------------------------------------------
    def _download(self, source: str, endpoint: str) -> bytes:
        if self._ext is None:
            raise RuntimeError("no external client")
        return self._ext.get_bytes(source, endpoint, max_bytes=DOWNLOAD_MAX)

    def ready(self) -> bool:
        return self.path.exists() and self.built_at() > 0 and self._meta("schema") == SCHEMA_VERSION

    def _meta(self, key: str) -> str:
        rows = self._q("SELECT value FROM meta WHERE key=?", key)
        return rows[0][0] if rows else ""

    def built_at(self) -> float:
        try:
            return float(self._meta("built") or 0)
        except ValueError:
            return 0.0

    def counts(self) -> dict:
        try:
            return json.loads(self._meta("counts") or "{}")
        except ValueError:
            return {}

    def build(self) -> dict:
        self.building = True
        try:
            return build(self.path, self._fetch, self._log, self._clock())
        finally:
            self.building = False

    def due(self, now: float | None = None) -> bool:
        now = self._clock() if now is None else now
        if not self.ready():
            return True
        return now - self.built_at() > REFRESH_S and datetime.fromtimestamp(now).hour in NIGHT

    async def run(self) -> None:
        """Build at first start (nothing there yet); then rebuild weekly, at night."""
        while True:
            if self.due():
                try:
                    await asyncio.to_thread(self.build)
                except Exception as exc:  # stays usable with the old copy
                    self._log(f"gaeilge: build failed ({exc}); "
                              + ("the old dictionaries stay" if self.ready() else "no dictionary"))
                    await asyncio.sleep(6 * 3600)
                    continue
            await asyncio.sleep(CHECK_S)

    def _q(self, sql: str, *params) -> list[tuple]:
        if not self.path.exists():
            return []
        try:
            with sqlite3.connect(f"file:{self.path}?mode=ro", uri=True) as con:
                return con.execute(sql, params).fetchall()
        except sqlite3.Error:
            return []

    # -- lookups ---------------------------------------------------------------------
    def lemmas(self, word: str, pos: str | None = None) -> list[dict]:
        """BuNaMo's entries headed `word` (any part of speech, or `pos`)."""
        rows = self._q("SELECT id, lemma, pos, gender, declension, forms, attrs FROM lemmas "
                       "WHERE lemma=? ORDER BY id", word.strip())
        out = [{"id": r[0], "lemma": r[1], "pos": r[2], "gender": r[3], "declension": r[4],
                "forms": json.loads(r[5]), "attrs": json.loads(r[6])} for r in rows]
        return [x for x in out if pos is None or x["pos"] == pos]

    def entries(self, word: str, pos: str | None = None) -> list[dict]:
        """Wiktionary's entries headed `word`."""
        rows = self._q("SELECT id, word, pos, gender, senses, forms, ipa, etymology FROM entries "
                       "WHERE word=? ORDER BY id", word.strip())
        out = [self._entry(r) for r in rows]
        return [x for x in out if pos is None or x["pos"] == pos]

    @staticmethod
    def _entry(r: tuple) -> dict:
        return {"id": r[0], "word": r[1], "pos": r[2], "gender": r[3], "senses": json.loads(r[4]),
                "forms": json.loads(r[5]), "ipa": json.loads(r[6]), "etymology": r[7]}

    def headwords(self, text: str) -> list[tuple[str, str]]:
        """[(headword, how)] for a word as written — a headword itself ("madra", "madra"),
        or a form of one ("madraí", "plNom"; "mná", "sgGen"; "bhfuil", "a form")."""
        variants = demutations(text.strip())
        if not variants:
            return []
        marks = ",".join("?" * len(variants))
        rows = self._q(f"SELECT key, word, label, kind FROM forms WHERE key IN ({marks})",
                       *variants)
        exact = text.strip().lower()
        _RANK = {"b": 0, "w": 1, "f": 2}
        # per word, the labels by (kind, key): BuNaMo's labels before Wiktionary's, the
        # word as written before one reached by undoing a mutation
        found: dict[str, dict[tuple[str, str], set[str]]] = {}
        for key, word, label, kind in rows:
            found.setdefault(word, {}).setdefault((kind, key), set()).add(label)
        heads = []
        for word, by in found.items():
            (kind, key), labels = min(by.items(), key=lambda kv: (_RANK[kv[0][0]],
                                                                  kv[0][1] != exact))
            mutation = variants.get(key, "")
            if mutation and kind == "b":             # a lenited verb: its past forms; an
                kept = {lab for lab in labels if (     # eclipsed one: its dependent forms
                    mutation.startswith(("lenited", "with d'")) and ".Indep." in lab
                    and lab.split(".")[0] in ("Past", "PastCont", "Cond"))
                    or (mutation == "eclipsed" and ".Dep." in lab)}
                labels = kept or labels
            self_ = word.lower() == key and not mutation
            heads.append((word, "self" if self_ else forms_words(labels), kind, mutation,
                          key == exact or (kind == "b" and not mutation)))
        # as written first, then BuNaMo's words, then Wiktionary's; a word reached only
        # by undoing a mutation stays only when nothing of BuNaMo's is spelt as written
        heads.sort(key=lambda h: (not h[4], h[1] != "self", _RANK[h[2]], h[0]))
        if any(h[4] and h[2] == "b" and not h[3] for h in heads):
            heads = [h for h in heads if not h[3]]
        return [(w, how, kind, mutation) for w, how, kind, mutation, _ in heads[:4]]

    def is_english(self, text: str) -> bool:
        """An English word the dictionaries gloss something as ("bean", "ban") — so a
        bare "the plural of bean" is not taken for Irish."""
        return bool(self._q("SELECT 1 FROM glosses WHERE gloss=? LIMIT 1", _gloss_key(text)))

    def known(self, text: str) -> bool:
        return any(not m for _, _, _, m in self.headwords(text))

    def words_for(self, english: str, limit: int = 3) -> list[dict]:
        """Wiktionary entries glossed `english` ("dog" → madra, gadhar …): those that
        mainly mean it first, then those in BuNaMo (the Standard knows them), then the
        ones the example sentences use more."""
        key = _gloss_key(english)
        if not key:
            return []
        rows = self._q("SELECT DISTINCT e.id, e.word, e.pos, e.gender, e.senses, e.forms, e.ipa, "
                       "e.etymology, g.prime FROM glosses g JOIN entries e ON e.id=g.id "
                       "WHERE g.gloss=? ORDER BY g.prime LIMIT 24", key)
        if not rows:
            return []
        standard = {r[1] for r in rows if self.lemmas(r[1])}
        ranked = sorted(rows, key=lambda r: (r[8], r[1] not in standard, -self.uses(r[1]),
                                             r[2] not in ("noun", "verb", "adj"), -len(r[5])))
        return [self._entry(r[:8]) for r in ranked[:limit]]

    def uses(self, word: str) -> int:
        rows = self._q("SELECT COUNT(DISTINCT id) FROM example_words WHERE word=?", word.lower())
        return rows[0][0] if rows else 0

    def random_noun(self) -> dict | None:
        """For a quiz (trivia.py): a noun the Standard knows (in BuNaMo) whose main
        meaning is one plain English word that leads back to it — the dictionaries' first
        word for that gloss, so the question is fair. With "english" set."""
        rows = self._q("SELECT e.id, g.gloss FROM entries e JOIN glosses g ON g.id=e.id WHERE "
                       "e.pos='noun' AND g.prime=1 AND g.gloss NOT LIKE '% %' AND "
                       "length(g.gloss) >= 3 AND EXISTS (SELECT 1 FROM lemmas l WHERE "
                       "l.lemma=e.word AND l.pos='noun') ORDER BY RANDOM() LIMIT 24")
        fair = []
        for eid, gloss in rows:
            top = self.words_for(gloss, 1)
            if top and top[0]["id"] == eid:
                fair.append({**top[0], "english": gloss})
                if self.uses(top[0]["word"]) >= 1:        # an everyday word, not gramafón
                    return fair[-1]
        return fair[0] if fair else None

    def variant_of(self, said: str, word: str) -> bool:
        """`said` is `word`, a form of it, or a word the dictionaries call a form of it —
        tigh for teach ("alternative form of teach"), marked wrong once."""
        s = said.strip().strip(".!?,\"'").lower()
        if not s:
            return False
        if s == word.lower() or s in self.all_forms(word):
            return True
        return any(re.search(rf"\bform of {re.escape(word)}\b", g, re.I)
                   for e in self.entries(s) for sense in e["senses"] for g in sense["glosses"])

    def all_forms(self, word: str) -> set[str]:
        """Every form of the word's headwords, lower case — for finding it in sentences."""
        out = {word.lower()}
        for head, *_ in self.headwords(word):
            out.add(head.lower())
            for lem in self.lemmas(head):
                for fs in lem["forms"].values():
                    out.update(f.lower() for f in fs)
            rows = self._q("SELECT key FROM forms WHERE word=? AND kind='w'", head)
            out.update(r[0] for r in rows)
        return {f for f in out if " " not in f}

    def examples(self, word: str, n: int = 2) -> list[tuple[str, str]]:
        forms = sorted(self.all_forms(word))[:200]
        if not forms:
            return []
        marks = ",".join("?" * len(forms))
        rows = self._q(f"SELECT e.ga, e.en, MAX(x.word=?) AS exact FROM example_words x "
                       f"JOIN examples e ON e.id=x.id WHERE x.word IN ({marks}) GROUP BY e.id "
                       f"ORDER BY exact DESC, length(e.ga) LIMIT ?",
                       word.lower(), *forms, n)
        return [(ga, en) for ga, en, _ in rows]

    def example_pair(self, ga: str) -> tuple[str, str] | None:
        ga = ga.strip().rstrip(".!?")
        rows = self._q("SELECT ga, en FROM examples WHERE ga IN (?, ?, ?, ?) LIMIT 1",
                       ga, ga + ".", ga + "?", ga + "!")
        return (rows[0][0], rows[0][1]) if rows else None

    # -- An Gramadóir ----------------------------------------------------------------
    def check(self, text: str) -> list[dict]:
        """An Gramadóir's findings for an Irish text — [] when it finds nothing wrong.
        The one call to the network on a turn; asked for by name only."""
        if self._ext is None:
            raise RuntimeError("no external client")
        src = self._ext.sources.get(SOURCE_CHECK)
        client = (src.meta.get("client") if src else None) or "mowca"
        reply = self._ext.post_form(SOURCE_CHECK, "check",
                                    {"teacs": text, "teanga": "en", "cliant": client})
        data = json.loads(reply)
        if not isinstance(data, list):
            raise ValueError("an answer I couldn't read")
        return [{"text": e.get("errortext", ""), "msg": e.get("msg", ""),
                 "rule": e.get("ruleId", "")} for e in data if isinstance(e, dict)]

    def checks(self) -> bool:
        src = self._ext.sources.get(SOURCE_CHECK) if self._ext is not None else None
        return src is not None and src.enabled

    # -- for irish.py's translator -------------------------------------------------
    def glossary(self, asked: str) -> str:
        """A note for the translator: the dictionary's Irish for an English word or short
        phrase — "" when there is none or it is not a word ("I live in Cork")."""
        if not self.ready() or len(asked.split()) > 3 or not re.search(r"[a-z]", asked, re.I):
            return ""
        entries = self.words_for(asked, 3)
        if not entries:
            return ""
        words = []
        for e in entries:
            tag = e["pos"].replace("adj", "adjective").replace("prep", "preposition")
            if e["gender"]:
                tag += ", " + ("masculine" if e["gender"] == "masc" else "feminine")
            words.append(f"{e['word']} ({tag})")
        return (f" The dictionary (Wiktionary; Foras na Gaeilge's BuNaMo) gives for "
                f"\"{asked}\": {', '.join(words)} — use the first unless the sense needs "
                "another.")


# ------------------------------------------------------------- words for notes ----

LABELS = {"sgNom": "nominative singular", "sgGen": "genitive singular",
          "sgVoc": "vocative singular", "plNom": "nominative plural",
          "plGen": "genitive plural", "plVoc": "vocative plural",
          "sgGenMasc": "genitive singular masculine", "sgGenFem": "genitive singular feminine",
          "sgVocMasc": "vocative singular masculine", "sgVocFem": "vocative singular feminine",
          "graded": "comparative and superlative (níos / is)", "abstractNoun": "abstract noun",
          "verbalNoun": "verbal noun", "verbalAdjective": "verbal adjective (past participle)",
          "sg1": "with me", "sg2": "with you", "sg3Masc": "with him", "sg3Fem": "with her",
          "pl1": "with us", "pl2": "with you (plural)", "pl3": "with them",
          "full": "the possessive",
          "sgNomArt": "nominative singular with the article", "sgGenArt": "genitive singular "
          "with the article", "plNomArt": "nominative plural with the article",
          "plGenArt": "genitive plural with the article"}
_DECL = {"1": "1st declension", "2": "2nd declension", "3": "3rd declension",
         "4": "4th declension", "5": "5th declension"}


_POS_LABELS = {"noun", "adjective", "verb", "preposition", "possessive", "nounPhrase", "adj",
               "prep", "pron", "adv", "name", "phrase", "intj", "conj", "num", "det", "particle",
               "prefix", "suffix", "proverb", "prep_phrase", "character", "contraction",
               "article", "interfix"}


def forms_words(labels: set[str]) -> str:
    """What a word is to its headword, from the labels of the forms it matched: "the
    nominative plural and the genitive plural", "the past tense, with a pronoun — the
    dependent form, after ní, an, go, nach", "the word itself"."""
    tense: dict[tuple[str, str], set[str]] = {}
    out: list[str] = []
    order = list(LABELS)
    for label in sorted(labels, key=lambda lab: (order.index(lab) if lab in LABELS else 99, lab)):
        if label in _POS_LABELS:
            continue
        parts = label.split(".")
        if len(parts) == 3 and parts[0] in TENSES:
            tense.setdefault((parts[0], parts[2]), set()).add(parts[1])
        elif len(parts) == 2 and parts[0] in MOODS:
            out.append(f"the {MOODS[parts[0]]}, {PERSONS.get(parts[1], 'with a pronoun')}")
        elif label in LABELS:
            out.append("the " + LABELS[label])
        elif label.startswith(("a ", "an ", "the ")):
            out.append(label)
        else:
            out.append("the " + label)
    for (t, person), deps in tense.items():
        text = f"the {TENSES[t]} tense, {PERSONS.get(person, 'with a pronoun')}"
        if deps == {"Dep"}:
            text += " — the dependent form, after ní, an, go, nach"
        out.append(text)
    out = list(dict.fromkeys(out))
    return " and ".join(out[:3]) if out else "the word itself"


def gender_words(gender: str) -> str:
    return {"masc": "masculine", "fem": "feminine"}.get(gender, "")


def meaning_words(entry: dict | None, n: int = 2) -> str:
    """"dog; hound" from Wiktionary's first senses."""
    if not entry:
        return ""
    bits = []
    for s in entry["senses"][:n]:
        g = "; ".join(s["glosses"][:3])
        tags = [t for t in s["tags"] if t in _RARE or t in ("Munster", "Ulster", "Connacht")]
        bits.append(g + (f" ({', '.join(tags)})" if tags else ""))
    return " | ".join(bits)


def ipa_words(entry: dict | None) -> str:
    if not entry or not entry["ipa"]:
        return ""
    ipa, tags = entry["ipa"][0]
    return f"pronounced {ipa}" + (f" ({tags})" if tags else "")


def noun_words(noun: dict) -> str:
    f = noun["forms"]
    bits = []
    kind = ", ".join(x for x in (gender_words(noun["gender"]),
                                 _DECL.get(noun["declension"], "")) if x)
    if noun["attrs"].get("isProper") == "1":
        kind = ("proper noun, " + kind) if kind else "proper noun"
    if kind:
        bits.append(f"[{kind}]")
    if f.get("sgGen"):
        bits.append("genitive singular " + " / ".join(f["sgGen"][:2]))
    if f.get("plNom"):
        bits.append("plural " + " / ".join(f["plNom"][:2]))
    if f.get("plGen"):
        bits.append("genitive plural " + " / ".join(f["plGen"][:2])
                    + (" (weak plural)" if noun["attrs"].get("strength") == "weak" else ""))
    if f.get("sgVoc"):
        bits.append("vocative " + f["sgVoc"][0])
    if noun["attrs"].get("isProper") == "1":
        return "; ".join(bits)
    art = articled(noun)
    arts = [f"{art['sgNom']}", f"{art['sgGen']} (of the)"]
    if "plNom" in art:
        arts.append(art["plNom"])
    if "plGen" in art:
        arts.append(f"{art['plGen']} (of the)")
    bits.append("with the article: " + ", ".join(arts))
    return "; ".join(bits)


def adjective_words(adj: dict) -> str:
    f = adj["forms"]
    decl = f", {_DECL[adj['declension']]}" if adj["declension"] in _DECL else ""
    bits = [f"[adjective{decl}]"]
    nom = (f.get("sgNom") or [adj["lemma"]])[0]
    bits.append(f"after a feminine noun {lenite(nom)}")
    if f.get("sgGenMasc"):
        bits.append("genitive masculine " + f["sgGenMasc"][0])
    if f.get("sgGenFem"):
        bits.append("genitive feminine " + f["sgGenFem"][0])
    if f.get("plNom"):
        bits.append("plural " + f["plNom"][0])
    if f.get("graded"):
        g = f["graded"][0]
        bits.append(f"comparative níos {g}, superlative is {g}")
    if f.get("abstractNoun"):
        bits.append("abstract noun " + f["abstractNoun"][0])
    return "; ".join(bits)


def preposition_words(prep: dict) -> str:
    f = prep["forms"]
    order = ("sg1", "sg2", "sg3Masc", "sg3Fem", "pl1", "pl2", "pl3")
    return "[preposition] with the pronouns: " + ", ".join(
        f"{f[k][0]} ({LABELS[k]})" for k in order if f.get(k))


def lemma_words(lemma: dict, entry: dict | None, full: bool = True) -> str:
    """One lemma's line: "madra — dog [noun, masculine, 4th declension]; genitive
    singular madra; plural madraí; …; pronounced /…/ (Munster)"."""
    head = lemma["lemma"]
    meaning = meaning_words(entry)
    text = head + (f" — {meaning}" if meaning else "")
    if lemma["pos"] == "noun":
        text += " " + noun_words(lemma)
    elif lemma["pos"] == "adjective":
        text += " " + adjective_words(lemma)
    elif lemma["pos"] == "verb":
        text += " [verb] " + (verb_summary(lemma) if full else
                              "verbal noun " + (lemma["forms"].get("verbalNoun") or ["?"])[0])
    elif lemma["pos"] == "preposition":
        text += " " + preposition_words(lemma)
    elif lemma["pos"] == "nounPhrase":
        f = lemma["forms"]
        text += " [noun phrase] " + "; ".join(f"the {LABELS[k]} {v[0]}" for k, v in f.items()
                                               if k in LABELS)
    elif lemma["pos"] == "possessive":
        text += " [possessive]"
    said = ipa_words(entry)
    if said:
        text += "; " + said
    return text


def entry_words(entry: dict) -> str:
    """A Wiktionary-only word (no BuNaMo entry): meaning, part of speech, its listed
    forms, pronunciation."""
    tag = _POS.get(entry["pos"], entry["pos"])
    if entry["gender"]:
        tag += ", " + gender_words(entry["gender"])
    text = f"{entry['word']} — {meaning_words(entry)} [{tag}]"
    forms = [f"{tags} {form}" for form, tags in entry["forms"] if tags and form != "-"]
    if forms:
        text += "; " + ", ".join(forms[:5])
    said = ipa_words(entry)
    if said:
        text += "; " + said
    return text


def describe(desk: Desk, word: str, full: bool = True, prefer: str = "") -> tuple[str, list[dict]]:
    """Everything the dictionaries say about a word as written: (the facts, the BuNaMo
    lemmas found) — "madraí is the nominative plural and the genitive plural of madra.
    madra — dog [masculine, 4th declension]; …". `prefer`: the part of speech asked about
    (a verb when conjugating: bí the verb before bí the resin)."""
    word = word.strip()
    heads = desk.headwords(word)
    if not heads:
        return "", []
    picked = [h for h in heads if h[2] == "b" or h[1] == "self"] or heads[:1]
    facts: list[str] = []
    lemmas_found: list[dict] = []
    for head, how, _kind, mutation in picked[:2]:
        if mutation and how == "the word itself":
            facts.append(f"{word} is {head} {mutation}")
        elif mutation:
            facts.append(f"{word} is {how} of {head}, {mutation}")
        elif how != "self":
            facts.append(f"{word} is {how} of {head}")
        want = prefer or ("verb" if re.search(r"tense|imperative|subjunctive", how) else
                          "noun" if re.search(r"singular|plural", how) else "")
        lemmas = sorted(desk.lemmas(head), key=lambda x: x["pos"] != want)
        entries = sorted(desk.entries(head), key=lambda x: _POS.get(x["pos"], x["pos"]) != want)
        if lemmas:
            for lem in lemmas[:2]:
                pos_w = {"adjective": "adj", "preposition": "prep"}.get(lem["pos"], lem["pos"])
                entry = next((e for e in entries if e["pos"] == pos_w),
                             entries[0] if entries else None)
                facts.append(lemma_words(lem, entry, full))
                lemmas_found.append(lem)
        else:
            for entry in entries[:2]:
                facts.append(entry_words(entry))
    return ". ".join(f for f in facts if f), lemmas_found


def examples_words(pairs: list[tuple[str, str]]) -> str:
    return " ".join(f"Example: {ga} — {en}" for ga, en in pairs)


_SMALL = {"a", "an", "na", "is", "go", "ar", "ag", "i", "le", "do", "de", "mo", "ó", "agus",
          "ní", "tá", "sé", "sí", "mé", "tú", "é", "í"}


def phrase_words(desk: Desk, phrase: str) -> str:
    """A phrase word by word — "go raibh maith agat": go, raibh (a form of bí), maith,
    agat (ag, with you) — and the whole when an example sentence is exactly it."""
    facts = []
    pair = desk.example_pair(phrase)
    if pair:
        facts.append(f'"{pair[0]}" means: {pair[1]}')
    for token in _TOKEN.findall(phrase)[:6]:
        if token.lower() in _SMALL:
            continue
        text, _ = describe(desk, token, full=False)
        if text:
            facts.append(text[:300])
    return ". ".join(facts)


# --------------------------------------------------------------------- asking ----

_IRISH = re.compile(r"\b(?:irish|gaelic|gaeilge|as gaeilge|gaelige)\b", re.I)
_PLURAL = re.compile(r"\bplurals?\b", re.I)
_GENITIVE = re.compile(r"\bgenitives?\b|\bginideach\b|\bpossessive form\b", re.I)
_GENDER = re.compile(r"\bgenders?\b|\bmasculine\b|\bfeminine\b", re.I)
_DECLENSION = re.compile(r"\bdeclensions?\b|\bdeclined?\b", re.I)
_ARTICLE_ASK = re.compile(r"\b(?:with|and|after|take) the (?:definite )?article\b|"
                          r"\bdefinite article\b", re.I)
_TENSE = re.compile(r"\b(?P<t>past habitual|habitual|imperfect|past|present|future|conditional|"
                    r"imperative|subjunctive)\b(?:\s+tense)?", re.I)
_CONJUGATE = re.compile(r"\bconjugat\w*|\btenses?\b|\bverbal noun\b|\bverbal adjective\b|"
                        r"\bpast participle\b|\bverb forms?\b", re.I)
_MEAN = re.compile(r"\b(?:mean|means|meaning|stand for|stands for|translat\w*)\b", re.I)
_EXAMPLE = re.compile(r"\b(?:examples?|sentences?|in a sentence|usage|use (?:it|this|that))\b",
                      re.I)
_POS_ASK = re.compile(r"\b(?:a noun|a verb|an adjective|a preposition|part of speech|what kind of "
                      r"word|what sort of word)\b", re.I)
_CHECK = re.compile(r"\b(?:correct|right|proper|good|grammatical(?:ly)?|valid)\s+irish\b|"
                    r"\bcheck (?:my|this|that|the|the following|its)?\s*"
                    r"(?:irish|grammar|sentence)\b|"
                    r"\bgrammar\b|\bmistakes?\b|\bgrammatically\b|"
                    r"\bis (?:this|that|it) (?:correct|right|grammatical|good irish)\b", re.I)
_QUOTED = re.compile(r"[\"“”«»]([^\"“”«»]{1,120})[\"“”«»]|(?<!\w)[‘']([^'‘’]{1,120})[’'](?!\w)")
_DOES_MEAN = re.compile(r"\bwhat (?:does|do)\s+(?P<w>.+?)\s+mean\b", re.I)
_CONJ_OF = re.compile(r"\bconjugat\w*\s+(?:the verb\s+)?(?P<w>[^\s?.!,]+)", re.I)
_WORD = re.compile(r"\b(?:the\s+)?(?:word|noun|verb|adjective|preposition)\s+"
                  r"(?!(?:for|of|in|is|that|means?|meaning|which|and|or)\b)(?P<w>[^\s?.!,]+)", re.I)
_WITH = re.compile(r"\b(?:with|using|containing)\s+(?:the\s+(?:word|verb|noun)\s+)?"
                   r"(?P<w>[^\s?.!,]+)", re.I)
_GENDER_OF = re.compile(r"\bgender (?:is|of|does|has)\s+(?:the\s+(?:word|noun)\s+)?"
                        r"(?P<w>[^\s?.!,]+)", re.I)
_OF = re.compile(r"\b(?:of|for)\s+(?:the\s+(?:word|noun|verb|adjective)\s+)?(?P<w>[^\s?.!,]+"
                 r"(?:\s+[^\s?.!,]+){0,2}?)\s*(?:in (?:irish|gaelic)|as gaeilge)?\s*[?.!]*$", re.I)
_IS = re.compile(r"\bis\s+(?P<w>[^\s?.!,]+)\s+(?:masculine|feminine|a verb|a noun|an adjective|"
                 r"plural|singular|first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th)\b", re.I)
_IT = re.compile(r"\b(?:it|its|that|this|that word|this word|the word|that one)\b", re.I)
_SKIP = re.compile(r"^(?:irish|gaelic|gaeilge|the|a|an|this|that|it|its|word|that word|this word|"
                   r"for|of|in|is|means?|meaning|have|has|do|does|say|sentence|example)$", re.I)
_STOP = {"what", "whats", "what's", "the", "plural", "genitive", "gender", "irish", "gaelic",
         "word", "mean", "means", "meaning", "does", "conjugate", "tense", "past", "present",
         "future",
         "example", "sentence", "with", "for", "and", "that", "this", "how", "you", "say", "its",
         "masculine", "feminine", "noun", "verb", "adjective", "declension", "article", "give",
         "tell", "about", "please", "can", "could", "would", "which", "correct", "right", "good"}

NOTE = ("[Irish, from the dictionaries — BuNaMo (Foras na Gaeilge, the Official Standard's "
        "forms) and Wiktionary — the only facts to use about it; give each Irish form exactly "
        "as written here, with its fadas, and say nothing the note does not say; if it does "
        "not answer what was asked, say the dictionaries do not say: {facts}]")
NOT_FOUND = ('[Irish, from the dictionaries: "{what}" is not in them. Say so in one sentence '
             "and do not offer Irish from memory.]")
CHECKED = ("[An Gramadóir, the Irish grammar checker, on \"{text}\": {result}. Report that in "
           "English, quoting the Irish exactly; do not add corrections of your own.]")
UNCHECKED = ("[An Gramadóir, the Irish grammar checker, could not be reached ({why}); say you "
             "could not check it just now.]")
NO_CHECKER = ("[An Gramadóir, the Irish grammar checker, is switched off, so \"{text}\" cannot be "
              "checked; say so, and do not judge the Irish yourself.]")
SHOWN = ('[Showing on the screen now: "{text}"; do not describe the screen.]')
MARKS = ("[Irish, from the dictionaries", "[An Gramadóir")
_ASPECTS = (_PLURAL, _GENITIVE, _GENDER, _DECLENSION, _ARTICLE_ASK, _CONJUGATE, _MEAN, _EXAMPLE,
            _POS_ASK)


class Talk:
    """What was last spoken of in Irish — "its plural", "that word" refer to this."""

    def __init__(self) -> None:
        self.subject, self.at = "", -1e9

    def remember(self, subject: str, now: float) -> None:
        self.subject, self.at = subject, now

    def recent(self, now: float) -> bool:
        return bool(self.subject) and now - self.at <= RECENT_S


LAST = Talk()


def quoted(said: str) -> str:
    m = _QUOTED.search(said)
    return (m.group(1) or m.group(2) or "").strip() if m else ""


def _clean(word: str) -> str:
    return word.strip(" \"'“”‘’«»,:;.?!").strip()


def subject_of(said: str, recent: str = "") -> str:
    """The word asked about: quoted, "what does X mean", "conjugate X", "the word X",
    "the plural of X" — else what was last spoken of, when the question says "it"."""
    q = quoted(said)
    if q:
        return _clean(q)
    for pattern in (_DOES_MEAN, _CONJ_OF, _WORD, _IS, _GENDER_OF, _OF, _WITH):
        m = pattern.search(said)
        if m:
            w = _clean(m.group("w"))
            w = re.sub(r"\s+in (?:irish|gaelic)$|\s+as gaeilge$", "", w, flags=re.I)
            if w and not _SKIP.match(w):
                return w
    if recent and _IT.search(said):
        return recent
    return ""


def irish_token(desk: Desk, said: str) -> str:
    """A word of the question the dictionaries know, when no pattern names one — "what
    gender has teach got?": a token with a fada, or one BuNaMo knows that is no English
    word of the gloss index; the question's own words (plural, Irish, …) skipped."""
    for token in _TOKEN.findall(said):
        low = token.lower()
        if low in _STOP or len(low) < 3:
            continue
        if re.search(r"[áéíóú]", low) or (desk.known(token) and not desk.is_english(token)):
            return token
    return ""


def tense_of(said: str) -> str:
    m = _TENSE.search(said)
    return _TENSE_WORDS.get(m.group("t").lower(), "") if m else ""


def check_text(said: str) -> str:
    """The Irish to check — quoted, or after a colon, or the sentence itself when it is
    Irish."""
    from mowca.irish import looks_irish

    q = quoted(said)
    if q:
        return q
    if ":" in said:
        after = said.split(":", 1)[1].strip(" ?.!")
        if after:
            return after
    plain = _IRISH.sub("", _CHECK.sub("", said)).strip(" ?.!,")
    plain = re.sub(r"^\W*(?:is|are|does|would)\s+", "", plain, flags=re.I).strip(" ?.!,")
    return plain if looks_irish(plain) else ""


def findings_words(findings: list[dict]) -> str:
    if not findings:
        return "nothing wrong found"
    bits = [f"\"{f['text']}\" — {f['msg']}" for f in findings[:4] if f["text"] or f["msg"]]
    return f"{len(findings)} issue(s): " + "; ".join(bits)


def phrase_note(desk: Desk, phrase: str, show, now: float, talk: Talk) -> str:
    facts = phrase_words(desk, phrase)
    if not facts:
        return NOT_FOUND.format(what=phrase)
    talk.remember(phrase, now)
    shown = ""
    if show is not None:
        show(phrase, f"Irish: {phrase}", "", False, None)
        shown = SHOWN.format(text=phrase)
    return NOTE.format(facts=facts[:1400]) + ("\n" + shown if shown else "")


# A compound's prefix, and what it adds — "how is drochaimsir built?" (it was
# "not in them", looked up with its article, and the Irish rule said it again instead)
PREFIXES = {"droch": "bad", "dea": "good", "sean": "old", "ró": "too, over-",
            "mí": "un-, mis-", "neamh": "non-, un-", "fíor": "true, very", "ard": "high, chief",
            "príomh": "main, chief", "leath": "half", "comh": "co-, equal", "il": "many, multi-",
            "frith": "anti-, counter-", "sár": "excellent, super-", "an": "very (intensive)",
            "fo": "sub-, under-", "do": "hard to, un-", "so": "easy to"}
_IRISH_ARTICLE = re.compile(r"^(?:an|na)\s+(?:t-)?", re.I)


def how_made(said: str) -> bool:
    from mowca.irish import HOW_MADE
    return bool(HOW_MADE.search(said))


def parts_of(desk: Desk, word: str) -> tuple[str, str, str] | None:
    """(the prefix, what it adds, the word it is put before — as a headword) for a
    compound the dictionaries know the second part of; None for no such compound."""
    low = word.lower()
    for prefix in sorted(PREFIXES, key=len, reverse=True):
        rest = low[len(prefix):].lstrip("-")
        if low.startswith(prefix) and len(rest) >= 3:
            heads = desk.headwords(rest)
            if heads:
                return prefix, PREFIXES[prefix], heads[0][0]
    return None


def parts_words(word: str, parts: tuple[str, str, str]) -> str:
    prefix, adds, head = parts
    rest = word.lower()[len(prefix):].lstrip("-")
    mutated = f", written {rest} after it (lenited)" if rest != head.lower() else ""
    return (f"{word} is a compound: the prefix {prefix}- ({adds}) put before {head}{mutated} "
            f"— prefix and word written as one")


def note_for(desk: Desk, said: str, show=None, now: float | None = None,
             talk: Talk | None = None) -> str | None:
    """The dictionaries' note for a question about Irish grammar or words, or None when it
    is not one. With `show` (glyphs.Writer.put) the form asked for goes on the matrix."""
    from mowca.irish import looks_irish

    now = time.monotonic() if now is None else now
    talk = LAST if talk is None else talk
    recent = talk.subject if talk.recent(now) else ""
    aspects = {"plural": bool(_PLURAL.search(said)), "genitive": bool(_GENITIVE.search(said)),
               "gender": bool(_GENDER.search(said)), "declension": bool(_DECLENSION.search(said)),
               "article": bool(_ARTICLE_ASK.search(said)), "tense": tense_of(said),
               "conjugate": bool(_CONJUGATE.search(said)), "mean": bool(_MEAN.search(said)),
               "example": bool(_EXAMPLE.search(said)), "pos": bool(_POS_ASK.search(said)),
               "made": bool(how_made(said))}
    asked = any(aspects.values())
    irish_said = bool(_IRISH.search(said))
    grammar = any(aspects[k] for k in ("genitive", "gender", "declension", "article", "tense",
                                       "conjugate", "pos"))
    other_language = bool(re.search(r"\b(?:english|polish|french|german|japanese|spanish)\b",
                                    said, re.I)) and not irish_said
    subject = subject_of(said, recent) or (irish_token(desk, said) if (irish_said or recent)
                                           and asked else "")
    if not subject and recent and asked:
        subject = recent                    # "what's the plural?" right after madra
    if not subject or other_language:
        return None
    if _IRISH_ARTICLE.match(subject) and desk.headwords(_IRISH_ARTICLE.sub("", subject)):
        subject = _IRISH_ARTICLE.sub("", subject)   # "an drochaimsir": drochaimsir, its article off
    heads = desk.headwords(subject)
    if not irish_said:
        # not said to be Irish: an Irish-looking word, or an Irish conversation going on,
        # or a word the dictionaries know asked about by its grammar (gender, genitive,
        # conjugation — English has none), or quoted, or no English word — never "the
        # plural of bean" from nothing (the English bean, though bean is a woman)
        if not asked:
            return None
        if not heads:
            if " " in subject and looks_irish(subject) and (recent or aspects["mean"]):
                return phrase_note(desk, subject, show, now, talk)
            return None
        known = any(not m for *_, m in heads)
        if not (looks_irish(subject) or recent or (known and (grammar or quoted(said)
                                                              or not desk.is_english(subject)))):
            return None
    # the word: Irish as written, or English to look up ("the plural of dog in Irish")
    word = subject
    if not heads and " " in subject and looks_irish(subject):
        return phrase_note(desk, subject, show, now, talk)
    if not heads:
        entries = desk.words_for(subject, 2)
        if not entries:
            return NOT_FOUND.format(what=subject)
        word = entries[0]["word"]
    prefer = "verb" if aspects["tense"] or aspects["conjugate"] else \
        "noun" if aspects["plural"] or aspects["genitive"] or aspects["gender"] else ""
    facts, lemmas = describe(desk, word, full=not (aspects["tense"] or aspects["conjugate"]),
                             prefer=prefer)
    if not facts:
        return NOT_FOUND.format(what=subject)
    extra: list[str] = []
    shown_form = word
    noun = next((x for x in lemmas if x["pos"] == "noun"), None)
    verb = next((x for x in lemmas if x["pos"] == "verb"), None)
    if noun:
        f = noun["forms"]
        art = {} if noun["attrs"].get("isProper") == "1" else articled(noun)   # no "na Corcaí"
        if aspects["plural"] and f.get("plNom"):
            shown_form = f["plNom"][0]
            extra.append(f"the plural of {noun['lemma']} is {shown_form}" +
                         (f", with the article {art['plNom']}" if "plNom" in art else ""))
        if aspects["genitive"] and f.get("sgGen"):
            shown_form = f["sgGen"][0]
            text = f"the genitive singular of {noun['lemma']} is {shown_form}"
            if "sgGen" in art:
                text += f" ({art['sgGen']} = of the)"
            if f.get("plGen"):
                text += f"; genitive plural {f['plGen'][0]}" + (
                    f" ({art['plGen']})" if "plGen" in art else "")
            extra.append(text)
        if aspects["gender"] or aspects["declension"]:
            gender = gender_words(noun["gender"]) or "of no recorded gender"
            decl = f", {_DECL[noun['declension']]}" if noun["declension"] in _DECL else ""
            extra.append(f"{noun['lemma']} is {gender}{decl}")
    if verb and (aspects["tense"] or aspects["conjugate"]):
        tense = aspects["tense"] or "Past"
        extra.append(conjugation_words(verb, tense))
        if not aspects["tense"]:
            extra.append(conjugation_words(verb, "PresCont"))
        shown_form = verb["lemma"]
    if aspects["made"] and (made := parts_of(desk, word)):   # "how is it built?"
        extra.append(parts_words(word, made))
    pairs = desk.examples(word, 2) if aspects["example"] or (not asked and not lemmas) else []
    if pairs:
        extra.append(examples_words(pairs))
    elif aspects["example"]:
        extra.append(f"no example sentence with {word} in the dictionaries")
    text = " ".join(x if x.endswith(("?", ".", "!", "]")) else x + "." for x in [*extra, facts])
    talk.remember(word, now)
    shown = ""
    if show is not None:
        about = f"Irish: {word}" if shown_form == word else f"the {word} form asked for"
        show(shown_form, about, "", False, None)
        shown = SHOWN.format(text=shown_form)
    return NOTE.format(facts=text[:1400]) + ("\n" + shown if shown else "")


# --------------------------------------------------------------------- tools ----

def tools(desk: Desk) -> list:
    from mowca.tools import Tool

    def lookup(text: str) -> str:
        text = text.strip()
        if not desk.ready():
            return "the Irish dictionaries are not built yet; say you can't check"
        facts, _ = describe(desk, text)
        if facts:
            return facts
        entries = desk.words_for(text, 4)
        if not entries:
            return f'"{text}" is not in the Irish dictionaries'
        return " | ".join(describe(desk, e["word"], full=False)[0] or entry_words(e)
                          for e in entries)

    def conjugate(verb: str, tense: str = "") -> str:
        lemmas = desk.lemmas(verb.strip(), "verb")
        if not lemmas:
            heads = [h for h, *_ in desk.headwords(verb) if desk.lemmas(h, "verb")]
            lemmas = desk.lemmas(heads[0], "verb") if heads else []
        if not lemmas:
            return f'"{verb}" is not a verb in the Irish dictionaries'
        t = _TENSE_WORDS.get(re.sub(r"\s+tense$", "", tense.strip().lower()), "")
        if not t:
            return f"{verb.strip()}: " + verb_summary(lemmas[0])
        return conjugation_words(lemmas[0], t)

    def examples(word: str) -> str:
        pairs = desk.examples(word.strip(), 3)
        return examples_words(pairs) if pairs else \
            f"no example sentence with {word} in the dictionaries"

    def check(text: str) -> str:
        if not desk.checks():
            return "An Gramadóir is switched off; say you can't check the grammar"
        try:
            return findings_words(desk.check(text.strip()))
        except Exception as exc:
            return f"An Gramadóir could not be reached ({exc})"

    out = [Tool("irish_lookup", "Look up Irish (Gaeilge) in the dictionaries: an Irish word "
                "or form (its headword, meaning, gender, declension, genitive, plural, the "
                "forms with the article, pronunciation in IPA) or an English word (its Irish "
                "words). Never give Irish grammar or words from memory.",
                {"text": {"type": "string", "description": "an Irish or English word"}},
                ["text"], lookup),
           Tool("irish_conjugate", "An Irish verb's forms in a tense, with the Official "
                "Standard's mutations: every person, the autonomous form, the negative and "
                "the question. No tense: a summary of all tenses.",
                {"verb": {"type": "string", "description": "the verb's base form, e.g. ith"},
                 "tense": {"type": "string", "description": "past, present, future, "
                           "conditional, past habitual, imperative, subjunctive"}},
                ["verb"], conjugate),
           Tool("irish_examples", "Example sentences in Irish using a word, with English "
                "translations, from Wiktionary and Tatoeba.",
                {"word": {"type": "string"}}, ["word"], examples)]
    if desk.checks():
        out.append(Tool("irish_check", "Check an Irish sentence's grammar and spelling with An "
                        "Gramadóir (Kevin Scannell's checker): each issue with its text and "
                        "message, or nothing wrong found. Only for Irish the person gives.",
                        {"text": {"type": "string", "description": "the Irish text"}},
                        ["text"], check))
    return out


# ---------------------------------------------------------------------- rule ----

try:
    from mowca.inject import ContextInjector

    class GaeilgeInjector(ContextInjector):
        """ "What's the plural of madra?", "conjugate ith in the past", "what does bhfuil
        mean?", "is 'tá mé go maith' correct Irish?": the dictionaries' facts — or An
        Gramadóir's findings — before the LLM."""

        marks = MARKS
        varied = True

        def __init__(self, desk: Desk, log: Callable[[str], None] | None = None, show=None):
            super().__init__()
            self._desk, self._log, self._show = desk, log or (lambda m: None), show

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp

            said = unstamp(messages[-1]["content"]).split("\n")[0]
            now = time.monotonic()
            if _CHECK.search(said) and (_IRISH.search(said) or LAST.recent(now)):
                irish_text = check_text(said)
                if irish_text:
                    if not self._desk.checks():
                        return NO_CHECKER.format(text=irish_text)
                    return await self._checked(irish_text)
            if not (_IRISH.search(said) or LAST.recent(now) or re.search(r"[áéíóú]", said)
                    or _QUOTED.search(said) or any(r.search(said) for r in _ASPECTS)):
                return None
            if not self._desk.ready():
                return None
            note = await asyncio.to_thread(note_for, self._desk, said, self._show, now)
            if note:
                self._log(f"gaeilge: {note[:160]}")
            return note

        async def _checked(self, irish_text: str) -> str:
            started = time.perf_counter()
            try:
                findings = await asyncio.wait_for(asyncio.to_thread(self._desk.check, irish_text),
                                                  CHECK_TIMEOUT_S)
            except Exception as exc:
                self._log(f"gaeilge: An Gramadóir failed — {exc!r}")
                return UNCHECKED.format(why="not reachable")
            self._log(f"gaeilge: An Gramadóir on {irish_text!r}: {len(findings)} issue(s) "
                      f"({(time.perf_counter() - started) * 1000:.0f} ms)")
            return CHECKED.format(text=irish_text, result=findings_words(findings))
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    GaeilgeInjector = None  # type: ignore[assignment,misc]


if __name__ == "__main__":        # python -m mowca.gaeilge build — the dictionaries, now
    import sys
    import tomllib

    from mowca.external import open_external

    cfg = tomllib.loads(Path(sys.argv[2] if len(sys.argv) > 2 else "config.toml").read_text())
    ext = open_external(cfg.get("external", {}), log=print)
    if ext is None:
        sys.exit("[external] is off in the config")
    Desk(ext, log=print).build()
