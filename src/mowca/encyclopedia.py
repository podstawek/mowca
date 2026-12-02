# ruff: noqa: RUF001 — IPA marks in the pronunciation-guide pattern are meant
"""Wikipedia's articles: "can you check in Wikipedia what synesthesia is?"

Asked to check Wikipedia, the fast LLM answered from its own memory and the screen
showed the title. Now the article is read, and its lead is the only thing
the LLM may answer from:

- **first the house's own copy**: Alex's nightly download on gpubox keeps Kiwix ZIM
  files of English and Polish Wikipedia (`~/archivedisk/wikipedia`, the `_maxi` ones,
  with the articles as HTML, a title index and a full-text index inside); a kiwix-serve
  container there (`deploy/kiwix/`) answers over the LAN in tens of milliseconds —
  `[sources.kiwix]`: the catalogue (which books, which month), title suggestions, the
  full-text search, an article's page;
- **then Wikipedia online** (`[sources.wikipedia]`, the same API as the news): when the
  container is down, or the local copy has no article under that name — its search
  corrects spellings ("synesthesis" finds Synesthesia), and its extract is plain text;
- the article's lead (up to LEAD_CHARS) and its sections (up to BODY_CHARS — not the
  references, see-also, external links) are kept: the first SENTENCES are told, "tell me
  more" / "more info" / "give me details" the next ones, section by section
  (headlines.LAST_TOLD arbitrates "more" between the news, the Spark and this); the
  tool takes a section's name for the details of one thing. A lead of one sentence
  ("Kilcoe Castle") left "more info" to the LLM, which invented the rest;
- the rule (EncyclopediaInjector) catches "check in Wikipedia …", "what does Wikipedia
  say about …", "according to Wikipedia …", "sprawdź w Wikipedii …"; the `wikipedia`
  tool covers what it misses, and the Spark gets the same tool for its deep answers
  (web.py), told to look there first for anything an encyclopedia covers.

Nothing here runs unasked: the only background work is re-reading the catalogue (one
request an hour) so the book's name follows the monthly file.
"""

from __future__ import annotations

import asyncio
import contextlib
import html as html_
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser

from mowca.external import Unavailable

SOURCE_LOCAL = "kiwix"            # the house's own copy, served by kiwix-serve on gpubox
SOURCE_PUBLIC = "wikipedia"       # Wikipedia's API (the same source as the news)
NAME = "Wikipedia"                # headlines.LAST_TOLD: "tell me more" is about the article
SENTENCES = 5                     # of the lead told at once
LEAD_CHARS = 6000                 # of an article's lead section kept
BODY_CHARS = 12000                # of its sections kept, after the lead
RECENT_S = 300.0                  # "tell me more" this long after
BOOKS_S = 3600.0                  # the local catalogue re-read this often
RETRY_S = 120.0                   # the local copy unreachable: not tried again for this long
MAX_ITEMS = 6                     # of a disambiguation page's choices
RANDOM_TRIES = 8                  # random articles looked at for one worth a quiz question
RANDOM_LEAD = 500                 # … which has a lead at least this long
RANDOM_SECTIONS = 2               # … and at least this many sections (not a stub)
LANGS = {"en": "eng", "pl": "pol"}   # the catalogue's language codes (ISO 639-3)

NOTE = ('[Wikipedia — "{title}" ({where}): the only facts to use about it. Answer in up to '
        '{n} spoken sentences from this, in your own words, nothing from memory; name '
        'Wikipedia only if asked where it is from: {text}]')
CHOICES_NOTE = ('[Wikipedia — "{title}" ({where}) is a disambiguation page: {text} It lists '
                '{items}. Ask which one is meant, in one sentence.]')
MORE_NOTE = '[More from the Wikipedia article "{title}": {text}]'
ALL_TOLD_NOTE = ('[That was all of the Wikipedia article on "{title}" (as far as it is kept). '
                 'Say so in one sentence.]')
NOT_FOUND = ('[Wikipedia has no article on "{topic}" ({checked}). Say so in one sentence; if '
             'you know something about it yourself you may add it, saying it is not from '
             'Wikipedia.]')
UNREACHABLE = ("[Wikipedia cannot be reached right now — neither the house's own copy nor "
               "online. Say so; do not answer from memory as if it came from Wikipedia.]")
WHAT_NOTE = ("[Asked to check Wikipedia, but not what for: ask what they want looked up, in "
             "one sentence.]")
MARKS = ("[Wikipedia —", "[More from the Wikipedia", "[That was all of the Wikipedia",
         "[Wikipedia has no", "[Wikipedia cannot", "[Asked to check Wikipedia")

_WIKI = r"(?:wikipedia|wiki|the encyclop(?:a)?edia|wikipedi[aię]|encyklopedi[aię])"
# the ask: a verb, then the source — or the source, then a question
_ASK = re.compile(
    r"\b(?:check|look(?: it| this| that)? up|look|search|see|find|read|consult|ask|verify)\b"
    r"[^.?!]{0,40}?\b(?:in|on|from|with|at) " + _WIKI + r"\b|"
    r"\b(?:check|ask|consult|search|try|open|use)\s+" + _WIKI + r"\b|"
    r"\bwhat does " + _WIKI + r" say about\b|\baccording to " + _WIKI + r"\b|"
    r"\b" + _WIKI + r" (?:says?|entry|article|page) (?:about|on|for)\b|"
    r"\b(?:in|on|from|per) " + _WIKI + r"[,:]? (?:what|who|where|when|why|how|which)\b|"
    r"\bsprawdź (?:w|na) " + _WIKI + r"|\b(?:według|wedle) " + _WIKI + r"|"
    r"\bco (?:mówi|pisze|podaje) " + _WIKI + r"\b|\bw wikipedii\b|\bz wikipedii\b", re.I)
