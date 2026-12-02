"""Trivia: "give me a trivia question", "quiz me", "a world knowledge question" — one
question from one of the house's own resources, judged against that resource's answer.

asked for trivia, the LLM asked back what it had just been told (the
Japanese for Monday, with the reading inside the question), then Alex's own family out
of the memory notes, called a right answer "Close" (and put "5 children" on the screen),
and marked "tigh" wrong for house when the Irish dictionary has it as a form of teach.
The screen's captioner had proposed "Dublin" for "What's the capital of Ireland?". So:

- the question is drawn from a resource, never from the conversation or the memory
  store: a random article from the house's copy of Wikipedia (kiwix-serve's /random),
  a common word from the Japanese or the Irish dictionary, a kanji by JLPT level, an
  item from this week's news archive, or a town from the GeoNames list (which county?);
- the answer is kept here, not given to the LLM when it asks — it cannot leak it;
- the next thing the person says is judged here, by the resource's own forms (tigh is
  teach; getsuyou is 月曜日): right, close or wrong — the LLM only words the verdict;
- the screen shows the kind of question while it is open and the answer once judged;
- the ledger (provenance.py) records which resource each question came from;
- a trivia note claims the message (inject.CLAIMS): the rule runs before the request
  rules, and none of them reads the answer as a request — "Cork" for "Which county is
  Passage West in?" had also brought the day's Cork news.

Kinds are picked by what is asked for ("a language question", "quiz me on kanji", "a
news question") or at random, never the same kind twice running. "Another one", "next",
"more" within RECENT_S of a question ask for another.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import random
import re
import time
import unicodedata
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from mowca import provenance

RECENT_S = 300.0        # an open question waits this long for its answer; "another one"
                        # this long after the last one asks for another
MAX_WORDS = 8           # an answer is short: more words is talk of something else
RIGHT, CLOSE = 0.85, 0.6    # how alike (difflib) a said answer and the answer must be
NEWS_DAYS = 7           # news questions come from items this recent …
NEWS_IMPORTANCE = 3     # … of at least this importance (1–5)
TOWN_PEOPLE = 5000      # towns asked about have at least this many people
QUESTION_TRIES = 3      # articles or items tried for one question the LLM writes well
TITLE_WORDS = 4         # an article's title longer than this is a phrase, not an answer
# KANJIDIC's JLPT levels are the old four (4 the easiest); N5 and N4 asked for are its 4
OLD_JLPT = {5: 4, 4: 4, 3: 3, 2: 2, 1: 1}

CAPTIONS = {"wikipedia": "Wikipedia quiz", "japanese": "Japanese quiz", "irish": "Irish quiz",
            "kanji": "Kanji quiz", "news": "News quiz", "places": "Ireland quiz"}
MARKS = ("[Trivia",)

ASK_NOTE = ('[Trivia question, from {resource}: ask them exactly this, and nothing else — no '
            "hint, no choices, no explanation, and never the answer, which is kept outside "
            'this conversation until they answer: "{text}"]')
NO_QUESTION_NOTE = ("[Trivia: no question could be made right now — {why}. Say so in one "
                    "sentence; never make one up from what you know or from this "
                    "conversation.]")
JUDGED_NOTE = ('[Trivia — your question "{text}" (from {resource}) was answered "{said}": '
               "{verdict} {tell} The facts: {facts}. One or two short sentences; you may offer "
               "another question.]")
TELL = {"right": "Say they are right, and give the answer in full: {answer}.",
        "close": "Say they were close but not quite, and give the answer in full: {answer}.",
        "wrong": "Say plainly it is wrong — never 'close' — and give the answer: {answer}.",
        "pass": "They gave up: give the answer: {answer}."}
VERDICT = {"right": "RIGHT.", "close": "CLOSE.", "wrong": "WRONG.", "pass": "NOT ANSWERED."}
SHOWN_NOTE = '\n[Showing on the screen now: "{text}" — do not describe the screen.]'

LAST_RESOURCE = [""]    # what the last question came from (provenance.describe_note)

# ------------------------------------------------------------------- asking ----

_QUIZ = re.compile(r"\b(?:trivia|quiz(?:zes)?|przepytaj|zagadk\w*)", re.I)
_ASK = re.compile(
    r"\b(?:(?:test|challenge|quiz) me|ask me (?:a |another |one more |some |any )?"
    r"(?:question|something|anything|one)|(?:general|world) knowledge questions?|"
    r"(?:knowledge|language|news|geography|history|science|wikipedia|japanese|irish|kanji|"
    r"vocabulary|places) questions?|zadaj mi (?:jakieś )?pytanie|pytanie (?:z wiedzy|na "
    r"wiedzę))\b", re.I)
_NOT = re.compile(r"\b(?:i have|i've got|i got|my|his|her|their|about|regarding|answer(?:ed)?|"
                  r"what(?:'s| is| was)) (?:a |the |this |that )?(?:\w+ )?questions?\b|"
                  r"\bquestions? (?:about|on|for|regarding|is|was)\b", re.I)
_MORE = re.compile(r"^\W*(?:(?:and|ok(?:ay)?|so|yes|yeah|sure|please)[\s,]+)*(?:another(?: one| "
                   r"question)?|one more|next(?: one| question)?|more(?: questions?)?|again|keep "
                   r"going|go on|continue|hit me|jeszcze(?: jedno| raz)?|następne|dalej|kolejne)"
                   r"(?:[\s,]+(?:please|one|question|proszę))*\W*$", re.I)
_KIND = (
    ("places", re.compile(r"\b(?:irish (?:places|towns|counties|cities|geography)|places|towns|"
                          r"counties|geography of ireland|about ireland|ireland)\b", re.I)),
    ("kanji", re.compile(r"\bkanji\b", re.I)),
    ("japanese", re.compile(r"\bjapan(?:ese)?\b", re.I)),
    ("irish", re.compile(r"\b(?:irish|gaeilge|gaelic)\b", re.I)),
    ("news", re.compile(r"\b(?:news|current affairs|headlines|this week)\b", re.I)),
    ("wikipedia", re.compile(r"\b(?:wikipedia|world knowledge|general knowledge|history|"
                             r"science|geography|the world|general)\b", re.I)),
    ("language", re.compile(r"\b(?:languages?|words?|vocabulary|translation)\b", re.I)),
)
_LEVEL = re.compile(r"\b(?:jlpt ?|level |n)([1-5])\b", re.I)


def asks(said: str, recent: bool = False) -> bool:
    """A trivia question asked for — or, right after one, "another one"."""
    if _QUIZ.search(said):
        return True
    if _ASK.search(said) and not _NOT.search(said):
        return True
    return recent and bool(_MORE.match(said))


def kind_of(said: str) -> str:
    """The kind asked for ("a news question", "quiz me on kanji"), "language" for either
    dictionary, or "" for any."""
    for kind, rx in _KIND:
        if rx.search(said):
            return kind
    return ""


def level_of(said: str) -> int | None:
    m = _LEVEL.search(said)
    return int(m.group(1)) if m else None


# ------------------------------------------------------------------ judging ----

_PASS = re.compile(r"^\W*(?:i (?:don'?t|do not) know|no idea|not sure|pass|skip|i give up|"
                   r"give up|tell me|what(?:'s| is) (?:it|the answer)|nie wiem|poddaj[eę] się|"
                   r"nie mam pojęcia)\b", re.I)
_QUESTION = re.compile(r"^\W*(?:what|who|where|when|how|why|which|can|could|do|does|did|are|"
                       r"will|would|should|tell me|give me|show me|set|play|remind|co|jak|"
                       r"gdzie|kiedy|kto|dlaczego|czy)\b", re.I)
_NOT_ANSWER = re.compile(r"^\W*(?:thanks|thank you|ok(?:ay)?|cool|nice|great|good|fine|hello|"
                         r"hi|hey|stop|never mind|forget it|cancel|enough|dzięki|dziękuję|dobra|"
                         r"wystarczy)\b\W*$", re.I)
_NUMBERS = {w: str(i) for i, w in enumerate(
    ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
     "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
     "nineteen", "twenty"))}
_DROP = re.compile(r"\b(?:the|a|an|county|co|it'?s|it is|that'?s|that is|i think|i'?d say|maybe|"
                   r"probably|is it|was it|hmm+|um+|uh+|chyba|to jest|jest)\b")


def norm(text: str) -> str:
    """Lower case, no accents, no punctuation, small numbers as digits, no article or
    hedge: "It's Dublin, I think" -> "dublin"; "getsuyōbi" -> "getsuyobi"."""
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    t = _DROP.sub(" ", f" {t} ")             # before the apostrophes go: "it's", "that's"
    t = re.sub(r"[^\w\s]", " ", t)
    t = " ".join(_NUMBERS.get(w, w) for w in t.split())
    return re.sub(r"\s+", " ", t).strip()


@dataclass
class Question:
    kind: str
    text: str                 # as asked
    answer: str               # as told after
    accepted: list[str]       # answers that count (normalised when judged)
    facts: str                # one line told with the verdict
    resource: str             # provenance words
    caption: str = ""         # on the screen while open ("Ireland quiz"); "" when drawn
    shown: str = ""           # the note for what the screen shows when asked (kanji drawn)
    draw: str = ""            # the writing drawn once judged (the kanji, the word); else
    at: float = 0.0           # the answer is captioned
    check: Callable[[str], bool] | None = None    # the resource's own test (tigh for teach)


def judge(q: Question, said: str) -> str | None:
    """"right" | "close" | "wrong" | "pass" — or None when what was said is not an
    answer (a question, a request, small talk, too long): the question is dropped."""
    s = said.strip()
    if _PASS.match(s):
        return "pass"
    if asks(s) or _MORE.match(s) or _QUESTION.match(s) or _NOT_ANSWER.match(s):
        return None
    n = norm(s)
    if not n or len(n.split()) > MAX_WORDS:
        return None
    if q.check is not None and q.check(s):
        return "right"
    best = 0.0
    asked = _tokens(q.text)
    said_t = _tokens(n, generic=False)
    if said_t and said_t <= asked:        # "Nevada" for Tonopah, Nevada: the question's
        return "wrong"                    # own words, however alike the answer
    for acc in q.accepted:
        a = norm(acc)
        if not a:
            continue
        if n == a or re.search(rf"(?<!\w){re.escape(a)}(?!\w)", n):
            return "right"
        # the telling words: "Kilcoe" for Kilcoe Castle, "Adrian" for Pope Adrian VI —
        # all of what they said is in the answer, it is at least half of the answer's
        # telling words, and it adds to what the question itself said ("pope" does not)
        telling = _tokens(a, generic=False)
        if said_t and said_t <= telling and len(said_t) >= len(telling) / 2 \
                and said_t - asked:
            return "right"
        # how alike, with the kind of thing left out of both ("castle" made Blarney
        # Castle close to Kilcoe Castle); a word alone too: "it was dublin i believe"
        a_t = " ".join(w for w in a.split() if w not in _GENERIC) or a
        n_t = " ".join(w for w in n.split() if w not in _GENERIC) or n
        best = max(best, difflib.SequenceMatcher(None, n_t, a_t).ratio())
        if len(a_t) >= 4:
            best = max(best, *(difflib.SequenceMatcher(None, w, a_t).ratio()
                               for w in n_t.split()))
    if best >= RIGHT:
        return "right"
    return "close" if best >= CLOSE else "wrong"


# ------------------------------------------------------- the LLM writes a question ----

QUESTION_PROMPT = (
    "You write one trivia question for a spoken quiz. You are given facts and the answer. "
    "Write one question, one sentence of at most 30 words, that a well-read person could "
    "answer with exactly that answer from those facts. It must be a question: begin with "
    "Which, What, Who, Where or When and end with a question mark — never a statement like "
    "'This town …'. Never use the answer or any word of it in the question; no choices, no "
    "hints, nothing else. Reply with the question only.")
# not for a household quiz: a random article may be about anything (one was "Rape")
_UNSUITABLE = re.compile(r"\b(?:sex|sexual|sexually|rape|raped|rapist|porn\w*|erotic\w*|genital\w*|"
                         r"incest|p[ae]edophil\w*|prostitut\w*|murder\w*|serial killer|suicide|"
                         r"torture\w*|massacre\w*|genocide|holocaust|terroris\w*|execution\w*|"
                         r"beheading|abuse|cocaine|heroin|methamphetamine)\b", re.I)
NEWS_PROMPT = (
    "You write one quiz question from a news item for a spoken quiz. Pick one short, "
    "definite fact the text states — a name, a place, a number — as the answer, and write "
    "one question, one sentence of at most 30 words, that asks for it and gives enough of "
    "the story to be answerable. Never put the answer or any word of it in the question. "
    "Reply exactly as: Q: <question> | A: <answer of at most five words>")
_STOP = frozenset({"the", "and", "for", "with", "from", "that", "this", "not", "but", "are",
                   "was", "were", "has", "have", "its", "his", "her", "their", "into", "over",
                   "under", "about", "after", "before", "which", "what", "when", "where", "who"})
# the kind of thing, not the thing: "castle" may be in a question about Kilcoe Castle
_GENERIC = frozenset({"county", "city", "town", "village", "river", "lake", "island", "mountain",
                      "castle", "church", "cathedral", "abbey", "bridge", "road", "street",
                      "house", "hall", "palace", "museum", "station", "airport", "hospital",
                      "school", "university", "college", "park", "stadium", "film", "band",
                      "album", "song", "novel", "book", "battle", "war", "treaty", "club",
                      "team", "league", "railway", "company", "state", "national", "united",
                      "north", "south", "east", "west", "saint", "lough", "bay", "point"})


def _chat(llm: dict, system: str, user: str, max_tokens: int = 100,
          timeout: float = 10.0) -> str:
    body = {"model": llm["model"], "max_tokens": max_tokens, "temperature": 0.3,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}]}
    request = urllib.request.Request(llm["base_url"].rstrip("/") + "/chat/completions",
                                     json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            reply = json.load(response)["choices"][0]["message"].get("content") or ""
    except (OSError, ValueError, KeyError, IndexError):
        return ""
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S)
    return " ".join(reply.split()).strip().strip("\"'“”")


def _tokens(text: str, generic: bool = True) -> set[str]:
    return {w[:5] for w in re.findall(r"\w+", norm(text))
            if len(w) >= 4 and w not in _STOP and (generic or w not in _GENERIC)}


def leaks(question: str, answer: str) -> bool:
    """The question gives the answer away: the whole answer is in it, or more than half
    of its telling words are (by their first five letters; not the kind of thing — castle,
    river, county). "Which pope …?" for Pope Adrian VI is fair; "Which Nevada town …?"
    for Tonopah, Nevada too — Tonopah is still to be said."""
    a = norm(answer)
    if a and a in norm(question):
        return True
    telling = _tokens(answer, generic=False)
    return bool(telling) and len(telling & _tokens(question)) > len(telling) / 2


def write_question(llm: dict, facts: str, answer: str,
                   log: Callable[[str], None] | None = None) -> str | None:
    """One question with `answer` as its answer, from the fast LLM — or None when it
    would not come out right (no question mark, too long, the answer given away)."""
    q = _chat(llm, QUESTION_PROMPT, f"Facts: {facts}\nAnswer: {answer}")
    why = ("no question" if not q.endswith("?") or q.count("?") > 1 or "!" in q or ". " in q
           else "too long" if len(q) > 260 else "the answer in it" if leaks(q, answer) else "")
    if why:                           # chatter around it, two sentences, or the answer in it
        if log is not None:
            log(f"trivia: {why} — {q[:120]!r} for {answer!r}")
        return None
    return q


def write_news_question(llm: dict, text: str) -> tuple[str, str] | None:
    """(question, answer) from a news item's text — the answer must be in the text."""
    reply = _chat(llm, NEWS_PROMPT, text, max_tokens=120)
    m = re.match(r"^\W*Q:\s*(.+?)\s*\|\s*A:\s*(.+?)\W*$", reply, re.S)
    if not m:
        return None
    q, a = m.group(1).strip(), m.group(2).strip().rstrip(".")
    words = _tokens(a) or {w[:5] for w in norm(a).split()}
    said = {w[:5] for w in norm(text).split()}
    if not q.endswith("?") or len(a.split()) > 5 or not words or not words <= said \
            or leaks(q, a):
        return None
    return q, a


