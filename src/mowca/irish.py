"""Irish, said by an Irish voice: "how do you say thank you in Irish?"

Kokoro and Piper can't say Irish; abair.ie (Trinity College Dublin) can. So a request
for the Irish of something is answered here, before the LLM:

- the Irish text: the fast LLM translates (Irish already given is kept as it is); a
  place name is checked against the gazetteer's names for that place (data/ie-places.tsv:
  Kinsale -> Cionn tSáile), so a town's Irish name is the one on record;
- Mowca says a short lead-in in its own voice ("In Irish, thank you is:"; none for
  "again"), then the Irish in Neasa's voice (Munster, abair.ie [sources.abair]);
- the Irish spelling goes on the matrix (and is printed in text mode);
- "again" says it again, "slower" slower; "check that with the Spark" / "that's not
  right" asks the Spark (thinking off) for its translation and says that;
- "jak się mówi dziękuję po irlandzku?" works the same, with a Polish lead-in;
- "the name of the place in Irish?", "no, the place where you're situated": the place
  last spoken of, from the gazetteer (else the words are picked out by the fast LLM);
- "are you sure?" after the voice LLM's own 'X in Irish is "Y"' checks that with the
  Spark — and after any other reply of the LLM's, it is the LLM's to answer.

Only the Irish text goes to abair.ie; its answers are kept (by text and speed).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import re
import time
import urllib.request
import wave
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

SOURCE = "abair"
VOICE = "ga_MU_nnc_piper"        # Neasa, Munster
SLOW_RATE = 1.5                  # abair's speakingRate: above 1 is slower
FOLLOW_S = 180.0                 # "again", "slower", "ask the Spark" this long after
MAX_WORDS = 14                   # longer than this: not a word or phrase to say
STOP_WAIT_S = 20.0               # the lead-in not reported spoken by then: go on anyway
CACHE = 64

_IRISH = r"(?:irish|gaelic|gaeilge)"
_END = r"(?:,?\s*please)?\s*[?.!]*\s*$"
_ASK = [re.compile(p, re.I) for p in (
    # how do you say X in Irish / how would I pronounce X as Gaeilge
    r"\bhow (?:do|would|should|can|could) (?:you|i|we|one) (?:say|pronounce|write)\s+"
    r"(?P<x>.+?)\s+(?:in|as)\s+" + _IRISH + _END,
    # how is X said/pronounced in Irish
    r"\bhow (?:is|are)\s+(?P<x>.+?)\s+(?:said|pronounced|spoken)\s+(?:in|as)\s+" + _IRISH + _END,
    # what's the Irish (word) for X
    r"\bwhat(?:'s| is| are)\s+the\s+" + _IRISH + r"\s+(?:word |phrase |name |greeting )?"
    r"for\s+(?P<x>.+?)" + _END,
    # what's X in Irish
    r"\bwhat(?:'s| is| are)\s+(?P<x>.+?)\s+(?:in|as)\s+" + _IRISH + _END,
    # (can you) translate X into Irish
    r"\btranslate\s+(?P<x>.+?)\s+(?:in|into|to)\s+" + _IRISH + _END,
    # say X in Irish; pronounce X in Irish; tell me X in Irish
    r"^\W*(?:(?:please|can you|could you|would you)\s+)*(?:say|pronounce|tell me)\s+"
    r"(?P<x>.+?)\s+(?:in|as)\s+" + _IRISH + _END,
    # the Irish pronunciation of X; how do you pronounce the Irish name for X
    r"\b(?:the\s+)?" + _IRISH + r"\s+(?:pronunciation|word|name|for)\s+(?:of\s+|for\s+)?"
    r"(?P<x>.+?)" + _END,
    # how do you pronounce X (in Irish)? — X is Irish already: "Cionn tSáile"
    r"\bhow (?:do you|to|would you) (?:pronounce|say)\s+(?:the\s+)?" + _IRISH +
    r"\s+(?:word |phrase |name )?(?P<x>.+?)" + _END,
    # Polish: jak się mówi X po irlandzku; powiedz X po irlandzku; jak jest X po irlandzku
    r"\bjak (?:się )?(?:mówi|powiedzieć|powiesz|wymawia|wymówić|brzmi|jest|będzie)\s+"
    r"(?P<x>.+?)\s+po irlandzku" + _END,
    # how do you pronounce Cionn tSáile — no "Irish", but Irish spelling: fadas, tS, bhf
    r"\bhow (?:do you|to|would you|should i) (?:pronounce|say)\s+(?P<x>[^?]*?(?:[áéíóúÁÉÍÓÚ]|"
    r"\b(?:tS|bhf|gC|dT|nG|mB|bP|n-)\w)[^?]*?)" + _END,
    r"\b(?:powiedz|wymów|przeczytaj)\s+(?P<x>.+?)\s+po irlandzku" + _END,
    r"\bjak (?:się )?(?:mówi|powiedzieć|powiesz|wymówić|jest|będzie|brzmi)\s+po irlandzku,?"
    r"\s+(?P<x>.+?)" + _END,
    # how do you say in Irish (,) X — the language first
    r"\bhow (?:do|would|should|can|could) (?:you|i|we|one) (?:say|pronounce)\s+(?:in|as)\s+"
    + _IRISH + r",?\s+(?P<x>.+?)" + _END,
)]
# Any mention of Irish as a language: the fast LLM then says what is wanted in Irish —
# "how do you say in Irish thank you?", "no, say it in Irish" (word orders
# and "it" the patterns above missed, so the LLM answered and Kokoro read the Irish)
_MENTION = re.compile(r"\b(?:in|into|as|w)\s+(?:irish|gaelic|gaeilge)\b|\bpo irlandzku\b|"
                      r"\b(?:irish|gaelic)\s+(?:word|phrase|name|pronunciation|for|version)\b|"
                      r"\bas gaeilge\b", re.I)
_PRONOUN = {"it", "that", "this", "them", "those", "these", "so", "to", "to samo"}
_NOT = re.compile(r"\bthe irish (?:say|pronounce|call|write)\b|\birish (?:time|news|weather|"
                  r"accent|examiner|times)\b", re.I)
# A question about the grammar or the meaning of Irish ("what's the plural of madra in
# Irish?", "what does bhfuil mean?", "is this correct Irish?") is the dictionaries'
# (gaeilge.py), not a request to hear something said — it goes on to the rules
_GRAMMAR = re.compile(r"\b(?:plurals?|genitives?|gender|masculine|feminine|declensions?|"
                      r"conjugat\w*|tenses?|verbal noun|past participle|what does .+ mean|"
                      r"meaning of|means in|example sentences?|in a sentence|correct irish|"
                      r"proper irish|good irish|grammar|grammatical\w*|mistakes?|a noun|a verb|"
                      r"an adjective)\b", re.I)
# how a word is made — a question about it, never "say it": "Can you explain how this
# word in Irish is built? What does it consist of?" was said again in Irish, three times,
# "please think it through" too. Only where nothing asked to hear words:
# "how do you say origin in Irish?" still is one
HOW_MADE = re.compile(r"\b(?:explain\w*|explanation|(?:is|it'?s|was) (?:it |this |that )?(?:built|"
                      r"made up|formed|composed)|built|consists?(?: of)?|break (?:it|this|that) "
                      r"down|what (?:are|is) (?:it|this|that) made of|etymolog\w*|where does "
                      r"(?:it|this|that) come from|literal(?:ly)?|its (?:parts|roots?|origins?)|"
                      r"wytłumacz|wyjaśnij|z czego się składa)\b", re.I)
_LEADING = re.compile(r"^(?:the\s+(?:word|phrase|name|placename|place name|greeting|"
                      r"sentence)(?:\s+(?:of|for))?|słowo|wyraz|zwrot|nazwę)\s+", re.I)
# "the place", "that town", "where you are": something spoken of before, not words to
# translate — "the name of the place in Irish?" was answered "den áit"
_REFERENCE = re.compile(r"^(?:(?:the|that|this|its|your|my|our)\s+(?:place|town|village|city|"
                        r"county|spot|location|name|one|place name|placename|address)"
                        r"(?:\s+(?:where|you|i|we|that|which|mowca)\b.*)?|"
                        r"where\s+(?:you|i|we|mowca)\b.*|here|there|tam|tutaj|tu|"
                        r"to miejsce|ta miejscowość)$", re.I)
# a run of capitalised words, as a place's name is written ("Mizen Head", "Dún na nGall")
_RUNS = re.compile(r"[A-ZÁÉÍÓÚ][\w'\u2019-]*(?:\s+(?:na|an|of|na h|[A-ZÁÉÍÓÚ][\w'\u2019-]*))*")
# "No, the place where you're situated" right after an Irish answer: what to say instead
_CORRECTION = re.compile(r"^\W*(?:no|nope|not that|not that one|i meant|i mean|nie|nie to)"
                         r"\b[,.:!]?\s+(?P<x>.+?)[?.!]*$", re.I)
# the voice LLM's own claim, to check with the Spark when doubted: 'Kinsale in Irish
# is "Cionn tSáile"' (made up)
_CLAIM = [re.compile(p, re.I) for p in (
    r"(?P<x>[^.\n\"\u201c]{1,60}?)\s+in " + _IRISH + r" is[:,]?\s*[\"\u201c']?"
    r"(?P<y>[^\"\u201d'\n]{1,80}?)[\"\u201d']?\s*(?:[.!]|$)",
    r"the " + _IRISH + r" (?:word |name |phrase )?(?:for|of) (?P<x>[^.\n\"\u201c]{1,60}?) is[:,]?"
    r"\s*[\"\u201c']?(?P<y>[^\"\u201d'\n]{1,80}?)[\"\u201d']?\s*(?:[.!]|$)",
)]
# "the town Clonakilty", "the village of Inch", "miasto Kinsale": the place itself
# ("the town Clonakilty" missed the gazetteer, and the Spark said Clonmel's name)
_PLACE_WORDS = re.compile(r"^(?:the\s+)?(?:town|village|city|county|island|parish|townland|"
                          r"place|peninsula|mountain|lake|river|beach|bay|harbour|"
                          r"miasto|miasteczko|wieś|wyspa|hrabstwo)\s+(?:of\s+|called\s+)?",
                          re.I)
# from the start of the sentence, so a longer one still counts: "Can you repeat that one
# more time?" (7 words) went to the LLM, and the English voice read "abhainn"
_AGAIN = re.compile(r"^\W*(?:(?:sorry,? |ok(?:ay)?,? |and |can you |could you |would you |"
                    r"will you |please |just )*(?:say (?:it|that) (?:again|once more|one more "
                    r"time)|again|once again|once more|one more time|repeat(?! after)"
                    r"(?: (?:it|that|the word|that word|this))?|say it once more|come again)|"
                    r"jeszcze raz|powtórz)\b", re.I)
_SLOWER = re.compile(r"\b(?:slower|more slowly|slowly|wolniej|powoli)\b", re.I)
# "are you sure?" after an Irish answer: the voice LLM said "it checks out" from nothing
# — the Spark checks it instead
_SPARK = re.compile(r"\b(?:are you sure|is (?:that|it|this) (?:correct|right|accurate|proper)|"
                    r"(?:is|was) (?:that|it) the (?:right|correct) (?:irish|translation|word)|"
                    r"double[- ]check|check (?:that |it |this )?again|is that so|"
                    r"are you certain|i don'?t think so|think (?:deeper|harder|again|it through|"
                    r"about (?:it|this|that))|na pewno|czy to (?:jest )?"
                    r"(?:dobrze|poprawn\w*|prawda)|"
                    r"(?:check|ask|try) (?:it |that |this )?(?:with |on )?the spark|"
                    r"ask the spark|that(?:'s| is) not (?:right|correct)|that(?:'s| is) wrong|"
                    r"that isn'?t right|"
                    r"i don'?t think that'?s right|wrong translation|that'?s not (?:the )?irish|"
                    r"zapytaj spark\w*|sprawdź (?:to )?(?:ze? |na )?spark\w*|to (?:nie tak|źle))\b",
                    re.I)

TRANSLATE_PROMPT = (
    "Give the Irish (Gaeilge) for what the person wants said in Irish, as it is normally "
    "written, with every síneadh fada. The everyday Irish for a greeting or a phrase; a "
    "name's established Irish form. If it is already Irish, give it back unchanged. Reply "
    "with the Irish only: no quotes, no English, no explanation.")
PLACE_NOTE = (" It is the place {name}, County {county}, in Ireland. Its names on record: "
              "{names}. Reply with its official Irish name — one of those if one is Irish.")
MENTION_NOTE = (" It mentions the place {name}, County {county}, in Ireland, whose names on "
                "record are: {names}. Use its Irish name from those.")
EXTRACT_PROMPT = (
    "You pick out words; you never translate. Mowca can play words in a real Irish voice. "
    "Is the person's last message asking to hear something said (or pronounced) in "
    "Irish? If so, COPY the words they want said, exactly as they appear — from their "
    "message, or, when they say 'it' or 'that', from the conversation (when Mowca's last "
    "reply contains an Irish phrase in quotes, copy that Irish phrase; when they describe "
    "a thing — 'the place', 'where you are' — copy its name from the conversation). Copy, never "
    "translate: for 'how do you say in Irish good night?' reply: good night. No quotes, "
    "no 'in Irish', nothing else. Questions about Irish things, the language itself, or "
    "anything else: reply ?")
SPARK_NOTE = (" Another model said: {before} — the person doubts it. Give the correct Irish "
              "(it may be the same).")


@dataclass
class Said:
    asked: str          # what the person wanted in Irish: "thank you"
    irish: str          # "Go raibh maith agat"
    by: str = "fast"    # who translated: fast | spark | as given | place
    polish: bool = False


def asked_for(said: str) -> tuple[str, bool] | None:
    """(what to say in Irish, asked in Polish) or None."""
    text = said.strip()
    if _NOT.search(text) or _GRAMMAR.search(text) or len(text.split()) > MAX_WORDS + 8:
        return None
    for pattern in _ASK:
        m = pattern.search(text)
        if m:
            x = m.group("x").strip(" \"'\u201c\u201d\u2018\u2019,:")
            x = _LEADING.sub("", x).strip(" \"'\u201c\u201d\u2018\u2019,:")
            if x and len(x.split()) <= MAX_WORDS:
                return x, polish(text)
    return None


# The phrase last said in a voice of its own, Irish or Japanese, in English: "How would you
# say the same phrase in Irish?" after "He is my friend" in Japanese was said "an abairt
# chéanna" — the same phrase — and "Into Irish." got nothing
PHRASE = {"asked": "", "said": "", "lang": "", "at": -1e9}
_SAME = re.compile(r"^(?:the same|that same|the same (?:phrase|sentence|thing|words?|one)|"
                   r"(?:that|this) (?:phrase|sentence)|to samo|tę samą frazę|to zdanie)$", re.I)
_PRONOUNS = {"it", "that", "this", "to"}
_ELLIPSIS = {"and", "now", "also", "so", "then", "ok", "okay", "what", "how", "about", "a",
             "i"}
LANGS = {"irish": r"(?:irish|gaelic|gaeilge|as gaeilge|po irlandzku)",
         "japanese": r"(?:japanese|nihongo|po japońsku)"}


def remember_phrase(asked: str, said: str, lang: str, now: float | None = None) -> None:
    PHRASE.update(asked=asked, said=said, lang=lang,
                  at=time.monotonic() if now is None else now)


def other_phrase(said: str, x: str | None, lang: str, reply: str = "",
                 now: float | None = None) -> str:
    """The phrase last said in the other voice, when this turn wants it in `lang`: "the
    same phrase in Irish", "Into Irish.", "and in Japanese?", or "say it in Irish" right
    after it; "" otherwise."""
    now = time.monotonic() if now is None else now
    if not PHRASE["asked"] or PHRASE["lang"] == lang or now - PHRASE["at"] > FOLLOW_S:
        return ""
    if x is not None and set(re.findall(r"\w+", x.lower())) <= _ELLIPSIS:
        x = None                                  # "And in Japanese?": "and" is no phrase
    if x is not None:
        x = x.strip(" ?.!").lower()
        if _SAME.match(x) or (x in _PRONOUNS and PHRASE["said"] and PHRASE["said"] in reply):
            return PHRASE["asked"]
        return ""
    alone = (r"^\W*(?:(?:and|now|also|ok(?:ay)?|so|then|please|what about|how about|i)\W+)*"
             r"(?:(?:say it|translate it|(?:can|could) you do it|do it)\W+)?"
             r"(?:(?:in|into|to|as)\s+)?" + LANGS[lang] +
             r"(?:\W+(?:too|as well|now|please|then|also))*\W*$")
    return PHRASE["asked"] if re.match(alone, said, re.I) else ""


def refers(asked: str) -> bool:
    """"the place", "where you are": something spoken of, to be found in the conversation."""
    return asked.lower() in _PRONOUN or bool(_REFERENCE.match(asked.strip()))


# after an Irish answer, "No, please calculate 27 times 38" was said in
# Irish ("27 uair 38"), and so were "No. No." and "No, I don't want you to say that in
# Irish, please" — a correction is words to say, never a sum, a request or a question
_SUM = re.compile(r"\d\s*(?:[-+*/x×÷^]|times|by|plus|minus|divided|multiplied|over|to the"
                  r")\s*\d|\b(?:calculat\w*|comput\w*|work out|how (?:much|many)|sum|"
                  r"multiply|divide|add up|subtract|percent)\b", re.I)
_REQUEST = re.compile(r"^\W*(?:(?:please|can you|could you|would you|will you|do|did|does|"
                      r"is|are|what|why|who|where|when|which|how|tell me|let's|stop|forget)"
                      r"\b)|\?\s*$", re.I)
_ONLY_NO = re.compile(r"^(?:\W*(?:no|nope|nie|not|stop|wait|ok|okay|yes)\W*)+$", re.I)
# "I don't want it in Irish", "not in Irish", "stop speaking Irish", "in English, please"
_DECLINED = re.compile(
    r"\b(?:don'?t|do not|didn'?t|did not|never) (?:want|need|ask(?:ed)?|say|speak|use|"
    r"answer)\b[^.?!]*\b" + _IRISH + r"\b|\bnot (?:in|as) " + _IRISH + r"\b|\bstop "
    r"(?:speaking|saying|using|answering in|talking in|translating)\b[^.?!]*|\bwithout (?:the "
    r")?" + _IRISH + r"\b|\bin english\b|\benough (?:of the )?" + _IRISH + r"\b|"
    r"\bwhy (?:in|are you (?:speaking|saying it in)) " + _IRISH + r"\b", re.I)


def declined(said: str) -> bool:
    """Irish not wanted: the Irish rule lets go of the turn and of its follow-ups."""
    return bool(_DECLINED.search(said))


def corrected(said: str) -> str:
    """"No, the place where you're situated" -> "the place where you're situated"; "" when
    not a correction of what to say ("No, please calculate 27 times 38", "No. No.")."""
    m = _CORRECTION.match(said.strip())
    if not m or len(said.split()) > MAX_WORDS + 2:
        return ""
    x = m.group("x").strip(" \"'\u201c\u201d\u2018\u2019,:")
    x = _LEADING.sub("", x).strip(" \"'\u201c\u201d\u2018\u2019,:")
    if _ONLY_NO.match(x) or _SUM.search(x) or _REQUEST.search(x):
        return ""
    return x


def claimed(reply: str) -> tuple[str, str] | None:
    """(what, its Irish) the voice LLM claimed in its reply — 'Kinsale in Irish is
    "Cionn tSáile"' — or None."""
    for pattern in _CLAIM:
        m = pattern.search(reply)
        if m:
            x = _LEADING.sub("", m.group("x").strip(" \"'\u201c\u201d,:")).strip()
            y = m.group("y").strip(" \"'\u201c\u201d\u2018\u2019,:")
            if x and y and norm_words(x) != norm_words(y) and len(y.split()) <= MAX_WORDS:
                return x, y
    return None