# the mention of the source, taken out before the topic is read: "in Wikipedia", "what
# does Wikipedia say about", "according to Wikipedia,", "w Wikipedii"
# — and what joins it to the topic: "check wikipedia FOR Ballycotton lighthouse" was looked
# up as "Hey, check for Ballycotton lighthouse"
_SOURCE = re.compile(r"(?:\b(?:according to|what does|co (?:mówi|pisze|podaje))\s+)?"
                     r"(?:\b(?:in|on|from|with|at|per|w|na|z|według|wedle)\s+)?" + _WIKI +
                     r"\b(?:\s+(?:says?|entry|article|page)\s+(?:about|on|for)|"
                     r"\s+(?:for|about|on|regarding|o|na temat|odnośnie))?[,:]?", re.I)
# "Hey,", "Mowca,", "ok so": not the topic either
_HEY = re.compile(r"^\W*(?:(?:hey|hi|hello|yo|ok(?:ay)?|so|well|right|now|please|mowca|hej|"
                  r"cześć|dobra|no|to)\b[\s,!]*)+", re.I)
# Wikipedia's news (headlines.py), the download job (lan_jobs.py), the copy itself
_NOT = re.compile(r"\b(?:news|headlines?|wiadomo\w*|download\w*|dumps?|zim|job|cron|backup|"
                  r"copy of wikipedia|kiwix)\b", re.I)
# "more info", "and more", "now give me details" are the next part too —
# a specific ask ("more about the owner") is not: the LLM and its tool take that
_MORE = re.compile(r"^\W*(?:(?:and |so |ok(?:ay)? |yes,? |now |then )?(?:tell me more|more|go on|"
                   r"what else|continue|carry on|read on|read more|more about (?:it|that|this)|"
                   r"anything else|the rest|keep going|more (?:info|information|details?)|"
                   r"(?:give me |tell me )?(?:the |some |more )?details?|in more detail|elaborate|"
                   r"expand on (?:it|that|this)|więcej|dalej|co jeszcze|czytaj dalej|"
                   r"(?:więcej )?(?:szczegół(?:y|ów)|informacji)|rozwiń)"
                   r"(?:[,\s]+(?:please|about (?:it|that|this)|from wikipedia|on (?:that|it|this)|"
                   r"proszę))*)\W*$", re.I)
_PRONOUN = re.compile(r"^(?:it|that|this|them|him|her|the same|to|tego|to samo)$", re.I)
_POLISH = re.compile(r"[ąćęłńśźżĄĆĘŁŃŚŹŻ]|\b(?:sprawdź|według|wedle|wikipedii|co to|czym|kim|"
                     r"kto|jest|są|był|była)\b", re.I)
# "can you", "please", the verbs of asking: not the topic
_FILLER = re.compile(r"\b(?:can|could|would|will|do|did) (?:you|u)\b|\bplease\b|\bfor me\b|"
                     r"\bquickly\b|\bjust\b|\bmaybe\b|\bproszę\b|\bmożesz\b|\bmógłbyś\b", re.I)
_VERBS = re.compile(r"^\W*(?:(?:check|look up|look|search|find|read|tell me|say|give me|"
                    r"explain|describe|see|verify|consult|ask|sprawdź|powiedz|poszukaj|zobacz|"
                    r"wyjaśnij|opisz)\b[\s,]*(?:and\b)?\s*)+", re.I)
_TOPIC = [re.compile(p, re.I) for p in (
    # what synesthesia is / what the French Revolution was / what a quark does
    r"\bwhat (?P<t>.+?) (?:is|are|was|were|means?|does|did|do|is about|was about)\b.*$",
    # what is synesthesia / what are quarks / what was the French Revolution
    r"\bwhat (?:is|are|was|were|does|do|did)(?: an?| the)? (?P<t>.+?)(?: mean| about)?$",
    r"\bwho (?P<t>.+?) (?:is|was|were|are)\b.*$",
    r"\bwho (?:is|was|were|are)(?: an?| the)? (?P<t>.+)$",
    r"\bwhen (?:did|was|were|is|does) (?P<t>.+?)(?: happen\w*| born| die\w*| built| founded|"
    r" start\w*| end\w*| invented| discovered| begin| take place| live\w*)?$",
    r"\bwhere (?:is|was|are|were|does|do) (?P<t>.+?)(?: located| situated| live\w*| come from)?$",
    r"\bhow (?:does|do|did|is|was|are|were) (?P<t>.+?)(?: work\w*| made| built| defined)?$",
    r"\bhow (?P<t>.+?) (?:works?|worked|happened|began|started|came about|is made|is defined|"
    r"is built)\b.*$",
    r"\bwhy (?:is|was|are|were|does|do|did) (?P<t>.+)$",
    r"\b(?:the )?(?:definition|meaning|history|origin|story|article|entry|page) (?:of|on|for|"
    r"about) (?P<t>.+)$",
    r"\b(?:about|on|regarding|concerning) (?P<t>.+)$",
    # Polish: co to jest synestezja; czym jest …; kim był …; o synestezji
    r"\b(?:co to (?:jest|są|było|był|była)|czym (?:jest|są|było|był|była)|"
    r"kim (?:jest|był|była|byli|są)|kto to (?:jest|był|była)|kto (?:to )?(?:jest|był|była))"
    r" (?P<t>.+)$",
    r"\b(?:o|na temat|odnośnie) (?P<t>.+)$",
)]
# "… and look it up", "… Look it up.": the ask, said after the subject — "No, I meant
# melancholic and look it up in Wikipedia." looked up "I meant melancholic and look it up";
# and "no, I meant", "I mean" before it: a correction, not the subject
_LOOK_IT_UP = re.compile(r"(?:[\s,.;:!?]+(?:and|then|so)?\s*|^\s*)(?:please\s+)?(?:look|check|"
                         r"search|find|read)\s+(?:it|that|this|them)(?:\s+(?:up|out))?\b.*$",
                         re.I | re.S)