# --------------------------------------------------------------- the desk ----

class Desk:
    """The resources a question may come from, and the screen."""

    def __init__(self, encyclopedia=None, japanese=None, gaeilge=None, news=None,
                 gazetteer=None, llm: dict | None = None, show=None, writer=None,
                 log: Callable[[str], None] | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.encyclopedia, self.japanese, self.gaeilge = encyclopedia, japanese, gaeilge
        self.news, self.gazetteer, self.llm = news, gazetteer, llm
        self._show = show                 # display.show_answer: a caption
        self._writer = writer             # glyphs.Writer: a kanji or a word drawn
        self._log, self._clock = log or (lambda m: None), clock
        self.why = ""

    def kinds(self) -> list[str]:
        out = []
        if self.encyclopedia is not None and self.llm and self.encyclopedia.local():
            out.append("wikipedia")
        if self.japanese is not None and self.japanese.ready():
            out += ["japanese", "kanji"]
        if self.gaeilge is not None and self.gaeilge.ready():
            out.append("irish")
        if self.news is not None and self.llm:
            out.append("news")
        if self.gazetteer is not None:
            out.append("places")
        return out

    def make(self, kind: str = "", level: int | None = None,
             last: str = "") -> Question | None:
        """A question of `kind` ("" for any but `last`); None with `why` set."""
        kinds = self.kinds()
        if not kinds:
            self.why = "none of the house's resources for questions is available"
            return None
        if kind == "language":
            choices = [k for k in ("japanese", "irish") if k in kinds]
        elif kind:
            choices = [kind] if kind in kinds else []
        else:
            choices = [k for k in kinds if k != last] or kinds
        if not choices:
            self.why = f"there is no resource for {kind} questions here"
            return None
        random.shuffle(choices)
        for k in choices:
            try:
                q = getattr(self, f"_{k}")(level)
            except Exception as exc:                    # one resource failing: the next
                self._log(f"trivia: {k} — {exc!r}")
                q = None
            if q is not None:
                return q
        self.why = f"the {' and '.join(choices)} resource{'s' if len(choices) > 1 else ''} " \
                   f"gave no question"
        return None

    def _wikipedia(self, level) -> Question | None:
        from mowca.encyclopedia import sentences

        tries = QUESTION_TRIES
        while tries > 0:
            article = self.encyclopedia.random()
            if article is None:
                return None
            bare = re.sub(r"\s*\([^)]*\)\s*$", "", article.title).strip()
            if len(bare.split()) > TITLE_WORDS:          # a phrase, not a name: no answer
                self._log(f"trivia: \"{article.title}\" is no answer to say")
                continue
            lead = sentences(article.lead)
            if _UNSUITABLE.search(f"{article.title} {' '.join(lead[:2])}"):
                self._log(f"trivia: \"{article.title}\" is not for a household quiz")
                continue
            tries -= 1
            text = write_question(self.llm, " ".join(lead[:6])[:1500], bare, self._log)
            if text is None:
                continue
            accepted = list(dict.fromkeys([bare, article.title,
                                           re.sub(r"^the\s+", "", bare, flags=re.I)]))
            return Question("wikipedia", text, bare, accepted, " ".join(lead[:2])[:400],
                            provenance.WIKI_ARTICLE.format(title=article.title,
                                                           where=article.where),
                            CAPTIONS["wikipedia"])
        return None

    def _japanese(self, level) -> Question | None:
        from mowca import japanese as jp

        w = self.japanese.random_common()
        if w is None:
            return None
        english = w["english"]
        accepted: list[str] = []
        for e in [w, *self.japanese.words_for(english, 6, kanji_first=True)]:
            for form in e["kanji"] + e["readings"]:
                accepted.append(form)
            for r in e["readings"]:
                rom = jp.romaji(r)
                accepted += [rom, rom.replace("ou", "o").replace("uu", "u")]
        form, reading = w["kanji"][0], w["readings"][0]
        return Question("japanese", f'What is the Japanese word for "{english}"?',
                        f"{form} ({reading}, {jp.romaji(reading)})",
                        list(dict.fromkeys(accepted)), jp.word_facts([w], 1),
                        provenance.JAPANESE_DICT, CAPTIONS["japanese"], draw=form)

    def _kanji(self, level) -> Question | None:
        from mowca import japanese as jp

        k = self.japanese.random_kanji(OLD_JLPT.get(level) if level else None)
        if k is None:
            return None
        lit = k["literal"]
        meanings = [m for m in k["meanings"] if m]
        if not meanings:
            return None
        accepted = []
        for m in meanings:
            accepted += [m, re.sub(r"\s*\(.*?\)", "", m), re.sub(r"^to\s+", "", m)]
        readings = [r.replace(".", "").strip("-") for r in (k["kun"] + k["on"])[:2]]
        read = ", ".join(f"{r} ({jp.romaji(r)})" for r in readings)
        shown = ""
        if self._writer is not None:
            shown = "\n" + self._writer.put(lit, f"a kanji to guess (JLPT level {k['jlpt']} "
                                                 "of 4, 4 the easiest)", quiz=True)
            text = "What does the kanji on the screen mean?"
        else:
            text = f"What does the kanji {lit} mean?"
        return Question("kanji", text, f"{lit} — {', '.join(meanings[:3])}, read {read}",
                        list(dict.fromkeys(accepted)), jp.kanji_facts(self.japanese, lit,
                                                                      parts=False),
                        provenance.JAPANESE_DICT, "", shown=shown, draw=lit)

    def _irish(self, level) -> Question | None:
        from mowca import gaeilge as ga

        w = self.gaeilge.random_noun()
        if w is None:
            return None
        english, word = w["english"], w["word"]
        accepted = list(dict.fromkeys(
            [word, *(e["word"] for e in self.gaeilge.words_for(english, 6))]))
        desk = self.gaeilge
        facts = ga.describe(desk, word, full=False)[0][:400] or ga.entry_words(w)
        return Question("irish", f'What is the Irish for "{english}"?',
                        f"{word}" + (f" ({ga.gender_words(w['gender'])})" if w["gender"]
                                     else ""),
                        accepted, facts, provenance.IRISH_DICT, CAPTIONS["irish"],
                        check=lambda s: desk.variant_of(s, word))

    def _news(self, level) -> Question | None:
        from datetime import date

        now = self._clock()
        items = [it for it in self.news.archive.published_between(now - NEWS_DAYS * 86400, now)
                 if it.importance >= NEWS_IMPORTANCE and (it.gist or it.summary)]
        random.shuffle(items)
        for it in items[:QUESTION_TRIES]:
            body = f"{it.title}. {it.gist or it.summary}"[:1200]
            qa = write_news_question(self.llm, body)
            if qa is None:
                self._log(f"trivia: no good question from news #{it.id}")
                continue
            q, a = qa
            credit = self.news.credit(it)
            day = date.fromtimestamp(it.published).strftime("%A %-d %B")
            return Question("news", f"From this week's news: {q}", a, [a],
                            f"{it.gist or it.summary} ({credit}, {day})"[:400],
                            f"{provenance.news_archive()} ({credit})", CAPTIONS["news"])
        return None

    def _places(self, level) -> Question | None:
        from mowca.places import county_of

        towns = [t for t in self.gazetteer.towns(TOWN_PEOPLE)
                 if county_name(t.county).lower() not in t.name.lower()]
        if not towns:
            return None
        t = random.choice(towns)
        county = county_name(t.county)
        accepted = list(dict.fromkeys([county, county_of(t.county), t.county]))
        return Question("places", f"Which county is {t.name} in?", f"County {county}", accepted,
                        f"{t.name} is in County {county}"
                        + (f", population about {t.population:,}" if t.population else ""),
                        provenance.PLACES, CAPTIONS["places"])

    # -- the screen

    def display(self, q: Question) -> str:
        """What the screen shows while the question is open: the note's line for it."""
        if q.shown:
            return q.shown
        if self._show is None or not q.caption:
            return ""
        self._show(q.caption)
        return SHOWN_NOTE.format(text=q.caption)

    def reveal(self, q: Question) -> str:
        """The answer on the screen once judged: the writing drawn (a kanji, a word with
        its kana in turn) or the answer captioned."""
        if q.draw and self._writer is not None:
            return "\n" + self._writer.put(q.draw, q.answer)
        if self._show is None:
            return ""
        short = re.sub(r"\s*\(.*?\)", "", q.answer).strip()[:18]
        self._show(short)
        return SHOWN_NOTE.format(text=short)


def county_name(county: str) -> str:
    """"Mayo County" -> "Mayo"; "Dublin City", "South Dublin", "Fingal" -> "Dublin"."""
    name = re.sub(r"\s+(?:County|City)$", "", county).strip()
    if re.search(r"\bDublin\b|^Fingal$|Rathdown", name):
        return "Dublin"
    return name


# ---------------------------------------------------------------- the rule ----

OPEN: list[Question | None] = [None]
LAST_AT = [-1e9]
LAST_KIND = [""]


def ask_note(q: Question) -> str:
    return ASK_NOTE.format(resource=q.resource, text=q.text)


def judged_note(q: Question, said: str, verdict: str) -> str:
    return JUDGED_NOTE.format(text=q.text, resource=q.resource, said=said.strip(),
                              verdict=VERDICT[verdict], tell=TELL[verdict].format(answer=q.answer),
                              facts=q.facts)


try:
    from mowca.inject import ContextInjector

    class TriviaInjector(ContextInjector):
        """ "Give me a trivia question": one from a resource, the answer kept here; the
        next thing said is judged against it."""

        marks = MARKS

        def __init__(self, desk: Desk, log: Callable[[str], None] | None = None,
                     clock: Callable[[], float] = time.monotonic) -> None:
            super().__init__()
            self._desk, self._log, self._clock = desk, log or (lambda m: None), clock

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp

            said = unstamp(messages[-1]["content"]).split("\n")[0]
            now = self._clock()
            q = OPEN[0]
            if q is not None and now - q.at > RECENT_S:
                OPEN[0] = q = None
            if q is not None:
                verdict = judge(q, said)
                OPEN[0] = None
                if verdict is not None:
                    LAST_RESOURCE[0] = q.resource
                    shown = await asyncio.to_thread(self._desk.reveal, q)
                    self._log(f"trivia: {verdict} — {said!r} for {q.answer!r} ({q.kind})")
                    return judged_note(q, said, verdict) + shown
                self._log(f"trivia: {said!r} is no answer — the question dropped")
            if not asks(said, recent=now - LAST_AT[0] <= RECENT_S):
                return None
            kind = kind_of(said)
            q = await asyncio.to_thread(self._desk.make, kind, level_of(said), LAST_KIND[0])
            LAST_AT[0] = now
            if q is None:
                self._log(f"trivia: no question — {self._desk.why}")
                return NO_QUESTION_NOTE.format(why=self._desk.why)
            q.at = now
            OPEN[0], LAST_KIND[0], LAST_RESOURCE[0] = q, q.kind, q.resource
            shown = await asyncio.to_thread(self._desk.display, q)
            self._log(f"trivia: {q.kind} — {q.text!r} (the answer: {q.answer!r})")
            return ask_note(q) + shown
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    TriviaInjector = None  # type: ignore[assignment,misc]