# a reply's opening sound, "[clear throat] …", is no note: "Can you translate that into
# Japanese?" went past such a reply to an older one
_SOUND = re.compile(r"^(?:\s*\[[a-z]+(?: [a-z]+){0,3}\])+\s*", re.I)


def last_reply(messages: list[dict]) -> str:
    """The LLM's (or this rule's) last spoken reply before the newest message, whole."""
    from mowca.clock import unstamp

    for m in reversed(messages[:-1]):
        content = m.get("content")
        if m.get("role") == "assistant" and isinstance(content, str):
            text = _SOUND.sub("", unstamp(content)).strip()
            if text and not text.startswith("["):
                return text
    return ""


def left_to_others(said: str, ask: tuple | None) -> bool:
    """A turn for another rule, though it mentions the language — when it asks for no
    new words to say ("how do you say origin in Irish?" does; its translation is the
    Spark's anyway): "think it through" and "look it up" are the deep answer's (deep.py;
    the Irish rule ran first and said the word again), how a word is made the
    dictionaries'."""
    from mowca import deep

    if ask is not None and not refers(ask[0]):
        return False
    low = said.lower()
    return bool(deep._TRIGGER.search(low) or deep._RESEARCH.search(low)
                or HOW_MADE.search(said))


def mentions_irish(said: str) -> bool:
    return bool(_MENTION.search(said)) and not _NOT.search(said) \
        and not _GRAMMAR.search(said) and not HOW_MADE.search(said) \
        and len(said.split()) <= MAX_WORDS + 12