_MEANT = re.compile(r"^\W*(?:(?:no|nope|not that)\b[\s,.!]*)*(?:i\s+(?:meant|mean|said|asked "
                    r"about|was asking about)|i'?m asking about)\s+(?:the\s+(?:town|place|"
                    r"word|one)\s+)?", re.I)
# "for the same thing, Amiga 2000": the reference back, then the subject itself — looked up
# as "For the same thing, Amiga 2000", which found the Amiga Ranger
_SAME = re.compile(r"^(?:(?:for|about|on|with)\s+)?(?:the same(?:\s+(?:thing|one|topic))?|that|"
                   r"this|it)\s*[,:]\s+(?=\S)", re.I)
# "No, Amiga 2000." just after an article: the right subject, to look up in its place —
# answered from memory instead; not "no, thanks", "no, stop"
_CORRECTION = re.compile(r"^\W*(?:no|nope|not that(?: one)?)\b[\s,.!-]+(?:the\s+)?(?P<t>.+?)\W*$",
                         re.I)
_NOT_A_TOPIC = re.compile(r"^(?:thanks?|thank you|stop|wait|never ?mind|worries|problem|"
                          r"that'?s (?:it|fine|all|ok(?:ay)?|enough)|ok(?:ay)?|fine|enough|"
                          r"(?:i|you|it|he|she|they|we|that|this|there|not|just|but|and)\b.*|"
                          r"(?:it|that|there|he|she)'s\b.*)$", re.I)
CORRECTION_S = 120.0               # "No, X" this long after an article: X looked up
_TRIM = " \"'“”‘’,:;?.!"
_REF = re.compile(r"\[(?:\d+|[a-z]|note \d+|citation needed|[A-Z]{1,2})\]")
_IPA = re.compile(r"\s*\((?:[^()]*?(?:[/ˈˌː]|pronounced|pronunciation|listen|IPA)[^()]*?)\)")
_SPACE = re.compile(r"\s+")
_ENTRY = re.compile(r"<entry>(.*?)</entry>", re.S)
_TAG = {k: re.compile(rf"<{k}[^>]*>(.*?)</{k}>", re.S) for k in ("name", "language", "title",
                                                                   "link", "description",
                                                                   "updated", "issued")}
_ITEM = re.compile(r"<item>(.*?)</item>", re.S)
# the entry's own page: its href names the book as the URLs want it ("wikipedia_en_all_
# maxi_2026-08"); <name> is the ZIM's metadata name ("wikipedia_en_all") — kiwix-serve
# answered 404 to that
_BOOK_LINK = re.compile(r'<link[^>]*type="text/html"[^>]*href="/content/([^"/?]+)', re.S)
_MONTH = re.compile(r"(\d{4})-(\d{2})")
# sections that are not the article: its apparatus (English and Polish)
_APPARATUS = re.compile(r"^(?:references?|notes?|citations?|footnotes?|sources?|bibliography|"
                        r"further reading|external links?|see also|gallery|works cited|"
                        r"explanatory notes|przypisy|uwagi|bibliografia|zobacz też|"
                        r"linki zewnętrzne|literatura|galeria|źródła)$", re.I)
_HEADING = re.compile(r"^\s*(={2,})\s*(.+?)\s*\1\s*$", re.M)   # "== History ==" (extracts)
# a disambiguation page's first line: "Mercury may refer to:", "Mercury most commonly
# refers to:", "Jowisz może oznaczać:"
# pages no quiz question is made from: lists, categories, years, days, name pages
_NOT_QUIZ = re.compile(r"^(?:Category|Template|Portal|File|Wikipedia|Help|Draft|Module|Talk|"
                       r"User)\s*:|^(?:Lists? of|Index of|Glossary of|Outline of|Timeline of|"
                       r"Bibliography of|Discography)\b|^\d{1,4}(?:s| BC| AD)?(?: in \w+)?$|"
                       r"^(?:January|February|March|April|May|June|July|August|September|"
                       r"October|November|December) \d{1,2}$|\((?:surname|given name|name|"
                       r"disambiguation)\)$", re.I)
_REFERS = re.compile(r"\b(?:may|might|can|could|most (?:commonly|often)|commonly|usually|"
                     r"also)\s+(?:also\s+)?refers?\s+to\b|\brefers? to:|"
                     r"może (?:się )?(?:odnosić|dotyczyć|oznaczać)|to:$", re.I)
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December")


# ---------------------------------------------------------------- the article ----

