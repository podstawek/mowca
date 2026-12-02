"""Japanese said by a Japanese voice: "how do you say coffee in Japanese?", "how do you
pronounce 雲?", "pronounce it" after a kanji (Kokoro read the
Japanese as English — speaches' Kokoro has the jf_/jm_ voices but no Japanese
phonemizer, so kana and kanji come back as nothing).

The VOICEVOX Engine (open source, voices by many studios) runs on macbox, on the LAN
([voicevox] base_url; deploy/voicevox/README.md). Like the Irish (irish.py):

- the Japanese: written in the request, it is said as given; an English word is the
  dictionary's (japanese.py: JMdict, "coffee" -> コーヒー), romaji the dictionary knows
  is its word ("kumo" -> 雲); anything longer the fast LLM translates;
- "it", "that", "this kanji": the Japanese in Mowca's last reply (in Japanese script,
  or in romaji, written out by the fast LLM), else what was asked for before, else —
  "how do you say that?" — what the person said before, else what is on the screen;
- Mowca says a lead-in in its own voice ("In Japanese, coffee is:"), then the Japanese
  in the VOICEVOX voice, no louder than its own (irish.Loudness);
- **the reading is the dictionary's**: the engine reads kanji with OpenJTalk, and for
  a word in JMdict its reading is compared with the dictionary's (生: セイ or なま); a
  different one is said from the dictionary's kana instead;
- the word goes on the matrix (kanji and kana in turn) and is remembered for "what does
  it mean?"; "again" says it again, "slower" slower.

Nothing leaves the LAN. The voice's terms ask for a credit ("VOICEVOX:冥鳴ひまり"),
given in docs/VOICES.md and by about_myself.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import re
import time
import urllib.parse
import urllib.request
import wave
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from mowca import irish

SPEAKER = 14                     # 冥鳴ひまり (Meimei Himari), ノーマル: calm, clear
# the voices' names, for the credit their terms ask for, in romaji too: the English
# voice reads it ("VOICEVOX:冥鳴ひまり")
NAMES = {14: "Meimei Himari (冥鳴ひまり)", 29: "No.7", 13: "Aoyama Ryūsei (青山龍星)",
         11: "Kurono Takehiro (玄野武宏)", 2: "Shikoku Metan (四国めたん)",
         3: "Zundamon (ずんだもん)", 8: "Kasukabe Tsumugi (春日部つむぎ)"}
SLOW_SPEED = 0.7                 # the engine's speedScale for "slower"
FOLLOW_S = 180.0                 # "again", "slower" this long after
MAX_WORDS = 10                   # longer than this: not a word or phrase to say
TIMEOUT_S = 8.0
CACHE = 64

_JP = re.compile(r"[぀-ヿ一-鿿々]")
# a run of Japanese with the digits written into it: "1950年に生まれました" lost its year
# and was said 年に生まれました; VOICEVOX reads the digits in Japanese
_DIGITS = r"[0-9\uff10-\uff19](?:[0-9\uff10-\uff19,.]*[0-9\uff10-\uff19])?"
_JP_RUN = re.compile(rf"(?:{_DIGITS})?[぀-ヿ一-鿿々]+(?:(?:{_DIGITS})?[぀-ヿ一-鿿々]+)*"
                     rf"(?:{_DIGITS})?")
# … and with its punctuation: ろく、なな
_JP_TEXT = re.compile(rf"(?:{_DIGITS})?[぀-ヿ一-鿿々、。「」〜\uff5e\uff01\uff1f]+"
                      rf"(?:(?:{_DIGITS})?[぀-ヿ一-鿿々、。「」〜\uff5e\uff01\uff1f]+)*"
                      rf"(?:{_DIGITS})?")
_JA = r"(?:japanese|nihongo)"
_END = irish._END
_FILLER = r"(?:(?:ok(?:ay)?|so|and|now|but|please|hey|yes|yeah|yet|no|well|then|just|" \
          r"alright|mowca)\W+)*"
_ASK = [re.compile(p, re.I) for p in (
    # how do you say it in Japanese? One coffee, please — the words in the next sentence
    # (the LLM answered, in romaji read as English)
    r"\bhow (?:do|would|can|could) (?:you|i|we) say (?:it|this|that|the following"
    r"(?: phrase| sentence| words)?) in " + _JA + r"\s*[?:.]\s+(?P<x>[^?]+?)\s*[?.!]*\s*$",
    # say in Japanese (the following phrase): X
    r"\bsay in " + _JA + r",?(?:\s+the following(?: phrase| sentence| words)?)?\s*[:.]?\s+"
    r"(?P<x>(?!please\b)[^?]+?)\s*[?.!]*\s*$",
    # how do you say X in Japanese / how would I pronounce X in Japanese
    r"\bhow (?:do|would|should|can|could) (?:you|i|we|one) (?:say|pronounce)\s+"
    r"(?P<x>.+?)\s+(?:in|as)\s+" + _JA + _END,
    # how is X said/pronounced in Japanese
    r"\bhow (?:is|are)\s+(?P<x>.+?)\s+(?:said|pronounced|spoken)\s+(?:in|as)\s+" + _JA + _END,
    # (yes, but) say X in Japanese; pronounce X in Japanese; translate X into Japanese
    r"\b(?:say|pronounce)\s+(?P<x>.+?)\s+(?:in|as)\s+" + _JA + _END,
    # tell me the result in Japanese — what was said, not "tell me a joke in Japanese"
    r"\b(?:tell|give) me\s+(?P<x>(?:it|that|this|(?:the|that) (?:result|answer|number|total|"
    r"sum)))\s+(?:in|as)\s+" + _JA + _END,
    # (how would you) translate it into Japanese? X — the words in the next sentence;
    # translate into Japanese the following phrase. X (the LLM answered)
    r"\btranslat(?:e|ing)\s+(?:(?:it|this|that|the following(?: \w+)?)\s+)?(?:in|into|to)\s+"
    + _JA +
    r"(?:,?\s+(?:the following|this)(?: phrase| sentence| words)?)?\s*[,.:?]\s+"
    r"(?P<x>[^?]+?)\s*[?.!]*\s*$",
    r"\btranslat(?:e|ing)\s+(?P<x>.+?)\s+(?:in|into|to)\s+" + _JA + _END,
    # the Japanese pronunciation of X
    r"\b(?:the\s+)?" + _JA + r"\s+pronunciation\s+(?:of|for)\s+(?P<x>.+?)" + _END,
    # how do you pronounce the Japanese word X
    r"\bhow (?:do you|to|would you|should i) (?:pronounce|say)\s+(?:the\s+)?" + _JA +
    r"\s+(?:word |phrase |name )(?P<x>.+?)" + _END,
    # how do you say in Japanese X — the language first; "How do you say... In Japanese.
    # My dog Rex is not so quick." came in three pieces
    r"\bhow (?:to|(?:do|would|should|can|could) (?:you|i|we|one)) (?:say|pronounce)\s+"
    r"(?:in|as)\s+" + _JA + r"\s*[,.:?]?\s+(?P<x>[^?]+?)" + _END,
    # what's X in Japanese — not "what's the kanji for X"
    r"\bwhat(?:'s| is| are)\s+(?P<x>.+?)\s+in\s+" + _JA + _END,
    # "Good weather in Japanese.", "A car in Japanese." — the words alone
    r"^\W*" + _FILLER + r"(?P<x>[^?.!]+?)\s+in\s+" + _JA + _END,
    # how do you pronounce 雲 — written in Japanese, no "Japanese" needed
    r"\bhow (?:do you|to|would you|should i|do i) (?:pronounce|say|read)\s+"
    r"(?P<x>[^?]*?[぀-ヿ一-鿿々][^?]*?)" + _END,
    r"\b(?:say|pronounce|read(?: out)?)\s+(?P<x>[^?]*?[぀-ヿ一-鿿々][^?]*?)" + _END,
    # Polish: jak się mówi X po japońsku; powiedz X po japońsku; jak się czyta 雲
    r"\bjak (?:się )?(?:mówi|powiedzieć|powiesz|wymawia|wymówić|czyta|przeczytać|brzmi|jest)\s+"
    r"(?P<x>.+?)\s+po japońsku" + _END,
    r"\b(?:powiedz|wymów|przeczytaj)\s+(?P<x>.+?)\s+po japońsku" + _END,
    r"\bjak (?:się )?(?:wymawia|czyta)\s+(?P<x>[^?]*?[぀-ヿ一-鿿々][^?]*?)" + _END,
)]
# not a word to say: a question about the writing or the meaning (the dictionary rule's)
_ABOUT = (r"kanji|characters?|written|write|writing|spell\w*|mean\w*|hiragana|katakana|"
          r"romaji|furigana|grammar|conjugat\w*|plural|concept")
_ABOUT_JAPANESE = re.compile(rf"\b(?:{_ABOUT})\b", re.I)
# … and, for the words alone ("X in Japanese"), a question of another kind
_NOT_SAY = re.compile(rf"\b(?:{_ABOUT})\b|^(?:do|does|did|is|are|can|could|tell|explain|why|"
                      r"who|where|when|which)\b", re.I)
# "Translate the following sentence into Japanese." — the words come next: wait for them
# (it said 後文, "the following sentence")
_FORWARD = re.compile(r"^(?:the following(?: phrase| sentence| words| text)?|(?:my|a|the) "
                      r"(?:phrase|sentence|text)|something|some words)$", re.I)
# "The following phrase, X. Please translate it to Japanese." — "it" is what came before
_LEAD = re.compile(r"^\W*(?:the following|this|my)\s+(?:phrase|sentence|words|text)\W*", re.I)
_TRANSLATE = re.compile(r"\btranslat\w*\b", re.I)
# "translate it all into Japanese" after the weather forecast: what Mowca said — not
# "it all" translated, すべて
_WHOLE = {"all", "everything", "whole", "of", "the", "thing", "what", "you", "just", "said",
          "told", "me", "that", "it", "this", "now"}
_YOU_SAID = re.compile(r"\b(?:(?:what|everything|all) you (?:just )?(?:said|told me|read)|you "
                       r"(?:just )?said|your (?:answer|reply|forecast)|the (?:weather )?forecast|"
                       r"it all|all (?:of )?(?:that|this|it)|everything|the whole thing|"
                       r"co (?:właśnie )?powiedziałeś|wszystko)\b", re.I)
_REACTION = re.compile(r"^(?:no|nope|not|wrong|that'?s|it'?s not|you|i mean)\b", re.I)
_POINTING = {"say", "that", "it", "this", "please", "again", "now", "just"}
# any mention of Japanese as a language: the fast LLM picks out what is wanted, when no
# pattern did (as irish.py does)
_MENTION = re.compile(r"\b(?:in|into|to|as)\s+" + _JA + r"\b|\bpo japońsku\b|\b" + _JA +
                      r"\s+(?:word|phrase|version|pronunciation)\b", re.I)
# what points back: the Japanese last spoken of
_REFERS = {"it", "that", "this", "them", "this one", "that one", "the word", "this word",
           "that word", "the kanji", "this kanji", "that kanji", "the character",
           "this character", "that character", "this phrase", "that phrase", "this sentence",
           "that sentence", "the same phrase", "the same sentence", "the same", "to",
           "ten wyraz", "to słowo", "the result", "the answer",
           "the number", "the total", "the sum", "that result", "that answer", "that number",
           "this number", "wynik", "ten wynik", "tę liczbę", "what you said"}
# "pronounce it", "yes, but pronounce it in Japanese", "Pronounciation of this." (Whisper's
# spelling, after a kanji was shown): only when something Japanese was
_POINTER = r"(?:it|that|this|(?:the|that) (?:result|answer|number|total|sum)|" \
           r"the word|this word|that word|the kanji|this kanji|that kanji|" \
           r"this one|that one|the character|this character)"
_PRONOUNCE_IT = re.compile(
    r"^\W*" + _FILLER + r"(?:(?:can|could|would) you\W+)?(?:"
    r"how (?:do|would|should|can) (?:you|i|we) (?:pronounce|say|read) " + _POINTER + r"|"
    r"how (?:to|is) (?:pronounce |say |read )?" + _POINTER + r"(?: pronounced| said| read)?|"
    r"(?:(?:give|tell) me |what(?:'s| is) )?(?:the )?(?:(?:correct|proper|right|real|actual) )?"
    r"(?:" + _JA + r" )?prono?unciation(?: (?:of|for) " + _POINTER + r")?(?: in " + _JA + r")?|"
    r"(?:say|pronounce|read) " + _POINTER + r"(?:\W+(?:out loud|aloud|for me|please|in "
    + _JA + r"))*|"
    r"jak (?:się )?(?:to )?(?:wymawia|czyta|mówi)|wymów to|przeczytaj to|powiedz to)\W*$",
    re.I)
# "Can you tell me the result in Japanese?" after "173 times 12 is 2,076." — the number
# (the LLM said it had no record of it); VOICEVOX reads digits as Japanese
_RESULT = re.compile(r"\b(?:result|answer|number|total|sum|wynik\w*|liczb\w*)\b", re.I)
_NUMBER = re.compile(r"(?<![\w.,])(?P<minus>-|minus |negative )?(?P<n>\d{1,3}(?:,\d{3})+(?:\.\d+)?|"
                     r"\d+(?:\.\d+)?)(?![\w,]*\d)", re.I)
_PRONOUNCE_WORD = re.compile(r"\b(?:pronounc\w*|pronounciation|read|wymawia|wymów|czyta)\b",
                             re.I)
_SLOWER = re.compile(r"\b(?:slower|more slowly|slowly|wolniej|powoli)\b", re.I)
_AGAIN = irish._AGAIN

TRANSLATE_PROMPT = (
    "Give the Japanese for what the person wants said in Japanese, as it is normally "
    "written, in kanji and kana: the everyday Japanese for a greeting or a phrase, a "
    "foreign name in katakana. If it is Japanese written in romaji, write it in Japanese "
    "script. Numbers in hiragana as they are said: 67 is ろくじゅうなな, but numbers named "
    "one by one stay apart — six, seven is ろく、なな (六七 was read sixty-seven, 26 Oct "
    "2026). A range with から: 10度から12度 (10〜12 was read ten, twelve). Units in Japanese: "
    "ミリ, キロ, 度, never mm or km. A place name in katakana as it sounds: Cork is コーク, "
    "never コルク (the cork of a bottle). Reply with the Japanese only: no romaji, no quotes, "
    "no English, no explanation.")
# "pronounce it" after a reply giving Japanese in romaji ("Six is roku, seven is shichi.")
EXTRACT_PROMPT = (
    "You copy out Japanese words; you never translate. Mowca's reply below may give "
    "Japanese words written in romaji (Latin letters). Copy only those words, in the order "
    "given, converted to kana sound by sound — katakana for a loanword (koohii: コーヒー), "
    "hiragana otherwise (roku: ろく) — with 、 between the words of a list. Never translate "
    "an English word. If the reply gives no Japanese in romaji, reply ?")


@dataclass
class Said:
    asked: str                   # what the person wanted in Japanese: "coffee"
    japanese: str                # "コーヒー"
    reading: str = ""            # the dictionary's kana, when it knows the word
    by: str = "dictionary"       # dictionary | romaji | fast | as given | spoken of
    polish: bool = False


def polish(said: str) -> bool:
    return bool(re.search(r"po japońsku|\bjak (?:się )?(?:to )?(?:mówi|wymawia|czyta)|"
                          r"\b(?:wymów|przeczytaj|powiedz)\b", said, re.I))


def asked_for(said: str) -> tuple[str, bool] | None:
    """(what to say in Japanese, asked in Polish) or None; the words may point back
    ("it", "this kanji"). A turn of several sentences is read from its end: "How do you
    say... A car in Japanese. How do you say 6x7 in Japanese?" asks for 6x7."""
    text = re.sub(r"\s*(?:\.\.\.|\u2026)\s*", " ", said).strip()   # "How do you say... X"
    text = re.sub(r"\b(?:uh+|um+|erm|uhm)\b\W*", "", text, flags=re.I).strip()
    # "please say that in Japanese voice"
    text = re.sub(r"\b(?:in|with) (?:a |the |your )?(" + _JA + r") (?:voice|accent)\b", r"in \1",
                  text, flags=re.I)
    if irish.mentions_irish(text):
        return None
    sentences = [x for x in re.split(r"(?<=[.?!])\s+", text) if x.strip()]
    for k in range(1, len(sentences) + 1):
        found = _asked_in(" ".join(sentences[-k:]))
        if found is not None:
            return _before(found, sentences[:-k], " ".join(sentences[-k:]))
    return None


