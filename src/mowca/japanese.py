"""Japanese from the dictionaries, not from memory — "what's the kanji for cloud?", "how is
this kanji built?", "what does 石炭 mean?", "an example sentence with 雲" (asked for
after the fast LLM had offered 煤 (soot) for coal and explained a kanji from the day
before when asked about the one on the screen).

The facts are the EDRDG's — the same files WWWJDIC is built from — and KanjiVG's:

- KANJIDIC2: every kanji's readings, meanings, strokes, school grade, JLPT level,
  frequency rank and radical (13,108 of them);
- KanjiVG: each kanji as a tree of its parts with their places and roles (雲: 雨 on top,
  the radical, over 云, the phonetic part; 云 itself 二 and 厶);
- JMdict: the words — kanji forms, readings, senses with parts of speech, which are common
  (~219,000 entries) — looked up by Japanese form or by English gloss;
- the Tatoeba (Tanaka) examples: ~148,000 sentence pairs, each word indexed.

WWWJDIC's own machine interface works, but edrdg.org's robots.txt forbids its cgi-bin to
every agent and the EDRDG closed its wiki under bot load (2026), so Mowca never calls it.
Instead the files are downloaded (external.toml [sources.edrdg], [sources.kanjivg]) into
one SQLite file, ~/.mowca/japanese.db, built at first start and rebuilt weekly at night
— the licence (CC BY-SA 4.0; the examples CC BY) asks for regular updates and
attribution, which introspect.py gives from external.toml's `about`. Nothing on a turn's
path touches the network: lookups are indexed SQLite, a few milliseconds.

Three ways in: a rule (JapaneseInjector) that appends a [Japanese, from the dictionary …]
note before the LLM; a check on glyphs.py's pick, so "the kanji for coal" draws 石炭 when
the fast LLM offered something whose glosses do not say coal; and two tools for the rest.
"""

from __future__ import annotations

import asyncio
import gzip
import io
import json
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from mowca.announce import MOWCA_DIR

SOURCE = "edrdg"
SOURCE_PARTS = "kanjivg"
DB = MOWCA_DIR / "japanese.db"
REFRESH_S = 7 * 86400.0           # the EDRDG files change daily; a week is plenty
NIGHT = range(2, 6)               # rebuilt only in these hours
CHECK_S = 1800.0
DOWNLOAD_MAX = 64 * 1024 * 1024
SCHEMA_VERSION = "7"             # a dictionary built to an older schema is rebuilt
# a word on the screen: the kanji full size, then its reading in kana, in turn
KANJI_S, KANA_S, WORD_SHOW_S = 4.0, 2.0, 40.0
# an example sentence: scrolled across at this speed, this many times
SCROLL_PX_S, SCROLL_PASSES = 20.0, 3
# the word for an English word: the dictionary's first choice gives way when the example
# sentences whose English has the word use it this often or less, and another at least
# this often and this many times as often (贈り物, not 景品, for gift)
TRANSLATES_FEW, TRANSLATES_MANY, TRANSLATES_TIMES = 2, 5, 3

# ------------------------------------------------------------------ romaji ----

_KANA = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "ゐ": "wi", "ゑ": "we", "を": "o", "ん": "n",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o", "ゔ": "vu",
}
_SMALL_Y = {"ゃ": "ya", "ゅ": "yu", "ょ": "yo"}


def romaji(kana: str) -> str:
    """Hepburn romaji of hiragana or katakana ("せきたん" → sekitan, "トウキョウ" →
    toukyou, "きって" → kitte, "しゃしん" → shashin); other characters pass through."""
    hira = "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in kana)
    out: list[str] = []
    i = 0
    while i < len(hira):
        c = hira[i]
        nxt = hira[i + 1] if i + 1 < len(hira) else ""
        if c == "っ":
            following = _KANA.get(nxt, "")
            out.append(following[0] if following and following[0] not in "aiueo" else "")
        elif c == "ー":
            out.append(out[-1][-1] if out and out[-1] and out[-1][-1] in "aiueo" else "")
        elif nxt in _SMALL_Y and c in _KANA and _KANA[c].endswith("i") and len(_KANA[c]) > 1:
            base = _KANA[c][:-1]
            y = _SMALL_Y[nxt]
            if base in ("sh", "ch", "j"):
                y = y[1:]
            out.append(base + y)
            i += 1
        elif c == "ん":
            out.append("n'" if nxt and _KANA.get(nxt, "")[:1] in ("a", "i", "u", "e", "o", "y")
                       else "n")
        else:
            out.append(_KANA.get(c, c))
        i += 1
    return "".join(out).replace("cch", "tch")     # Hepburn: まっちゃ is matcha


def _syllables() -> dict[str, str]:
    """Romaji syllable -> hiragana: the table above turned round (じ, ず, お for ji, zu,
    o), the y-combinations (kya, sha, cho …) and a few non-Hepburn spellings."""
    table: dict[str, str] = {}
    for kana, roma in _KANA.items():
        if kana in "ぁぃぅぇぉゐゑぢづを" or roma in table:
            continue
        table[roma] = kana
    for kana, roma in list(_KANA.items()):
        if kana in "ぁぃぅぇぉゐぢ" or not roma.endswith("i") or len(roma) < 2:
            continue
        base = roma[:-1]
        for small, y in _SMALL_Y.items():
            table.setdefault(base + (y[1:] if base in ("sh", "ch", "j") else y), kana + small)
    table.update({"si": "し", "ti": "ち", "tu": "つ", "hu": "ふ", "zi": "じ", "wo": "を"})
    return table


_ROMA = _syllables()


def kana_of(word: str) -> str | None:
    """Hiragana for a word written in romaji ("Fukubukuro" → ふくぶくろ, "matcha" →
    まっちゃ, "kon'nichiwa" → こんにちわ, "Tōkyō" → とうきょう); None when it is not
    romaji throughout ("concept", "during")."""
    w = word.lower().strip()
    for long, plain in (("ā", "aa"), ("ī", "ii"), ("ū", "uu"), ("ē", "ee"), ("ō", "ou")):
        w = w.replace(long, plain)
    out: list[str] = []
    i = 0
    while i < len(w):
        if w[i] == "'":
            i += 1
            continue
        if w.startswith("tch", i) or (i + 1 < len(w) and w[i] == w[i + 1]
                                      and w[i] not in "aiueon'"):
            out.append("っ")                       # matcha, kitte, gakkou
            i += 1
            continue
        for size in (3, 2, 1):
            piece = w[i:i + size]
            if piece in _ROMA:
                out.append(_ROMA[piece])
                i += size
                break
        else:
            return None
    return "".join(out) or None


# -------------------------------------------------------------------- build ----

_JP = re.compile(r"[぀-ヿ一-鿿々]")
_KANJI_CHAR = re.compile(r"^[一-鿿々]$")
_PAREN = re.compile(r"\([^()]*\)")      # the innermost first: "dog (Canis (lupus) familiaris)"
_ARTICLE = re.compile(r"^(?:a|an|the) ")
# a gloss narrowed by a qualifier — "run (in a stocking)", "run (on a bank)" — is not what
# "run" means; "bear (any mammal of family Ursidae)" and "(real) ability" are
_NARROW = re.compile(r"\((?:in|on|of|for|at|as|to|by|from|with|e\.g\.|esp\.|i\.e\.|usu\.)\b", re.I)
_TO = re.compile(r"^to ")