@dataclass
class Article:
    title: str
    lead: str                  # the lead section, plain, up to LEAD_CHARS
    where: str                 # "the house's own copy, August 2026" | "Wikipedia online"
    lang: str = "en"
    items: list[str] = field(default_factory=list)   # a disambiguation page's choices
    sections: list[tuple[str, str]] = field(default_factory=list)   # (heading, text), in order

    @property
    def choices(self) -> bool:
        return bool(self.items) and bool(_REFERS.search(self.lead))

    @property
    def headings(self) -> list[str]:
        return [h for h, _ in self.sections]

    def parts(self) -> list[str]:
        """Every sentence to tell, in order: the lead, then each section with its
        heading before its first sentence."""
        out = sentences(self.lead)
        for heading, text in self.sections:
            body = sentences(text)
            if body:
                out += [f"{heading}: {body[0]}", *body[1:]]
        return out

    def section(self, name: str) -> tuple[str, str] | None:
        """The section whose heading matches the name (case blind, a part of it is
        enough): (heading, text), or None."""
        want = name.strip(_TRIM + " ").lower()
        if not want:
            return None
        for heading, text in self.sections:
            if heading.lower() == want:
                return heading, text
        for heading, text in self.sections:
            if want in heading.lower() or heading.lower() in want:
                return heading, text
        return None

    def body(self, limit: int) -> str:
        """The lead and the sections, headed, up to limit characters — for a reader
        that takes a page at once (the Spark)."""
        out, used = [self.lead], len(self.lead)
        for heading, text in self.sections:
            if used >= limit:
                break
            chunk = f"== {heading} ==\n{text}"
            if used + len(chunk) > limit:
                chunk = cut_at_sentence(chunk, limit - used)
            out.append(chunk)
            used += len(chunk)
        return "\n\n".join(x for x in out if x)


def cut_at_sentence(text: str, limit: int) -> str:
    """The text cut to limit, at a sentence end when one lies in the second half."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut[:cut.rfind(". ") + 1] if ". " in cut[limit // 2:] else cut


def keep_sections(sections: list[tuple[str, str]], limit: int = BODY_CHARS
                  ) -> list[tuple[str, str]]:
    """The sections that are the article (not its apparatus), with text, up to limit
    characters in all."""
    out: list[tuple[str, str]] = []
    used = 0
    for heading, text in sections:
        heading, text = heading.strip(), text.strip()
        if not text or not heading or _APPARATUS.match(heading):
            continue
        if used + len(text) > limit:
            text = cut_at_sentence(text, limit - used)
            if not text:
                break
        out.append((heading, text))
        used += len(text)
        if used >= limit:
            break
    return out


class _Lead(HTMLParser):
    """A Wikipedia page as the ZIM holds it: the lead's paragraphs before the first
    section heading, then each section's paragraphs under its heading — not the
    infobox, hatnotes, pictures, reference marks or the edit links; a disambiguation
    page's list items kept too (the lead's as items, a section's as its text)."""

    SKIP = frozenset({"table", "sup", "style", "script", "figure", "figcaption", "noscript",
                      "math", "svg", "nav", "aside", "ol", "audio", "video"})
    VOID = frozenset({"img", "br", "hr", "input", "meta", "link", "wbr", "source", "track",
                      "area", "base", "col", "embed", "param"})
    # a class, id or role that begins with one of these: "infobox vcard", "thumbinner",
    # "ib-settlement", "geo-dms" — whole tokens, not substrings: the page's <html> carries
    # "skin-thumbsize-clientpref-standard", and "thumb" in it skipped the page
    SKIP_CLASS = ("hatnote", "infobox", "navbox", "thumb", "mw-empty-elt", "mw-editsection",
                  "noprint", "sidebar", "metadata", "ambox", "shortdescription", "reflist",
                  "mw-kartographer", "side-box", "dablink", "rellink", "noexcerpt",
                  "mw-indicators", "ib-", "coordinates", "geo-")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.paragraphs: list[str] = []       # the lead's
        self.items: list[str] = []            # the lead's list items
        self.sections: list[tuple[str, list[str]]] = []   # (heading, paragraphs and items)
        self._skip: list[str] = []            # the tags being skipped, innermost last
        self._in: str | None = None           # "h1" | "title" | "h2" | "p" | "li" | None
        self._text: list[str] = []
        self.done = False                     # past the lead

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in self.VOID:                  # no end tag: never on the skip stack
            if tag == "br" and self._in and not self._skip:
                self._text.append(" ")
            return
        tokens = f"{attrs.get('class') or ''} {attrs.get('id') or ''} {attrs.get('role') or ''}" \
            .split()
        if tag in self.SKIP or any(t.startswith(self.SKIP_CLASS) for t in tokens) \
                or attrs.get("role") in ("note", "navigation"):
            self._skip.append(tag)
            return
        if self._skip:
            if tag in self.SKIP or tag in ("div", "span", "ul", "li", "p", "a", "b", "i", "h2",
                                           "h3", "section"):
                self._skip.append(tag)        # nested: closed in order
            return
        if tag == "h2":                       # the lead ends where the first section begins;
            self.done = True                  # a section ends where the next one begins
            self._in, self._text = tag, []
            return
        if tag == "h3" or (tag == "section" and attrs.get("data-mw-section-id")
                           not in (None, "0")):
            self.done = True                  # a subsection stays with its section
            if tag == "h3":
                self._in, self._text = "h3", []   # its heading is not text
            return
        if (tag in ("h1", "title") and not self.title) or \
                (tag in ("p", "li") and self._in is None):
            self._in, self._text = tag, []

    def handle_endtag(self, tag):
        if self._skip:
            if tag == self._skip[-1]:
                self._skip.pop()
            return
        if self._in and tag == self._in:
            text = _SPACE.sub(" ", "".join(self._text)).strip()
            if tag in ("h1", "title"):
                self.title = re.sub(r"\s+[-–—|]\s+.*$", "", text) if tag == "title" else text
            elif tag == "h2":
                self.sections.append((text, []))
            elif tag == "h3":
                pass
            elif not self.done:
                if tag == "p" and len(text) > 1:
                    self.paragraphs.append(text)
                elif tag == "li" and text:
                    self.items.append(text)
            elif text and self.sections and ((tag == "p" and len(text) > 1) or tag == "li"):
                self.sections[-1][1].append(text if text[-1] in ".!?" else text + ".")
            self._in, self._text = None, []

    def handle_data(self, data):
        if self._in and not self._skip:
            self._text.append(data)