def _before(found: tuple[str, bool], earlier: list[str], ask: str) -> tuple[str, bool]:
    """ "it" in "The following phrase, X. Please translate it to Japanese." or "I love
    sushi. Translate it into Japanese." is X, said just before in the same turn."""
    if not refers(found[0]) or not earlier:
        return found
    text = " ".join(earlier)
    lead = _LEAD.match(text)
    if not lead and not _TRANSLATE.search(ask):
        return found
    x = re.sub(r"^\W*" + _FILLER, "", text[lead.end():] if lead else text, flags=re.I)
    x = x.strip(" .!?,:\"'\u201c\u201d")
    if not x or len(x.split()) > MAX_WORDS or _MENTION.search(x) or _ABOUT_JAPANESE.search(x) \
            or _YOU_SAID.search(x) \
            or (not lead and (len(x.split()) < 3 or _REACTION.match(x))):
        return found
    return x, found[1]


def _asked_in(text: str) -> tuple[str, bool] | None:
    if len(text.split()) > MAX_WORDS + 8:
        return None
    if _PRONOUNCE_IT.match(text):    # before "X in Japanese": not "give me the pronunciation
        return "it", polish(text)     # of that" as the words
    for pattern in _ASK:
        m = pattern.search(text)
        if m:
            x = m.group("x").strip(" \"'\u201c\u201d\u2018\u2019,:")
            x = re.sub(r"^the\s+(?:word|phrase|name|greeting)\s+(?:for\s+)?", "", x,
                       flags=re.I)
            # "How would you say in Japanese the... Uh... That's a red car.": a sentence
            # after the "the" — "In Japanese, the That's a red car is:"
            x = re.sub(r"^the\s+(?=[A-Z])", "", x)
            said_words = set(re.findall(r"\w+", x.lower()))
            if len(x.split()) > 1 and said_words <= _POINTING:
                x = "that"                    # "Say that, say that in Japanese."
            elif said_words and said_words <= _WHOLE and said_words & {
                    "all", "everything", "whole", "said", "told"}:
                x = "what you said"           # "it all", "all of that", "what you said"
            if x and set(re.findall(r"\w+", x.lower())) <= irish._ELLIPSIS:
                continue                       # "And in Japanese?": no word to say
            if _FORWARD.match(x):
                return "", polish(text)        # nothing to say yet: the LLM asks for it
            if x and len(x.split()) <= MAX_WORDS and not (_NOT_SAY.search(x)
                                                         and not _JP.search(x)):
                return x, polish(text)
    return None


