"""Units in words, for the voice: what the screen and the log keep as "171 GB", "60 km/h".

Chatterbox reads the letters of a unit as best it can: "GB" came out "G-bay", "km/h"
"km slash h" (Alex). So, on the way to an English voice (a text transformer,
like the sounds' filter), a number's unit is spelt out — "171 gigabytes", "60 kilometres
an hour", "1 gigabyte" — and a few symbols are said in words wherever they stand. Only
after a number for the short ones ("5 m", "20 s"), so "M8", "the A road" and "7:55 am"
stay as they are. The LLM's text is not changed: only what the voice is given.

Long numbers are said in words too: "39916800" (11!) came out as a string of odd
syllables, and "39,916,800" not much better (Alex). Five digits or more,
or any number written with thousands commas, becomes "thirty-nine million, nine
hundred and sixteen thousand, eight hundred"; past the quadrillions only the first
figures are said ("about 2.4 quintillion"). Years and other short numbers are left be.
"""

from __future__ import annotations

import re

# unit: (one, many) — case matters ("MB" megabytes, "mb" not a thing said)
UNITS: dict[str, tuple[str, str]] = {
    "km/h": ("kilometre an hour", "kilometres an hour"),
    "kph": ("kilometre an hour", "kilometres an hour"),
    "mph": ("mile an hour", "miles an hour"),
    "m/s": ("metre a second", "metres a second"),
    "km": ("kilometre", "kilometres"),
    "cm": ("centimetre", "centimetres"),
    "mm": ("millimetre", "millimetres"),
    "m": ("metre", "metres"),
    "kg": ("kilogram", "kilograms"),
    "g": ("gram", "grams"),
    "TB": ("terabyte", "terabytes"),
    "GB": ("gigabyte", "gigabytes"),
    "MB": ("megabyte", "megabytes"),
    "KB": ("kilobyte", "kilobytes"),
    "kB": ("kilobyte", "kilobytes"),
    "GHz": ("gigahertz", "gigahertz"),
    "MHz": ("megahertz", "megahertz"),
    "kHz": ("kilohertz", "kilohertz"),
    "Hz": ("hertz", "hertz"),
    "kWh": ("kilowatt-hour", "kilowatt-hours"),
    "Wh": ("watt-hour", "watt-hours"),
    "kW": ("kilowatt", "kilowatts"),
    "W": ("watt", "watts"),
    "mAh": ("milliamp-hour", "milliamp-hours"),
    "Ah": ("amp-hour", "amp-hours"),
    "mA": ("milliamp", "milliamps"),
    "A": ("amp", "amps"),
    "V": ("volt", "volts"),
    "ms": ("millisecond", "milliseconds"),
    "s": ("second", "seconds"),
    "min": ("minute", "minutes"),
    "°C": ("degree", "degrees"),
    "°F": ("degree Fahrenheit", "degrees Fahrenheit"),
}
# longest first, so "km/h" is not read as "km" and "/h"
_UNIT = "|".join(re.escape(u) for u in sorted(UNITS, key=len, reverse=True))
_NUMBER = r"(?P<n>(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?)"
_AFTER = re.compile(_NUMBER + r"(?P<gap>\s?)(?P<u>" + _UNIT + r")(?![\w/])")
# needing a space before them ("20 s", "5 m"): no "1990s"; "A" and "V" also after a digit
_SPACED = frozenset({"s", "m", "g", "A"})
# said in words wherever they stand
_SYMBOLS = ((re.compile(r"\bkm/h\b"), "kilometres an hour"),
            (re.compile(r"(?<=\d)\s?°(?![CF])"), " degrees"))


def _one(n: str) -> bool:
    return re.fullmatch(r"0*1(?:\.0+)?", n.replace(",", "")) is not None


_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
         "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
         "eighteen", "nineteen"]