def clean(text: str) -> str:
    """Plain text for speaking: no reference marks, no pronunciation guides."""
    text = _REF.sub("", text)
    text = _IPA.sub("", text)
    text = re.sub(r"\s+([,.;:)])", r"\1", text)
    text = re.sub(r"\(\s*\)", "", text)
    return _SPACE.sub(" ", text).strip()


def page_of(markup: str, limit: int = LEAD_CHARS, body: int = BODY_CHARS
            ) -> tuple[str, str, list[str], list[tuple[str, str]]]:
    """(title, the lead's text, a disambiguation page's items, the sections) from an
    article's HTML."""
    p = _Lead()
    with contextlib.suppress(Exception):      # broken HTML: what was read so far
        p.feed(markup)
    text = cut_at_sentence(_SPACE.sub(" ", " ".join(clean(x) for x in p.paragraphs)).strip(),
                           limit)
    sections = keep_sections([(clean(h), _SPACE.sub(" ", " ".join(clean(x) for x in paras)))
                              for h, paras in p.sections], body)
    return (html_.unescape(p.title).strip(), text, [clean(i) for i in p.items][:MAX_ITEMS * 2],
            sections)


def lead_of(markup: str, limit: int = LEAD_CHARS) -> tuple[str, str, list[str]]:
    """(title, the lead's text, a disambiguation page's items) from an article's HTML."""
    title, text, items, _ = page_of(markup, limit)
    return title, text, items


def split_extract(extract: str, limit: int = LEAD_CHARS, body: int = BODY_CHARS
                  ) -> tuple[str, list[tuple[str, str]]]:
    """Wikipedia's plain-text extract — the lead, then "== Heading ==" lines before each
    section (a deeper "=== Sub ===" stays with its section) — as (lead, sections)."""
    lead_end = None
    pieces: list[tuple[str, list[str]]] = []
    pos = 0
    for m in _HEADING.finditer(extract):
        chunk = extract[pos:m.start()]
        if lead_end is None:
            lead_end = m.start()
            lead = chunk
        elif pieces:
            pieces[-1][1].append(chunk)
        if len(m.group(1)) == 2:
            pieces.append((m.group(2), []))
        pos = m.end()
    tail = extract[pos:]
    if lead_end is None:
        lead = tail
    elif pieces:
        pieces[-1][1].append(tail)
    lead = cut_at_sentence(clean(_SPACE.sub(" ", lead)), limit)
    sections = keep_sections([(clean(h), clean(_SPACE.sub(" ", " ".join(c))))
                              for h, c in pieces], body)
    return lead, sections


def sentences(text: str) -> list[str]:
    from mowca.wikipedia import sentences as split

    return split(text)


def month_words(name: str) -> str:
    """"wikipedia_en_all_maxi_2026-08" -> "August 2026"; "" when the name has no month."""
    m = _MONTH.search(name)
    if not m or not 1 <= int(m.group(2)) <= 12:
        return ""
    return f"{MONTHS[int(m.group(2)) - 1]} {m.group(1)}"


def parse_catalog(xml: str) -> dict[str, tuple[str, str]]:
    """The kiwix-serve catalogue (OPDS): language -> (book name, its month) — the
    newest book per language."""
    books: dict[str, tuple[str, str, str]] = {}
    codes = {v: k for k, v in LANGS.items()}
    for entry in _ENTRY.findall(xml):
        name = _BOOK_LINK.search(entry) or _TAG["name"].search(entry)
        language = _TAG["language"].search(entry)
        if not name:
            continue
        name = html_.unescape(name.group(1).strip())
        lang = codes.get(html_.unescape(language.group(1).strip()).split(",")[0]
                         if language else "", "")
        if not lang:
            m = re.search(r"_([a-z]{2,3})_", name)
            lang = m.group(1) if m else ""
        if lang not in LANGS or "wikipedia" not in name.lower():
            continue
        stamp = _MONTH.search(name)
        key = stamp.group(0) if stamp else ""
        if lang not in books or key > books[lang][2]:
            books[lang] = (name, month_words(name), key)
    return {lang: (name, month) for lang, (name, month, _) in books.items()}


def parse_search(xml: str, book: str) -> list[tuple[str, str]]:
    """kiwix-serve's full-text results (RSS): [(title, path inside the book)]."""
    out = []
    for item in _ITEM.findall(xml):
        title = _TAG["title"].search(item)
        link = _TAG["link"].search(item)
        if not title or not link:
            continue
        href = html_.unescape(link.group(1).strip())
        m = re.search(rf"/content/{re.escape(book)}/(.+?)(?:\?|$)", href)
        path = m.group(1) if m else href.lstrip("/")
        out.append((html_.unescape(title.group(1).strip()), path))
    return out


def suggestions(data) -> list[tuple[str, str]]:
    """kiwix-serve's title suggestions (JSON): [(title, path)] — not its "containing"
    pattern entry."""
    out = []
    for s in data if isinstance(data, list) else []:
        if not isinstance(s, dict) or s.get("kind") == "pattern":
            continue
        value = str(s.get("value") or s.get("label") or "").strip()
        if value:
            out.append((value, str(s.get("path") or f"A/{value.replace(' ', '_')}")))
    return out