def number_in(reply: str) -> str:
    """The number a reply gives as its answer — the first after the last "is", "equals",
    "=", else its first ("60 days until Christmas Day, 25 December") — as VOICEVOX should
    read it: "2,076", "マイナス4"; "" for none."""
    parts = re.split(r"\b(?:is|equals|makes|comes to|gives|wynosi)\b|=", reply)
    m = _NUMBER.search(parts[-1]) if len(parts) > 1 else None
    m = m or _NUMBER.search(reply)
    if not m:
        return ""
    return ("マイナス" if m.group("minus") else "") + m.group("n")


def refers(asked: str) -> bool:
    return asked.lower().strip(" ?.!") in _REFERS


def follow_up(said: str) -> str | None:
    """ "again" | "slower" | None — short sentences only."""
    words = len(said.split())
    if _SLOWER.search(said) and words <= 8:
        return "slower"
    if _AGAIN.search(said) and words <= 10:
        return "again"
    return None


def lead_in(said: Said, how: str = "") -> str:
    """Mowca's own words before the Japanese, in its usual voice; "" for none. Never the
    Japanese itself: the English voice can't say it."""
    if how == "again":
        return ""
    if how == "slower":
        return "Wolniej:" if said.polish else "More slowly:"
    translated = said.by in ("dictionary", "fast", "number")
    if translated and len(said.asked.split()) > 8:    # a reply translated: not read again
        return "Po japońsku:" if said.polish else "In Japanese:"
    if said.polish:
        return f"Po japońsku „{said.asked}” to:" if translated else "Wymawia się to tak:"
    return f"In Japanese, {said.asked} is:" if translated else "It's pronounced:"