def polish(said: str) -> bool:
    return "po irlandzku" in said.lower()


# Words only Irish has (or nearly): with fadas and Irish spellings (tS, bhf, gC), what
# tells "Go raibh maith agat" (said as it is) from "thank you" (translated) before the
# translation is back — so the lead-in can be said meanwhile
_IRISH_WORDS = {"raibh", "agat", "agaibh", "duit", "daoibh", "thoil", "bhfuil", "conas", "maith",
                "mhaith", "slán", "slan", "sláinte", "slainte", "mise", "atá", "níl", "oíche",
                "maidin", "dia", "fáilte", "failte", "céad", "míle", "agus", "seo", "tá", "mé",
                "tú", "sé", "sí", "bhaile", "baile", "liom", "leat", "dom", "mo", "go", "ar",
                "an", "na", "is", "le", "do"}
_DISTINCT = _IRISH_WORDS - {"go", "ar", "an", "na", "is", "le", "do", "mo", "seo", "dom"}
_ORTHO = re.compile(r"\b(?:tS|bhf|gC|dT|nG|mB|bP|n-|t-)\w|\w(?:bh|mh|dh|fh)\b")
_POLISH_ONLY = re.compile(r"[ąćęłńśźżĄĆĘŁŃŚŹŻ]")


def looks_irish(text: str, polish_ask: bool = False) -> bool:
    """Irish already ("Go raibh maith agat", "Cionn tSáile"), not English or Polish."""
    if _POLISH_ONLY.search(text):
        return False
    words = re.findall(r"[\w'-]+", text.lower())
    if not words:
        return False
    if re.search(r"[áéíúÁÉÍÚ]", text) or (re.search(r"[óÓ]", text) and not polish_ask):
        return True
    if _ORTHO.search(text):
        return True
    known = [w for w in words if w in _IRISH_WORDS]
    return any(w in _DISTINCT for w in known) and len(known) >= max(1, len(words) / 2)