# -------------------------------------------------------------------- the ask ----

def asks(said: str) -> bool:
    """Named Wikipedia (not its news, not the download job) and wants something found."""
    return bool(_ASK.search(said)) and not _NOT.search(said)


def topic_of(said: str) -> str:
    """The subject to look up: "Can you check in wikipedia what synesthesis is?" ->
    "synesthesis"; "" when none is named; a pronoun when it refers back."""
    text = re.sub(r"\.{2,}|…", " ", said).strip()     # pieces joined: "Tell me about... X"
    text = _SOURCE.sub(" ", text)
    text = _LOOK_IT_UP.sub("", text).strip() or text
    text = _MEANT.sub("", text) or text
    text = _FILLER.sub(" ", text)
    text = _SPACE.sub(" ", text).strip(_TRIM + " ")
    text = _HEY.sub("", text) or text
    text = _VERBS.sub("", text).strip(_TRIM + " ")
    text = _SAME.sub("", text)
    for pattern in _TOPIC:
        m = pattern.search(text)
        if m:
            text = m.group("t")
            break
    text = text.strip(_TRIM + " ")
    text = re.sub(r"^(?:an?|some)\s+", "", text, flags=re.I)
    text = re.sub(r"\s+(?:is|are|was|were|means?|mean|about|exactly|really|actually)$", "",
                  text, flags=re.I)
    return text.strip(_TRIM + " ")


def correction(said: str) -> str | None:
    """ "No, Amiga 2000." -> "Amiga 2000": a subject put right — named (a capital or a
    digit in it), a few words, not "no, thanks"."""
    m = _CORRECTION.match(said.strip())
    if m is None:
        return None
    topic = m.group("t").strip(_TRIM + " ")
    if not topic or len(topic.split()) > 5 or _NOT_A_TOPIC.match(topic) \
            or _PRONOUN.match(topic) or not re.search(r"[A-Z0-9]", topic):
        return None
    return topic


def flat(said: str) -> str:
    """Pieces joined without their full stops: "Can you look up? Nikon F1. In Wikipedia."
    -> "Can you look up Nikon F1 In Wikipedia" — one ask, said in three."""
    return _SPACE.sub(" ", re.sub(r"(?:[.?!]+|\u2026)(?=\s|$)", " ", said)).strip()


def language_of(said: str) -> str:
    return "pl" if _POLISH.search(said) else "en"


def wants_more(said: str) -> bool:
    return bool(_MORE.match(said.strip())) and len(said.split()) <= 8


# ------------------------------------------------------------------- the desk ----

@dataclass
class Told:
    article: Article
    told: int                  # sentences told so far
    at: float