KANA_ALONE = "word usually written using kana alone"


def written(entry: dict) -> str:
    """How a JMdict word is normally written: in kana when it says so (コーヒー, not
    its first kanji form 珈琲; おはよう, not お早う), else its first kanji form."""
    first = (entry.get("senses") or [{}])[0]
    if not entry["kanji"] or KANA_ALONE in first.get("misc", []):
        return entry["readings"][0]
    return entry["kanji"][0]


def credit(speaker: int) -> str:
    """The credit the voice's terms ask for."""
    return f"the voice VOICEVOX:{NAMES.get(speaker, f'style {speaker}')}"


def _first_gloss(entry: dict) -> str:
    first = (entry.get("senses") or [{}])[0].get("gloss") or [""]
    return first[0].lower().removeprefix("to ")


def hiragana(kana: str) -> str:
    return "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in kana)


def sounds(kana: str) -> str:
    """Kana as its sounds, to compare a reading with what the engine read: its marks
    off (アリ'ガトオ/ゴザイマ'_ス), long vowels spelt out — ありがとう and アリガトオ alike."""
    from mowca import japanese

    text = re.sub("['/_、\uff0c,.?\uff1f\uff01!\\s・]", "", kana)
    out = japanese.romaji(hiragana(text))
    for long, plain in (("ou", "oo"), ("ei", "ee"), ("ā", "aa"), ("ī", "ii"), ("ū", "uu"),
                        ("ē", "ee"), ("ō", "oo")):
        out = out.replace(long, plain)
    return out


def reads_as(kana: str, reading: str) -> bool:
    """The engine's reading (its kana) is the dictionary's."""
    return not reading or sounds(kana) == sounds(reading)


def romaji_of(said: Said, kana: str = "") -> str:
    from mowca import japanese

    if said.reading:
        return japanese.romaji(said.reading)
    if kana:                                  # its accent phrases as words
        return " ".join(sounds(part) for part in kana.split("/") if part)
    return japanese.romaji(said.japanese) if not re.search(r"[一-鿿々]", said.japanese) else ""