_POSITIONS = {"top": "on top", "bottom": "below", "left": "on the left", "right": "on the right",
              "tare": "hanging over from the top left", "nyo": "wrapping round from the bottom "
              "left", "kamae": "as the enclosure", "kamae1": "as the enclosure",
              "kamae2": "as the enclosure"}


def _gloss_key(gloss: str) -> str:
    g = gloss.lower()
    while _PAREN.search(g):                 # "dog (Canis (lupus) familiaris)": nested
        g = _PAREN.sub("", g)
    g = g.strip(" ,;.")
    g = re.sub(r"\s+", " ", g)
    return _ARTICLE.sub("", g)


def _tree(g: ET.Element) -> dict:
    """KanjiVG's <g> with kvg:element as {"e", "pos", "radical", "phon", "parts": [...]};
    groups without an element (stroke bundles) are folded into their parent."""
    ns = "{http://kanjivg.tagaini.net}"
    node = {"e": g.get(ns + "element") or "",
            "pos": g.get(ns + "position") or "",
            "radical": g.get(ns + "radical") or "",
            "phon": bool(g.get(ns + "phon")),
            "original": g.get(ns + "original") or "",
            "parts": []}
    seen: set[tuple[str, str]] = set()
    for child in g:
        if not child.tag.endswith("}g") and child.tag != "g":
            continue
        sub = _tree(child)
        candidates = [sub] if sub["e"] else sub["parts"]
        for cand in candidates:
            key = (cand["e"], child.get(ns + "part") or "")
            if cand["e"] and key not in seen:
                seen.add(key)
                node["parts"].append(cand)
    return node


def _build_kanjidic(con: sqlite3.Connection, raw: bytes) -> int:
    n = 0
    with gzip.open(io.BytesIO(raw)) as f:
        for _, el in ET.iterparse(f):
            if el.tag != "character":
                continue
            lit = el.findtext("literal") or ""
            rm = el.find("reading_meaning/rmgroup")
            data = {
                "grade": el.findtext("misc/grade"),
                "strokes": el.findtext("misc/stroke_count"),
                "freq": el.findtext("misc/freq"),
                "jlpt": el.findtext("misc/jlpt"),
                "radical": el.findtext("radical/rad_value"),
                "on": [r.text for r in rm.findall("reading") if r.get("r_type") == "ja_on"]
                if rm is not None else [],
                "kun": [r.text for r in rm.findall("reading") if r.get("r_type") == "ja_kun"]
                if rm is not None else [],
                "meanings": [m.text for m in rm.findall("meaning") if not m.get("m_lang")]
                if rm is not None else [],
                "nanori": [r.text for r in el.findall("reading_meaning/nanori")],
            }
            con.execute("INSERT OR REPLACE INTO kanji VALUES (?, ?)", (lit, json.dumps(data)))
            n += 1
            el.clear()
    return n


def _build_kanjivg(con: sqlite3.Connection, raw: bytes) -> int:
    n = 0
    ns = "{http://kanjivg.tagaini.net}"
    with gzip.open(io.BytesIO(raw)) as f:
        for _, el in ET.iterparse(f):
            if el.tag != "kanji":
                continue
            top = next((g for g in el if (g.tag == "g" or g.tag.endswith("}g"))
                        and g.get(ns + "element")), None)
            if top is not None:
                tree = _tree(top)
                con.execute("INSERT OR REPLACE INTO parts VALUES (?, ?)",
                            (tree["e"], json.dumps(tree, ensure_ascii=False)))
                n += 1
            el.clear()
    return n


def _build_jmdict(con: sqlite3.Connection, raw: bytes) -> int:
    n = 0
    with gzip.open(io.BytesIO(raw)) as f:
        for _, el in ET.iterparse(f):
            if el.tag != "entry":
                continue
            seq = int(el.findtext("ent_seq") or 0)
            kanji = [k.text for k in el.findall("k_ele/keb") if k.text]
            readings = [r.text for r in el.findall("r_ele/reb") if r.text]
            pri = [p.text or "" for p in el.findall("k_ele/ke_pri")] + \
                  [p.text or "" for p in el.findall("r_ele/re_pri")]
            rank = min((int(p[2:]) for p in pri if p.startswith("nf")), default=99)
            common = any(p.startswith(("ichi1", "news1", "spec1", "gai1")) for p in pri) \
                or rank <= 24
            senses = []
            for s in el.findall("sense"):
                glosses = [g.text for g in s.findall("gloss") if g.text]
                if not glosses:
                    continue
                senses.append({"pos": [p.text for p in s.findall("pos") if p.text],
                               "misc": [m.text for m in s.findall("misc") if m.text],
                               "gloss": glosses})
            if not senses:
                el.clear()
                continue
            con.execute("INSERT OR REPLACE INTO words VALUES (?, ?, ?, ?, ?, ?)",
                        (seq, json.dumps(kanji, ensure_ascii=False),
                         json.dumps(readings, ensure_ascii=False),
                         json.dumps(senses, ensure_ascii=False), int(common), rank))
            con.executemany("INSERT INTO forms VALUES (?, ?)",
                            [(form, seq) for form in {*kanji, *readings}])
            # prime: 1 the first gloss of the first sense (what the word mainly means), 2
            # another gloss of the first sense, 3 a later sense — so "bear" is 熊 before
            # 結ぶ, "to bear (fruit)"
            # a verb's "to bear" also answers "bear", a step behind a noun's main meaning
            # (耐える had come before 熊) but before later senses (選択権, "a say"); an
            # interjection, counter, suffix or prefix two steps behind (あの — "say; well;
            # um" — for say; 走, a suffix, for run)
            keys: dict[str, int] = {}
            for si, sense in enumerate(senses[:3]):
                minor = any(re.search(r"interjection|counter|suffix|prefix|particle", p)
                            for p in sense["pos"])
                for gi, g in enumerate(sense["gloss"]):
                    k = _gloss_key(g)
                    if k:
                        prime = (1 if si == 0 and gi == 0 else 2 if si == 0 else 3) + 2 * minor
                        if _NARROW.search(g):       # "run (in a stocking)": not the run
                            prime += 2
                        keys.setdefault(k, prime)
                        if _TO.match(k):
                            keys.setdefault(_TO.sub("", k), prime + 1)
            con.executemany("INSERT INTO glosses VALUES (?, ?, ?)",
                            [(k, seq, prime) for k, prime in keys.items()])
            n += 1
            el.clear()
    return n


_B_WORD = re.compile(r"^([^\s(\[{~]+)")
_EN_WORD = re.compile(r"[a-z]+")


def _build_examples(con: sqlite3.Connection, raw: bytes) -> int:
    n = 0
    with gzip.open(io.BytesIO(raw)) as f:
        lines = f.read().decode("utf-8", errors="replace").splitlines()
    for i in range(0, len(lines) - 1):
        a, b = lines[i], lines[i + 1]
        if not a.startswith("A: ") or not b.startswith("B: "):
            continue
        body = a[3:].split("#ID=")[0]
        jp, _, en = body.partition("\t")
        if not jp or not en:
            continue
        n += 1
        con.execute("INSERT INTO examples VALUES (?, ?, ?)", (n, jp.strip(), en.strip()))
        con.executemany("INSERT INTO example_en VALUES (?, ?)",
                        [(w, n) for w in set(_EN_WORD.findall(en.lower()))])
        rows = []
        for token in b[3:].split():
            m = _B_WORD.match(token)
            if m:
                rows.append((m.group(1), int("~" in token), n))
            m2 = re.search(r"\{([^}]+)\}", token)
            if m2 and m and m2.group(1) != m.group(1):
                rows.append((m2.group(1), int("~" in token), n))
        con.executemany("INSERT INTO example_words VALUES (?, ?, ?)", rows)
    return n


SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE kanji (literal TEXT PRIMARY KEY, data TEXT);
CREATE TABLE parts (literal TEXT PRIMARY KEY, tree TEXT);
CREATE TABLE words (id INTEGER PRIMARY KEY, kanji TEXT, readings TEXT, senses TEXT,
                    common INTEGER, rank INTEGER);
CREATE TABLE forms (form TEXT, id INTEGER);
CREATE TABLE glosses (gloss TEXT, id INTEGER, prime INTEGER);
CREATE TABLE examples (id INTEGER PRIMARY KEY, jp TEXT, en TEXT);
CREATE TABLE example_words (word TEXT, good INTEGER, id INTEGER);
CREATE TABLE example_en (word TEXT, id INTEGER);
"""
INDEXES = """
CREATE INDEX forms_form ON forms (form);
CREATE INDEX glosses_gloss ON glosses (gloss);
CREATE INDEX example_words_word ON example_words (word, good DESC);
CREATE INDEX example_en_word ON example_en (word, id);
"""

FILES = (("kanjidic2", SOURCE, "kanjidic2", _build_kanjidic),
         ("kanjivg", SOURCE_PARTS, "xml", _build_kanjivg),
         ("jmdict", SOURCE, "jmdict", _build_jmdict),
         ("examples", SOURCE, "examples", _build_examples))


def build(path: Path, fetch: Callable[[str, str], bytes],
          log: Callable[[str], None] = lambda m: None, when: float | None = None) -> dict:
    """Download the four files through `fetch(source, endpoint)` and write the database
    beside `path`, then move it into place. Returns the counts."""
    tmp = path.with_suffix(".db.tmp")
    tmp.unlink(missing_ok=True)
    counts: dict[str, int] = {}
    started = time.monotonic()
    con = sqlite3.connect(tmp)
    try:
        con.executescript(SCHEMA)
        for name, source, endpoint, builder in FILES:
            raw = fetch(source, endpoint)
            counts[name] = builder(con, raw)
            log(f"japanese: {name} — {counts[name]:,} entries")
            con.commit()
        con.executescript(INDEXES)
        con.execute("INSERT INTO meta VALUES ('built', ?)", (str(when or time.time()),))
        con.execute("INSERT INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
        con.execute("INSERT INTO meta VALUES ('counts', ?)", (json.dumps(counts),))
        con.commit()
    finally:
        con.close()
    os.replace(tmp, path)
    log(f"japanese: dictionary built in {time.monotonic() - started:.0f} s — "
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
        params = {}
        if source == SOURCE_PARTS:
            release, _ = self._ext.get_json(SOURCE_PARTS, "latest", fallback=False)
            tag = str(release.get("tag_name", ""))      # "r20260714"
            if not re.fullmatch(r"r\d{8}", tag):
                raise ValueError(f"unexpected KanjiVG release tag {tag!r}")
            params = {"date": tag[1:]}
        return self._ext.get_bytes(source, endpoint, max_bytes=DOWNLOAD_MAX, **params)

    def ready(self) -> bool:
        return self.path.exists() and self.built_at() > 0 and self._meta("schema") == SCHEMA_VERSION

    def _meta(self, key: str) -> str:
        try:
            with sqlite3.connect(f"file:{self.path}?mode=ro", uri=True) as con:
                row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
            return row[0] if row else ""
        except sqlite3.Error:
            return ""

    def built_at(self) -> float:
        try:
            with sqlite3.connect(f"file:{self.path}?mode=ro", uri=True) as con:
                row = con.execute("SELECT value FROM meta WHERE key='built'").fetchone()
            return float(row[0]) if row else 0.0
        except (sqlite3.Error, ValueError):
            return 0.0

    def counts(self) -> dict:
        try:
            with sqlite3.connect(f"file:{self.path}?mode=ro", uri=True) as con:
                row = con.execute("SELECT value FROM meta WHERE key='counts'").fetchone()
            return json.loads(row[0]) if row else {}
        except (sqlite3.Error, ValueError):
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
                    self._log(f"japanese: build failed ({exc}); "
                              + ("the old dictionary stays" if self.ready() else "no dictionary"))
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
    def kanji(self, ch: str) -> dict | None:
        rows = self._q("SELECT data FROM kanji WHERE literal=?", ch)
        if not rows:
            return None
        data = json.loads(rows[0][0])
        data["literal"] = ch
        return data

    def components(self, ch: str) -> dict | None:
        rows = self._q("SELECT tree FROM parts WHERE literal=?", ch)
        return json.loads(rows[0][0]) if rows else None

    def _entries(self, ids: list[int]) -> list[dict]:
        out = []
        for wid in ids:
            rows = self._q("SELECT kanji, readings, senses, common, rank FROM words WHERE id=?",
                           wid)
            if rows:
                k, r, s, common, rank = rows[0]
                out.append({"id": wid, "kanji": json.loads(k), "readings": json.loads(r),
                            "senses": json.loads(s), "common": bool(common), "rank": rank})
        return out

    def word(self, text: str, limit: int = 4) -> list[dict]:
        """Entries written or read `text`, the common ones first."""
        rows = self._q("SELECT DISTINCT w.id, w.common, w.rank FROM forms f JOIN words w "
                       "ON w.id=f.id WHERE f.form=? ORDER BY w.common DESC, w.rank LIMIT ?",
                       text.strip(), limit)
        return self._entries([r[0] for r in rows])

    def words_for(self, english: str, limit: int = 3, kanji_first: bool = False) -> list[dict]:
        """Entries whose gloss is `english` ("coal" → 石炭, 炭 …): those that mainly mean
        it first (熊 before 結ぶ for bear), then the common ones, then — asked for kanji —
        those written with kanji (卓 before テーブル), then by frequency."""
        key = _gloss_key(english)
        if not key:
            return []
        rows = self._q("SELECT DISTINCT w.id, w.common, w.rank, w.kanji, g.prime, w.readings "
                       "FROM glosses g JOIN words w ON w.id=g.id WHERE g.gloss=? ORDER BY "
                       "g.prime, w.common DESC, w.rank LIMIT 16", key)
        # asked for kanji, a word written with kanji comes first (言う before あの — "say;
        # well; um" — for "the kanji for say"), then what a word mainly means; an uncommon
        # word's main meaning does not beat a common word's second (一走り before 走る for
        # run): the uncommon ones two steps behind; level, the word the example sentences
        # use more (食べる over 喫する for eat, 家 over 家屋 for house), then the frequency rank
        form = {r[0]: json.loads(r[3])[0] if r[3] != "[]" else json.loads(r[5])[0] for r in rows}
        uses = {wid: self.uses(f) for wid, f in form.items()}
        ranked = sorted(rows, key=lambda r: (r[3] == "[]" if kanji_first else 0,
                                             r[4] + (0 if r[1] else 2), -uses[r[0]], r[2],
                                             r[3] == "[]", len(r[3])))
        # the order above trusts the meaning a word lists first, and that can be a rarer
        # sense (景品, "gift, premium", before 贈り物, "present, gift"): what the example
        # sentences say the English with decides when the first choice barely appears there
        # and another clearly does — only then, so 将軍 doesn't take "general" from 一般
        word = key.removeprefix("to ")
        top = ranked[0] if len(ranked) > 1 else None
        if top and _EN_WORD.fullmatch(word) and \
                (first := self.translating(form[top[0]], word)) <= TRANSLATES_FEW:
            said = {r[0]: self.translating(form[r[0]], word) for r in ranked[1:]
                    if not (kanji_first and top[3] != "[]" and r[3] == "[]")}
            best = max(said, key=lambda wid: said[wid], default=None)
            if best and said[best] >= TRANSLATES_MANY and \
                    said[best] >= TRANSLATES_TIMES * max(1, first):
                ranked.sort(key=lambda r: r[0] != best)
        return self._entries([r[0] for r in ranked[:limit]])

    def random_common(self) -> dict | None:
        """For a quiz (trivia.py): a common word written with kanji whose main meaning is
        one plain English word that leads back to it — the dictionary's first word for
        that gloss, so the question is fair. With "english" set. None when none came up."""
        rows = self._q("SELECT w.id, g.gloss FROM words w JOIN glosses g ON g.id=w.id WHERE "
                       "w.common=1 AND w.kanji != '[]' AND g.prime=1 AND g.gloss NOT LIKE '% %' "
                       "AND length(g.gloss) >= 3 ORDER BY RANDOM() LIMIT 24")
        fair = []
        for wid, gloss in rows:
            top = self.words_for(gloss, 1, kanji_first=True)
            if top and top[0]["id"] == wid:
                fair.append({**top[0], "english": gloss})
                if self.uses(top[0]["kanji"][0]) >= 2:    # an everyday word, not 中流
                    return fair[-1]
        return fair[0] if fair else None

    def random_kanji(self, level: int | None = None) -> dict | None:
        """For a quiz: a kanji with a JLPT level — the one asked for (5 the easiest), or
        any — with its meanings and readings; None when the dictionary has none."""
        like = f'%"jlpt": "{level}"%' if level else '%"jlpt": "%'
        rows = self._q("SELECT literal FROM kanji WHERE data LIKE ? ORDER BY RANDOM() LIMIT 1",
                       like)
        return self.kanji(rows[0][0]) if rows else None

    def uses(self, form: str) -> int:
        """How many example sentences use the word — a measure of how usual it is."""
        rows = self._q("SELECT COUNT(*) FROM example_words WHERE word=?", form)
        return rows[0][0] if rows else 0

    def translating(self, form: str, english: str) -> int:
        """How many example sentences use the word where their English has `english` in
        it (贈り物 in 42 with "gift", 景品 in none); 0 with a dictionary built before the
        English was indexed."""
        rows = self._q("SELECT COUNT(DISTINCT x.id) FROM example_words x WHERE x.word=? AND "
                       "EXISTS (SELECT 1 FROM example_en e WHERE e.word=? AND e.id=x.id)",
                       form, english)
        return rows[0][0] if rows else 0

    def example_pair(self, jp: str) -> tuple[str, str] | None:
        """An example sentence as kept, with its English — found with or without its
        final stop (the screen's text loses it)."""
        jp = jp.strip().rstrip("\u3002.!?\uff01\uff1f")
        rows = self._q("SELECT jp, en FROM examples WHERE jp IN (?, ?, ?, ?) LIMIT 1",
                       jp, jp + "\u3002", jp + "\uff1f", jp + "\uff01")
        return (rows[0][0], rows[0][1]) if rows else None

    def examples(self, text: str, n: int = 2) -> list[tuple[str, str]]:
        rows = self._q("SELECT e.jp, e.en FROM example_words x JOIN examples e ON e.id=x.id "
                       "WHERE x.word=? ORDER BY x.good DESC, length(e.jp) LIMIT ?", text.strip(), n)
        return [(jp, en) for jp, en in rows]

    # -- the picker's check ----------------------------------------------------------
    def knows(self, text: str) -> bool:
        """A word written or read `text`, or a kanji, in the dictionary."""
        text = text.strip()
        if not text:
            return False
        if self.word(text, 1):
            return True
        return len(text) == 1 and self.kanji(text) is not None

    def check_pick(self, said: str, text: str, about: str) -> tuple[str, str] | None:
        """The fast LLM's pick for "the kanji for coal" against the dictionary: kept when
        it is a form of a word glossed coal, else the dictionary's own word (煤, soot, was
        drawn for coal). "Show me the kanji" names no word: the picker's own
        label does ("the kanji for daughter"), and that is checked; a word the dictionary
        does not know at all (女儿 — Chinese — with the reading "jōshi") is
        said to be unknown, so no reading is made up for it. None: nothing to say (not
        such a request, or the word asked for is not in the dictionary)."""
        if not _JP.search(text):
            return None
        english = asked_english(said)
        from_label = english is None
        if from_label:
            m = _LABEL_ENGLISH.search(about)
            english = m.group("w").strip() if m else None
        entries = self.words_for(english, kanji_first=not re.search(
            r"\b(?:kana|hiragana|katakana)\b", said, re.I)) if english else []
        if not entries:
            if from_label and not self.knows(text):
                self._log(f"japanese: the picker's {text!r} is not in the dictionary")
                return text, ("not a word the Japanese dictionary knows — it may be Chinese "
                              "or a mistake; say you can't vouch for it and give no reading")
            return None
        wants_kana = bool(re.search(r"\b(?:kana|hiragana|katakana)\b", said, re.I))
        forms = {f for e in entries for f in (e["kanji"] + e["readings"])}
        if text in forms:
            return None
        if _KANJI_CHAR.match(text):            # 能 for ability: KANJIDIC says so
            k = self.kanji(text)
            key = _gloss_key(english)
            if k and any(_gloss_key(m) == key or _TO.sub("", _gloss_key(m)) == key
                         or key in m.lower().split() for m in k["meanings"]):
                return None
        top = entries[0]
        pick = (top["readings"][0] if wants_kana or not top["kanji"] else top["kanji"][0])
        reading = top["readings"][0]
        said_as = f"{pick}, read {romaji(reading)}" if pick != reading else \
            f"{pick}, {romaji(reading)}"
        self._log(f"japanese: the picker's {text!r} for {english!r} replaced by {pick!r} "
                  f"(the dictionary)")
        return pick, f"the Japanese for {english}: {said_as}"


# ------------------------------------------------------------- words for notes ----

def kanji_facts(desk: Desk, ch: str, parts: bool = True) -> str:
    """One line of facts about a kanji, from KANJIDIC and KanjiVG."""
    k = desk.kanji(ch)
    if k is None:
        return ""
    bits = [f"{ch} — {', '.join(k['meanings'][:4]) or 'no meaning recorded'}"]
    if k["on"]:
        bits.append("on-reading " + ", ".join(f"{romaji(r)} ({r})" for r in k["on"][:3]))
    if k["kun"]:
        bits.append("kun-reading " + ", ".join(f"{romaji(r.replace('.', '').strip('-'))} ({r})"
                                              for r in k["kun"][:3]))
    if k["nanori"]:
        bits.append("in names " + ", ".join(romaji(r) for r in k["nanori"][:3]))
    misc = []
    if k["strokes"]:
        misc.append(f"{k['strokes']} strokes")
    if k["grade"]:
        g = int(k["grade"])
        misc.append(f"school grade {g}" if g <= 6 else "taught in secondary school" if g == 8
                    else "a name kanji")
    if k["jlpt"]:
        misc.append(f"JLPT N{k['jlpt']}")
    if k["freq"]:
        misc.append(f"frequency rank {k['freq']} of 2,500")
    else:
        misc.append("not among the 2,500 most frequent")
    if misc:
        bits.append("; ".join(misc))
    if parts:
        built = components_words(desk, ch)
        if built:
            bits.append(built)
    return "; ".join(bits) + "."


def _part_words(desk: Desk, node: dict, depth: int = 0) -> str:
    def name(e: str) -> str:
        k = desk.kanji(e)
        return f"{e} ({k['meanings'][0].split(' (')[0]})" if k and k["meanings"] else e

    parts = node.get("parts") or []
    if not parts:
        return ""
    pieces = []
    for p in parts:
        piece = name(p["e"])
        role = []
        if p.get("pos") in _POSITIONS:
            role.append(_POSITIONS[p["pos"]])
        if p.get("radical"):
            role.append("the radical")
        if p.get("phon"):
            role.append("the phonetic part, which gives the on-reading")
        if role:
            piece += " " + ", ".join(role)
        pieces.append(piece)
    text = (" and ".join(pieces) if len(pieces) <= 2
            else ", ".join(pieces[:-1]) + " and " + pieces[-1])
    if depth == 0:
        deeper = [f"{p['e']} itself is {_part_words(desk, p, 1)}" for p in parts
                  if p.get("parts") and len(p["parts"]) > 1]
        if deeper:
            text += "; " + "; ".join(deeper[:2])
    return text


def components_words(desk: Desk, ch: str) -> str:
    tree = desk.components(ch)
    if not tree or not tree.get("parts"):
        return ""
    return "built of " + _part_words(desk, tree)


def word_facts(entries: list[dict], limit: int = 3) -> str:
    """"石炭 (せきたん, sekitan) — coal [noun] — common. Other words: 炭 (すみ, sumi) —
    charcoal [noun] — common" — the first is the answer; the others are named as other
    words, so their readings are not given as the first word's (青 was said to be read
    omoi, from 重い)."""
    lines = []
    for e in entries[:limit]:
        form = e["kanji"][0] if e["kanji"] else e["readings"][0]
        reading = e["readings"][0]
        head = f"{form} ({reading}, {romaji(reading)})" if form != reading else \
            f"{form} ({romaji(reading)})"
        senses = []
        for s in e["senses"][:2]:
            pos = s["pos"][0].split(" (")[0] if s["pos"] else ""
            misc = ", ".join(m.split(" (")[0] for m in s["misc"][:1])
            tag = ", ".join(t for t in (pos, misc) if t)
            senses.append("; ".join(s["gloss"][:3]) + (f" [{tag}]" if tag else ""))
        lines.append(f"{head} — " + " | ".join(senses) + (" — common" if e["common"] else ""))
    if len(lines) > 1:
        return lines[0] + ". Other words with that meaning, each its own: " + "; ".join(lines[1:])
    return lines[0] if lines else ""


def examples_words(pairs: list[tuple[str, str]]) -> str:
    return " ".join(f"Example: {jp} — {en}" for jp, en in pairs)


# --------------------------------------------------------------------- asking ----

_FOR = re.compile(r"\b(?:kanji|japanese(?: word| character| characters)?|hiragana|katakana|"
                  r"kana|characters?|word)\s+(?:for|of|meaning)\s+(?:the\s+|a\s+|an\s+)?"
                  r"[\"'“]?(?P<w>[a-z][a-z' -]{0,30}?)[\"'”]?"
                  r"(?:\s+in\s+(?:japanese|kanji|kana|hiragana|katakana))?\s*[?.!]*$", re.I)
# "the character for autumn in Japanese": the word is autumn — "autumn in Japanese" was
# looked up, and not found
# "and for winter?", "now for winter", "for winter" right after the dictionary gave the
# kanji for autumn: the next English word asked for in Japanese (the rule
# stepped aside, and the fast LLM's pick "冬 (fuyu)" was drawn as one piece of writing —
# small, with the romaji, and no kana in turn). "For" or "of" is required: "and now the
# weather?" is the weather's
_NEXT = re.compile(r"^\W*(?:(?:and|now|then|ok(?:ay)?|so|what about|how about|next|also)"
                   r"[\s,]+)*(?P<for>(?:for|of)\s+)?(?:(?:the|a|an)\s+)?"
                   r"(?P<w>[a-z][a-z' -]{0,30}?)\W*$", re.I)
_NEXT_NOT = re.compile(r"^(?:in|as|this|that|it|them|one|me|again|more|please|kana|hiragana|"
                       r"katakana|romaji|kanji|japanese|example|real|instance)\b", re.I)
# a bare word after the rule's own note — "now daughter", "and star", "winter" — is the
# next word ("now daughter" went to the LLM, which gave Chinese, an invented
# reading and "mac sí"); not an answer, a thanks, a question or another request
_NOT_NEXT_BARE = re.compile(
    r"^(?:yes|yeah|yep|no|nope|ok|okay|fine|thanks|thank you|cheers|great|cool|nice|good|"
    r"right|wrong|correct|sure|please|stop|cancel|wait|hello|hi|hey|mowca|sorry|repeat|"
    r"louder|quieter|why|what|who|how|when|where|which|the weather|weather|time|news|"
    r"battery|music|dzi[ęe]ki|tak|nie|dobra|super|czekaj|stop)\b", re.I)
_IN_JP = re.compile(r"\b(?:how (?:do|would|to) (?:you |i )?say|what(?:'s| is)|say|write|"
                    r"show(?: me)?)\s+[\"'“]?(?P<w>[a-z][a-z' -]{0,30}?)[\"'”]?\s+in "
                    r"(?:japanese|kanji|kana|hiragana|katakana)\b", re.I)
# "coal in hiragana" — the word alone, not "show this in kana" (glyphs.py's)
_IN_JP_BARE = re.compile(r"^\W*[\"'“]?(?P<w>[a-z][a-z' -]{0,30}?)[\"'”]?\s+in "
                         r"(?:japanese|kanji|kana|hiragana|katakana)\b\W*$", re.I)
_NOT_A_WORD = re.compile(r"^(?:show|display|draw|put|how|what|tell|give|and|now|"
                         r"then|also|no|not)\b|\b(?:this|that|it|them|one|me)$", re.I)
_LEAD = re.compile(r"^(?:the |a )?(?:kanji|word|japanese|characters?) (?:for|of) ", re.I)
# the English in the picker's own label: "the kanji for daughter, read as jōshi"
_LABEL_ENGLISH = re.compile(r"\b(?:for|of|meaning|means)\s+(?:the\s+|a\s+|an\s+)?[\"'“]?"
                            r"(?P<w>[a-z][a-z' -]{1,30}?)[\"'”]?"
                            r"(?=\s*[,.;:(]|\s+(?:read|in|written)\b|\s*$)", re.I)
_BUILT = re.compile(r"\b(?:built|made (?:of|up|from)|compos\w*|consist\w*|components?|parts|"
                    r"radicals?|elements|structure|decompos\w*|strokes?|what(?:'s| is) "
                    r"in it)\b", re.I)
_MEAN = re.compile(r"\b(?:mean|meaning|means|stand for|stands for|signif\w*|translat\w*)\b",
                   re.I)
_READ = re.compile(r"\b(?:read|reading|readings|pronounc\w*|say it|how do you say)\b", re.I)
_LEVEL = re.compile(r"\b(?:jlpt|level|grade|common|frequen\w*|how often|rare|school)\b", re.I)
_EXAMPLE = re.compile(r"\b(?:examples?|sentences?|in a sentence|used|usage|use it|use this|"
                      r"context)\b", re.I)
_THIS = re.compile(r"\b(?:this|that|the|it) (?:kanji|character|word|one|symbol)\b|"
                   r"\b(?:is|does|was|about) (?:it|this|that)\b|\b(?:it|this|that)\b", re.I)
_SHOW = re.compile(r"\b(?:show|display|draw|write|put)\b", re.I)
# "show me the ability one", "the fire kanji", "the ability part": a part by its meaning
_PART_BY_NAME = re.compile(r"\b(?:the|that) (?P<name>[a-z][a-z ]{1,30}?) (?:one|kanji|character|"
                           r"part|component|radical)\b", re.I)
_JAPANESE_ASK = re.compile(r"\b(?:japanese|kanji|kana|hiragana|katakana|romaji|furigana|"
                           r"on-?reading|kun-?reading|jlpt)\b", re.I)
_JP_RUN = re.compile(r"[぀-ヿ一-鿿々]+")
# "how do you say that in Japanese?" — the word meant is the one just talked about
_POINT = re.compile(r"\b(?:how (?:do|would|to) (?:you |i )?say|what(?:'s| is)|say|write)\s+"
                    r"(?:that|it|this)(?: word)?\s+in (?:japanese|kanji)\b|"
                    r"\bthe (?:japanese|kanji) (?:for|of) (?:that|it|this)\b", re.I)
_ROMAJI_WORD = re.compile(r"[A-Za-zāīūēōĀĪŪĒŌ']{4,}")
RECENT_S = 300.0
# a number in the turn: a sum or a word problem, not a question about the word just shown —
# "75 apples… divide each into three pieces. How many pieces will you have?" got the
# railway's dictionary entry, "pieces" read as a kanji's parts
# "one" left out: "that one", "the fire one"
_NUMBER = re.compile(r"\d|\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|"
                     r"twelve|\w+teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|"
                     r"hundred|thousand|million|half|dozen)\b", re.I)


def turn_said(messages: list[dict]) -> str:
    """What the person said since Mowca's last reply: one turn can be several messages
    ("If you have… seventy-five apples…", "How many pieces will you have?")."""
    from mowca.clock import said_by_person, unstamp

    parts = []
    for m in reversed(messages):
        content = m.get("content")
        if m.get("role") != "user" or not isinstance(content, str):
            break
        if said_by_person(content):
            parts.append(unstamp(content).split("\n")[0])
    return " ".join(reversed(parts))

NOTE = ("[Japanese, from the dictionary — the only facts to use about it; say each reading "
        "aloud in romaji, as given in brackets, and never spell out kana; add nothing the "
        "note does not say, and if it does not answer what was asked, say the dictionary "
        "does not say: {facts}]")
NOT_FOUND = ('[Japanese, from the dictionary: "{what}" is not in it. Say so in one sentence '
             "and do not offer a kanji or a reading from memory.]")
SHOWN_WORD = ('[Showing on the screen now: "{text}", and in turn its reading {reading}. Say '
              "the word and its reading from the facts in one short sentence of your own, not "
              'the same way every time — not "the kanji for X is on the screen".]')
SHOWN_PARTS = ("[Showing on the screen now: the parts of {kanji} side by side, {parts}. Name "
               "each with its meaning from the facts; do not describe the screen.]")
SHOWN_SENTENCE = ('[Showing on the screen now: the sentence "{jp}" scrolling across; say it '
                  "and give its English from the facts; do not describe the screen.]")
MARKS = ("[Japanese, from the dictionary",)


class Talk:
    """What the rule last spoke of — "it", "the ability one" refer to this."""

    def __init__(self) -> None:
        self.subject, self.reading, self.at = "", "", -1e9
        self.parts: dict[str, str] = {}          # a part's meaning word -> the part

    def remember(self, subject: str, reading: str, parts: dict[str, str], now: float) -> None:
        if subject in self.parts.values():       # "the ability one", then "the fire one":
            parts = {**self.parts, **parts}      # the parent's parts stay known
        self.subject, self.reading, self.parts, self.at = subject, reading, parts, now

    def recent(self, now: float) -> bool:
        return bool(self.subject) and now - self.at <= RECENT_S


LAST = Talk()


def asked_english(said: str) -> str | None:
    """The English word asked for in Japanese: "the kanji for coal", "how do you say coal
    in Japanese"."""
    m = _FOR.search(said) or _IN_JP.search(said) or _IN_JP_BARE.match(said)
    if not m:
        return None
    w = _LEAD.sub("", m.group("w").strip(" '\"“”"))
    if _NOT_A_WORD.search(w):
        return None
    if not w or w.lower() in ("this", "that", "it", "me", "something", "the following"):
        return None
    return w


def mentioned_word(desk: Desk, texts: list[str]) -> str | None:
    """A Japanese word in what was just said (the person's last message, then Mowca's
    last reply): written in Japanese, or in romaji the dictionary knows and that is not
    an English word — "Fukubukuro" → 福袋 ("how do you say that in
    Japanese?" after it was talked about drew the rule's own older word, 景品)."""
    for text in texts:
        for run in _JP_RUN.findall(text):
            if desk.word(run, 1):
                return run
        for token in _ROMAJI_WORD.findall(text):
            kana = kana_of(token)
            if not kana or len(kana) < 3:
                continue
            entries = desk.word(kana, 1)
            if entries and not desk.words_for(token.lower(), 1):
                top = entries[0]
                return top["kanji"][0] if top["kanji"] else top["readings"][0]
    return None


def next_english(said: str) -> str | None:
    """The English word of a follow-up right after one was answered from the dictionary:
    "and for winter?", "now for winter", "for winter", "now daughter", "winter" — None
    for "and for this one", "and for example", "and in romaji", "thanks", "and the
    time?" or anything that is not that shape (a bare word is one or two words)."""
    m = _NEXT.match(said)
    if not m:
        return None
    w = m.group("w").strip(" '\"“”")
    if not w or _NOT_A_WORD.search(w) or _NEXT_NOT.match(w):
        return None
    if not m.group("for") and (len(w.split()) > 2 or _NOT_NEXT_BARE.match(w)):
        return None
    return w


def reading_of(desk: Desk, subject: str, entries: list[dict] | None = None) -> str:
    """The kana to show under a word or kanji: the word's reading, else the kanji's
    first kun-reading (its dots and hyphens gone), else its on-reading."""
    if entries:
        return entries[0]["readings"][0]
    words = desk.word(subject, 1)
    if words and words[0]["kanji"] and words[0]["kanji"][0] == subject:
        return words[0]["readings"][0]
    k = desk.kanji(subject) if _KANJI_CHAR.match(subject) else None
    if k:
        for r in k["kun"] + k["on"]:
            return r.replace(".", "").strip("-")
    return ""


def parts_map(desk: Desk, text: str) -> dict[str, str]:
    """Each part of the kanji in `text`, by every word it could be called by ("fire",
    "ability", "capital city", "capital") — for "show me the ability one"."""
    out: dict[str, str] = {}

    def walk(node: dict, depth: int) -> None:
        for p in node.get("parts") or []:
            k = desk.kanji(p["e"])
            for meaning in (k["meanings"] if k else []):
                key = _gloss_key(meaning)
                if key:
                    out.setdefault(key, p["e"])
                    for w in key.split():
                        if len(w) > 3:
                            out.setdefault(w, p["e"])
            if depth < 1:
                walk(p, depth + 1)

    for ch in text:
        tree = desk.components(ch) if _KANJI_CHAR.match(ch) else None
        if tree:
            walk(tree, 0)
    return out


def part_asked(said: str, parts: dict[str, str]) -> str | None:
    """The part meant by "show me the ability one", "the fire kanji", "show me 能"."""
    if not parts:
        return None
    for run in _JP_RUN.findall(said):
        if run in parts.values():
            return run
    low = said.lower()
    if not (_SHOW.search(said) or _PART_BY_NAME.search(said)):
        return None
    m = _PART_BY_NAME.search(said)
    names = [m.group("name").lower()] if m else []
    names += sorted(parts, key=len, reverse=True)
    for name in names:
        if name in parts and re.search(rf"\b{re.escape(name)}\b", low):
            return parts[name]
    return None


def subject_of(said: str, on_screen: str = "", recent: str = "") -> str | None:
    """The Japanese asked about: written in the message, or "this kanji" — what the rule
    last spoke of, else what is on the screen."""
    m = _JP_RUN.search(said)
    if m:
        return m.group(0)
    aspect = any(r.search(said) for r in (_BUILT, _MEAN, _READ, _LEVEL, _EXAMPLE))
    if not _THIS.search(said) and not (aspect and recent):
        return None                 # "give me a sample sentence" right after 夏: about 夏
    if recent:
        return recent
    m = _JP_RUN.search(on_screen)
    return m.group(0) if m else None


_KANA_CHAR = re.compile(r"[぀-ヿ]")
_MARKS = str.maketrans({"。": ". ", "、": ", ", "「": '"', "」": '"', "『": '"', "』": '"',
                        "\uff1f": "? ", "\uff01": "! ", "・": " "})
_BRACKET = re.compile(r"\s*\(([^()]*)\)")


def spoken(text: str, desk: Desk | None = None) -> str:
    """What an English voice is given to say for a reply with Japanese in it: kana as
    romaji, a word with kanji as its reading in romaji when the dictionary knows it (else
    left out — the voice can't read it), and a bracket that only repeats what was just
    said dropped: "景品 (けいひん, keihin)" → "keihin" (the LLM wrote けいひん
    in its reply for the English voice to read). The screen and the conversation keep
    the Japanese; ~1 ms a word."""
    if not _JP.search(text):
        return text

    def run(m: re.Match) -> str:
        part, pieces, kana, i = m.group(0), [], "", 0
        while i < len(part):
            if _KANA_CHAR.match(part[i]) and part[i] != "々":
                kana += part[i]
                i += 1
                continue
            if kana:
                pieces.append(romaji(kana))
                kana = ""
            for j in range(min(len(part), i + 8), i, -1):      # the longest word known
                reading = reading_of(desk, part[i:j]) if desk is not None else ""
                if reading:
                    pieces.append(romaji(reading))
                    i = j
                    break
            else:
                i += 1
        if kana:
            pieces.append(romaji(kana))
        return " ".join(pieces)

    out = _JP_RUN.sub(run, text.translate(_MARKS))

    def echo(m: re.Match) -> str:
        said = m.string[:m.start()].rstrip().lower()
        parts = [p.strip().lower() for p in m.group(1).split(",") if p.strip()]
        return "" if parts and all(said.endswith(p) for p in parts) else m.group(0)

    out = _BRACKET.sub(echo, out)
    return re.sub(r"\s{2,}", " ", re.sub(r"\s+([.,!?])", r"\1", out)).strip()


def for_voice(desk: Desk | None):
    """spoken(), as a text transformer for a TTS service (add_text_transformer)."""
    async def transform(text: str, aggregation_type) -> str:
        return spoken(text, desk)
    return transform


def word_pixels(text: str, reading: str):
    """The kanji full size for KANJI_S, then its reading in kana for KANA_S, round and
    round for WORD_SHOW_S (glyphs.Alternating) — or None when the font lacks either, so the
    word is drawn alone for the usual time."""
    from mowca import glyphs

    if not reading or reading == text:
        return None
    kanji, kana = glyphs.render(text), glyphs.render(reading)
    if not kanji or not kana:
        return None
    return glyphs.Alternating([(kanji, KANJI_S), (kana, KANA_S)], WORD_SHOW_S)


def dress(desk: Desk):
    """For glyphs.Writer: a Japanese word drawn by anyone — the rule, the show_text tool —
    gets its kanji and kana in turn, when the dictionary knows its reading."""
    def pixels(text: str):
        if not _JP.search(text) or " " in text or not desk.ready():
            return None
        return word_pixels(text, reading_of(desk, text))

    return pixels


def _show_word(show, text: str, reading: str, about: str) -> str:
    pixels = word_pixels(text, reading)
    show(text, about, "", False, pixels)
    return SHOWN_WORD.format(text=text, reading=reading) if pixels else \
        (f'[Showing on the screen now: "{text}". Say what it is from the facts in one short '
         "sentence of your own, not the same way every time; do not describe the screen.]")


def _show_sentence(show, jp: str, word: str) -> str:
    """An example sentence scrolling across, SCROLL_PASSES times."""
    from mowca import glyphs

    strip = glyphs.render_scrolling(jp, SCROLL_PX_S, SCROLL_PASSES)
    if strip is None:
        return ""
    show(jp, f"an example sentence with {word}", "", False, strip)
    return SHOWN_SENTENCE.format(jp=jp)


def _show_parts(desk: Desk, show, kanji: str) -> str:
    from mowca import glyphs

    tree = desk.components(kanji)
    parts = [p["e"] for p in (tree or {}).get("parts") or []][:4]
    if not parts:
        return ""
    text = " ".join(parts)
    pixels = glyphs.render(text)
    if pixels is None:
        return ""
    show(text, f"the parts of {kanji}", "", False, pixels)
    return SHOWN_PARTS.format(kanji=kanji, parts=" and ".join(parts) if len(parts) <= 2
                              else ", ".join(parts[:-1]) + " and " + parts[-1])


def _word_note(desk: Desk, entries: list[dict], show, about: str, talk: Talk,
               now: float) -> str:
    """The note for a word looked up, the word drawn with its reading, and remembered."""
    top = entries[0]
    form = top["kanji"][0] if top["kanji"] else top["readings"][0]
    reading = top["readings"][0]
    shown = _show_word(show, form, reading if form != reading else "",
                       f"{about}: {form}, read {romaji(reading)}") if show else ""
    talk.remember(form, reading, parts_map(desk, form), now)
    return NOTE.format(facts=word_facts(entries)) + ("\n" + shown if shown else "")


def note_for(desk: Desk, said: str, on_screen: str = "", show=None,
             now: float | None = None, screen_newer: bool = False,
             talk: Talk | None = None, followed: bool = False,
             before: list[str] | None = None) -> str | None:
    """The dictionary's note for a question about Japanese, or None when it is not one.
    With `show` (glyphs.Writer.put) the word is drawn with its reading in kana beneath,
    and a question about a kanji's parts draws the parts themselves. `followed`: the
    person's message before this one was answered by this rule, so "and for winter?"
    asks for the next word. `before`: what was said since — the person's last message
    and Mowca's last reply — where "say that in Japanese" finds its word when the rule
    did not answer the last turn."""
    import time

    now = time.monotonic() if now is None else now
    talk = LAST if talk is None else talk
    recent = talk.subject if talk.recent(now) and not screen_newer else ""
    english = asked_english(said) or (next_english(said) if followed else None)
    if english:
        entries = desk.words_for(english, kanji_first=bool(re.search(r"\bkanji\b", said, re.I)))
        if entries:
            return _word_note(desk, entries, show, f"the Japanese for {english}", talk, now)
        return NOT_FOUND.format(what=english) if _JAPANESE_ASK.search(said) else None
    if not followed and _POINT.search(said):
        # the last turn was not this rule's: "that" is what was said since, not its word
        word = mentioned_word(desk, before or [])
        if word is None:
            return None
        return _word_note(desk, desk.word(word, 3), show, f"the Japanese for {word}", talk,
                          now)
    if recent:
        part = part_asked(said, talk.parts)
        if part:
            reading = reading_of(desk, part)
            shown = _show_word(show, part, reading, f"{part}, a part of {talk.subject}") \
                if show else ""
            talk.remember(part, reading, parts_map(desk, part), now)
            facts = kanji_facts(desk, part) or f"{part} has no entry of its own"
            return NOTE.format(facts=facts) + ("\n" + shown if shown else "")
    subject = subject_of(said, on_screen, recent)
    if subject is None:
        return None
    aspects = [bool(r.search(said)) for r in (_BUILT, _MEAN, _READ, _LEVEL, _EXAMPLE)]
    from_context = subject not in said
    if from_context and (not any(aspects) or (_SHOW.search(said) and not aspects[0])):
        return None                        # "show this in kana": glyphs.py's
    if len(subject) > 4 and not desk.word(subject, 1):
        pair = desk.example_pair(subject)
        if pair:                           # the sentence scrolling by, asked about
            return NOTE.format(facts=f'the sentence "{pair[0]}" means: {pair[1]}')
    if not from_context and not any(aspects) and not _JAPANESE_ASK.search(said):
        return None                        # Japanese in passing, no question about it
    facts = []
    entries: list[dict] = []
    if _KANJI_CHAR.match(subject):
        facts.append(kanji_facts(desk, subject, parts=True))
        entries = desk.word(subject, 1)
        if entries and (aspects[4] or not facts[0]):
            facts.append(word_facts(entries, 1))
    else:
        entries = desk.word(subject, 3)
        if entries:
            facts.append(word_facts(entries))
        if (aspects[0] or not entries) and all(_KANJI_CHAR.match(c) for c in subject):
            facts.extend(kanji_facts(desk, c, parts=False) for c in subject[:3])
    pairs = desk.examples(subject, 2) if aspects[4] or not any(facts) else []
    if pairs:
        facts.append(examples_words(pairs))
    facts = [f for f in facts if f]
    if not facts:
        return NOT_FOUND.format(what=subject)
    reading = reading_of(desk, subject, entries if entries and entries[0]["kanji"]
                         and entries[0]["kanji"][0] == subject else None)
    shown = ""
    if show:
        if aspects[4] and pairs:
            shown = _show_sentence(show, pairs[0][0], subject)
        elif aspects[0] and _KANJI_CHAR.match(subject):
            shown = _show_parts(desk, show, subject)
        elif subject != on_screen or not from_context:
            shown = _show_word(show, subject, reading, kanji_facts(desk, subject, parts=False)
                               [:80] if _KANJI_CHAR.match(subject) else "")
    talk.remember(subject, reading, parts_map(desk, subject), now)
    return NOTE.format(facts=" ".join(facts)) + ("\n" + shown if shown else "")


# --------------------------------------------------------------------- tools ----

def tools(desk: Desk) -> list:
    from mowca.tools import Tool

    def lookup(text: str) -> str:
        text = text.strip()
        if not desk.ready():
            return "the Japanese dictionary is not built yet; say you can't check"
        if _JP.search(text):
            if _KANJI_CHAR.match(text):
                facts = kanji_facts(desk, text)
                words = desk.word(text, 1)
                return (facts + (" " + word_facts(words, 1) if words else "")) or \
                    f"{text} is not in the dictionary"
            words = desk.word(text)
            return word_facts(words) if words else f"{text} is not in the dictionary"
        words = desk.words_for(text, 4)
        return word_facts(words, 4) if words else \
            f'no Japanese word glossed "{text}" in the dictionary'

    def examples(word: str) -> str:
        pairs = desk.examples(word.strip(), 3)
        return examples_words(pairs) if pairs else \
            f"no example sentence with {word} in the dictionary"

    return [Tool("japanese_lookup", "Look up Japanese in the dictionary: an English word (its "
                 "Japanese words, readings in kana and romaji, parts of speech, which are "
                 "common), a Japanese word, or one kanji (its meanings, readings, strokes, "
                 "grade, JLPT level and the parts it is built of). Never give Japanese "
                 "from memory.",
                 {"text": {"type": "string", "description": "an English word, a Japanese "
                                                             "word or a single kanji"}},
                 ["text"], lookup),
            Tool("japanese_examples", "Example sentences using a Japanese word or kanji, "
                 "with English translations, from the Tatoeba corpus.",
                 {"word": {"type": "string"}}, ["word"], examples)]


# ---------------------------------------------------------------------- rule ----

try:
    from mowca.inject import ContextInjector

    class JapaneseInjector(ContextInjector):
        """ "What's the kanji for cloud?", "how is this kanji built?", "what does 石炭
        mean?": the dictionary's facts, before the LLM — and the word drawn with its
        reading, or a kanji's parts drawn, when a writer is given."""

        marks = MARKS
        varied = True

        def __init__(self, desk: Desk, log: Callable[[str], None] | None = None, show=None):
            super().__init__()
            self._desk, self._log, self._show = desk, log or (lambda m: None), show

        async def note(self, text: str, messages: list[dict]) -> str | None:
            import time

            from mowca import glyphs
            from mowca.clock import said_by_person, unstamp

            said = unstamp(messages[-1]["content"]).split("\n")[0]
            now = time.monotonic()
            on_screen = glyphs.LAST_TEXT[0] if glyphs.LAST_SHOWN[0] == "text" \
                and glyphs.shown_recently() and _JP.search(glyphs.LAST_TEXT[0]) else ""
            about_recent = (bool(on_screen) or LAST.recent(now)) \
                and not _NUMBER.search(turn_said(messages)) and bool(
                _THIS.search(said) or _BUILT.search(said) or _MEAN.search(said)
                or _READ.search(said) or _EXAMPLE.search(said) or _PART_BY_NAME.search(said))
            # the person's message before this one carries this rule's note: "and for
            # winter?" is the next word
            before = next((m["content"] for m in reversed(messages[:-1])
                           if m.get("role") == "user" and isinstance(m.get("content"), str)
                           and said_by_person(m["content"])), "")
            followed = MARKS[0] in before
            reply = next((m["content"] for m in reversed(messages[:-1])
                          if m.get("role") == "assistant" and isinstance(m.get("content"), str)),
                         "")
            since = [unstamp(before).split("\n")[0], reply] if not followed else []
            if not (_JAPANESE_ASK.search(said) or _JP.search(said) or about_recent
                    or (followed and next_english(said))):
                return None
            if not self._desk.ready():
                return None
            screen_newer = bool(on_screen) and glyphs.SHOWN_AT[0] > LAST.at + 1.0 \
                and on_screen != LAST.subject
            note = await asyncio.to_thread(note_for, self._desk, said, on_screen, self._show,
                                           now, screen_newer, None, followed, since)
            if note:
                self._log(f"japanese: {note[:160]}")
            return note
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    JapaneseInjector = None  # type: ignore[assignment,misc]


if __name__ == "__main__":        # python -m mowca.japanese build — the dictionary, now
    import sys
    import tomllib

    from mowca.external import open_external

    cfg = tomllib.loads(Path(sys.argv[2] if len(sys.argv) > 2 else "config.toml").read_text())
    ext = open_external(cfg.get("external", {}), log=print)
    if ext is None:
        sys.exit("[external] is off in the config")
    Desk(ext, log=print).build()