class Encyclopedia:
    """Articles from the house's copy (kiwix) first, Wikipedia online second."""

    def __init__(self, ext, log: Callable[[str], None] | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._ext, self._log, self._clock = ext, log or (lambda m: None), clock
        self._books: dict[str, tuple[str, str]] = {}
        self._books_at = -1e9
        self._down_at = -1e9
        self.last: Told | None = None

    def _on(self, sid: str) -> bool:
        src = self._ext.sources.get(sid) if self._ext is not None else None
        return src is not None and src.enabled

    def local(self) -> bool:
        return self._on(SOURCE_LOCAL)

    def public(self) -> bool:
        return self._on(SOURCE_PUBLIC)

    def books(self) -> dict[str, tuple[str, str]]:
        """language -> (book, month) from the local catalogue, re-read hourly; the
        last known when the container is down; Unavailable when nothing is known."""
        now = self._clock()
        if now - self._books_at >= BOOKS_S:
            try:
                xml, _ = self._ext.get_text(SOURCE_LOCAL, "catalog", fallback=False,
                                            cache=False, polite=False)
            except Unavailable:
                if not self._books:
                    raise
            else:
                books = parse_catalog(xml)
                if books != self._books:
                    self._log("encyclopedia: the house's copy — " + ", ".join(
                        f"{lang}: {name}" for lang, (name, _) in sorted(books.items())))
                self._books, self._books_at = books, now
        return self._books

    def describe(self) -> str:
        """For the start-up log."""
        if not self.local():
            return "the house's copy off; " + ("Wikipedia online" if self.public() else "off")
        try:
            books = self.books()
        except Unavailable as exc:
            return f"the house's copy not reachable ({exc}); " + \
                ("Wikipedia online as fallback" if self.public() else "no fallback")
        return "the house's copy — " + ", ".join(
            f"{lang} {month or name}" for lang, (name, month) in sorted(books.items())) + \
            ("; Wikipedia online as fallback" if self.public() else "")

    # ---- lookups (blocking: run in a thread)

    def _local(self, topic: str, lang: str) -> Article | None:
        book, month = self.books().get(lang, ("", ""))
        if not book:
            return None
        bare = re.sub(r"^the\s+", "", topic, flags=re.I)
        candidates = list(dict.fromkeys((topic, bare)))
        if bare[:1].isupper():                        # "Beatles": The Beatles
            candidates.append(f"The {bare}")
        path = title = ""
        for term in candidates:
            data, _ = self._ext.get_json(SOURCE_LOCAL, "suggest", fallback=False, book=book,
                                         term=term)
            found = suggestions(data)
            exact = [f for f in found if f[0].lower() == term.lower()]
            if found:
                title, path = (exact or found)[0]
                break
        if not path:
            xml, _ = self._ext.get_text(SOURCE_LOCAL, "search", fallback=False, cache=False,
                                        polite=False, book=book, pattern=topic)
            hits = parse_search(xml, book)
            if not hits:
                return None
            title, path = hits[0]
        markup, _ = self._ext.get_text(SOURCE_LOCAL, "article", fallback=False, cache=False,
                                       polite=False, book=book, path=path)
        heading, lead, items, sections = page_of(markup)
        if not lead and not items:
            return None
        where = "the house's own copy" + (f", {month}" if month else "")
        return Article(heading or title, lead, where, lang, items, sections)

    def _public(self, topic: str, lang: str) -> Article | None:
        suffix = "" if lang == "en" else f"_{lang}"
        data, _ = self._ext.get_json(SOURCE_PUBLIC, "search" + suffix, fallback=False, q=topic)
        hits = ((data or {}).get("query") or {}).get("search") or []
        if not hits:
            return None
        title = hits[0]["title"]
        data, _ = self._ext.get_json(SOURCE_PUBLIC, "article" + suffix, fallback=False,
                                     title=title)
        pages = ((data or {}).get("query") or {}).get("pages") or []
        raw = (pages[0].get("extract") or "") if pages else ""
        if not raw.strip():
            return None
        extract, sections = split_extract(raw)
        items: list[str] = []
        if _REFERS.search(extract):               # a disambiguation page: its lines are choices
            lines = [x.strip() for x in raw.split("\n") if x.strip() and not _HEADING.match(x)]
            items = [clean(x) for x in lines[1:]][:MAX_ITEMS * 2]
            extract, sections = clean(lines[0]) if lines else extract, []
        return Article(pages[0].get("title") or title, extract, "Wikipedia online", lang, items,
                       sections)

    def random(self, lang: str = "en", tries: int = RANDOM_TRIES) -> Article | None:
        """A random article from the house's copy worth a quiz question (trivia.py): a
        real article — no category, list, year or name page, no disambiguation — with a
        lead of RANDOM_LEAD characters and RANDOM_SECTIONS sections at least. None when
        the copy is off or down, or nothing suitable came up in `tries`."""
        now = self._clock()
        if not self.local() or now - self._down_at <= RETRY_S:
            return None
        try:
            book, month = self.books().get(lang, ("", ""))
        except Unavailable:
            return None
        if not book:
            return None
        where = "the house's own copy" + (f", {month}" if month else "")
        started = time.monotonic()
        for n in range(1, tries + 1):
            try:
                markup, _ = self._ext.get_text(SOURCE_LOCAL, "random", fallback=False,
                                               cache=False, polite=False, book=book)
            except Unavailable as exc:
                self._down_at = now
                self._log(f"encyclopedia: the house's copy failed — {exc}")
                return None
            heading, lead, items, sections = page_of(markup)
            if not heading or items or _NOT_QUIZ.search(heading) or len(lead) < RANDOM_LEAD \
                    or len(sections) < RANDOM_SECTIONS:
                continue
            self._log(f"encyclopedia: a random article — \"{heading}\" ({len(lead)} chars + "
                      f"{len(sections)} sections; {n} looked at, "
                      f"{(time.monotonic() - started) * 1000:.0f} ms)")
            return Article(heading, lead, where, lang, [], sections)
        self._log(f"encyclopedia: no random article worth a question in {tries} tries")
        return None

    def lookup(self, topic: str, lang: str = "en") -> tuple[Article | None, list[str]]:
        """(the article or None, where was checked: "local", "online")."""
        checked: list[str] = []
        now = self._clock()
        started = time.monotonic()
        article = None
        if self.local() and now - self._down_at > RETRY_S:
            try:
                article = self._local(topic, lang)
                checked.append("local")
            except Unavailable as exc:
                self._down_at = now
                self._log(f"encyclopedia: the house's copy failed — {exc}; online next")
            except Exception as exc:
                self._log(f"encyclopedia: the house's copy — {exc!r}")
        if article is None and self.public():
            try:
                article = self._public(topic, lang)
                checked.append("online")
            except Unavailable as exc:
                self._log(f"encyclopedia: Wikipedia online failed — {exc}")
            except Exception as exc:
                self._log(f"encyclopedia: Wikipedia online — {exc!r}")
        took = (time.monotonic() - started) * 1000
        if article is not None:
            self._log(f"encyclopedia: {topic!r} -> \"{article.title}\" ({article.where}, "
                      f"{len(article.lead)} chars + {len(article.sections)} sections, "
                      f"{took:.0f} ms)")
        else:
            self._log(f"encyclopedia: {topic!r} — nothing ({', '.join(checked) or 'nothing '
                      'reachable'}, {took:.0f} ms)")
        return article, checked

    async def alookup(self, topic: str, lang: str = "en") -> tuple[Article | None, list[str]]:
        return await asyncio.to_thread(self.lookup, topic, lang)

    # ---- what is said

    def note_for(self, article: Article | None, topic: str, checked: list[str],
                 n: int = SENTENCES) -> str:
        from mowca import headlines

        if article is None:
            if not checked:
                return UNREACHABLE
            words = {"local": "the house's own copy", "online": "online"}
            return NOT_FOUND.format(topic=topic, checked=" and ".join(words[c] for c in checked))
        headlines.LAST_TOLD[0] = NAME
        if article.choices:
            self.last = Told(article, 0, self._clock())
            return CHOICES_NOTE.format(title=article.title, where=article.where,
                                       text=article.lead,
                                       items="; ".join(article.items[:MAX_ITEMS]))
        parts = article.parts()
        self.last = Told(article, min(n, len(parts)), self._clock())
        return NOTE.format(title=article.title, where=article.where, n=n,
                           text=" ".join(parts[:n]))

    def more_note(self, n: int = SENTENCES) -> str | None:
        """The next sentences of the article last told, when it was told recently."""
        from mowca import headlines

        told = self.last
        if told is None or self._clock() - told.at > RECENT_S \
                or headlines.LAST_TOLD[0] != NAME:
            return None
        parts = told.article.parts()
        if told.told >= len(parts):
            return ALL_TOLD_NOTE.format(title=told.article.title)
        chunk = parts[told.told:told.told + n]
        told.told += len(chunk)
        told.at = self._clock()
        return MORE_NOTE.format(title=told.article.title, text=" ".join(chunk))