def failed_words(said: Said, why: str) -> str:
    read = romaji_of(said)
    if said.polish:
        return ("Nie mogę teraz połączyć się z japońskim głosem"
                + (f" — czyta się to {read}." if read else "."))
    return (f"I couldn't reach the Japanese voice just now ({why})"
            + (f" — it's read {read}." if read else "."))


def llm_translator(base_url: str, model: str, timeout: float = 6.0
                   ) -> Callable[[str], Awaitable[str]]:
    """An OpenAI-compatible endpoint as a translator: what to say -> Japanese."""
    url = base_url.rstrip("/") + "/chat/completions"

    def post(asked: str) -> str:
        body = {"model": model, "max_tokens": max(60, 3 * len(asked)), "temperature": 0,
                "messages": [{"role": "system", "content": TRANSLATE_PROMPT},
                             {"role": "user", "content": asked}]}
        request = urllib.request.Request(url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = irish.clean((json.load(response)["choices"][0]["message"].get("content")
                                or "").replace("\n", ""))   # a reply translated: lines
        return "".join(_JP_TEXT.findall(text)).strip("、。") if _JP.search(text) else ""

    async def translate(asked: str) -> str:
        return await asyncio.wait_for(asyncio.to_thread(post, asked), timeout + 2)

    return translate


def in_reply(kana: str, reply: str) -> str:
    """Of the kana words extracted, those the reply really gave in romaji, joined with 、 —
    the LLM translated "It's about forty kilometres." when told only to copy."""
    said = sounds(re.sub(r"[^a-zāīūēō]", "", reply.lower()))
    words = [w for w in re.split(r"[、。,\s]+", kana) if w]
    kept = [w for w in words if not re.search(r"[一-鿿々]", w) and re.fullmatch(
        r"[぀-ヿ]+", w) and len(sounds(w)) >= 2 and sounds(w) in said]
    return "、".join(kept)


WANT_PROMPT = (
    "You pick out words; you never translate. Mowca can say words in a real Japanese "
    "voice. Is the person's last message asking to hear something said in Japanese? If "
    "so, COPY the words they want said, exactly as they appear in their message, and only "
    "those — not their own words around them (for 'how do you say... in Japanese... the "
    "thing is... my son is tall' reply: my son is tall); when they "
    "say 'it' or 'that', reply: that. Never write Japanese yourself: copy the person's own "
    "words. No quotes, no 'in Japanese', nothing else. A "
    "question about Japanese — what a word means, how it is written, the kanji — or "
    "anything else: reply ?")


def llm_wanted(base_url: str, model: str, timeout: float = 4.0
               ) -> Callable[[str, list[dict]], Awaitable[str]]:
    """(the person's words, the conversation before) -> what to say in Japanese, or ""."""
    url = base_url.rstrip("/") + "/chat/completions"

    def post(said: str, recent: list[dict]) -> str:
        lines = [f"{'Mowca' if m['role'] == 'assistant' else 'Person'}: {m['content']}"
                 for m in recent]
        user = ("Conversation:\n" + "\n".join(lines) + "\n\n" if lines else "") + \
            f"Last message: {said}"
        body = {"model": model, "max_tokens": 60, "temperature": 0,
                "messages": [{"role": "system", "content": WANT_PROMPT},
                             {"role": "user", "content": user}]}
        request = urllib.request.Request(url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = irish.clean(json.load(response)["choices"][0]["message"].get("content") or "")
        text = text.strip(" .")
        if text in ("?", "") or re.search(r"\bjapan", text, re.I):
            return ""
        if _JP.search(text):   # it translated, told only to copy: it wants
            spoken = [m["content"] for m in recent if m["role"] == "assistant"]   # Japanese
            return "that" if any(text.strip("。") in m for m in spoken[-1:]) else text
        if text.lower() == "that":            # pointing back only if they pointed
            return text if re.search(r"\b(?:it|that|this)\b", said, re.I) else ""
        return text if irish.said_in(text, [said]) else ""   # made up: not what was said

    async def want(said: str, recent: list[dict]) -> str:
        return await asyncio.wait_for(asyncio.to_thread(post, said, recent), timeout + 2)

    return want


def llm_extractor(base_url: str, model: str, timeout: float = 4.0
                  ) -> Callable[[str], Awaitable[str]]:
    """Mowca's reply -> the Japanese it gives, in Japanese script, or ""."""
    url = base_url.rstrip("/") + "/chat/completions"

    def post(reply: str) -> str:
        body = {"model": model, "max_tokens": 60, "temperature": 0,
                "messages": [{"role": "system", "content": EXTRACT_PROMPT},
                             {"role": "user", "content": f"Mowca's reply: {reply}"}]}
        request = urllib.request.Request(url, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = irish.clean(json.load(response)["choices"][0]["message"].get("content") or "")
        return in_reply(text, reply)

    async def extract(reply: str) -> str:
        return await asyncio.wait_for(asyncio.to_thread(post, reply), timeout + 2)

    return extract


# ----------------------------------------------------------------- the voice ----

class VoicevoxError(Exception):
    pass


class Voicevox:
    """The VOICEVOX Engine's HTTP API: Japanese text -> 16-bit mono PCM (24 kHz), and the
    kana it read."""

    def __init__(self, base_url: str, speaker: int = SPEAKER, timeout: float = TIMEOUT_S,
                 log: Callable[[str], None] | None = None) -> None:
        self.base_url, self.speaker, self.timeout = base_url.rstrip("/"), speaker, timeout
        self._log = log or (lambda m: None)
        self._cache: OrderedDict[tuple, tuple[bytes, int, str]] = OrderedDict()

    def _call(self, path: str, params: dict | None = None, body: dict | None = None) -> bytes:
        url = f"{self.base_url}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
        data = json.dumps(body).encode() if body is not None else (b"" if params else None)
        request = urllib.request.Request(url, data, {"Content-Type": "application/json"}
                                         if body is not None else {})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read()
        except OSError as exc:      # URLError, HTTPError, timeouts
            raise VoicevoxError(f"the engine at {self.base_url}: {exc}") from exc

    def about(self) -> tuple[str, str]:
        """(the engine's version, the speaker's name and style) — raises VoicevoxError."""
        version = json.loads(self._call("/version"))
        for s in json.loads(self._call("/speakers")):
            for style in s.get("styles", []):
                if style.get("id") == self.speaker:
                    return version, f"{s['name']} ({style['name']})"
        raise VoicevoxError(f"no voice with style id {self.speaker}")

    async def query(self, text: str) -> dict:
        raw = await asyncio.to_thread(self._call, "/audio_query",
                                      {"text": text, "speaker": self.speaker})
        return json.loads(raw)

    async def say(self, text: str, speed: float = 1.0, reading: str = ""
                  ) -> tuple[bytes, int, str]:
        """PCM, its rate, and the kana said. With `reading` (the dictionary's kana) a
        different reading of the engine's is replaced by it."""
        key = (text, speed, reading)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        try:
            q = await self.query(text)
            if reading and not reads_as(q.get("kana", ""), reading):
                self._log(f"voicevox: {text} read {q.get('kana', '')!r}, the dictionary "
                          f"says {reading} — said as the dictionary reads it")
                q = await self.query(reading)
            q["speedScale"] = speed
            raw = await asyncio.to_thread(self._call, "/synthesis", {"speaker": self.speaker},
                                          q)
            with wave.open(io.BytesIO(raw)) as w:
                if w.getsampwidth() != 2:
                    raise VoicevoxError(f"{8 * w.getsampwidth()}-bit audio")
                pcm, sr = w.readframes(w.getnframes()), w.getframerate()
                if w.getnchannels() == 2:
                    pcm = irish._left(pcm)
        except (KeyError, TypeError, ValueError, wave.Error) as exc:
            raise VoicevoxError(f"an answer I couldn't read ({exc})") from exc
        out = (pcm, sr, q.get("kana", ""))
        self._cache[key] = out
        while len(self._cache) > CACHE:
            self._cache.popitem(last=False)
        return out


try:
    from pipecat.frames.frames import (
        BotStoppedSpeakingFrame,
        Frame,
        InterruptionFrame,
        LLMContextFrame,
        SpeechOutputAudioRawFrame,
        TTSSpeakFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    from mowca.clock import said_by_person, unstamp
    from mowca.inject import person_said

    class JapaneseSpeaker(FrameProcessor):
        """Before the LLM: a request to hear something said in Japanese is answered here."""

        def __init__(self, voice: Voicevox, translate: Callable[[str], Awaitable[str]],
                     desk=None, show: Callable[[str, str], object] | None = None,
                     paced: bool = True, log: Callable[[str], None] | None = None,
                     clock: Callable[[], float] = time.monotonic,
                     loudness: irish.Loudness | None = None,
                     slow_speed: float = SLOW_SPEED,
                     extract: Callable[[str], Awaitable[str]] | None = None,
                     want: Callable[[str, list[dict]], Awaitable[str]] | None = None) -> None:
            super().__init__()
            self._voice, self._translate, self._desk = voice, translate, desk
            self._extract, self._want = extract, want
            self._show = show or (lambda text, about: None)
            self._paced, self._clock = paced, clock
            self._log = log or (lambda m: None)
            self._loudness = loudness or irish.Loudness()
            self._slow = slow_speed
            self.last: Said | None = None
            self._own: set[str] = set()      # this rule's answers in the conversation
            self._last_at = -1e9
            self._out_rate = 24000
            self._spoken = asyncio.Event()
            self._task: asyncio.Task | None = None
            self._warm: asyncio.Task | None = None

        async def setup(self, setup) -> None:
            await super().setup(setup)
            self._out_rate = getattr(setup, "audio_out_sample_rate", None) or self._out_rate
            if self._paced:
                self._warm = asyncio.create_task(self._warm_up())

        async def _warm_up(self) -> None:
            """The engine loads a voice on its first request (0.6-0.9 s): done now."""
            started = time.perf_counter()
            try:
                await self._voice.query("こんにちは")
            except (VoicevoxError, ValueError) as exc:
                self._log(f"voicevox: not ready — {exc}; Japanese is spelt out until it is")
                return
            took = (time.perf_counter() - started) * 1000
            self._log(f"voicevox: the voice loaded ({took:.0f} ms)")

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, BotStoppedSpeakingFrame):
                self._spoken.set()
            elif isinstance(frame, InterruptionFrame) and self._task and not self._task.done():
                self._task.cancel()
                self._log("voicevox: talked over")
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
                        LEDGER.turn(said)
                        self._task = asyncio.create_task(self._answer(frame.context, *job))
                        return                       # answered here: not for the LLM
            await self.push_frame(frame, direction)

        async def _wanted(self, said: str, messages: list[dict]) -> tuple[str, Said] | None:
            """("new" | "again" | "slower", what to say) or None."""
            how = follow_up(said)
            if how and self.last is not None and self._clock() - self._last_at <= FOLLOW_S \
                    and self.last.japanese in irish.last_reply(messages):
                return how, self.last
            ask = asked_for(said)
            if irish.left_to_others(said, ask):
                self._log(f"voicevox: {said[:60]!r} — for the dictionary or the Spark, not "
                          f"said in Japanese")
                return None
            same = irish.other_phrase(said, ask[0] if ask else None, "japanese",
                                      irish.last_reply(messages))
            if same:                              # the Irish just said, now in Japanese
                self._log(f"voicevox: {said!r} is the phrase just said in Irish, {same!r}")
                ask = (same, polish(said))
            if ask is None:
                ask = await self._wanted_by_llm(said, messages)
            if ask is None or not ask[0]:
                return None                  # nothing, or "the following sentence" to come
            asked, polish_ask = ask
            try:
                if refers(asked):
                    return await self._pointed_at(said, messages, polish_ask)
                return "new", await self._japanese_for(asked, polish_ask)
            except Exception as exc:  # the translator down: the voice LLM answers instead
                self._log(f"voicevox: no Japanese for {asked!r} — {exc!r}")
                return None

        async def _wanted_by_llm(self, said: str, messages: list[dict]
                                 ) -> tuple[str, bool] | None:
            """A turn that mentions Japanese, and no pattern took: the fast LLM copies out
            what is wanted said, if anything — checked word for word against the turn
            and the conversation."""
            if self._want is None or not _MENTION.search(said) or _ABOUT_JAPANESE.search(said) \
                    or len(said.split()) > MAX_WORDS + 20:
                return None
            started = time.perf_counter()
            try:
                asked = await self._want(said, irish.recent(messages))
            except Exception as exc:  # the LLM down: it answers instead, or doesn't
                self._log(f"voicevox: couldn't tell what to say — {exc!r}")
                return None
            self._log(f"voicevox: {said[:70]!r} asks for {asked or 'nothing in Japanese'!r} "
                      f"({(time.perf_counter() - started) * 1000:.0f} ms)")
            if not asked:
                return None
            return ("that" if set(re.findall(r"\w+", asked.lower())) <= _POINTING
                    else asked), polish(said)

        def _reading(self, text: str) -> str:
            """The dictionary's kana for a word written as `text`, else ""."""
            if self._desk is None or not self._desk.ready() or not re.search(r"[一-鿿々]", text):
                return ""
            entries = self._desk.word(text, 1)
            if entries and text in entries[0]["kanji"]:
                return entries[0]["readings"][0]
            return ""

        async def _pointed_at(self, said: str, messages: list[dict], polish_ask: bool
                              ) -> tuple[str, Said] | None:
            """ "Pronounce it", "how do you say that in Japanese?" — in this order:
            - the Japanese written in Mowca's last reply;
            - what the person asked for in Japanese before — the LLM answered it, in romaji
              ("Say that in Japanese." after its "chikyuu de ichiban…");
            - the Japanese it gave in romaji ("Six is roku, seven is shichi."), written out
              by the fast LLM;
            - "say that" (not "pronounce it"): what the person said before, translated —
              "I'd like two coffees and a biscuit, please." / "How do you say that in
              Japanese?" got the word of an older answer (快晴);
            - the Japanese on the screen.
            None: nothing Japanese to point at — the LLM answers."""
            from mowca import glyphs

            reply = irish.last_reply(messages)
            if _YOU_SAID.search(said):                # "translate it all": Mowca's reply
                spoken = self._spoken_reply(messages)
                if spoken:
                    return "new", await self._japanese_for(spoken, polish_ask)
            number = number_in(reply) if _RESULT.search(said) else ""
            if number:                                # "the result in Japanese"
                return "new", Said(number.replace("マイナス", "minus "), number, "", "number",
                                   polish_ask)
            runs = list(dict.fromkeys(_JP_RUN.findall(reply)))
            if runs:
                text = "、".join(runs) if sum(map(len, runs)) <= 20 else max(runs, key=len)
                return "new", Said(text, text, self._reading(text), "spoken of", polish_ask)
            # the person's turn before Mowca's last reply, its pieces joined ("How do you
            # say in Japanese?" / "The fastest train on earth.") — not a piece of this one
            last_said = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"),
                            default=-1)
            earlier = messages[:max(last_said, 0)]
            before = unstamp(person_said(earlier)) if earlier and earlier[-1].get("role") \
                == "user" and isinstance(earlier[-1].get("content"), str) \
                and said_by_person(earlier[-1]["content"]) else ""
            ask = asked_for(before) if before else None
            if ask is not None and ask[0] and not refers(ask[0]):
                return "new", await self._japanese_for(ask[0], polish_ask)
            if reply and self._extract is not None and re.search(r"[a-z]", reply, re.I):
                started = time.perf_counter()
                text = await self._extract(reply)
                self._log(f"voicevox: the Japanese in {reply[:60]!r}: {text or 'none'} "
                          f"({(time.perf_counter() - started) * 1000:.0f} ms)")
                if text:
                    return "new", Said(text, text, self._reading(text), "spoken of",
                                       polish_ask)
            if before and not _PRONOUNCE_WORD.search(said) and not _JP.search(before) \
                    and len(before.split()) <= MAX_WORDS:
                return "new", await self._japanese_for(before.strip(" .!?"), polish_ask)
            if glyphs.LAST_SHOWN[0] == "text" and glyphs.shown_recently():
                m = _JP_RUN.search(glyphs.LAST_TEXT[0])
                if m:
                    text = m.group(0)
                    return "new", Said(text, text, self._reading(text), "spoken of",
                                       polish_ask)
            return None

        def _spoken_reply(self, messages: list[dict]) -> str:
            """Mowca's last reply in its own words — not one of this rule's answers ("I
            mean the forecast you just said", after すべて), not Japanese."""
            for m in reversed(messages[:-1]):
                content = m.get("content")
                if m.get("role") != "assistant" or not isinstance(content, str) \
                        or content in self._own or _JP.search(content):
                    continue
                text = re.sub(r"\s+", " ", re.sub(r"\[\[.*?\]\]|\[[a-z]+(?: [a-z]+){0,3}\]",
                                                  "", unstamp(content), flags=re.I)).strip()
                if text and not text.startswith("["):
                    return text
            return ""

        async def _japanese_for(self, asked: str, polish_ask: bool) -> Said:
            from mowca import japanese

            if _JP.search(asked):                     # "how do you pronounce 雲?"
                text = "、".join(_JP_RUN.findall(asked))
                return Said(text, text, self._reading(text), "as given", polish_ask)
            desk = self._desk if self._desk is not None and self._desk.ready() else None
            if desk is not None and len(asked.split()) <= 3:
                word = await asyncio.to_thread(japanese.mentioned_word, desk, [asked])
                entries = await asyncio.to_thread(desk.word, word, 1) if word else []
                if entries:                           # "arigatou": romaji the dictionary knows
                    form = written(entries[0])
                    return Said(asked, form, self._reading(form), "romaji", polish_ask)
                if not polish_ask:
                    entries = await asyncio.to_thread(desk.words_for, asked, 1)
                    # a phrase only when it is what the entry first means: "good weather"
                    # got 快晴, "clear weather" first — いい天気 is the phrase
                    phrase = re.sub(r"^(?:a|an|the|to)\s+", "", asked.strip().lower())
                    if entries and " " in phrase and _first_gloss(entries[0]) != phrase:
                        entries = []
                    if entries:                       # "coffee": JMdict's コーヒー
                        form = written(entries[0])
                        return Said(asked, form, self._reading(form), "dictionary", polish_ask)
            text = await self._translate(asked)
            if not text:
                raise ValueError("no Japanese in the translation")
            return Said(asked, text, self._reading(text), "fast", polish_ask)

        async def _answer(self, context, how: str, said: Said) -> None:
            from mowca.activity import BOARD
            from mowca.provenance import LEDGER

            BOARD.begin("rules", mark=False)
            BOARD.end("rules", used=True)
            BOARD.answered()
            for what in used_for(said, how):
                LEDGER.used(what)
            intro = lead_in(said, how)
            self.last, self._last_at = said, self._clock()
            if said.by in ("dictionary", "fast", "number"):   # English asked: for the Irish
                irish.remember_phrase(said.asked, said.japanese, "japanese")
            self._remember(said)
            self._show(said.japanese, f"the Japanese for {said.asked}"
                       if said.by in ("dictionary", "fast") else said.japanese)
            self._log(f"voicevox: {how} {said.asked!r} -> {said.japanese}"
                      + (f" ({said.reading})" if said.reading else "") + f" [{said.by}]")
            if not self._paced:                       # text mode: printed, never said
                read = romaji_of(said)
                note = " ".join(x for x in (intro, said.japanese) if x) + \
                    (f" ({read})" if read else "")
                context.add_message({"role": "assistant", "content": note})
                self._own.add(note)
                await self.push_frame(TTSSpeakFrame(note, append_to_context=False))
                return
            started, took = time.perf_counter(), [0.0]

            async def say():
                out = await self._voice.say(said.japanese, self._slow if how == "slower"
                                            else 1.0, said.reading)
                took[0] = (time.perf_counter() - started) * 1000
                return out

            fetch = asyncio.create_task(say())
            if intro:
                self._spoken.clear()
                await self.push_frame(TTSSpeakFrame(intro, append_to_context=False))
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._spoken.wait(), irish.STOP_WAIT_S)
            try:
                pcm, sr, kana = await fetch
            except VoicevoxError as exc:
                self._log(f"voicevox: failed — {exc}")
                words = failed_words(said, str(exc).split(": ")[-1])
                context.add_message({"role": "assistant", "content": words})
                await self.push_frame(TTSSpeakFrame(words, append_to_context=False))
                return
            read = romaji_of(said, kana)
            note = " ".join(x for x in (intro, said.japanese) if x) + (f" ({read})" if read
                                                                      else "")
            context.add_message({"role": "assistant", "content": note})
            self._own.add(note)
            from mowca.provenance import VOICEVOX
            LEDGER.used(VOICEVOX)
            self._log(f"voicevox: {kana} — the engine took {took[0]:.0f} ms; played "
                      f"{(time.perf_counter() - started) * 1000:.0f} ms after the request, "
                      f"after the lead-in")
            pcm = irish.resample(pcm, sr, self._out_rate)
            await self._play(irish.as_loud(pcm, self._out_rate, self._loudness.level))

        def _remember(self, said: Said) -> None:
            """For "what does it mean?" next: the dictionary rule's word."""
            from mowca import japanese

            if self._desk is not None and self._desk.ready():
                japanese.LAST.remember(said.japanese, said.reading or said.japanese,
                                       japanese.parts_map(self._desk, said.japanese),
                                       self._clock())

        async def _play(self, pcm: bytes) -> None:
            # speech frames, as the Irish: Mowca speaking, so the barge-in gate holds
            step = self._out_rate // 50 * 2
            for i in range(0, len(pcm), step):
                await self.push_frame(SpeechOutputAudioRawFrame(pcm[i:i + step],
                                                                self._out_rate, 1))
            self._log(f"voicevox: {len(pcm) / 2 / self._out_rate:.1f} s of Japanese")

        async def cleanup(self) -> None:
            for task in (self._task, self._warm):
                if task and not task.done():
                    task.cancel()
            await super().cleanup()
except ModuleNotFoundError:  # pragma: no cover
    JapaneseSpeaker = None  # type: ignore[assignment,misc]


def used_for(said: Said, how: str) -> list[str]:
    """What the answer was built from, for the record (provenance.py)."""
    from mowca import provenance as p

    if how in ("again", "slower"):
        return ["the Japanese already given, said again"]
    return {"dictionary": [p.JAPANESE_DICT + " — for the word"],
            "romaji": [p.JAPANESE_DICT + " — for the word written in romaji"],
            "fast": [p.TRANSLATED_FAST],
            "as given": [p.AS_GIVEN_JA],
            "spoken of": [p.SPOKEN_OF_JA],
            "number": [p.NUMBER_JA]}[said.by] + \
        ([p.JAPANESE_DICT + " — for the reading"] if said.reading and said.by in
         ("fast", "as given", "spoken of") else [])