_TENS = ["_", "_", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SCALES = ("", "thousand", "million", "billion", "trillion", "quadrillion", "quintillion",
           "sextillion", "septillion", "octillion", "nonillion", "decillion")
WORDS_UP_TO = 10 ** 18          # said in full below this; above, the first figures only
_MONEY = {"€": ("euro", "euro"), "£": ("pound", "pounds"), "$": ("dollar", "dollars")}
# five digits or more, or thousands commas; not inside a word, a version or an address
_LONG = re.compile(r"(?P<cur>[€£$])?(?<![\w.,])(?P<n>[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{4,})"
                   r"(?P<frac>\.\d+)?(?!\w|,\d|\.\d)")


def _hundreds(n: int) -> str:
    hundred, rest = divmod(n, 100)
    words = [f"{_ONES[hundred]} hundred"] if hundred else []
    if rest:
        if hundred:
            words.append("and")
        if rest < 20:
            words.append(_ONES[rest])
        else:
            tens, one = divmod(rest, 10)
            words.append(_TENS[tens] + (f"-{_ONES[one]}" if one else ""))
    return " ".join(words)


def number_words(n: int) -> str:
    """12345 -> "twelve thousand, three hundred and forty-five" (British, with "and")."""
    if n == 0:
        return "zero"
    if n >= WORDS_UP_TO:
        digits = len(str(n))
        scale = min((digits - 1) // 3, len(_SCALES) - 1)
        if scale == len(_SCALES) - 1 and digits > 3 * scale + 3:
            mantissa = f"{n / 10 ** (digits - 1):.1f}".rstrip("0").rstrip(".")
            return f"about {mantissa} times ten to the power of {digits - 1}"
        lead = f"{n / 10 ** (3 * scale):.1f}".rstrip("0").rstrip(".")
        return f"about {lead} {_SCALES[scale]}"
    groups = []
    scale = 0
    while n:
        n, group = divmod(n, 1000)
        if group:
            groups.append(_hundreds(group) + (f" {_SCALES[scale]}" if scale else ""))
        scale += 1
    groups.reverse()
    if len(groups) > 1 and " " not in groups[-1] and groups[-1] in _ONES + _TENS:
        return ", ".join(groups[:-1]) + " and " + groups[-1]   # "...thousand and five"
    return ", ".join(groups)


def say_numbers(text: str) -> str:
    """"11! is 39916800" -> "11! is thirty-nine million, nine hundred and sixteen
    thousand, eight hundred"; "€1,250,000" -> "one million, two hundred and fifty
    thousand euro". Numbers under 10,000 written without commas stay digits."""
    def words(m: re.Match) -> str:
        n = int(m.group("n").replace(",", ""))
        said = number_words(n)
        frac = m.group("frac")
        if frac and n < WORDS_UP_TO:
            said += " point " + " ".join(_ONES[int(d)] for d in frac[1:])
        cur = m.group("cur")
        if cur:
            one, many = _MONEY[cur]
            said += " " + (one if n == 1 and not frac else many)
        return said

    return _LONG.sub(words, text)


# Names the voice reads as one odd word: "macbox" came out "fleythearth" (Alex).
# Said as the words they are made of; the screen and the log keep the name.
SAY_AS = {"macbox": "Mac box"}
_SAY_AS = re.compile(r"\b(?:" + "|".join(map(re.escape, SAY_AS)) + r")\b", re.I)


def say_names(text: str) -> str:
    """"macbox's GPU" -> "Mac box's GPU"."""
    return _SAY_AS.sub(lambda m: SAY_AS[m.group(0).lower()], text)


def say_units(text: str) -> str:
    """"171 GB free, 60 km/h" -> "171 gigabytes free, 60 kilometres an hour"."""
    def unit(m: re.Match) -> str:
        u = m.group("u")
        if u in _SPACED and not m.group("gap"):
            return m.group(0)
        one, many = UNITS[u]
        return f"{m.group('n')} {one if _one(m.group('n')) else many}"

    text = _AFTER.sub(unit, text)
    for pattern, words in _SYMBOLS:
        text = pattern.sub(words, text)
    return text


def for_voice():
    """say_names(), say_units() and say_numbers() as a text transformer for a TTS service
    (add_text_transformer)."""
    async def transform(text: str, aggregation_type) -> str:
        return say_numbers(say_units(say_names(text)))
    return transform