def follow_up(said: str) -> str | None:
    """"again" | "slower" | "spark" | None — only short sentences count."""
    words = len(said.split())
    if _SPARK.search(said) and words <= 12:
        return "spark"
    if _SLOWER.search(said) and words <= 8:
        return "slower"
    if _AGAIN.search(said) and words <= 10:
        return "again"
    return None


def clean(reply: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", reply, flags=re.S).strip()
    text = text.splitlines()[0] if text else ""
    return text.strip().strip("\"'`\u201c\u201d\u2018\u2019*").rstrip(".").strip()


def lead_in(said: Said, how: str = "") -> str:
    """Mowca's own words before the Irish (in its usual voice); "" for none."""
    if how == "again":
        return ""
    if how == "slower":
        return "Wolniej:" if said.polish else "More slowly:"
    if how == "spark":
        return "Sprawdzę to ze Sparkiem." if said.polish else "Let me check with the Spark."
    if said.polish:
        return f"Po irlandzku „{said.asked}” to:" if said.by != "as given" \
            else "Po irlandzku brzmi to tak:"
    if said.by == "as given":
        return "The Irish pronunciation is:"
    return f"In Irish, {said.asked} is:"


# --------------------------------------------------------------- translating ----

def place_name(asked: str, gazetteer) -> str:
    """The place named in what was asked ("the town Clonakilty" -> "Clonakilty"), as
    the gazetteer knows it exactly — the whole words, or a run of capitalised words in
    them — else ""."""
    if gazetteer is None:
        return ""
    plain = _PLACE_WORDS.sub("", asked.strip())
    runs = _RUNS.findall(plain)
    for text in dict.fromkeys((plain, *sorted(runs, key=len, reverse=True))):
        if text[:1].isupper() and gazetteer.all(text):
            return text
    return ""


def place_in(texts: list[str], gazetteer) -> str:
    """The place last spoken of: the gazetteer's name found in the latest of the texts
    that names one (towns before anything else in a text), else ""."""
    if gazetteer is None:
        return ""
    for text in reversed(texts):
        found = [(gazetteer.all(r)[0], r) for r in dict.fromkeys(_RUNS.findall(text))
                 if gazetteer.all(r)]
        # not a lone word that may just begin a sentence: "Cross", "Rock", "Bridge"
        found = [f for f in found if " " in f[1] or f[0].population
                 or not re.search(rf"(?:^|[.!?]\s+){re.escape(f[1])}\b", text)]
        if found:
            return min(found, key=lambda f: (f[0].kind[0] != "P", -f[0].population))[1]
    return ""


def only_place(asked: str, name: str) -> bool:
    """The place is all that was asked ("the town Clonakilty", "Kinsale"), not a part of
    it ("my name is Alex and I live in Cork")."""
    from mowca.places import norm

    return bool(name) and norm(_PLACE_WORDS.sub("", asked.strip())) == norm(name)


def place_names(asked: str, gazetteer, mention: bool = False) -> str:
    """The PLACE_NOTE (or, mention: the MENTION_NOTE) for the place named in what was
    asked, else ""."""
    name = place_name(asked, gazetteer)
    if not name:
        return ""
    place = gazetteer.all(name)[0]
    names = list(dict.fromkeys((place.name, *place.names)))[:12]
    return (MENTION_NOTE if mention else PLACE_NOTE).format(
        name=place.name, county=place.county, names=", ".join(names))


def on_record(irish: str, asked: str, gazetteer) -> str:
    """The gazetteer's own spelling of the place's Irish name (with its fadas), when the
    translation is one of its names; the translation otherwise."""
    from mowca.places import norm

    name = place_name(asked, gazetteer)
    if not name:
        return irish
    for place in gazetteer.all(name)[:1]:
        same = [n for n in place.names if norm(n) == norm(irish)]
        if same:
            return max(same, key=lambda n: sum(not c.isascii() for c in n))
    return irish


def llm_translator(base_url: str, model: str, timeout: float = 6.0,
                   thinking_off: bool = False) -> Callable[[str, str], Awaitable[str]]:
    """An OpenAI-compatible endpoint as a translator: (what, extra note) -> Irish."""
    url = base_url.rstrip("/") + "/chat/completions"

    def post(asked: str, note: str) -> str:
        body = {"model": model, "max_tokens": 200 if thinking_off else 60, "temperature": 0,
                "messages": [{"role": "system", "content": TRANSLATE_PROMPT + note},
                             {"role": "user", "content": asked}]}
        if thinking_off:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        request = urllib.request.Request(url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return clean(json.load(response)["choices"][0]["message"].get("content") or "")

    async def translate(asked: str, note: str = "") -> str:
        return await asyncio.wait_for(asyncio.to_thread(post, asked, note), timeout + 2)

    return translate


def llm_extractor(base_url: str, model: str, timeout: float = 4.0
                  ) -> Callable[[str, list[dict]], Awaitable[str]]:
    """(the person's words, the conversation before) -> what to say in Irish, or ""."""
    url = base_url.rstrip("/") + "/chat/completions"

    def post(said: str, recent: list[dict]) -> str:
        lines = [f"{'Mowca' if m['role'] == 'assistant' else 'Person'}: {m['content']}"
                 for m in recent]
        user = ("Conversation:\n" + "\n".join(lines) + "\n\n" if lines else "") + \
            f"Last message: {said}"
        body = {"model": model, "max_tokens": 60, "temperature": 0,
                "messages": [{"role": "system", "content": EXTRACT_PROMPT},
                             {"role": "user", "content": user}]}
        request = urllib.request.Request(url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = clean(json.load(response)["choices"][0]["message"].get("content") or "")
        if text in ("?", "") or not said_in(text, [said, *(m["content"] for m in recent)]):
            return ""                          # made up or translated: not what was said
        if mentions_irish(text) or re.search(r"\b(irish|gaelic|irlandzk\w*)\b", text, re.I) \
                or norm_words(text) == norm_words(said):
            return ""                          # the whole question copied: not a request
        return text

    async def extract(said: str, recent: list[dict]) -> str:
        return await asyncio.wait_for(asyncio.to_thread(post, said, recent), timeout + 2)

    return extract


def norm_words(text: str) -> str:
    from mowca.places import norm

    return norm(text)


def said_in(words: str, texts: list[str]) -> bool:
    """The words appear, as words, in one of the texts (accents and case aside)."""
    from mowca.places import norm

    key = norm(words)
    return bool(key) and any(f" {key} " in f" {norm(t)} " for t in texts)


def recent(messages: list[dict], n: int = 6) -> list[dict]:
    """The conversation before the newest message: spoken turns, stamps and notes off."""
    from mowca.clock import unstamp

    out = []
    for m in messages[:-1]:
        content = m.get("content")
        if m.get("role") not in ("user", "assistant") or not isinstance(content, str):
            continue
        text = _SOUND.sub("", unstamp(content)).split("\n")[0].strip()
        if text and not text.startswith("["):
            out.append({"role": m["role"], "content": text[:300]})
    return out[-n:]


# ----------------------------------------------------------------- the voice ----

class AbairError(Exception):
    pass


class Abair:
    """abair.ie's synthesis: Irish text -> 16-bit mono PCM at its own rate."""

    def __init__(self, ext, voice: str = VOICE, log: Callable[[str], None] | None = None) -> None:
        self._ext, self.voice = ext, voice
        self._log = log or (lambda m: None)
        self._cache: OrderedDict[tuple[str, float], tuple[bytes, int]] = OrderedDict()

    def body(self, text: str, rate: float) -> dict:
        audio = {"audioEncoding": "LINEAR16"}
        if rate != 1.0:
            audio["speakingRate"] = rate
        return {"synthinput": {"text": text},
                "voiceparams": {"languageCode": "ga-IE", "name": self.voice},
                "audioconfig": audio, "outputType": "JSON"}

    async def say(self, text: str, rate: float = 1.0) -> tuple[bytes, int]:
        key = (text, rate)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        from mowca.external import Unavailable

        try:
            reply = await self._ext.apost_json(SOURCE, "synthesis", self.body(text, rate))
            with wave.open(io.BytesIO(base64.b64decode(reply["audioContent"]))) as w:
                if w.getsampwidth() != 2:
                    raise AbairError(f"{8 * w.getsampwidth()}-bit audio")
                pcm, sr = w.readframes(w.getnframes()), w.getframerate()
                if w.getnchannels() == 2:
                    pcm = _left(pcm)
        except Unavailable as exc:
            raise AbairError(str(exc)) from exc
        except (KeyError, TypeError, ValueError, wave.Error) as exc:
            raise AbairError(f"an answer I couldn't read ({exc})") from exc
        self._cache[key] = (pcm, sr)
        while len(self._cache) > CACHE:
            self._cache.popitem(last=False)
        return pcm, sr


def _left(pcm: bytes) -> bytes:
    import numpy as np

    return np.frombuffer(pcm, dtype=np.int16)[::2].tobytes()


# abair's Neasa is loud: "Oíche Shamhna" at 20 ms RMS p90 12,985, clipped at full scale,
# against Chatterbox's 2,050–2,590 (Kokoro's 4,500). Five times the voice, its echo
# crossed the barge-in gate and Mowca cut her off ("In the hall."). So the
# Irish is brought down to the voice's own loudness, heard as it is spoken (VoiceMeter).
VOICE_P90 = 2300                 # until the voice has spoken


class Loudness:
    """How loud Mowca's own voice is: the p90 of the RMS of its recent 20 ms frames
    (the loud ones, the quiet ones and silence left out) — what its echo reaches."""

    def __init__(self, level: float = VOICE_P90, keep: int = 500) -> None:
        from collections import deque

        self._default = level
        self._frames: deque[float] = deque(maxlen=keep)   # ~10 s of speech

    def hear(self, pcm: bytes, rate: int) -> None:
        self._frames.extend(_rms(pcm, rate))

    @property
    def level(self) -> float:
        import numpy as np

        voiced = [r for r in self._frames if r > QUIET]
        return float(np.percentile(voiced, 90)) if len(voiced) >= 25 else self._default


QUIET = 300                      # 20 ms RMS below this: a pause, not speech


def _rms(pcm: bytes, rate: int) -> list[float]:
    import numpy as np

    n = max(1, rate // 50)
    a = np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype=np.int16).astype(np.float32)
    a = a[: len(a) // n * n].reshape(-1, n)
    return np.sqrt((a * a).mean(axis=1)).tolist() if len(a) else []


def as_loud(pcm: bytes, rate: int, level: float) -> bytes:
    """`pcm` no louder than `level` (its loud frames' p90 RMS); never made louder."""
    import numpy as np

    voiced = [r for r in _rms(pcm, rate) if r > QUIET]
    if not voiced:
        return pcm
    gain = level / float(np.percentile(voiced, 90))
    if gain >= 1.0:
        return pcm
    a = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) * gain
    return a.astype(np.int16).tobytes()


def resample(pcm: bytes, rate: int, to: int) -> bytes:
    if rate == to or not pcm:
        return pcm
    import numpy as np
    import soxr

    out = soxr.resample(np.frombuffer(pcm, dtype=np.int16), rate, to)
    return np.asarray(out, dtype=np.int16).tobytes()


def verdict(before: Said, after: Said) -> str:
    """Said after "Let me check with the Spark.", before the Spark's Irish."""
    from mowca.places import norm

    same = norm(before.irish) == norm(after.irish)
    if same and before.by == "place":
        return ("Zgadza się, tak jest w spisie nazw miejsc:" if after.polish else
                "That's the name on record for it:")
    if after.polish:
        return "Zgadza się:" if same else "Spark mówi, że lepiej tak:"
    return "It agrees:" if same else "The Spark would say it like this:"


def used_for(said: Said, how: str, helped: list[str] = ()) -> list[str]:
    """What the answer was built from, for the record (provenance.py): who translated,
    what helped. how: "new" | "again" | "slower" | "spark"."""
    from mowca import provenance as p

    if how in ("again", "slower"):
        return ["the translation already given, said again"]
    out: list[str] = []
    if how == "spark" or said.by == "spark":
        out.append(p.SPARK_CHECK if how == "spark" else p.TRANSLATED_SPARK)
    elif said.by == "as given":
        out.append(p.AS_GIVEN)
    else:                                              # "fast", "place"
        out.append(p.TRANSLATED_FAST)
    if "places" in helped or said.by == "place":
        out.append(p.PLACES)
    if "dictionary" in helped:
        out.append(p.IRISH_DICT + " — for the words")
    if "spark" in helped and p.SPARK_CHECK not in out:
        out.append(p.SPARK_CHECK)
    return out


def failed_words(said: Said, why: str) -> str:
    if said.polish:
        return f"Nie mogę teraz połączyć się z irlandzkim głosem — pisze się to {said.irish}."
    return (f"I couldn't reach the Irish voice just now ({why}) — it's written "
            f"{said.irish}.")


try:
    from pipecat.frames.frames import (
        BotStoppedSpeakingFrame,
        Frame,
        InterruptionFrame,
        LLMContextFrame,
        SpeechOutputAudioRawFrame,
        TTSAudioRawFrame,
        TTSSpeakFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.clock import said_by_person, unstamp
    from mowca.inject import person_said

    class IrishSpeaker(FrameProcessor):
        """Before the LLM: a request for the Irish of something is answered here."""

        def __init__(self, abair: Abair, translate: Callable[[str, str], Awaitable[str]],
                     spark: Callable[[str, str], Awaitable[str]] | None = None,
                     gazetteer=None, show: Callable[[str], object] | None = None,
                     paced: bool = True, log: Callable[[str], None] | None = None,
                     clock: Callable[[], float] = time.monotonic,
                     extract: Callable[[str, list[dict]], Awaitable[str]] | None = None,
                     glossary: Callable[[str], str] | None = None,
                     remember: Callable[[str], None] | None = None,
                     loudness: Loudness | None = None) -> None:
            super().__init__()
            self._abair, self._translate, self._spark = abair, translate, spark
            self._loudness = loudness or Loudness()
            self._extract = extract
            # the dictionaries (gaeilge.py): their Irish for the word asked goes to the
            # translator, and what was said is remembered for "and what's its plural?"
            self._glossary = glossary or (lambda asked: "")
            self._remember = remember or (lambda irish: None)
            self._gazetteer, self._paced = gazetteer, paced
            self._show = show or (lambda s: None)
            self._log = log or (lambda m: None)
            self._clock = clock
            self.last: Said | None = None
            self._helped: list[str] = []          # "places" | "dictionary" | "spark"
            self._last_at = -1e9
            self._out_rate = 24000
            self._spoken = asyncio.Event()
            self._task: asyncio.Task | None = None

        async def setup(self, setup) -> None:
            await super().setup(setup)
            self._out_rate = getattr(setup, "audio_out_sample_rate", None) or self._out_rate

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, BotStoppedSpeakingFrame):
                self._spoken.set()
            elif isinstance(frame, InterruptionFrame) and self._task and not self._task.done():
                self._task.cancel()
                self._log("irish: talked over")
            if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
                messages = frame.context.get_messages()
                last = messages[-1] if messages else None
                content = last.get("content") if last else None
                if last is not None and last.get("role") == "user" \
                        and isinstance(content, str) and said_by_person(content):
                    said = unstamp(person_said(messages)).split("\n")[0]
                    job = await self._wanted(said, messages)
                    if job is not None:
                        from mowca.provenance import LEDGER
                        LEDGER.turn(said)             # the record of what this answer used
                        self._task = asyncio.create_task(self._answer(frame.context, *job))
                        return                       # answered here: not for the LLM
            await self.push_frame(frame, direction)

        async def _wanted(self, said: str, messages: list[dict]
                          ) -> tuple[str, str | bool] | None:
            """("new", (asked, polish)) | (follow-up kind, "") | None."""
            ask = asked_for(said)
            if declined(said):
                self.last = None                  # its follow-ups ("No.") go too
                self._log(f"irish: {said[:60]!r} — Irish not wanted; left to the others")
                return None
            if left_to_others(said, ask):
                self._log(f"irish: {said[:60]!r} — for the dictionaries or the Spark, not "
                          f"said in Irish")
                return None
            same = other_phrase(said, ask[0] if ask else None, "irish", last_reply(messages))
            if same:                              # the Japanese just said, now in Irish
                self._log(f"irish: {said!r} is the phrase just said in Japanese, {same!r}")
                return "new", (same, polish(said))
            if ask is not None and not refers(ask[0]):
                return "new", ask
            if ask is None and self.last is not None \
                    and self._clock() - self._last_at <= FOLLOW_S and not follow_up(said):
                fix = corrected(said)             # "No, the place where you're situated"
                if fix:
                    ask = (fix, polish(said))
                    if not refers(fix) and self._extract is None:
                        return "new", ask
            if ask is not None and refers(ask[0]):
                name = place_in([m["content"] for m in recent(messages)], self._gazetteer)
                if name:
                    self._log(f"irish: {ask[0]!r} is the place last spoken of, {name}")
                    return "new", (name, ask[1])
            if (ask is not None or mentions_irish(said)) and self._extract is not None:
                started = time.perf_counter()
                try:
                    asked = await self._extract(said, recent(messages))
                except Exception as exc:  # the LLM down: the voice LLM answers instead
                    self._log(f"irish: couldn't tell what to say — {exc!r}")
                    asked = ""
                self._log(f"irish: {said!r} asks for {asked or 'nothing in Irish'!r} "
                          f"({(time.perf_counter() - started) * 1000:.0f} ms)")
                if asked and asked.lower() not in _PRONOUN \
                        and (ask is not None or not _SUM.search(asked)):
                    return "new", (asked, polish(said))
                return None
            how = follow_up(said)
            if how:
                reply = last_reply(messages)
                mine = self.last is not None and self._clock() - self._last_at <= FOLLOW_S \
                    and (not reply or said_in(self.last.irish, [reply]))
                if not mine:
                    # the voice LLM answered in between: its claim is checked, if there is
                    # one — "Are you sure?" re-checked "den áit" after the LLM had said
                    # "Cionn tSáile" of Kinsale
                    claim = claimed(reply) if reply else None
                    if how != "spark" or claim is None or self._spark is None:
                        return None
                    self.last = Said(claim[0], claim[1], "fast", polish(said))
                    self._last_at = self._clock()
                    self._log(f"irish: checking what the LLM said — {claim[0]!r} -> "
                              f"{claim[1]!r}")
                elif how == "spark" and self._spark is None:
                    return None
                return how, ""
            return None

        async def _answer(self, context, how: str, ask) -> None:
            from mowca.activity import BOARD  # a rules-only turn: the strip finishes it

            BOARD.begin("rules", mark=False)
            BOARD.end("rules", used=True)
            BOARD.answered()
            # The lead-in first: it never depends on the translation, and the ~1.3 s
            # Kokoro takes to say it covers the Spark's 0.5-1.3 s and abair.ie's ~0.3 s
            intro = self._intro(how, ask)
            if self._paced and intro:
                self._spoken.clear()
                await self.push_frame(TTSSpeakFrame(intro, append_to_context=False))
            started = time.perf_counter()
            try:
                said, rate = await self._decide(how, ask)
            except Exception as exc:  # the person hears why
                self._log(f"irish: no translation — {exc!r}")
                polish_ask = bool(ask and ask[1]) or bool(self.last and self.last.polish
                                                          and how != "new")
                text = ("Nie udało mi się teraz przetłumaczyć." if polish_ask else
                        "Sorry, I couldn't work out the Irish for that just now.")
                context.add_message({"role": "assistant", "content": text})
                await self.push_frame(TTSSpeakFrame(text, append_to_context=False))
                return
            took = (time.perf_counter() - started) * 1000
            before = self.last
            then = verdict(before, said) if how == "spark" and before else ""
            from mowca.provenance import LEDGER
            for what in used_for(said, how, self._helped):
                LEDGER.used(what)
            self.last, self._last_at = said, self._clock()
            if said.by != "as given":
                remember_phrase(said.asked, said.irish, "irish")
            self._remember(said.irish)
            self._show(said.irish)
            self._log(f"irish: {how} {said.asked!r} -> {said.irish!r} ({said.by}, {took:.0f} ms"
                      + (f", rate {rate}" if rate != 1.0 else "") + ")")
            # just what was said: "(said in Irish, Neasa's voice)" here was copied by the
            # LLM into its own reply — "(said in Japanese, Neasa's voice)", aloud
            note = " ".join(x for x in (intro, then, said.irish) if x)
            context.add_message({"role": "assistant", "content": note})
            if not self._paced:                       # text mode: the spelling, printed
                await self.push_frame(TTSSpeakFrame(
                    " ".join(x for x in (intro, then, said.irish) if x),
                    append_to_context=False))
                return
            fetch = asyncio.create_task(self._abair.say(said.irish, rate))
            if intro:
                waited = time.perf_counter()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._spoken.wait(), STOP_WAIT_S)
                self._log(f"irish: lead-in spoken {(time.perf_counter() - started):.1f} s "
                          f"after it began (waited {time.perf_counter() - waited:.1f} s more)")
            if then:                                  # "It agrees:" / "… like this:"
                self._spoken.clear()
                await self.push_frame(TTSSpeakFrame(then, append_to_context=False))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._spoken.wait(), STOP_WAIT_S)
            try:
                pcm, sr = await fetch
            except AbairError as exc:
                self._log(f"irish: abair.ie failed — {exc}")
                await self.push_frame(TTSSpeakFrame(failed_words(said, str(exc)),
                                                    append_to_context=False))
                return
            from mowca.provenance import ABAIR
            LEDGER.used(ABAIR)
            pcm = resample(pcm, sr, self._out_rate)
            await self._play(as_loud(pcm, self._out_rate, self._loudness.level))

        def _intro(self, how: str, ask) -> str:
            if how == "new":
                asked, polish_ask = ask
                return lead_in(Said(asked, "", "as given" if looks_irish(asked, polish_ask)
                                    else "fast", polish_ask))
            return lead_in(self.last, how)

        async def _decide(self, how: str, ask) -> tuple[Said, float]:
            self._helped = []                     # what helped besides the translator
            if how == "new":
                asked, polish_ask = ask
                if looks_irish(asked, polish_ask):    # Irish given: said as it is
                    return Said(asked, asked, "as given", polish_ask), 1.0
                from mowca.places import norm

                name = place_name(asked, self._gazetteer)    # "the town Clonakilty"
                if name and not only_place(asked, name):     # "I live in Cork": a sentence
                    note, name = place_names(name, self._gazetteer, mention=True), ""
                    self._helped.append("places")
                else:
                    note = place_names(name, self._gazetteer) if name else ""
                    if name:
                        self._helped.append("places")
                if not name:                                 # "dog": the dictionary's madra
                    words = self._glossary(asked)
                    note += words
                    if words:
                        self._helped.append("dictionary")
                irish = await self._translate(name or asked, note)
                if not irish:
                    raise ValueError("an empty translation")
                by = "spark" if self._translate is self._spark else "fast"
                if name:
                    by = "place"
                    english = norm(irish) == norm(name)        # the name given back
                    if (english or not self._is_name(irish, name)) \
                            and self._spark and self._spark is not self._translate:
                        # not one of the place's names on record: the fast LLM may have
                        # made it up ("An Mhíneach Head") — the Spark knows more
                        self._log(f"irish: {irish!r} is not an Irish name on record for "
                                  f"{name} — asking the Spark")
                        irish = await self._spark(name, note) or irish
                        self._helped.append("spark")
                    irish = on_record(irish, name, self._gazetteer)
                return Said(asked, irish, by, polish_ask), 1.0
            said = self.last
            if how == "slower":
                return said, SLOW_RATE
            if how == "spark":
                name = place_name(said.asked, self._gazetteer)
                if name and not only_place(said.asked, name):
                    name = ""
                note = (place_names(name, self._gazetteer) if name else "") + \
                    SPARK_NOTE.format(before=said.irish)
                irish = await self._spark(name or said.asked, note)
                if irish and name:
                    irish = on_record(irish, name, self._gazetteer)
                    if self._is_name(said.irish, name) and not self._is_name(irish, name):
                        # the record wins: asked to check "Cloich na Coillte", the Spark
                        # said "Cloich na gCoillte" — on record nowhere
                        self._log(f"irish: the Spark said {irish!r}, not on record for "
                                  f"{name}; keeping {said.irish!r}")
                        irish = said.irish
                if not irish:
                    raise ValueError("the Spark gave no translation")
                return Said(said.asked, irish, "spark", said.polish), 1.0
            return said, 1.0

        def _is_name(self, irish: str, asked: str) -> bool:
            from mowca.places import norm

            return any(norm(n) == norm(irish) for p in self._gazetteer.all(asked)[:1]
                       for n in (p.name, *p.names))

        async def _play(self, pcm: bytes) -> None:
            # Speech frames, not plain output audio: only TTS or speech audio counts as Mowca
            # speaking. Plain frames left the barge-in gate open, the mic heard Neasa as a
            # person, and she was cut off ~0.3 s in ("Correct.", "Pio.")
            step = self._out_rate // 50 * 2              # 20 ms chunks: barge-in can cut in
            for i in range(0, len(pcm), step):
                await self.push_frame(SpeechOutputAudioRawFrame(pcm[i:i + step],
                                                                self._out_rate, 1))
            self._log(f"irish: {len(pcm) / 2 / self._out_rate:.1f} s of Irish")

        async def cleanup(self) -> None:
            if self._task and not self._task.done():
                self._task.cancel()
            await super().cleanup()

    class VoiceMeter(FrameProcessor):
        """Right after the voice: how loud it is, for the Irish (Loudness) — its own
        audio only, not the Irish passing through."""

        def __init__(self, loudness: Loudness) -> None:
            super().__init__()
            self._loudness = loudness

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, TTSAudioRawFrame):
                self._loudness.hear(frame.audio, frame.sample_rate)
            await self.push_frame(frame, direction)
except ModuleNotFoundError:  # pragma: no cover
    IrishSpeaker = VoiceMeter = None  # type: ignore[assignment,misc]
