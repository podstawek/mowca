"""Text on the matrix: "show me the Japanese character for water" -> 水, as large as fits.

Asked to show a character, a word, a symbol or some text, Mowca works out exactly what
to write (the fast LLM, in one small request: "the kanji for water" -> 水, "hello in
Polish" -> cześć) — or takes it as said ("write HELLO on the screen") — and draws it
on the 64x30 screen in the largest size that fits, crisp: no grey edges on LEDs.

The panel's own fonts (BDF) cover Latin only, so this draws with system fonts:
GNU Unifont (fonts-unifont: every Japanese, Chinese and Korean character, pixel-drawn
at 16x16, so crisp at 16 and 32) when installed, else DejaVu Sans (Latin, Greek,
Cyrillic, many symbols). A character no font has is said so — never shown as a box.
Before this, the LLM had only show_colour, and showed blue for "water".
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from functools import lru_cache
from pathlib import Path

WIDTH, HEIGHT = 64, 30            # the screen above the status strip
TEXT_COLOUR = (230, 230, 230)
SHOW_S = 30.0
MAX_CHARS = 12
# crisp pixel fonts first, at sizes where they stay crisp; then outline fonts
FONTS = [
    ("/usr/share/fonts/opentype/unifont/unifont.otf", (32, 16)),
    # every emoji to Unicode 15.1 (1,777 checked) as 16x16 pixel art: 🐕 🚗 🐉 🌳
    ("/usr/share/fonts/opentype/unifont/unifont_upper.otf", (32, 16)),
    ("/usr/share/fonts/truetype/unifont/unifont.ttf", (32, 16)),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", tuple(range(30, 9, -2))),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", tuple(range(30, 7, -1))),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", tuple(range(30, 7, -1))),
]

# asking to see writing: a character, a word, a symbol, a sign, letters
_WRITING = re.compile(
    r"\b(characters?|kanji|kana|romaji|furigana|hanzi|hiragana|katakana|hangul|letters?|alphabet|symbols?|signs?|"
    r"glyphs?|emoji|words?|writing|written|spell(?:ed|ing)?|script|text|translation|"
    r"in (?:japanese|chinese|korean|greek|russian|arabic|hebrew|hindi|thai|polish|irish|"
    r"french|german|spanish|italian)|(?:japanese|chinese|korean|greek|russian|arabic|"
    r"hebrew|hindi|thai|polish|irish|french|german|spanish|italian) for|znak\w*|napis\w*|"
    r"słow\w*|liter\w*)\b", re.I)
_SHOW = re.compile(r"\b(show|display|write|draw|put|print|spell|pokaż|wyświetl|napisz|"
                   r"narysuj)\b", re.I)
# written out as said: "write HELLO on the screen", "show the text 'hi'"
_QUOTED = re.compile(r"[\"\u201c'\u2018]([^\"\u201d'\u2019]{1," + str(MAX_CHARS)
                     + r"})[\"\u201d'\u2019]")
_WRITE_AS_SAID = re.compile(r"^\W*(?:please |can you |could you )?(?:write|print|put|display)"
                            r"\s+(?P<text>.{1," + str(MAX_CHARS) + r"}?)\s+on (?:the |your )?"
                            r"(?:screen|display)\W*$", re.I)


# when something was last put on the screen (a colour or writing): follow-ups count
SHOWN_AT = [-1e9]
LAST_SHOWN = [""]          # "colour" | "text" | "answer" | "brightness": what is up, so
                           # "show it again" / "even darker" / "and for coal" are read right
LAST_TEXT = [""]           # the writing on the screen: what "this" is in "show this in kana"
LAST_ABOUT = [""]          # what it is ("the kanji for cloud, read kumo"), for "this kanji"
# "how is this kanji built?", "what does it mean?", "how is that read?" right after writing
# was drawn: about the writing, which the LLM is told (it took "tell me more"
# notes instead and explained a kanji from the day before)
_ABOUT_THIS = re.compile(r"\b(?:this|that|the) (?:kanji|character|word|symbol|letter|sign|"
                         r"glyph|one)\b|\b(?:is|does|was|about) (?:it|this|that)\b|"
                         r"\b(?:it|this|that)(?:'s| is| means| consists| reads)\b", re.I)
THIS_NOTE = ('[The person\'s "{this}" is what is on the screen: "{text}" — {about}. '
             "Answer about that, from what you know of it; nothing else was asked about.]")
RECENT_S = 300.0
# "now the letter A", "and now the kanji for tree", "no, I mean…", "next, blue"
FOLLOW_UP = re.compile(r"^\W*(?:ok(?:ay)?,?\s*|so,?\s*|and\s+|then\s+)*(?:now|next|then|also|"
                       r"how about|what about|no|i mean|not that|actually|teraz|a teraz|"
                       r"nie|in|as|write it|show it)\b", re.I)   # "and in romaji", "as kana"


# "show me a dog", "draw a dragon", "can you show a picture of a car?": a thing, as its
# emoji — not a colour ("show me a nice blue" is colours.py's)
_THING = re.compile(r"\b(?:show(?: me)?|draw(?: me)?|display|pokaż(?: mi)?|narysuj(?: mi)?)\s+"
                    r"(?:(?:a|an|the)\s+)?(?:(?:picture|drawing|icon|emoji|image)\s+of\s+"
                    r"(?:(?:a|an|the)\s+)?)?(?P<thing>[a-ząćęłńóśźż]+(?:\s[a-ząćęłńóśźż]+)?)"
                    r"(?:\s+(?:emoji|icon))?\W*$", re.I)
_NOT_THING = re.compile(r"^(?:me|it|this|that|them|us|you|your|my|our|his|her|their|"
                        r"something|anything|everything|what|how|where|which|more|again|"
                        r"news|weather|time|date|battery|status|screen|display|answer|list|"
                        r"options|colou?r|kolor|swój|twój|mój)\b", re.I)


def thing(said: str) -> str | None:
    """The thing asked to be shown ("a dog"), or None."""
    from mowca.colours import parse

    m = _THING.search(said.strip())
    if not m or _NOT_THING.match(m.group("thing")) or parse(said) is not None:
        return None
    return m.group("thing")


def shown_recently(now: float | None = None) -> bool:
    import time
    return (now if now is not None else time.monotonic()) - SHOWN_AT[0] < RECENT_S


# "for mail", "and for mario", "now a cat" right after an emoji was shown: another one
# (missed, so the LLM claimed "a Mario emoji is on the screen")
_MORE = re.compile(r"^\W*(?:(?:and|now|then|ok(?:ay)?|what about|how about|next)\s+)*"
                   r"(?:for|of|a|an|one for)\s+(?:(?:a|an|the)\s+)?"
                   r"(?P<thing>[\w'-]+(?:\s[\w'-]+)?)\W*$", re.I)


# "emoji for ireland", "the icon for mail", "flag of Poland": a picture asked for by
# name, with or without "show" — "emoji for ireland" had read the Irish news
_PICTURE = re.compile(r"\b(?:emoji|emojis|emoticon|icon|flag|flags|emotikon\w*|ikon\w*|"
                      r"flag[aęi]?)\b", re.I)


_FLAG = re.compile(r"\b(?:flags?|flag[aęi])\b", re.I)


_ON_SCREEN = re.compile(r"\b(?:your|the|on|my|ekran\w*|wyświetlacz\w*)\s+"
                        r"(?:screen|display|matrix)\b|\bekran\w*", re.I)


def wants_picture(said: str) -> bool:
    """An emoji, an icon or a flag asked for, or anything about the screen itself ("what's
    on your screen now?" read the events in Cork): not news, not the weather."""
    return bool(_PICTURE.search(said) or _ON_SCREEN.search(said))


# "Show it on the screen" right after Mowca *named* a character in words — "the letter A
# with an ogonek: ą" — showed the previous short answer again instead
_SHOW_IT = re.compile(r"^\W*(?:(?:please|now|ok(?:ay)?|and|so|just)\W+)*(?:show|display|put|"
                      r"draw|write|pokaż|wyświetl|napisz)\s+(?:it|that|this|to|go)\b.{0,30}$",
                      re.I)


def names_writing(reply: str) -> bool:
    """Mowca's reply naming a character or word to show: a letter outside plain ASCII
    (ą, 水, π), or "the letter A"."""
    return bool(re.search(r"[^\x00-\x7f\u2018-\u201d\u2013\u2014\u00b0\u20ac]", reply)
                or re.search(r"\b(?:letter|character|kanji|symbol) [A-Za-z]\b", reply))


def about_this(said: str, now: float | None = None) -> str | None:
    """A question about the writing just drawn ("how is this kanji built?"): a note
    naming it, or None."""
    import time

    m = _ABOUT_THIS.search(said)
    if not m or LAST_SHOWN[0] != "text" or not LAST_TEXT[0] or is_emoji(LAST_TEXT[0]) \
            or (now if now is not None else time.monotonic()) - SHOWN_AT[0] > RECENT_S \
            or _SHOW.search(said) or _QUOTED.search(said):
        return None
    return THIS_NOTE.format(this=m.group(0).strip(), text=LAST_TEXT[0],
                            about=LAST_ABOUT[0] or "the writing shown")


def another(said: str) -> str | None:
    """The next thing asked for right after an emoji was shown ("for mail"), or None."""
    m = _MORE.match(said.strip())
    if m and shown_recently() and LAST_SHOWN[0] == "text" and is_emoji(LAST_TEXT[0]):
        return m.group("thing")
    return None


def more_writing(said: str, before: str = "") -> bool:
    """"And for coal" right after "show me the kanji for rock": the kanji for coal — the
    same kind of writing as the request before (not a request, so the LLM
    *said* the kanji for coal was on the screen, and the screen said "Coal")."""
    m = _MORE.match(said.strip())
    if not m or not shown_recently() or LAST_SHOWN[0] not in ("text", "answer") \
            or is_emoji(LAST_TEXT[0]) or _NOT_THING.match(m.group("thing")):
        return False
    return bool(_WRITING.search(before) or _SHOW.search(before) or _MORE.match(before.strip()))


# a task, not a thing to look up: "show me random JLPT N2 kanji and ask me the meaning" —
# the rule redrew what was already on the screen, twice; the LLM picks one
# and calls show_text itself, as a quiz when asked
_TASK = re.compile(r"\b(?:random(?:ly)?|quiz\w*|test(?:ing)? me|ask me|guess|flash ?cards?|"
                   r"practi[cs]e|drill|losow\w*|zgad\w*|odpytaj\w*|przepytaj\w*|"
                   r"sprawdź mnie|zapytaj mnie)\b", re.I)


def asks(said: str, before: str = "", recent: bool = False) -> bool:
    """A request to show writing ("the Japanese character for water"), not a colour —
    or a follow-up naming writing right after something was shown or asked to be
    ("No, I mean the kanji which means water", "Now the letter A", "And now the kanji
    for tree" — missed without "show"). Not a task ("a random kanji, and
    ask me what it means"): the LLM's, with the show_text tool."""
    if _TASK.search(said):
        return False
    if another(said) or _PICTURE.search(said):      # an emoji, icon or flag: draw it
        return True
    if more_writing(said, before):                  # "and for coal" after a kanji
        return True
    writing = bool(_WRITING.search(said) or _QUOTED.search(said) or _WRITE_AS_SAID.match(said)
                   or thing(said))
    if _SHOW.search(said):
        return writing
    return writing and bool(FOLLOW_UP.match(said)) and (recent or bool(_SHOW.search(before)))


def as_said(said: str) -> str | None:
    """The text itself, when it was said: quoted, or "write HELLO on the screen"."""
    m = _QUOTED.search(said) or _WRITE_AS_SAID.match(said)
    return m.group(1).strip() if m else None


PICK_PROMPT = ("You decide what a small screen shows. From the request — read with the "
               "conversation before it, which may say what 'it' or 'the character' is — "
               "reply with exactly the characters to display: the character, word or symbol "
               "asked for, in its own script (the Japanese for water: 水; hello in Polish: "
               f"cześć; pi: π; the letter A: A), at most {MAX_CHARS} characters, then ' | ' "
               "and one short line saying what it is and how it is read, like: 水 | the "
               "kanji for water, read mizu. Several asked for at once (man, woman, child): all "
               "of them on one line, with spaces between, then one line for them all: "
               "男 女 子 | the kanji for man, woman and child, read otoko, onna, ko. "
               "Asked for what is on the screen in another "
               "script — kana, hiragana, katakana, romaji — give exactly that: 天気 in kana is "
               "てんき, in romaji tenki. The kanji for a word: the one it is usually "
               "written with — never a compound meaning something else (parent: 親, not 父母, "
               "which is father and mother) — and the reading given is that of what is "
               "shown (謝 is read sha, not arigatou). Asked, in any language, to show or "
               "draw a thing — an animal, an object, a plant, food, a vehicle — and not a "
               "character, word or script: its emoji, never a kanji; its single most "
               "common emoji (when several fit, the usual one — never ask which), and reply "
               "in three parts: <emoji> | <what it is> | <one colour name for the thing "
               "itself>. A country's or region's flag: flag: and its ISO code in lower "
               "case, then what it is — flag:ie | the Irish flag (Scotland gb-sct, England "
               "gb-eng, Wales gb-wls, the EU eu) — no colour; a flag with no country named: "
               "reply ?. A thing with no emoji of its "
               "own (a person, a game character, a brand; a table, a wall, a shelf): reply "
               "just: none — never a neighbouring thing instead, such as a chair for a table. "
               "Plain writing has only two parts. If it cannot be told what is meant, reply: ?")


# "that's not a table", "still not table", "wrong one", "no, not that" right after an emoji
# was drawn: the picker again without it, or no picture (🪑 for a table, twice,
# and the LLM promised "let me fix that" with nothing to fix it with)
_REJECT = re.compile(r"^\W*(?:no|nope|wrong(?: one| emoji)?|not (?:that|this|it)|that'?s "
                     r"(?:not|wrong)|that is (?:not|wrong)|this is (?:not|wrong)|it'?s not|"
                     r"still not|nie,? to nie|to nie|[źz]le)\b", re.I)
_REJECTED_THING = re.compile(r"\bnot (?:(?:a|an|the)\s+)?(?P<t>[a-ząćęłńóśźż][\w' -]{1,30}?)\W*$",
                             re.I)
REJECTED = ["", ""]        # (the emoji turned down, what it was for)
# a "no" that asks for something new is no rejection of what was drawn: "No, no, show me
# the time on the screen." and "No, I said the current time." after the Polish flag were
# taken for "wrong flag" — "I can't draw the Polish flag", again and again
_NEW_ASK = re.compile(r"\b(?:show|draw|display|put|write|give me|i (?:said|meant|asked(?: for)?|"
                      r"want(?:ed)?)|i'?d like|pokaż|narysuj|wyświetl|chodziło mi)\b", re.I)
# "show the time on the screen": the time now, written by this rule — "the time" is no
# thing to draw (_NOT_THING), and the LLM wrote "[show_text] 17:50" out loud instead
_SHOW_TIME = re.compile(
    r"\b(?:show|display|put|write|pokaż|wyświetl|napisz)\b.{0,25}?\b(?:the |current |exact |"
    r"right |a )*(?P<what>time|clock|date|godzin\w*|dat\w*)\b|"
    r"\b(?:the |current |exact )*(?P<what2>time|date)\b.{0,25}?\bon (?:the |your )?"
    r"(?:screen|display)\b", re.I)


def time_shown(said: str, now: time.struct_time | None = None) -> tuple[str, str] | None:
    """(what to write, what it is) for "show the time on the screen", or None — not for
    another place's time ("…in Tokyo": the world-time rule's)."""
    m = _SHOW_TIME.search(said)
    if not m or re.search(r"\b(?:in|w) [A-ZŁŚŻ]", said) or _TASK.search(said):
        return None
    now = now or time.localtime()
    what = (m.group("what") or m.group("what2")).lower()
    if what.startswith(("date", "dat")):
        return time.strftime("%-d %b", now), time.strftime("the date: %A %-d %B %Y", now)
    return time.strftime("%H:%M", now), time.strftime("the time now, %H:%M", now)


def rejects(said: str) -> str | None:
    """The thing a rejection right after an emoji is about ("that's not a table": table;
    "wrong one": what the emoji was drawn for), or None when it is no rejection."""
    if not (_REJECT.match(said) and shown_recently() and LAST_SHOWN[0] == "text"
            and is_emoji(LAST_TEXT[0])) or _NEW_ASK.search(said):
        return None
    m = _REJECTED_THING.search(said)
    thing_ = m.group("t").strip() if m else ""
    if not thing_ or _NOT_THING.match(thing_):
        thing_ = LAST_ABOUT[0].split(",")[0].strip() or "that"
    return re.sub(r"^(?:a|an|the)\s+", "", thing_, flags=re.I)


def without_rejected(request: str, wanted: str) -> str:
    """The picker's request with the emoji turned down for this thing excluded."""
    emoji, for_ = REJECTED
    if not emoji or not wanted or not (for_ in wanted.lower() or wanted.lower() in for_):
        return request
    return (f"{request} — not {emoji}, which was shown for it and turned down as wrong; "
            f"if no emoji is for it, reply none")


# the picker's text part with a romaji reading in brackets after the writing: "冬 (fuyu)"
_READING_TAIL = re.compile(r"^(?P<word>[^()\uff08\uff09]*[^\x00-\x7f][^()\uff08\uff09]*?)\s*"
                           r"[(\uff08](?P<tail>[A-Za-z][A-Za-z' -]{0,30})[)\uff09]$")


def pick(base_url: str, model: str, request: str, timeout: float = 5.0,
         conversation: str = "") -> tuple[str, str, str]:
    """(text to show, what it is, its colour — emoji only) from the fast LLM, or ("", "",
    "") when it could not — with the conversation, so "the kanji character" after
    "japanese for water" is 水."""
    # only while the writing is still up: an answer's caption since ("Coal") replaces it
    on_screen = (f"On the screen now: {LAST_TEXT[0]}\n" if LAST_TEXT[0] and LAST_SHOWN[0] == "text"
                 else "")
    asked = (f"Conversation so far:\n{conversation}\n\n{on_screen}Request: {request}"
             if conversation or on_screen else request)
    body = {"model": model, "max_tokens": 64, "temperature": 0,
            "messages": [{"role": "system", "content": PICK_PROMPT},
                         {"role": "user", "content": asked}]}
    req = urllib.request.Request(base_url.rstrip("/") + "/chat/completions",
                                 json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            reply = json.load(response)["choices"][0]["message"].get("content") or ""
    except (OSError, ValueError, KeyError, IndexError):
        return "", "", ""
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S).strip().strip("`\"'")
    reply = one_line(reply)
    text, _, rest = reply.partition("|")
    about, _, colour = rest.partition("|")
    text = text.strip().strip("\"'“”")
    about, colour = about.strip(), colour.strip()
    m = _READING_TAIL.match(text)
    if m:              # "冬 (fuyu)": the reading belongs to the second part — the whole was
        text = m.group("word").strip()    # drawn as one small line, with no kana
        if m.group("tail").lower() not in about.lower():
            about = (about + ", " if about else "") + f"read {m.group('tail')}"
    from mowca import flags

    if text.lower().startswith("flag:"):     # "flag:gb-sct": the emoji built here — the
        text = flags.emoji_of(text[5:])      # LLM wrote Wales's hidden tags for Scotland
    if text.lower() in ("none", "no emoji") or "<" in text or ">" in text \
            or (is_flag(text) and not flags.have(text)) \
            or (request.endswith(THING_HINT) and not is_emoji(text)):
        return "", NO_PICTURE, ""        # no emoji for it ("<emoji>" was drawn for Mario)
    if text in ("?", "") or len(text) > MAX_CHARS:
        return "", "", ""
    if is_emoji(text) and not colour and "," in about:   # "the emoji for a dog, brown"
        from mowca.colours import find_name

        tail = about.rsplit(",", 1)[1].strip()
        if find_name(tail) is not None:
            about, colour = about.rsplit(",", 1)[0].strip(), tail
    return text, about, colour if is_emoji(text) and not is_flag(text) else ""


def one_line(reply: str) -> str:
    """Several asked for, one line each ("男 | the kanji for man⏎女 | …"): one line, "男 女
    子 | …; …" — only the first was drawn, and the LLM said all three were."""
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    if len(lines) < 2 or not all("|" in line for line in lines):
        return reply
    parts = [[p.strip().strip("\"'“”") for p in line.split("|")] for line in lines]
    return " ".join(p[0] for p in parts) + " | " + "; ".join(p[1] for p in parts if p[1])


def is_flag(text: str) -> bool:
    """A flag emoji (🇮🇪: two regional-indicator letters, or 🏴 tag sequences): Unifont
    draws them as boxed letters — flags.py has them as pictures."""
    return any(0x1F1E6 <= ord(c) <= 0x1F1FF or 0xE0020 <= ord(c) <= 0xE007F for c in text)


def is_emoji(text: str) -> bool:
    """Pictures, not writing: emoji and pictographs (a colour suits them)."""
    return any(0x1F000 <= ord(c) <= 0x1FAFF or 0x2600 <= ord(c) <= 0x27BF for c in text)


def tint(colour: str) -> tuple[int, int, int] | None:
    """The colour named for an emoji, from colours.py's names; None: the usual white."""
    from mowca.colours import find_name, find_polish

    found = (find_name(colour) or find_polish(colour)) if colour else None   # "szary"
    if found is None:
        return None
    r, g, b = found.rgb
    if max(r, g, b) < 60:          # black or near: invisible on the panel — lift it
        return None
    return found.rgb


def recent_talk(messages: list[dict], turns: int = 3) -> str:
    """The last few exchanges as plain lines, without time stamps or notes."""
    from mowca.clock import unstamp

    lines = []
    for m in messages[-2 * turns - 1:-1]:
        content = m.get("content")
        if m.get("role") in ("user", "assistant") and isinstance(content, str):
            said = unstamp(content).split("\n[")[0].strip()
            if said and not said.startswith("["):
                lines.append(f"{'Person' if m['role'] == 'user' else 'Mowca'}: {said}")
    return "\n".join(lines)


# ------------------------------------------------------------------- drawing ----

@lru_cache(maxsize=32)
def _font(path: str, size: int):
    from PIL import ImageFont
    return ImageFont.truetype(path, size)


@lru_cache(maxsize=4096)
def _bitmap(path: str, ch: str) -> bytes:
    from PIL import Image, ImageDraw
    image = Image.new("L", (24, 24))
    ImageDraw.Draw(image).text((2, 2), ch, fill=255, font=_font(path, 16))
    return image.tobytes()


def _has(path: str, ch: str) -> bool:
    """Does the font draw this character (not nothing, not its 'missing' box)?"""
    if ch.isspace():
        return True
    drawn = _bitmap(path, ch)
    return any(drawn) and drawn != _bitmap(path, "\U0010fffd")


def font_for(text: str) -> tuple[str, tuple[int, ...]] | None:
    """The first installed font that has every character of the text."""
    for path, sizes in FONTS:
        if Path(path).exists() and all(_has(path, ch) for ch in text):
            return path, sizes
    return None


def _ink(path: str, size: int, text: str) -> list[list[bool]]:
    """The text's pixels at a size, cropped to its ink: rows of on/off."""
    from PIL import Image, ImageDraw

    font = _font(path, size)
    left, top, right, bottom = font.getbbox(text)
    w, h = right - left, bottom - top
    image = Image.new("L", (max(w, 1), max(h, 1)))
    ImageDraw.Draw(image).text((-left, -top), text, fill=255, font=font)
    data = image.tobytes()
    return [[data[y * w + x] >= 128 for x in range(w)] for y in range(h)]


def _stretch(rows: list[list[bool]], height: int) -> list[list[bool]]:
    """Each row doubled, but for the few that keep the result within `height`: those
    that change least (a row like its neighbour loses nothing when not doubled)."""
    extra = height - len(rows)                       # rows that may be doubled
    if extra >= len(rows):
        return [r for r in rows for _ in (0, 1)]
    def change(i: int) -> int:                        # how different from its neighbours
        return sum(a != b for j in (i - 1, i + 1) if 0 <= j < len(rows)
                   for a, b in zip(rows[i], rows[j], strict=True))
    single = set(sorted(range(len(rows)), key=change)[:len(rows) - extra])
    return [r for i, r in enumerate(rows) for _ in ((0,) if i in single else (0, 1))]


def _pixel_font(path: str, text: str) -> list[tuple[int, int]] | None:
    """Unifont is drawn on a 16x16 grid: at 16 and doubled it stays crisp. A kanji fills
    the cell, so doubled it is 32 tall, two more than the screen: doubled across, and
    all but the two least-changing rows doubled down — 32x30, every stroke kept."""
    rows = _ink(path, 16, text)
    h, w = len(rows), len(rows[0]) if rows else 0
    if w > WIDTH and len(text) > 1:
        return _two_lines(path, text)
    if not w or w > WIDTH or h > HEIGHT:
        return None
    sx = 2 if 2 * w <= WIDTH else 1
    if sx == 1 and h > HEIGHT:
        return None
    tall = _stretch(rows, HEIGHT) if sx == 2 else rows
    tall = [[v for v in r for _ in range(sx)] for r in tall]
    x0, y0 = (WIDTH - len(tall[0])) // 2, (HEIGHT - len(tall)) // 2
    return [(x0 + x, y0 + y) for y, r in enumerate(tall) for x, v in enumerate(r) if v]


def _squeeze(rows: list[list[bool]], height: int) -> list[list[bool]]:
    """Down to `height` rows, dropping those most like their neighbours."""
    while len(rows) > height:
        drop = min(range(len(rows)), key=lambda i, rows=rows: sum(
            a != b for j in (i - 1, i + 1) if 0 <= j < len(rows)
            for a, b in zip(rows[i], rows[j], strict=True)))
        rows = rows[:drop] + rows[drop + 1:]
    return rows


def _two_lines(path: str, text: str) -> list[tuple[int, int]] | None:
    """Too wide for one line at 16 px — "ありがとう" is 80 px (said "no font"):
    two lines of up to four, each squeezed to 15 rows if need be."""
    half = (len(text) + 1) // 2
    lines = [_ink(path, 16, part) for part in (text[:half].strip(), text[half:].strip())]
    if any(not r or not r[0] or len(r[0]) > WIDTH for r in lines):
        return None
    gap = 0
    if sum(len(r) for r in lines) > HEIGHT:
        lines = [_squeeze(r, HEIGHT // 2) for r in lines]
    elif sum(len(r) for r in lines) < HEIGHT:
        gap = 1
    total = sum(len(r) for r in lines) + gap
    y = (HEIGHT - total) // 2
    pixels = []
    for r in lines:
        x0 = (WIDTH - len(r[0])) // 2
        pixels += [(x0 + x, y + dy) for dy, row in enumerate(r) for x, v in enumerate(row) if v]
        y += len(r) + gap
    return pixels


class Alternating:
    """Writing that changes with time: steps of (pixels, seconds) shown in turn, round and
    round, for `total_s` — a kanji full size for 4 s, then its reading in kana for 2 s
    (the screen is too small for both at once). Carries the pixels of
    its first step where a plain list is expected (len, iteration)."""

    def __init__(self, steps: list[tuple[list[tuple[int, int]], float]], total_s: float):
        self.steps = [(px, max(0.1, float(secs))) for px, secs in steps if px]
        self.total_s = total_s
        self.period = sum(secs for _, secs in self.steps)

    def at(self, elapsed: float) -> list[tuple[int, int]]:
        if not self.steps:
            return []
        t = elapsed % self.period
        for px, secs in self.steps:
            if t < secs:
                return px
            t -= secs
        return self.steps[-1][0]

    def __iter__(self):
        return iter(self.steps[0][0] if self.steps else [])

    def __len__(self) -> int:
        return len(self.steps[0][0]) if self.steps else 0

    def __bool__(self) -> bool:
        return bool(self.steps)


class Scrolling:
    """Writing wider than the screen, drawn as one strip at 16 px and run across from
    right to left at `px_s` pixels a second, `passes` times — an example sentence in
    Japanese. Like Alternating: at(elapsed) and total_s for the
    Painter; the first screenful where a plain list is expected."""

    def __init__(self, columns: list[list[int]], px_s: float, passes: int, top: int):
        self.columns, self.px_s, self.passes, self.top = columns, px_s, passes, top
        self.width = len(columns)
        self.period = (self.width + WIDTH) / px_s          # one pass: in from the right,
        self.total_s = self.period * passes                 # out to the left

    def at(self, elapsed: float) -> list[tuple[int, int]]:
        # how far in from the right edge; rounded, so a frame drawn a few ms late or
        # early still lands on its own pixel (int() made jitter skip or repeat one)
        shift = round((elapsed % self.period) * self.px_s)
        out = []
        for x in range(WIDTH):
            col = x - WIDTH + shift
            if 0 <= col < self.width:
                out.extend((x, self.top + y) for y in self.columns[col])
        return out

    def __iter__(self):
        return iter(self.at(WIDTH / self.px_s))

    def __len__(self) -> int:
        return sum(len(c) for c in self.columns)

    def __bool__(self) -> bool:
        return self.width > 0


def render_scrolling(text: str, px_s: float = 20.0, passes: int = 3) -> Scrolling | None:
    """The text as a strip at 16 px (Unifont for Japanese, else the first font that has
    it), to scroll across; None when no font has it."""
    found = font_for(text)
    if found is None:
        return None
    rows = _ink(found[0], 16, text)
    if not rows or not rows[0]:
        return None
    if len(rows) > HEIGHT:
        rows = _squeeze(rows, HEIGHT)
    columns = [[y for y, row in enumerate(rows) if row[x]] for x in range(len(rows[0]))]
    return Scrolling(columns, px_s, passes, (HEIGHT - len(rows)) // 2)


def render_with_reading(text: str, reading: str) -> list[tuple[int, int]] | None:
    """A word with its reading beneath, both in Unifont at 16 px — 鯨 over くじら (asked
    the reading in kana on the screen, not romaji): the reading squeezed to
    the rows left under the word. None when either is missing from the font or too wide,
    so the caller falls back to the word alone."""
    found = font_for(text + reading)
    if found is None or "unifont" not in found[0] or not reading:
        return None
    path = found[0]
    top, low = _ink(path, 16, text), _ink(path, 16, reading)
    if not top or not top[0] or not low or not low[0] or len(top[0]) > WIDTH \
            or len(low[0]) > WIDTH or len(top) > HEIGHT - 8:
        return None
    gap = 1
    room = HEIGHT - len(top) - gap
    if len(low) > room:
        low = _squeeze(low, room)
    y = (HEIGHT - len(top) - gap - len(low)) // 2
    pixels = []
    for rows in (top, low):
        x0 = (WIDTH - len(rows[0])) // 2
        pixels += [(x0 + x, y + dy) for dy, row in enumerate(rows) for x, v in enumerate(row)
                   if v]
        y += len(rows) + gap
    return pixels


def render(text: str) -> list[tuple[int, int]] | None:
    """The lit pixels of the text, centred in 64x30, as large as fits; None if no font
    has it or it does not fit even small."""
    from PIL import Image, ImageDraw

    found = font_for(text)
    if found is None:
        return None
    path, sizes = found
    if "unifont" in path:
        return _pixel_font(path, text)
    for size in sizes:
        font = _font(path, size)
        left, top, right, bottom = font.getbbox(text)
        w, h = right - left, bottom - top
        if w <= WIDTH and h <= HEIGHT:
            image = Image.new("L", (WIDTH, HEIGHT))
            ImageDraw.Draw(image).text(((WIDTH - w) // 2 - left, (HEIGHT - h) // 2 - top),
                                       text, fill=255, font=font)
            data = image.tobytes()
            return [(i % WIDTH, i // WIDTH) for i, v in enumerate(data) if v >= 128]
    return None


def note(text: str, about: str, drawn: bool, quiz: bool = False) -> str:
    if not drawn and font_for(text) is not None:
        return (f"[Showing on the screen now: nothing — \"{text}\" is too long for the "
                f"screen (64 by 30 dots). Begin by saying it's too long to show"
                + (f", then that it is {about}" if about else "") + ".]")
    if not drawn:
        return (f"[Showing on the screen now: nothing — \"{text}\" cannot be drawn: no font "
                f"on the Pi has those characters (for Japanese, Chinese and Korean, Alex can "
                f"install fonts-unifont). Begin by saying you can't show it on your screen "
                f"yet"
                + (f", then that it is {about}" if about else "") + ".]")
    if quiz:
        return (f"[Showing on the screen now: \"{text}\"" + (f" — {about}" if about else "")
                + ". It is a quiz: ask, in one short sentence, what it means — never say its "
                "meaning or reading before they answer; then say whether they were right, "
                "with the meaning and reading.]")
    return (f"[Showing on the screen now: \"{text}\"" + (f" — {about}" if about else "")
            + ". Tell them, in one short sentence and not the same way every time, that it "
            "is up and what it is — exactly as given here, nothing else about it (\"Here it "
            "is.\", \"There you go — an angry face.\", \"OK, showing it now.\"); do not spell "
            "it out.]")


NO_PICTURE = "no picture"
THING_HINT = "(a thing to show: its emoji)"


def no_picture_note(what: str) -> str:
    return (f"[Showing on the screen now: nothing — there is no picture of {what} that Mowca "
            f"can draw. Say, in one short sentence, that you don't know how to draw "
            f"{what}; never say something is on the screen.]")


UNSURE_NOTE = ("[Showing on the screen now: nothing — it was not clear which character or word "
               "to show. Ask which one they mean, in one short sentence; never say something "
               "is on the screen.]")


class Writer:
    """Shows text on the display; for the rule and the tool."""

    def __init__(self, show, llm: dict | None = None, log=None, dress=None):
        self._show, self.llm, self._log = show, llm, log or (lambda m: None)
        # text → pixels of its own, or None: japanese.dress gives a word the kanji and
        # its kana in turn, whichever way it is asked for — the rule, the tool, or the
        # dictionary's own note ("show me the second option for Europe" came through the
        # tool and 欧州 stood alone)
        self.dress = dress

    def put(self, text: str, about: str = "", colour: str = "", quiz: bool = False,
            pixels: list[tuple[int, int]] | None = None) -> str:
        """Draw `text` (its own rendering, or `pixels` drawn already — a word with its
        reading beneath, a kanji's parts side by side) and say so in a note."""
        import time

        from mowca import flags

        if is_flag(text):                         # a picture of its own, in its colours
            pixels = flags.pixels(text)
            if pixels is not None:
                self._show(text, pixels, None)
                SHOWN_AT[0], LAST_SHOWN[0], LAST_TEXT[0] = time.monotonic(), "text", text
                LAST_ABOUT[0] = about
            self._log(f"glyphs: {text!r} ({flags.code_of(text)}) "
                      f"{'drawn' if pixels else 'no flag kept for it'}"
                      + (f" — {about}" if about else ""))
            return note(text, about, pixels is not None) if pixels else \
                no_picture_note(about or "that flag")
        if pixels is None and self.dress is not None:
            pixels = self.dress(text)             # a word: its kanji and kana in turn
        pixels = render(text) if pixels is None else pixels      # a list, or Alternating
        if pixels is None and is_emoji(text):
            # a joined emoji ("🐈‍⬛", cat + black) has no glyph: its first picture does
            text = re.split("[\u200d\ufe0f\U0001f3fb-\U0001f3ff]", text)[0] or text
            pixels = render(text)
        rgb = tint(colour) if is_emoji(text) else None
        if pixels is not None:
            self._show(text, pixels, rgb)
            SHOWN_AT[0], LAST_SHOWN[0], LAST_TEXT[0] = time.monotonic(), "text", text
            LAST_ABOUT[0] = about
        self._log(f"glyphs: {text!r} {'drawn' if pixels is not None else 'no font for it'}"
                  + (f" in {colour}" if rgb else "") + (f" — {about}" if about else ""))
        return note(text, about, pixels is not None, quiz)


def tool(writer: Writer):
    from mowca.tools import Tool

    def run(text: str, about: str = "", colour: str = "", quiz: bool = False) -> str:
        import time

        text = text.strip()
        if not text or len(text) > MAX_CHARS:
            return f"too long for the screen (at most {MAX_CHARS} characters); say so"
        if text == LAST_TEXT[0] and time.monotonic() - SHOWN_AT[0] < 10:
            return note(text, about, True, quiz)[1:-1]     # the rule drew it just now
        return writer.put(text, about, colour, quiz)[1:-1]

    return Tool("show_text", "Show a character, word or symbol on Mowca's LED screen, drawn "
                "large: the exact characters, in their own script (水 for the Japanese "
                "water, π, cześć); several at once with spaces between (男 女 子). Not for "
                "colours (show_colour) and not for answers. Asked for a random one, or to be "
                "tested or quizzed: choose one yourself and set quiz.",
                {"text": {"type": "string", "description": f"at most {MAX_CHARS} characters"},
                 "about": {"type": "string", "description": "what it is, e.g. 'the kanji "
                                                            "for water, read mizu'"},
                 "colour": {"type": "string", "description": "for an emoji only: the colour "
                                                             "name that suits the thing"},
                 "quiz": {"type": "boolean", "description": "true when the person is to "
                                                            "guess what it means"}},
                ["text"], run)


try:
    from mowca.inject import ContextInjector

    class GlyphInjector(ContextInjector):
        """ "Show me the Japanese character for water": 水 on the screen."""

        marks = ("[Showing on the screen now", "[The person's")
        varied = True

        def __init__(self, writer: Writer, check=None):
            super().__init__()
            self._writer = writer
            self._check = check          # japanese.Desk.check_pick: the dictionary's word

        async def _checked(self, said: str, shown: str, about: str) -> tuple[str, str]:
            """The fast LLM's pick against the dictionary, when there is one."""
            if self._check is None or not shown or is_emoji(shown) or is_flag(shown):
                return shown, about
            fixed = await asyncio.to_thread(self._check, said, shown, about)
            return fixed if fixed else (shown, about)

        async def note(self, text: str, messages: list[dict]) -> str | None:
            import asyncio

            from mowca.clock import unstamp

            said = unstamp(messages[-1]["content"]).split("\n")[0]
            before = next((unstamp(m["content"]).split("\n")[0] for m in reversed(messages[:-1])
                           if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
            replied = next((m["content"] for m in reversed(messages[:-1])
                            if m.get("role") == "assistant" and isinstance(m.get("content"), str)),
                           "")
            # the newest piece first (colours.py's way), then the pieces joined: "Now an
            # icon of..." / "Trousers." got "no emoji for trousers" from the LLM, the rule
            # having read "Trousers." alone
            joined = unstamp(text).split("\n")[0]
            if joined != said and not asks(said, before, shown_recently()) \
                    and asks(joined, before, shown_recently()):
                said = joined
            when = time_shown(said)
            if when:                                  # "show the time on the screen"
                self._writer._log(f"glyphs: {when[1]}")
                return await asyncio.to_thread(self._writer.put, when[0], when[1], "")
            rejected = rejects(said)
            if rejected:
                REJECTED[:] = [LAST_TEXT[0], rejected.lower()]
                self._writer._log(f"glyphs: {LAST_TEXT[0]!r} turned down for {rejected!r}")
            elif not asks(said, before, shown_recently()) and not (
                    _SHOW_IT.match(said) and names_writing(replied)):
                this = about_this(said)
                if this:
                    self._writer._log(f"glyphs: about what is on the screen — {LAST_TEXT[0]}")
                return this
            shown, about = (None, "") if rejected else (as_said(said), "")
            if shown is None:
                llm = self._writer.llm
                if not llm:
                    return None
                # a thing, not writing ("pokaż mi kota"): said so, or the kanji came back
                wanted = rejected or another(said) or (
                    thing(said) if not _WRITING.search(said) else None)
                if not wanted and _PICTURE.search(said):
                    wanted = re.sub(r"^(?:\W|\b(?:show(?: me)?|draw|the|an?|for|of|dla)\b)+",
                                    "",
                                    _PICTURE.sub("", said), flags=re.I).strip(" ?.!") or said
                # a flag goes without the hint: with it, the LLM answered "<emoji>" or
                # "none" for the Scottish and Welsh flags instead of flag:gb-sct
                request = (f"the emoji for {wanted} {THING_HINT}" if rejected else
                           f"{said} {THING_HINT}" if wanted and not _FLAG.search(said) else said)
                request = without_rejected(request, wanted or "")
                shown, about, colour = await asyncio.to_thread(
                    pick, llm["base_url"], llm["model"], request, 5.0, recent_talk(messages))
                if shown and shown == REJECTED[0] and request != said:
                    shown, about = "", NO_PICTURE         # the same one again: there is none
                if not shown and about == NO_PICTURE:
                    self._writer._log(f"glyphs: no picture of {wanted or said!r}")
                    return no_picture_note(wanted or "that")
                if not shown:
                    return UNSURE_NOTE        # it had stepped aside, and the LLM said "shown"
                shown, about = await self._checked(said, shown, about)
            else:
                colour = ""
            return await asyncio.to_thread(self._writer.put, shown, about, colour)
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    GlyphInjector = None  # type: ignore[assignment,misc]


# the LLM saying it put something on the screen: "I've shown the letter A on the screen"
CLAIM = re.compile(
    r"\b(?:i'?ve|i have|i'?ll|i will|here'?s|here is|now|it'?s|that'?s)\b[^.!?]{0,50}?\b"
    r"(?:shown|showing|show|displayed|displaying|put|drawn|drawing|written|lit)\b[^.!?]{0,60}?"
    r"\b(?:screen|display|matrix)\b|\b(?:is|are) (?:now )?(?:on|showing on|up on) (?:the |my )?"
    r"(?:screen|display)\b|\bon (?:the|my) screen now\b"
    r"|\b(?:here'?s|here is|there'?s)\b[^.!?]{0,60}?\bon (?:the |my )?(?:screen|display)\b"
    r"|\b(?:screen|display|matrix) (?:now )?(?:shows|is showing|displays|is displaying|has)\b",
    re.I)


def claims_shown(reply: str) -> bool:
    return bool(CLAIM.search(reply))


try:
    import asyncio
    import time as _time

    from pipecat.frames.frames import (
        Frame,
        LLMFullResponseEndFrame,
        LLMFullResponseStartFrame,
        LLMTextFrame,
    )
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class ScreenKeeper(FrameProcessor):
        """After the LLM: a reply saying something is on the screen when nothing was put
        there this turn — "I've shown the letter A on the screen", with no rule and no
        tool behind it — is made true: what the person asked for is shown,
        a colour or writing, belatedly but not falsely."""

        def __init__(self, context, writer: Writer, palette, log=None) -> None:
            super().__init__()
            self._context, self._writer, self._palette = context, writer, palette
            self._log = log or (lambda m: None)
            self._text, self._started = "", 0.0
            self._tasks: set[asyncio.Task] = set()

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if direction == FrameDirection.DOWNSTREAM:
                if isinstance(frame, LLMFullResponseStartFrame):
                    self._text, self._started = "", _time.monotonic()
                elif isinstance(frame, LLMTextFrame):
                    self._text += frame.text
                elif isinstance(frame, LLMFullResponseEndFrame) and self._text:
                    reply, self._text = self._text, ""
                    # a rule or a tool shows within a second or two before the reply
                    if claims_shown(reply) and SHOWN_AT[0] < self._started - 3.0:
                        task = asyncio.create_task(self._keep(reply))
                        self._tasks.add(task)
                        task.add_done_callback(self._tasks.discard)
            await self.push_frame(frame, direction)

        async def _keep(self, reply: str) -> None:
            from mowca import colours
            from mowca.clock import said_by_person, unstamp

            messages = self._context.get_messages()
            said = next((unstamp(m["content"]).split("\n")[0] for m in reversed(messages)
                         if m.get("role") == "user" and isinstance(m.get("content"), str)
                         and said_by_person(m["content"])), "")
            colour = (self._palette.request(said) or colours.parse(said)) \
                if self._palette is not None and not asks(said, recent=True) else None
            if colour is not None:
                self._palette.put(colour)
                self._log(f"glyphs: kept the claim with a colour — {reply[:80]!r}")
                return
            llm = self._writer.llm
            if not llm:
                return
            shown, about, colour = await asyncio.to_thread(
                pick, llm["base_url"], llm["model"], said, 5.0, recent_talk(
                    [*messages, {"role": "assistant", "content": reply}]))
            if shown:
                await asyncio.to_thread(self._writer.put, shown, about, colour)
                self._log(f"glyphs: kept the claim — {reply[:80]!r}")
            else:
                self._log(f"glyphs: the reply claims something is on the screen, nothing "
                          f"to show — {reply[:80]!r}")
except ModuleNotFoundError:  # pragma: no cover
    ScreenKeeper = None  # type: ignore[assignment,misc]