# ------------------------------------------------------------------- the tool ----

def tool(desk: Encyclopedia):
    from mowca.tools import Tool

    async def run(topic: str, language: str = "en", section: str = "") -> str:
        topic = topic.strip(_TRIM + " ")
        if not topic:
            return "no topic given"
        lang = language if language in LANGS else "en"
        last = desk.last
        if last is not None and last.article.title.lower() == topic.lower() \
                and desk._clock() - last.at <= RECENT_S:
            article, checked = last.article, ["kept"]   # the one just read: no second fetch
        else:
            article, checked = await desk.alookup(topic, lang)
        if article is None:
            if not checked:
                return "Wikipedia cannot be reached right now (neither the house's copy nor " \
                       "online); say so"
            return f"Wikipedia has no article on {topic!r}; say so, invent nothing"
        from mowca import headlines

        headlines.LAST_TOLD[0] = NAME
        parts = article.parts()
        if section:
            found = article.section(section)
            if found is None:
                have = "; ".join(article.headings) or "none"
                return (f"Wikipedia, \"{article.title}\" has no section {section!r}; its "
                        f"sections: {have}")
            heading, text = found
            body = sentences(text)
            told = parts.index(f"{heading}: {body[0]}") + len(body) if body else len(parts)
            desk.last = Told(article, min(told, len(parts)), desk._clock())
            return f"Wikipedia, \"{article.title}\", section {heading} ({article.where}): " \
                   f"{cut_at_sentence(text, LEAD_CHARS // 2)}"
        desk.last = Told(article, min(SENTENCES, len(parts)), desk._clock())
        text = " ".join(parts[:SENTENCES])
        if article.choices:
            text += " It lists: " + "; ".join(article.items[:MAX_ITEMS])
        elif article.headings:
            text += (f" — the article goes on; its sections: {'; '.join(article.headings)} "
                     f"(for one of them, call wikipedia again with section=…).")
        return f"Wikipedia, \"{article.title}\" ({article.where}): {text}"

    return Tool("wikipedia", "Look a topic up in Wikipedia (the house's own copy, else online) "
                "and get the article's opening: history, science, geography, people, places, "
                "buildings, events, terms — anything an encyclopedia covers — and always when "
                "asked to check Wikipedia. For the details of one aspect (its history, its "
                "owners, how it works) call it again with section set to one of the section "
                "names it returned. Answer only from what it returns, never from memory.",
                {"topic": {"type": "string", "description": "the subject, as an article's "
                                                            "title would put it"},
                 "language": {"type": "string", "enum": ["en", "pl"],
                              "description": "en unless the person speaks Polish"},
                 "section": {"type": "string", "description": "a section's name from an "
                                                              "earlier result, for its details"}},
                ["topic"], run)


# ------------------------------------------------------------------- the rule ----

try:
    from mowca.inject import ContextInjector

    class EncyclopediaInjector(ContextInjector):
        """"Check in Wikipedia what synesthesia is": the article's lead, before the LLM;
        "tell me more" the next part."""

        marks = MARKS

        def __init__(self, desk: Encyclopedia, log: Callable[[str], None] | None = None,
                     show=None) -> None:
            super().__init__()
            self._desk, self._log, self._show = desk, log or (lambda m: None), show

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp

            said = unstamp(messages[-1]["content"]).split("\n")[0]
            if wants_more(said):
                return self._desk.more_note()
            joined = unstamp(text).split("\n")[0]   # "Tell me about..." / "Kinsale."
            if not asks(said):                      # / "Look it up in Wikipedia.": one ask
                if asks(joined):
                    said = joined
                elif asks(flat(joined)):            # "Can you look up? Nikon F1." / "In
                    said = flat(joined)             # Wikipedia."
            topic = topic_of(said) if asks(said) else self._corrected(said)
            if topic is None:
                return None
            if not topic:
                return WHAT_NOTE
            if _PRONOUN.match(topic):
                return None                       # "check that in Wikipedia": the tool,
            #                                       which knows what "that" was
            article, checked = await self._desk.alookup(topic, language_of(said))
            note = self._desk.note_for(article, topic, checked)
            if article is not None and self._show is not None:
                with contextlib.suppress(Exception):
                    self._show(article.title)
            self._log(f"encyclopedia: {note[:160]}")
            return note

        def _corrected(self, said: str) -> str | None:
            """ "No, Amiga 2000." just after an article: the subject meant instead."""
            last = self._desk.last
            if last is None or self._desk._clock() - last.at > CORRECTION_S:
                return None
            topic = correction(said)
            if topic is None or topic.lower() == last.article.title.lower():
                return None
            return topic
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    EncyclopediaInjector = None  # type: ignore[assignment,misc]
