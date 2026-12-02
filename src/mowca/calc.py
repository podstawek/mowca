"""Exact calculations: arithmetic, units, world time, dates.

LLMs do sums and date maths by predicting tokens and get them wrong (measured:
"10 hours until 10 PM" at 10:15; even Qwen3-30B-A3B once said "6 h 45 min").
So Mowca computes them exactly and the LLM only phrases the result:

- CalcInjector (rules): a message that clearly asks for a calculation gets
  `[Calculated exactly …: 17 × 23 = 391]` appended — or, when it clearly asks but
  cannot be parsed, a note to say so instead of guessing;
- the same functions are the LLM's calculation tools (mowca/tools.py), for
  phrasing the rules miss — and a message with numbers and units (or clock times
  and a span) that no rule worked out gets a note to call the tool first: left to
  itself the LLM does the sum in its head and ignores the instruction not to
  ("3 cups of flour, how many grams?" → 375 g, "3 litres and 3 kilograms
  in metric tons" → 0.003003 t, with the tools offered and never called);
- number bases: "255 in hex", "1010 binary in decimal", "0xFF to binary",
  "binary for 42" — the number in every base in the note, and on the screen in decimal,
  hex and binary when the three fit, else the one asked for (CalcInjector `show`);
- compound quantities: "3 stones and 7 ounces in kilograms", "6 foot 2 in cm",
  "five feet eleven in metric" (the second number's unit implied: inches after feet,
  pounds after stone) — half-converted before (the ounces alone, and
  Qwen added the stones itself: 19.9 kg for 19.25).

Everything is in-process: a safe `ast` evaluator (no eval), `datetime` +
`zoneinfo` (DST-correct), and `pint` for units with Irish defaults (imperial
pints and gallons, a 250 ml cup). English and Polish; Whisper usually writes
digits, and number words are converted too.
"""

from __future__ import annotations

import ast
import contextlib
import json
import math
import operator
import os
import re
import time
import zoneinfo
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

# ------------------------------------------------------------------ numbers ----

_EN_UNITS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
             "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
             "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
             "eighteen": 18, "nineteen": 19}
_EN_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
            "eighty": 80, "ninety": 90}
_PL_UNITS = {"zero": 0, "jeden": 1, "jedna": 1, "jedno": 1, "dwa": 2, "dwie": 2, "trzy": 3,
             "cztery": 4, "pięć": 5, "sześć": 6, "siedem": 7, "osiem": 8, "dziewięć": 9,
             "dziesięć": 10, "jedenaście": 11, "dwanaście": 12, "trzynaście": 13,
             "czternaście": 14, "piętnaście": 15, "szesnaście": 16, "siedemnaście": 17,
             "osiemnaście": 18, "dziewiętnaście": 19}
_PL_TENS = {"dwadzieścia": 20, "trzydzieści": 30, "czterdzieści": 40, "pięćdziesiąt": 50,
            "sześćdziesiąt": 60, "siedemdziesiąt": 70, "osiemdziesiąt": 80,
            "dziewięćdziesiąt": 90}
_PL_HUNDREDS = {"sto": 100, "dwieście": 200, "trzysta": 300, "czterysta": 400,
                "pięćset": 500, "sześćset": 600, "siedemset": 700, "osiemset": 800,
                "dziewięćset": 900}
_SMALL = {**_EN_UNITS, **_EN_TENS, **_PL_UNITS, **_PL_TENS}
_SCALES = {"hundred": 100, "thousand": 1000, "million": 1_000_000, "tysiąc": 1000,
           "tysiące": 1000, "tysięcy": 1000, "milion": 1_000_000, "miliony": 1_000_000,
           "milionów": 1_000_000}
_NUMBER_WORDS = set(_SMALL) | set(_SCALES) | set(_PL_HUNDREDS) | {"and", "point", "przecinek"}


def words_to_digits(text: str) -> str:
    """"twenty three" -> "23", "one hundred and five" -> "105", "three point five" ->
    "3.5", "dwadzieścia trzy" -> "23"; everything else is left alone."""
    # a number keeps its own dots and commas ("3.5", "1,250"); a word does not take the
    # comma after it ("six foot two, what's that" — "two," was no number word)
    tokens = re.findall(r"\d[\d.,/%-]*|[\w'/%-]+|[^\w\s]|\s+", text)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        low = tokens[i].lower()
        if low in _SMALL or low in _PL_HUNDREDS or (low in _SCALES and low != "and"):
            j, words = i, []
            while j < len(tokens):
                t = tokens[j].lower()
                if t.isspace():
                    j += 1
                    continue
                if t in _NUMBER_WORDS and not (t == "and" and not words):
                    words.append(t)
                    j += 1
                    continue
                if words and words[-1] in ("point", "przecinek") and t in _SMALL:
                    words.append(t)
                    j += 1
                    continue
                break
            while words and words[-1] in ("and", "point", "przecinek"):
                words.pop()
            value = _words_value(words)
            if value is not None:
                out.append(_plain(value))
                # keep the whitespace that followed the last consumed word
                k = i
                consumed = 0
                while k < len(tokens) and consumed < len(words):
                    if not tokens[k].isspace():
                        consumed += 1
                    k += 1
                i = k
                continue
        out.append(tokens[i])
        i += 1
    return "".join(out)


def _words_value(words: list[str]) -> float | None:
    if not words:
        return None
    if "point" in words or "przecinek" in words:
        k = words.index("point") if "point" in words else words.index("przecinek")
        whole = _words_value(words[:k]) or 0
        digits = "".join(str(_SMALL[w]) for w in words[k + 1:] if w in _SMALL and _SMALL[w] < 10)
        return float(f"{int(whole)}.{digits}") if digits else None
    total = current = 0
    for w in words:
        if w == "and":
            continue
        if w in _SMALL:
            current += _SMALL[w]
        elif w in _PL_HUNDREDS:
            current += _PL_HUNDREDS[w]
        elif w in _SCALES:
            scale = _SCALES[w]
            if scale == 100:
                current = (current or 1) * 100
            else:
                total += (current or 1) * scale
                current = 0
        else:
            return None
    return total + current


def _plain(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def speak_number(x: float) -> tuple[str, bool]:
    """(text, rounded?): integers as they are, else 4 significant figures."""
    x = round(x, 9) if isinstance(x, float) else x  # 67.99999999999999 is 68
    if isinstance(x, int) or (abs(x) < 1e15 and float(x).is_integer()):
        return str(int(x)), False
    text = f"{x:.4g}"
    if "e" in text:
        return f"{x:.4e}", True
    return text, float(text) != x


# --------------------------------------------------------------- arithmetic ----

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod}


class CalcError(ValueError):
    pass


def safe_eval(expr: str) -> float:
    """Numbers, + - * / ** %, parentheses and sqrt() only — never Python's eval."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise CalcError(f"not an expression: {expr!r}") from exc

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, int | float) \
                and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and (abs(b) > 100 or abs(a) > 1e6):
                raise CalcError("power too large")
            if isinstance(node.op, ast.Div | ast.Mod) and b == 0:
                raise CalcError("division by zero")
            result = _OPS[type(node.op)](a, b)
            if isinstance(result, complex) or abs(result) > 1e18:
                raise CalcError("result out of range")
            return result
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "sqrt" and len(node.args) == 1 and not node.keywords:
            v = ev(node.args[0])
            if v < 0:
                raise CalcError("square root of a negative number")
            return math.sqrt(v)
        raise CalcError("only numbers and + - × ÷ powers and square roots")

    return ev(tree)


# spoken operator -> expression piece (longest phrases first when compiled)
_OPERATOR_WORDS = {
    "plus": "+", "add": "+", "added to": "+", "dodać": "+", "dodac": "+",
    "minus": "-", "take away": "-", "subtract": "-", "less": "-", "odjąć": "-", "odjac": "-",
    "times": "*", "multiplied by": "*", "x": "*", "×": "*", "razy": "*",
    "pomnożone przez": "*", "pomnozone przez": "*",
    "divided by": "/", "over": "/", "÷": "/", "podzielone przez": "/", "przez": "/",
    "to the power of": "**", "to the power": "**", "do potęgi": "**", "^": "**",
    "percent of": "/100*", "% of": "/100*", "procent z": "/100*", "procent od": "/100*",
    "squared": "**2", "do kwadratu": "**2", "cubed": "**3", "do sześcianu": "**3",
    "square root of": "sqrt", "the square root of": "sqrt", "pierwiastek z": "sqrt",
    "pierwiastek kwadratowy z": "sqrt",
}
_OP_RE = re.compile("|".join(sorted((re.escape(k) for k in _OPERATOR_WORDS), key=len,
                                    reverse=True)))
_NUM = r"\d+(?:[.,]\d+)?"
# words that may stand around a spoken sum without making it something else
_FILLER = {"what", "what's", "whats", "is", "the", "how", "much", "calculate", "compute",
           "work", "out", "please", "equals", "equal", "exactly", "then", "hey", "mowca",
           "ok", "okay", "so", "and", "can", "you", "tell", "me", "for", "ile", "to", "jest",
           "wynosi", "będzie", "policz", "oblicz", "proszę", "a", "about", "result", "of",
           "answer", "mooftzah", "quickly", "now", "i", "wonder",
           # a word to the last answer first: "Cool. Can you tell me how much is 375 divided
           # by 11?" was no sum, and the LLM passed calculate() its own '34.09.'
           "cool", "great", "nice", "good", "right", "alright", "well", "thanks", "thank",
           "um", "uh", "also", "next", "fine"}
_ARITH_LEAD = re.compile(
    r"\b(what(?:'s| is)|how much is|calculate|compute|work out|ile to|ile jest|ile wynosi|"
    r"ile będzie|policz|oblicz)\b", re.I)


def spoken_expression(text: str) -> str | None:
    """"17 times 23 plus 5" -> "17*23+5"; None if it is not a clean expression."""
    text = words_to_digits(text.lower()).replace("−", "-")
    text = re.sub(r"(\d),(\d{3})\b", r"\1\2", text)          # 1,234 -> 1234
    text = re.sub(r"(\d),(\d)", r"\1.\2", text)                # 3,5 -> 3.5 (Polish)
    text = re.sub(r"(\d)\s*%(?!\s*of)", r"\1 percent", text)
    pieces, pos, have_op, first = [], 0, False, None
    for m in re.finditer(rf"{_NUM}|{_OP_RE.pattern}|[()+\-*/]|\bpercent\b|\bprocent\b", text):
        gap = text[pos:m.start()]
        pos = m.end()
        if pieces and re.search(r"[a-ząćęłńóśźż]{2,}", gap) \
                and gap.strip() not in ("the", "a", "and", "is", "i"):
            return None  # a word between two parts of the expression: not a clean sum
        tok = m.group(0)
        first = m.start() if first is None else first
        if re.fullmatch(_NUM, tok):
            pieces.append(tok)
        elif tok in ("percent", "procent"):
            pieces.append("/100")
            have_op = True
        elif tok in "()+-*/":
            pieces.append(tok)
            have_op = have_op or tok not in "()"
        else:
            op = _OPERATOR_WORDS[tok]
            pieces.append("sqrt(" if op == "sqrt" else op)
            if op == "sqrt":
                pieces.append("\x00")  # close after the next number
            have_op = True
    if not have_op or not any(re.fullmatch(_NUM, p) for p in pieces):
        return None
    before = re.findall(r"[a-ząćęłńóśźż']+", text[:first])
    after = re.findall(r"[a-ząćęłńóśźż']+", text[pos:])
    if any(w not in _FILLER for w in before + after):
        return None  # "a good 2-3 hour walk" is not a sum
    expr, open_sqrt = "", 0
    for p in pieces:
        if p == "\x00":
            open_sqrt += 1
            continue
        expr += p
        if open_sqrt and re.fullmatch(_NUM, p):
            expr += ")" * open_sqrt
            open_sqrt = 0
    return expr + ")" * open_sqrt


def _evaluated(expression: str) -> tuple[float, str]:
    raw = expression.strip().replace("×", "*").replace("÷", "/").replace("^", "**")
    try:
        return safe_eval(raw), raw
    except CalcError:
        expr = spoken_expression(expression)
        if expr is None:
            raise CalcError(f"cannot read {expression!r} as a calculation") from None
        return safe_eval(expr), expr


def evaluate(expression: str) -> float:
    """The value calculate() says, as a number (for follow-ups), 12 digits."""
    return float(f"{_evaluated(expression)[0]:.12g}")


def calculate(expression: str) -> str:
    """"17*23", "15% of 80", "square root of 2" -> "17 × 23 = 391"."""
    value, shown = _evaluated(expression)
    text, rounded = speak_number(value)
    pretty = (shown.replace("/100*", "% of ").replace("sqrt(", "√(")
              .replace("**", " ^ ").replace("*", " × ").replace("/", " ÷ ")
              .replace("+", " + ").replace("-", " - ").replace("  ", " "))
    return f"{pretty.strip()} = {'about ' if rounded else ''}{text}"


# -------------------------------------------------------------------- units ----

# spoken unit name -> pint unit (Irish defaults: imperial pint/gallon, 250 ml cup)
UNIT_WORDS = {
    "km": "kilometer", "kilometre": "kilometer", "kilometres": "kilometer",
    "kilometer": "kilometer", "kilometers": "kilometer", "kilometrów": "kilometer",
    "kilometry": "kilometer", "kilometr": "kilometer",
    "mile": "mile", "miles": "mile", "mil": "mile", "mile ": "mile",
    "m": "meter", "metre": "meter", "metres": "meter", "meter": "meter", "meters": "meter",
    "metrów": "meter", "metry": "meter", "metr": "meter",
    "cm": "centimeter", "centimetre": "centimeter", "centimetres": "centimeter",
    "centimeter": "centimeter", "centimeters": "centimeter", "centymetrów": "centimeter",
    "centymetry": "centimeter", "mm": "millimeter", "millimetres": "millimeter",
    "millimeters": "millimeter", "milimetrów": "millimeter",
    "foot": "foot", "feet": "foot", "ft": "foot", "stóp": "foot", "stopy": "foot",
    "inch": "inch", "inches": "inch", "cali": "inch", "cale": "inch",
    "yard": "yard", "yards": "yard", "jardów": "yard",
    "kg": "kilogram", "kilo": "kilogram", "kilos": "kilogram", "kilogram": "kilogram",
    "kilograms": "kilogram", "kilogramów": "kilogram", "kilogramy": "kilogram",
    "g": "gram", "gram": "gram", "grams": "gram", "gramów": "gram", "gramy": "gram",
    "pound": "pound", "pounds": "pound", "lb": "pound", "lbs": "pound", "funtów": "pound",
    "funty": "pound", "ounce": "ounce", "ounces": "ounce", "oz": "ounce", "uncji": "ounce",
    "stone": "stone", "stones": "stone", "st": "stone",
    "tonne": "metric_ton", "tonnes": "metric_ton", "metric ton": "metric_ton",
    "metric tons": "metric_ton", "metric tonne": "metric_ton", "metric tonnes": "metric_ton",
    "ton": "metric_ton", "tons": "metric_ton", "tona": "metric_ton", "tony": "metric_ton",
    "litre": "liter", "litres": "liter", "liter": "liter", "liters": "liter", "l": "liter",
    "litrów": "liter", "litry": "liter", "ml": "milliliter", "millilitre": "milliliter",
    "millilitres": "milliliter", "milliliter": "milliliter", "milliliters": "milliliter",
    "mililitrów": "milliliter",
    "pint": "imperial_pint", "pints": "imperial_pint", "pinta": "imperial_pint",
    "gallon": "imperial_gallon", "gallons": "imperial_gallon", "galonów": "imperial_gallon",
    "us pint": "pint", "us pints": "pint", "us gallon": "gallon", "us gallons": "gallon",
    "cup": "mcup", "cups": "mcup", "szklanka": "mcup", "szklanki": "mcup", "szklanek": "mcup",
    "us cup": "cup", "us cups": "cup", "tablespoon": "tablespoon", "tablespoons": "tablespoon",
    "teaspoon": "teaspoon", "teaspoons": "teaspoon",
    "celsius": "degC", "centigrade": "degC", "degrees celsius": "degC", "°c": "degC",
    "celsjusza": "degC", "stopni celsjusza": "degC",
    "fahrenheit": "degF", "degrees fahrenheit": "degF", "°f": "degF", "fahrenheita": "degF",
    "stopni fahrenheita": "degF", "kelvin": "kelvin", "kelvins": "kelvin",
    "km/h": "kilometer/hour", "kph": "kilometer/hour", "kilometres per hour":
    "kilometer/hour", "kilometers per hour": "kilometer/hour", "kilometrów na godzinę":
    "kilometer/hour", "mph": "mile/hour", "miles per hour": "mile/hour",
    "m/s": "meter/second", "metres per second": "meter/second", "knots": "knot",
    "knot": "knot", "węzłów": "knot",
    "kwh": "kilowatt_hour", "kilowatt hours": "kilowatt_hour", "kilowatt hour":
    "kilowatt_hour", "joules": "joule", "joule": "joule", "calories": "kilocalorie",
    "kcal": "kilocalorie", "kalorii": "kilocalorie",
    "acre": "acre", "acres": "acre", "akrów": "acre", "hectare": "hectare",
    "hectares": "hectare", "hektarów": "hectare", "hektary": "hectare",
    "second": "second", "seconds": "second", "sekund": "second", "sekundy": "second",
    "minute": "minute", "minutes": "minute", "minut": "minute", "minuty": "minute",
    "hour": "hour", "hours": "hour", "godzin": "hour", "godziny": "hour", "godzina": "hour",
    "day": "day", "days": "day", "dni": "day", "dzień": "day", "doba": "day", "dobie": "day",
    "week": "week", "weeks": "week", "tygodni": "week", "tygodniu": "week", "tydzień": "week",
    "year": "year", "years": "year", "lat": "year", "roku": "year", "rok": "year",
    "square metres": "meter**2", "square meters": "meter**2", "metrów kwadratowych":
    "meter**2", "m2": "meter**2", "square feet": "foot**2", "square foot": "foot**2",
}
_UNIT_RE = "|".join(sorted((re.escape(u) for u in UNIT_WORDS), key=len, reverse=True))
_TO = r"(?:in|to|into|as|in terms of|na|w)"
_TARGET = rf"(?:degrees\s+|stopni\s+)?(?P<b>{_UNIT_RE}|metric)"
_CONVERT = re.compile(
    rf"(?P<v>-?\d+(?:\.\d+)?|\ban?\b|\bone\b)\s*(?:degrees\s+|stopni\s+)?(?P<a>{_UNIT_RE})\s+"
    rf"{_TO}\s+{_TARGET}\b", re.I)
# two quantities of one kind added up: "3 stones and 7 ounces in kg", "6 foot 2 in cm"
_PAIR = (rf"(?P<v1>\d+(?:\.\d+)?)\s*(?P<a1>{_UNIT_RE})\s*(?:and\s+|,\s*)?(?P<v2>\d+(?:\.\d+)?)"
         rf"(?:\s*(?P<a2>{_UNIT_RE}))?")
_COMPOUND = re.compile(
    rf"{_PAIR}(?:\s+|,?\s*(?:and\s+)?(?:what(?:'s| is| does)|how much is)\s+(?:that|it|this)"
    rf"(?: come to| make)?\s+){_TO}\s+{_TARGET}\b", re.I)
_IMPLIED = {"foot": "inches", "stone": "pounds", "pound": "ounces", "hour": "minutes",
            "minute": "seconds", "meter": "centimetres", "kilogram": "grams",
            "kilometer": "metres"}                 # "6 foot 2": the 2 is inches
# "in metric": the metric unit for what is given, as people say it
_METRIC = {"[mass]": "kilograms", "[length]": "metres", "[volume]": "litres",
           "[temperature]": "celsius", "[length] / [time]": "km/h", "[area]": "hectares"}
_METRIC_SMALL = {"foot": "centimetres", "inch": "centimetres", "ounce": "grams",
                 "mile": "kilometres", "pint": "ml", "imperial_pint": "ml", "cup": "ml",
                 "mcup": "ml", "tablespoon": "ml", "teaspoon": "ml"}
_HOW_MANY = re.compile(
    rf"\bhow many\s+(?P<b>{_UNIT_RE})\s+(?:are\s+)?(?:there\s+)?(?:in|is)\s+(?:a\s+|an\s+)?"
    rf"(?P<v>-?\d+(?:\.\d+)?)?\s*(?P<a>{_UNIT_RE})\b", re.I)

_HOW_MANY_PL = re.compile(
    rf"\bile\s+(?P<b>{_UNIT_RE})\s+(?:jest\s+|ma\s+|mieści się\s+)?(?:w|we)\s+"
    rf"(?P<v>-?\d+(?:\.\d+)?)?\s*(?P<a>{_UNIT_RE})\b", re.I)

_ureg = None


def _registry():
    global _ureg
    if _ureg is None:
        import pint

        _ureg = pint.UnitRegistry()
        _ureg.define("mcup = 250 * milliliter")        # the metric cup (Ireland, recipes)
    return _ureg


def warm_up() -> None:
    """Build the unit registry now (~0.2 s) rather than on the first question."""
    _registry()


def _unit(name: str) -> str:
    key = name.lower().strip()
    if key in UNIT_WORDS:
        return UNIT_WORDS[key]
    return key  # let pint try its own names (tools pass "kilometer", "degF", …)


def _quantity(value: float, unit: str):
    ureg = _registry()
    a = _unit(unit)
    if "deg" in a or a == "kelvin":
        return ureg.Quantity(float(value), ureg(a).units)
    return ureg.Quantity(float(value), a)


def metric_unit(from_unit: str) -> str:
    """The metric unit people would want for a quantity "in metric": feet and inches
    in centimetres, stone in kilograms, miles in kilometres, pints in ml."""
    a = _unit(from_unit)
    if a in _METRIC_SMALL:
        return _METRIC_SMALL[a]
    try:
        dims = str(_quantity(1, from_unit).dimensionality)
    except Exception as exc:  # pint: an unknown unit
        raise CalcError(f"cannot convert {from_unit} to metric: {exc}") from exc
    if dims not in _METRIC:
        raise CalcError(f"no metric unit known for {from_unit}")
    return _METRIC[dims]


def convert_units(value: float, from_unit: str, to_unit: str) -> str:
    """"5 miles = 8.047 kilometres" (imperial pints/gallons, 250 ml cups by default);
    to_unit "metric" picks the unit ("13 stone in metric" → kilograms)."""
    if to_unit.strip().lower() == "metric":
        to_unit = metric_unit(from_unit)
    try:
        out = _quantity(value, from_unit).to(_unit(to_unit))
    except Exception as exc:  # pint's own errors: unknown or incompatible units
        raise CalcError(f"cannot convert {from_unit} to {to_unit}: {exc}") from exc
    n, rounded = speak_number(float(out.magnitude))
    v, _ = speak_number(float(value))
    return f"{v} {from_unit} = {'about ' if rounded else ''}{n} {to_unit}"


def convert_compound(v1: float, a1: str, v2: float, a2: str | None, to_unit: str,
                     joined: str = " ") -> tuple[str, float, str]:
    """Two quantities of one kind added and converted — "3 stones and 7 ounces =
    about 19.25 kilograms", "6 foot 2 = about 187.96 cm"; a2 None means the unit the
    first implies (inches after feet, pounds after stone). Returns (line, result,
    unit) so a follow-up ("and in pounds?") can go on from the result."""
    if a2 is None:
        a2 = _IMPLIED.get(_unit(a1))
        if a2 is None:
            raise CalcError(f"the second number after {a1} has no unit")
        said = f"{speak_number(v1)[0]} {a1} {speak_number(v2)[0]}"
    else:
        said = f"{speak_number(v1)[0]} {a1}{joined}{speak_number(v2)[0]} {a2}"
    if to_unit.strip().lower() == "metric":
        to_unit = metric_unit(a1)
    try:
        total = _quantity(v1, a1) + _quantity(v2, a2)
        out = total.to(_unit(to_unit))
    except Exception as exc:  # incompatible: "3 litres and 3 kilograms"
        raise CalcError(f"{a1} and {a2} measure different things") from exc
    n, rounded = speak_number(float(out.magnitude))
    return f"{said} = {'about ' if rounded else ''}{n} {to_unit}", float(out.magnitude), to_unit


# ------------------------------------------------------------- number bases ----
# "255 in hex", "what's 1010 binary in decimal", "0xFF to binary", "hex FF in decimal",
# "binary for 42", "255 na szesnastkowo". The screen shows the
# number in all three bases when they fit, else the one asked for (CalcInjector).

_BASE_WORDS = {16: r"hex|hexadecimal|base 16|szesnastkow\w*|heksadecymaln\w*",
               2: r"binary|bin|base 2|binarn\w*|dwójkow\w*",
               10: r"decimal|dec|denary|base 10|dziesiętn\w*|decymaln\w*",
               8: r"octal|oct|base 8|ósemkow\w*|oktaln\w*"}
_BASE_NAME = {16: "hex", 2: "binary", 10: "decimal", 8: "octal"}
_BASE_RE = "|".join(_BASE_WORDS.values())
_BASE_NUM = r"(?:0x[0-9a-f]+|0b[01]+|0o[0-7]+|[0-9a-f]+)"
_BASE_Q = re.compile(
    rf"(?:(?P<from>{_BASE_RE})\s+)?(?:number\s+)?(?P<v>{_BASE_NUM})\b\s*"
    rf"(?:(?:in|as|w)\s+)?(?:(?P<from2>{_BASE_RE})\s+)?"
    rf"(?:in|to|into|as|na|w|->|=)\s+(?P<to>{_BASE_RE})\b", re.I)
_BASE_OF = re.compile(
    rf"\b(?P<to>{_BASE_RE})\s+(?:value\s+|form\s+|representation\s+|number\s+)?(?:of|for)\s+"
    rf"(?:(?P<from>{_BASE_RE})\s+)?(?:number\s+)?(?P<v>{_BASE_NUM})\b", re.I)
_BASE_ANY = re.compile(rf"\b(?:{_BASE_RE})\b", re.I)
_PREFIX = {"0x": 16, "0b": 2, "0o": 8}


def base_of(word: str | None) -> int | None:
    """The base a word names ("hex", "binary", "szesnastkowo"); None if it names none."""
    if not word:
        return None
    for base, pattern in _BASE_WORDS.items():
        if re.fullmatch(pattern, word.strip().lower()):
            return base
    return None


def parse_number(text: str, base: int | None = None, to: int | None = None) -> tuple[int, int]:
    """(value, its base) of "255", "0xFF", "1010", "ff" — the base named, or told by a
    prefix, by letters (hex), by only 0s and 1s when decimal is asked for (binary)."""
    v = text.strip().lower()
    if v[:2] in _PREFIX:
        base = base or _PREFIX[v[:2]]
        v = v[2:]
    if base is None:
        if re.search(r"[a-f]", v):
            if re.fullmatch(r"[a-f]+", v) and len(v) > 2:
                raise CalcError(f"'{text}' reads as a word, not a hex number — say 'hex {text}'")
            base = 16
        elif to == 10 and re.fullmatch(r"[01]+", v) and len(v) > 1:
            base = 2
        else:
            base = 10
    try:
        return int(v, base), base
    except ValueError as exc:
        raise CalcError(f"'{text}' is not a {_BASE_NAME[base]} number") from exc


def base_lines(n: int, extra: int | None = None) -> dict[int, str]:
    """The number written in each base, as shown: {10: "255", 16: "0xFF", 2: "0b11111111"}
    (and octal when asked for)."""
    lines = {10: str(n), 16: f"0x{n:X}", 2: f"0b{n:b}"}
    if extra == 8:
        lines[8] = f"0o{n:o}"
    return lines


def convert_base(value: str, to: str, from_base: str | None = None) -> str:
    """"255 (decimal) = 0xFF (hex) = 0b11111111 (binary)" — the number in every base, the
    one asked for first after the given one."""
    target = base_of(to)
    if target is None:
        raise CalcError(f"'{to}' is not a number base (hex, binary, decimal, octal)")
    n, src = parse_number(value, base_of(from_base), target)
    if n < 0:
        raise CalcError("negative numbers are not converted")
    lines = base_lines(n, target)
    order = [src, target] + [b for b in (10, 16, 2, 8) if b in lines and b not in (src, target)]
    return " = ".join(f"{lines[b]} ({_BASE_NAME[b]})" for b in order)


def _base_from_text(low: str, spec: dict) -> tuple[str, str] | None:
    m = _BASE_Q.search(low) or _BASE_OF.search(low)
    if not m:
        return None
    to = base_of(m.group("to"))
    src_word = m.group("from") or (m.groupdict().get("from2"))
    n, src = parse_number(m.group("v"), base_of(src_word), to)
    if n < 0:
        raise CalcError("negative numbers are not converted")
    lines = base_lines(n, to)
    spec.update(kind="base", n=n, src=src, to=to, lines=lines)
    order = [src, to] + [b for b in (10, 16, 2, 8) if b in lines and b not in (src, to)]
    return "base", " = ".join(f"{lines[b]} ({_BASE_NAME[b]})" for b in order)


# ------------------------------------------------------------------ places ----

_ALIASES = {
    "krakow": "Europe/Warsaw", "kraków": "Europe/Warsaw", "cracow": "Europe/Warsaw",
    "gdansk": "Europe/Warsaw", "gdańsk": "Europe/Warsaw", "wroclaw": "Europe/Warsaw",
    "wrocław": "Europe/Warsaw", "poznan": "Europe/Warsaw", "poznań": "Europe/Warsaw",
    "łódź": "Europe/Warsaw", "lodz": "Europe/Warsaw", "szczecin": "Europe/Warsaw",
    "warszawa": "Europe/Warsaw", "warszawie": "Europe/Warsaw", "krakowie": "Europe/Warsaw",
    "san francisco": "America/Los_Angeles", "seattle": "America/Los_Angeles",
    "las vegas": "America/Los_Angeles", "washington": "America/New_York",
    "boston": "America/New_York", "miami": "America/New_York", "atlanta": "America/New_York",
    "houston": "America/Chicago", "dallas": "America/Chicago", "san diego":
    "America/Los_Angeles", "beijing": "Asia/Shanghai", "peking": "Asia/Shanghai",
    "pekin": "Asia/Shanghai", "pekinie": "Asia/Shanghai", "mumbai": "Asia/Kolkata",
    "delhi": "Asia/Kolkata", "new delhi": "Asia/Kolkata", "bangalore": "Asia/Kolkata",
    "nowy jork": "America/New_York", "nowym jorku": "America/New_York",
    "tokio": "Asia/Tokyo", "londyn": "Europe/London", "londynie": "Europe/London",
    "paryż": "Europe/Paris", "paryżu": "Europe/Paris", "berlinie": "Europe/Berlin",
    "rzym": "Europe/Rome", "rzymie": "Europe/Rome", "moskwa": "Europe/Moscow",
    "moskwie": "Europe/Moscow", "wiedeń": "Europe/Vienna", "wiedniu": "Europe/Vienna",
    "praga": "Europe/Prague", "pradze": "Europe/Prague", "dublinie": "Europe/Dublin",
    "cork": "Europe/Dublin", "galway": "Europe/Dublin", "limerick": "Europe/Dublin",
    "belfast": "Europe/London", "edinburgh": "Europe/London", "manchester": "Europe/London",
    "glasgow": "Europe/London", "munich": "Europe/Berlin", "frankfurt": "Europe/Berlin",
    "hamburg": "Europe/Berlin", "milan": "Europe/Rome", "barcelona": "Europe/Madrid",
    "geneva": "Europe/Zurich", "hong kong": "Asia/Hong_Kong", "kyoto": "Asia/Tokyo",
    "osaka": "Asia/Tokyo", "rio": "America/Sao_Paulo", "rio de janeiro":
    "America/Sao_Paulo", "cape town": "Africa/Johannesburg", "dubai": "Asia/Dubai",
    "abu dhabi": "Asia/Dubai", "singapore": "Asia/Singapore", "sydney": "Australia/Sydney",
    "melbourne": "Australia/Melbourne", "perth": "Australia/Perth",
    "auckland": "Pacific/Auckland", "reykjavik": "Atlantic/Reykjavik",
}
# countries: one zone, or (for several) the one we say we assumed
_COUNTRIES = {
    "ireland": "Europe/Dublin", "irlandia": "Europe/Dublin", "irlandii": "Europe/Dublin",
    "poland": "Europe/Warsaw", "polska": "Europe/Warsaw", "polsce": "Europe/Warsaw",
    "england": "Europe/London", "uk": "Europe/London", "britain": "Europe/London",
    "scotland": "Europe/London", "wales": "Europe/London", "anglia": "Europe/London",
    "anglii": "Europe/London", "france": "Europe/Paris", "francja": "Europe/Paris",
    "francji": "Europe/Paris", "germany": "Europe/Berlin", "niemcy": "Europe/Berlin",
    "niemczech": "Europe/Berlin", "spain": "Europe/Madrid", "hiszpanii": "Europe/Madrid",
    "italy": "Europe/Rome", "włochy": "Europe/Rome", "włoszech": "Europe/Rome",
    "japan": "Asia/Tokyo", "japonia": "Asia/Tokyo", "japonii": "Asia/Tokyo",
    "china": "Asia/Shanghai", "chiny": "Asia/Shanghai", "chinach": "Asia/Shanghai",
    "india": "Asia/Kolkata", "indie": "Asia/Kolkata", "indiach": "Asia/Kolkata",
    "greece": "Europe/Athens", "grecji": "Europe/Athens", "portugal": "Europe/Lisbon",
    "iceland": "Atlantic/Reykjavik", "new zealand": "Pacific/Auckland",
    "america": "America/New_York", "the us": "America/New_York", "usa": "America/New_York",
    "the states": "America/New_York", "ameryce": "America/New_York",
    "stanach": "America/New_York", "canada": "America/Toronto", "kanadzie": "America/Toronto",
    "australia": "Australia/Sydney", "australii": "Australia/Sydney",
    "brazil": "America/Sao_Paulo", "brazylii": "America/Sao_Paulo",
    "russia": "Europe/Moscow", "rosji": "Europe/Moscow", "mexico": "America/Mexico_City",
}
_ASSUMED = {"america", "the us", "usa", "the states", "ameryce", "stanach", "canada",
            "kanadzie", "australia", "australii", "brazil", "brazylii", "russia", "rosji",
            "mexico"}


def _zone_places() -> dict[str, str]:
    places = {}
    for zone in zoneinfo.available_timezones():
        if "/" in zone and not zone.startswith(("Etc", "SystemV", "US/", "posix", "right")):
            places[zone.rsplit("/", 1)[1].replace("_", " ").lower()] = zone
    places.update(_COUNTRIES)
    places.update(_ALIASES)
    return places


_PLACES = _zone_places()
_PLACE_RE = re.compile(r"\b(" + "|".join(sorted((re.escape(p) for p in _PLACES), key=len,
                                                reverse=True)) + r")\b")


def find_place(name: str) -> tuple[str, str] | None:
    """(zone, how to name it) for a city, country or zone id."""
    key = name.strip().lower()
    if key in _PLACES:
        zone = _PLACES[key]
        label = name.strip().title()
        if key in _ASSUMED:
            label = f"{name.strip().title()} ({zone.split('/')[1].replace('_', ' ')} time, assumed)"
        return zone, label
    if name.strip() in zoneinfo.available_timezones():
        return name.strip(), name.strip()
    return None


def local_zone() -> zoneinfo.ZoneInfo:
    """The Pi's zone (Europe/Dublin), DST-aware — not a fixed offset."""
    try:
        return zoneinfo.ZoneInfo(os.path.realpath("/etc/localtime").split("zoneinfo/", 1)[1])
    except (IndexError, zoneinfo.ZoneInfoNotFoundError):
        return zoneinfo.ZoneInfo("Europe/Dublin")


# -------------------------------------------------------------------- dates ----

_WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4,
             "saturday": 5, "sunday": 6, "poniedziałek": 0, "poniedziałku": 0, "wtorek": 1,
             "wtorku": 1, "środa": 2, "środy": 2, "środę": 2, "czwartek": 3, "czwartku": 3,
             "piątek": 4, "piątku": 4, "sobota": 5, "soboty": 5, "sobotę": 5, "niedziela": 6,
             "niedzieli": 6, "niedzielę": 6}
_MONTHS = {"january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
           "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
           "december": 12, "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6, "jul": 7,
           "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
           "stycznia": 1, "lutego": 2, "marca": 3, "kwietnia": 4, "maja": 5, "czerwca": 6,
           "lipca": 7, "sierpnia": 8, "września": 9, "października": 10, "listopada": 11,
           "grudnia": 12}


def easter(year: int) -> date:
    """Western Easter Sunday (anonymous Gregorian computus)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    ll = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ll) // 451
    month = (h + ll - 7 * m + 114) // 31
    return date(year, month, (h + ll - 7 * m + 114) % 31 + 1)


def nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """The n-th weekday (Monday 0) of the month; n = -1: the last."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1))
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def st_brigids(year: int) -> date:
    """Ireland's February bank holiday (from 2023): 1 February when a Friday, else the
    first Monday of February."""
    first = date(year, 2, 1)
    return first if first.weekday() == 4 else nth_weekday(year, 2, 0, 1)


# name -> (label, function year -> date). The moving ones by their rule: "How many days
# till Thanksgiving?" got "Thanksgiving isn't a fixed date"
_NAMED_DAYS: dict[str, tuple[str, Callable[[int], date | list[date]]]] = {}
for _names, _label, _fn in (
    # ---- the year round, everywhere
    (("new year", "new year's day", "nowy rok", "nowego roku"), "New Year's Day",
     lambda y: date(y, 1, 1)),
    (("epiphany", "three kings", "three kings' day", "little christmas", "women's christmas",
      "nollaig na mban", "trzech króli", "święto trzech króli", "święta trzech króli",
      "objawienie pańskie", "objawienia pańskiego"), "the Epiphany (6 January)",
     lambda y: date(y, 1, 6)),
    (("valentine's day", "valentines day", "valentine's", "walentynki", "walentynek"),
     "Valentine's Day", lambda y: date(y, 2, 14)),
    (("women's day", "international women's day", "dzień kobiet", "dnia kobiet"),
     "International Women's Day", lambda y: date(y, 3, 8)),
    (("april fools' day", "april fools day", "april fool's day", "prima aprilis"),
     "April Fools' Day", lambda y: date(y, 4, 1)),
    (("earth day", "dzień ziemi", "dnia ziemi"), "Earth Day", lambda y: date(y, 4, 22)),
    (("may day", "labour day", "święto pracy", "święta pracy"), "May Day (1 May)",
     lambda y: date(y, 5, 1)),
    (("children's day", "dzień dziecka", "dnia dziecka"), "Children's Day (1 June)",
     lambda y: date(y, 6, 1)),
    (("halloween",), "Halloween", lambda y: date(y, 10, 31)),
    (("all saints", "all saints' day", "wszystkich świętych"), "All Saints' Day",
     lambda y: date(y, 11, 1)),
    (("all souls", "all souls' day", "zaduszki", "zaduszek", "dzień zaduszny",
      "dnia zadusznego"), "All Souls' Day", lambda y: date(y, 11, 2)),
    (("christmas eve", "polish christmas eve", "christmas eve in poland", "wigilia",
      "wigilii", "wigilia bożego narodzenia"), "Christmas Eve (Wigilia)",
     lambda y: date(y, 12, 24)),
    (("christmas", "christmas day", "boże narodzenie", "bożego narodzenia", "święta",
      "świąt", "pierwszy dzień świąt", "pierwszego dnia świąt"), "Christmas Day",
     lambda y: date(y, 12, 25)),
    (("st stephen's day", "stephen's day", "boxing day", "drugi dzień świąt",
      "drugiego dnia świąt", "lá fhéile stiofáin", "wren day"), "St Stephen's Day",
     lambda y: date(y, 12, 26)),
    (("new year's eve", "sylwester", "sylwestra"), "New Year's Eve", lambda y: date(y, 12, 31)),
    # ---- Easter and the days it moves
    (("easter", "easter sunday", "wielkanoc", "wielkanocy"), "Easter Sunday", easter),
    (("pancake tuesday", "pancake day", "shrove tuesday", "mardi gras"), "Pancake Tuesday",
     lambda y: easter(y) - timedelta(days=47)),
    (("ash wednesday", "środa popielcowa", "środy popielcowej", "popielec", "popielca"),
     "Ash Wednesday", lambda y: easter(y) - timedelta(days=46)),
    (("tłusty czwartek", "tłustego czwartku", "fat thursday"), "Tłusty czwartek",
     lambda y: easter(y) - timedelta(days=52)),
    (("palm sunday", "niedziela palmowa", "niedzieli palmowej"), "Palm Sunday",
     lambda y: easter(y) - timedelta(days=7)),
    (("holy thursday", "maundy thursday", "wielki czwartek", "wielkiego czwartku"),
     "Holy Thursday", lambda y: easter(y) - timedelta(days=3)),
    (("good friday", "wielki piątek", "wielkiego piątku"), "Good Friday",
     lambda y: easter(y) - timedelta(days=2)),
    (("holy saturday", "wielka sobota", "wielkiej soboty"), "Holy Saturday",
     lambda y: easter(y) - timedelta(days=1)),
    (("easter monday", "poniedziałek wielkanocny", "poniedziałku wielkanocnego",
      "lany poniedziałek", "lanego poniedziałku", "śmigus-dyngus", "śmigus dyngus"),
     "Easter Monday", lambda y: easter(y) + timedelta(days=1)),
    (("ascension", "ascension thursday", "ascension day", "wniebowstąpienie",
      "wniebowstąpienia"), "Ascension Thursday", lambda y: easter(y) + timedelta(days=39)),
    (("pentecost", "whit sunday", "whitsun", "zielone świątki", "zielonych świątek"),
     "Pentecost", lambda y: easter(y) + timedelta(days=49)),
    (("whit monday",), "Whit Monday", lambda y: easter(y) + timedelta(days=50)),
    (("corpus christi", "boże ciało", "bożego ciała"), "Corpus Christi",
     lambda y: easter(y) + timedelta(days=60)),
    # ---- Ireland
    (("st brigid's day", "saint brigid's day", "brigid's day", "imbolc", "lá fhéile bríde"),
     "St Brigid's Day (1 February)", lambda y: date(y, 2, 1)),
    (("st brigid's day bank holiday", "brigid's day bank holiday", "february bank holiday"),
     "the St Brigid's Day bank holiday", st_brigids),
    (("st patrick's day", "saint patrick's day", "patrick's day", "paddy's day",
      "st. patrick's day", "lá fhéile pádraig", "dzień świętego patryka",
      "dnia świętego patryka"), "St Patrick's Day", lambda y: date(y, 3, 17)),
    (("mother's day", "mothers day", "mothering sunday", "irish mother's day"),
     "Mother's Day (Ireland)", lambda y: easter(y) - timedelta(days=21)),
    (("may bank holiday",), "the May bank holiday", lambda y: nth_weekday(y, 5, 0, 1)),
    (("june bank holiday",), "the June bank holiday", lambda y: nth_weekday(y, 6, 0, 1)),
    (("bloomsday",), "Bloomsday", lambda y: date(y, 6, 16)),
    (("father's day", "fathers day"), "Father's Day (Ireland and the US)",
     lambda y: nth_weekday(y, 6, 6, 3)),
    (("august bank holiday",), "the August bank holiday", lambda y: nth_weekday(y, 8, 0, 1)),
    (("october bank holiday", "halloween bank holiday"), "the October bank holiday",
     lambda y: nth_weekday(y, 10, 0, -1)),
    (("the clocks go forward", "clocks go forward", "summer time", "daylight saving time",
      "czas letni", "czasu letniego"), "the clocks going forward (Ireland and Poland)",
     lambda y: nth_weekday(y, 3, 6, -1)),
    (("the clocks go back", "clocks go back", "winter time", "czas zimowy",
      "czasu zimowego"), "the clocks going back (Ireland and Poland)",
     lambda y: nth_weekday(y, 10, 6, -1)),
    (("the clocks change", "clocks change", "the clock change", "zmiana czasu",
      "zmiany czasu"), "the clocks changing (Ireland and Poland)",
     lambda y: [nth_weekday(y, 3, 6, -1), nth_weekday(y, 10, 6, -1)]),
    # ---- the US
    (("martin luther king day", "martin luther king jr. day", "mlk day"),
     "Martin Luther King Jr. Day", lambda y: nth_weekday(y, 1, 0, 3)),
    (("groundhog day",), "Groundhog Day", lambda y: date(y, 2, 2)),
    (("presidents' day", "presidents day", "president's day", "washington's birthday"),
     "Presidents' Day", lambda y: nth_weekday(y, 2, 0, 3)),
    (("pi day",), "Pi Day", lambda y: date(y, 3, 14)),
    (("cinco de mayo",), "Cinco de Mayo", lambda y: date(y, 5, 5)),
    (("mother's day in america", "american mother's day", "us mother's day",
      "mother's day in the us"), "Mother's Day (US)", lambda y: nth_weekday(y, 5, 6, 2)),
    (("memorial day",), "Memorial Day", lambda y: nth_weekday(y, 5, 0, -1)),
    (("flag day",), "Flag Day", lambda y: date(y, 6, 14)),
    (("juneteenth",), "Juneteenth", lambda y: date(y, 6, 19)),
    (("independence day", "fourth of july", "the fourth of july", "4th of july",
      "july 4th", "july fourth", "american independence day"), "Independence Day (US)",
     lambda y: date(y, 7, 4)),
    (("labor day", "us labor day", "american labor day"), "Labor Day (US)",
     lambda y: nth_weekday(y, 9, 0, 1)),
    (("grandparents day", "grandparents' day", "national grandparents day"),
     "Grandparents Day (US)", lambda y: nth_weekday(y, 9, 0, 1) + timedelta(days=6)),
    (("columbus day", "indigenous peoples' day", "indigenous peoples day"),
     "Columbus Day / Indigenous Peoples' Day", lambda y: nth_weekday(y, 10, 0, 2)),
    (("election day", "us election day", "american election day"), "Election Day (US)",
     lambda y: nth_weekday(y, 11, 0, 1) + timedelta(days=1)),
    (("veterans day", "veterans' day"), "Veterans Day", lambda y: date(y, 11, 11)),
    (("thanksgiving", "thanksgiving day", "american thanksgiving", "us thanksgiving",
      "święto dziękczynienia"), "Thanksgiving (US)", lambda y: nth_weekday(y, 11, 3, 4)),
    (("black friday",), "Black Friday", lambda y: nth_weekday(y, 11, 3, 4) + timedelta(days=1)),
    (("cyber monday",), "Cyber Monday", lambda y: nth_weekday(y, 11, 3, 4) + timedelta(days=4)),
    (("us clocks go forward", "american daylight saving"), "the US clocks going forward",
     lambda y: nth_weekday(y, 3, 6, 2)),
    (("us clocks go back", "end of american daylight saving"), "the US clocks going back",
     lambda y: nth_weekday(y, 11, 6, 1)),
    (("canadian thanksgiving", "thanksgiving in canada"), "Thanksgiving (Canada)",
     lambda y: nth_weekday(y, 10, 0, 2)),
    # ---- Poland
    (("dzień babci", "dnia babci", "grandma's day", "granny's day", "grandmother's day",
      "polish grandma's day"), "Dzień Babci (Grandma's Day)", lambda y: date(y, 1, 21)),
    (("dzień dziadka", "dnia dziadka", "grandpa's day", "grandad's day", "granddad's day",
      "grandfather's day", "polish grandpa's day"), "Dzień Dziadka (Grandpa's Day)",
     lambda y: date(y, 1, 22)),
    (("konstytucja 3 maja", "3 maja", "trzeci maja", "trzeciego maja", "święto konstytucji",
      "święta konstytucji", "święto konstytucji 3 maja", "święta konstytucji 3 maja",
      "constitution day", "polish constitution day"), "Constitution Day (Poland: 3 May)",
     lambda y: date(y, 5, 3)),
    (("dzień matki", "dnia matki", "polish mother's day", "mother's day in poland"),
     "Dzień Matki (Polish Mother's Day)", lambda y: date(y, 5, 26)),
    (("dzień ojca", "dnia ojca", "polish father's day", "father's day in poland"),
     "Dzień Ojca (Polish Father's Day)", lambda y: date(y, 6, 23)),
    (("noc kupały", "nocy kupały", "noc świętojańska", "nocy świętojańskiej",
      "st john's eve", "bonfire night"), "St John's Eve (Noc Kupały)",
     lambda y: date(y, 6, 23)),
    (("wniebowzięcie", "wniebowzięcia", "assumption", "assumption day",
      "święto wojska polskiego", "święta wojska polskiego"),
     "the Assumption (Polish Armed Forces Day)", lambda y: date(y, 8, 15)),
    (("dzień chłopaka", "dnia chłopaka", "boys' day", "boyfriend's day"),
     "Dzień Chłopaka (Boys' Day)", lambda y: date(y, 9, 30)),
    (("dzień nauczyciela", "dnia nauczyciela", "dzień edukacji narodowej",
      "dnia edukacji narodowej", "teachers' day", "teacher's day", "polish teachers' day"),
     "Dzień Edukacji Narodowej (Teachers' Day)", lambda y: date(y, 10, 14)),
    (("independence day in poland", "polish independence day", "święto niepodległości",
      "święta niepodległości", "dzień niepodległości", "dnia niepodległości",
      "11 listopada", "jedenasty listopada", "jedenastego listopada"),
     "Polish Independence Day", lambda y: date(y, 11, 11)),
    (("andrzejki", "andrzejek"), "Andrzejki", lambda y: date(y, 11, 30)),
    (("barbórka", "barbórki", "st barbara's day"), "Barbórka (St Barbara's Day)",
     lambda y: date(y, 12, 4)),
    (("mikołajki", "mikołajek", "st nicholas day", "saint nicholas day",
      "st nicholas' day"), "Mikołajki (St Nicholas Day)", lambda y: date(y, 12, 6)),
):
    for _n in _names:
        assert _n not in _NAMED_DAYS, _n        # one day per name
        _NAMED_DAYS[_n] = (_label, _fn)
_NAMED_RE = "|".join(sorted((re.escape(n) for n in _NAMED_DAYS), key=len, reverse=True))
_NAMED_HIT = re.compile(rf"\b(?:{_NAMED_RE})\b", re.I)   # "when is X": a named day in it

_CLOCK = re.compile(r"\b(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?|am|pm)?"
                    r"(?:\s*o'?clock)?\b", re.I)


def parse_clock(text: str) -> tuple[int, int, bool] | None:
    """"10 pm" / "22:00" / "10 o'clock" -> (hour, minute, ambiguous_12h)."""
    low = text.lower().strip()
    if low in ("midnight", "północ", "północy"):
        return 0, 0, False
    if low in ("noon", "midday", "południe", "południa"):
        return 12, 0, False
    m = _CLOCK.fullmatch(low) or _CLOCK.search(low)
    if not m or (not m.group("m") and not m.group("ap") and "o'clock" not in low
                 and "oclock" not in low and not re.fullmatch(r"\d{1,2}", low)):
        return None
    h, mi = int(m.group("h")), int(m.group("m") or 0)
    ap = (m.group("ap") or "").replace(".", "")
    if h > 23 or mi > 59:
        return None
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    return h, mi, not ap and h <= 12 and not m.group("m")


def parse_target(text: str, now: datetime, past: bool = False) -> tuple[datetime, str] | None:
    """A moment people name — next (or, past=True, last) occurrence: "10 pm",
    "midnight", "Friday", "31 October", "Halloween", "tomorrow", an ISO date."""
    low = text.lower().strip().rstrip("?.!")
    low = re.sub(r"^(the|this|next|coming|nadchodzący|najbliższy)\s+", "", low)
    tz = now.tzinfo

    def pick(candidates):
        cands = sorted(c for c in candidates if (c <= now if past else c > now))
        return (cands[-1] if past else cands[0]) if cands else None

    year = re.fullmatch(r"(?:the\s+)?(?:year|rok|roku)\s+(\d{4})|(\d{4})", low)
    if year:  # "the year 9000": its first moment
        y = int(year.group(1) or year.group(2))
        if 1 <= y <= 9999:
            return datetime(y, 1, 1, tzinfo=tz), f"1 January {y}"
    if low in ("tomorrow", "jutro", "jutra"):
        return datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), tz), "tomorrow"
    try:
        iso = datetime.fromisoformat(text.strip())
        return (iso if iso.tzinfo else iso.replace(tzinfo=tz)), iso.strftime("%-d %B %Y, %H:%M")
    except ValueError:
        pass
    # "Thanksgiving this year", "Christmas next year", "Wigilia w tym roku"
    later = bool(re.search(r"\s(?:next year|w przyszłym roku)$", low))
    low = re.sub(r"\s+(?:this year|next year|w tym roku|w przyszłym roku)$", "", low)
    for name, (label, fn) in _NAMED_DAYS.items():
        if re.fullmatch(rf"{re.escape(name)}('s)?( day)?", low):
            days = []
            for k in (-1, 0, 1, 2):
                got = fn(now.year + k)
                days += got if isinstance(got, list) else [got]
            if later:                         # next year's, not this year's still to come
                days = [d for d in days if d.year > now.year]
            hit = pick(datetime.combine(d, datetime.min.time(), tz) for d in days)
            # today is the day: not next year's (the October bank holiday, asked on it,
            # was 364 days off)
            if not past and (hit is None or days[1] == now.date()):
                return datetime.combine(now.date(), datetime.min.time(), tz), f"{label} (today)"
            return (hit, f"{label}, {hit.strftime('%A %-d %B %Y')}") if hit else None
    if low in _WEEKDAYS:
        delta = (_WEEKDAYS[low] - now.weekday()) % 7
        if past:
            delta = -((now.weekday() - _WEEKDAYS[low]) % 7 or 7)
        elif delta == 0:
            delta = 7
        d = now.date() + timedelta(days=delta)
        return datetime.combine(d, datetime.min.time(), tz), d.strftime("%A %-d %B")
    m = re.fullmatch(r"(?:the\s+)?(\d{1,2})(?:st|nd|rd|th|\.)?\s+(?:of\s+)?([a-ząćęłńóśźż]+)"
                     r"(?:\s+(\d{4}))?", low) or \
        re.fullmatch(r"([a-z]+)\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?", low)
    if m:
        a, b, year = m.groups()
        day, month = (a, b) if a.isdigit() else (b, a)
        if month in _MONTHS:
            years = [int(year)] if year else [now.year - 1, now.year, now.year + 1]
            try:
                cands = [datetime(y, _MONTHS[month], int(day), tzinfo=tz) for y in years]
            except ValueError:
                return None
            hit = cands[0] if year else pick(cands)
            if hit is None and not past:
                return datetime.combine(now.date(), datetime.min.time(), tz), "today"
            return (hit, hit.strftime("%A %-d %B %Y")) if hit else None
    clock = parse_clock(low)
    if clock:
        h, mi, ambiguous = clock
        base = [now.replace(hour=h, minute=mi, second=0, microsecond=0)]
        if ambiguous and h < 12:
            base.append(base[0] + timedelta(hours=12))
        cands = [b + timedelta(days=k) for b in base for k in (-1, 0, 1)]
        hit = pick(cands)
        if hit is None:
            return None
        day = ("today" if hit.date() == now.date() else "tomorrow"
               if hit.date() == now.date() + timedelta(days=1) else hit.strftime("%A"))
        name = {"midnight": "midnight", "północ": "midnight", "północy": "midnight",
                "noon": "noon", "midday": "noon", "południe": "noon", "południa": "noon"}
        return hit, f"{name.get(low) or hit.strftime('%-I:%M %p').replace(':00', '')} {day}"
    return None


def elapsed(a: datetime, b: datetime) -> timedelta:
    """Real time from a to b. Aware datetimes in the same zone subtract as wall
    clocks in Python — across a DST change that is an hour off — so go via UTC."""
    return b.astimezone(UTC) - a.astimezone(UTC)


def _n(n: int, word: str) -> str:
    """ "1 minute", "10 hours" — "10 hours 1 minutes" was said."""
    return f"{n} {word}{'s' if n != 1 else ''}"


def speak_span(delta: timedelta, unit: str | None = None) -> str:
    """"10 hours 28 minutes", "31 days", "745 hours" — in the unit asked for."""
    seconds = abs(delta.total_seconds())
    minutes = round(seconds / 60)
    if unit in ("millisecond", "milliseconds"):
        return f"{round(seconds * 1000):,} milliseconds"
    if unit in ("second", "seconds", "sekund"):
        return f"{round(seconds):,} seconds"
    if unit in ("year", "years", "lat"):
        return f"about {seconds / 86400 / 365.2425:,.1f} years"
    if unit in ("month", "months", "miesięcy"):
        return f"about {seconds / 86400 / 30.436875:,.1f} months"
    if unit in ("minute", "minutes", "minut"):
        return _n(minutes, "minute")
    if unit in ("hour", "hours", "godzin", "godziny", "godzina"):
        h, m = divmod(minutes, 60)
        return _n(h, "hour") + (f" {_n(m, 'minute')}" if m else "")
    if unit in ("week", "weeks", "tygodni", "tygodnie"):
        days = minutes // 1440
        w, d = divmod(days, 7)
        return _n(w, "week") + (f" {_n(d, 'day')}" if d else "")
    if unit in ("day", "days", "dni", "dzień"):
        return _n(math.ceil(minutes / 1440) if minutes % 1440 > 720 else minutes // 1440, "day")
    days, rest = divmod(minutes, 1440)
    h, m = divmod(rest, 60)
    if days >= 730:
        return f"{days:,} days (about {days / 365.2425:,.1f} years)"
    if days >= 3:
        return f"{days} days"
    parts = ([f"{days} day{'s' if days != 1 else ''}"] if days else []) + \
        ([f"{h} hour{'s' if h != 1 else ''}"] if h else []) + \
        ([f"{m} minute{'s' if m != 1 else ''}"] if m or not (days or h) else [])
    return " ".join(parts)


def now_local(clock: Callable[[], float] = time.time) -> datetime:
    return datetime.fromtimestamp(clock(), local_zone())


_DISTANCE = re.compile(r"\d\s*(?:km|kilomet\w*|miles?|mi|metres?|meters?|m)\b", re.I)


def time_until(target: str, unit: str | None = None, now: datetime | None = None) -> str:
    now = now or now_local()
    hit = parse_target(target, now)
    if hit is None and _DISTANCE.search(target):
        # time_until('31.07 miles') for "how long at 60 km/h?": the LLM read the journey as
        # a moment, then told Alex it could not tell "when 31.07 miles is"
        raise CalcError(f"{target!r} is a distance, not a moment — a journey's time is the "
                        "distance divided by the speed: call calculate with that division")
    if hit is None:
        raise CalcError(f"cannot tell when {target!r} is")
    when, label = hit
    if label.endswith("(today)"):     # its midnight is past: not "15 hours 58 minutes"
        return f"from now ({now.strftime('%A %H:%M')}) until {label}: none — it is today"
    by_date = unit in ("day", "days", "dni", "week", "weeks", "tygodni") or (
        unit is None and when.time() == datetime.min.time()
        and elapsed(now, when) > timedelta(hours=24))
    span = (speak_span(timedelta(days=(when.date() - now.date()).days), unit or "days")
            if by_date else speak_span(elapsed(now, when), unit))
    return f"from now ({now.strftime('%A %H:%M')}) until {label}: {span}"


def time_since(target: str, unit: str | None = None, now: datetime | None = None) -> str:
    now = now or now_local()
    hit = parse_target(target, now, past=True)
    if hit is None:
        raise CalcError(f"cannot tell when {target!r} was")
    when, label = hit
    by_date = unit in ("day", "days", "dni", "week", "weeks", "tygodni") or (
        unit is None and when.time() == datetime.min.time()
        and elapsed(when, now) > timedelta(hours=24))
    span = (speak_span(timedelta(days=(now.date() - when.date()).days), unit or "days")
            if by_date else speak_span(elapsed(when, now), unit))
    return f"since {label} until now ({now.strftime('%A %H:%M')}): {span}"


def day_of_week(target: str, now: datetime | None = None) -> str:
    now = now or now_local()
    hit = parse_target(target, now)
    if hit is None:
        raise CalcError(f"cannot tell which day {target!r} is")
    when, label = hit
    name = label.split(",")[0] if "," in label else ""
    return (f"{name + ', ' if name else ''}{when.strftime('%-d %B %Y')}, is a "
            f"{when.strftime('%A')}")


def when_is(target: str, now: datetime | None = None) -> str:
    """ "Thanksgiving (US) is on Thursday 26 November 2026 — in 31 days"."""
    now = now or now_local()
    hit = parse_target(target, now)
    if hit is None:
        raise CalcError(f"cannot tell when {target!r} is")
    when, label = hit
    name = label.split(",")[0]
    if label.endswith("(today)"):
        return f"{name.removesuffix(' (today)')} is today, {now.strftime('%A %-d %B %Y')}"
    days = (when.date() - now.date()).days
    return (f"{name} is on {when.strftime('%A %-d %B %Y')} — "
            + ("tomorrow" if days == 1 else f"in {days} days"))


def date_after(amount: int, unit: str = "days", now: datetime | None = None) -> str:
    now = now or now_local()
    unit = unit.lower()
    if unit.startswith(("week", "tydz", "tygod")):
        d = now.date() + timedelta(weeks=amount)
    elif unit.startswith(("month", "miesi")):
        month = now.month - 1 + amount
        year, month = now.year + month // 12, month % 12 + 1
        day = min(now.day, [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0)
                            else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1])
        d = date(year, month, day)
    else:
        d = now.date() + timedelta(days=amount)
    return (f"{amount} {unit} from today ({now.strftime('%A %-d %B')}) is "
            f"{d.strftime('%A %-d %B %Y')}")


def world_time(place: str, at: str | None = None, from_place: str | None = None,
               now: datetime | None = None) -> str:
    """The time now in a place, or a given time converted between places."""
    now = now or now_local()
    dest = find_place(place)
    if dest is None:
        raise CalcError(f"do not know the time zone of {place!r}")
    zone, label = dest
    if zone == str(now.tzinfo) and place == str(now.tzinfo):
        label = "Irish time"
    if at is None:
        t = now.astimezone(zoneinfo.ZoneInfo(zone))
        return (f"now in {label}: {t.strftime('%A %H:%M')} ({_offset(t)}), in words: "
                f"{time_in_words(t.hour, t.minute)}")  # 02:02 was said "two zero two"
    src_zone, src_label = (find_place(from_place) if from_place else None) or \
        (str(now.tzinfo), "here")
    clock = parse_clock(at)
    if clock is None:
        raise CalcError(f"cannot read the time {at!r}")
    h, mi, _ = clock
    src = datetime.combine(now.date(), datetime.min.time(), zoneinfo.ZoneInfo(src_zone)) \
        .replace(hour=h, minute=mi)
    t = src.astimezone(zoneinfo.ZoneInfo(zone))
    day = "" if t.date() == src.date() else (" the next day" if t.date() > src.date()
                                             else " the day before")
    return (f"{src.strftime('%H:%M')} {src_label} is {t.strftime('%H:%M')}{day} in "
            f"{label} (in words: {time_in_words(t.hour, t.minute)})")


def time_difference(a: str, b: str, now: datetime | None = None) -> str:
    """"Tokyo is 8 hours ahead of Dublin (now 11:51 in Dublin, 19:51 in Tokyo)"."""
    now = now or now_local()
    pa, pb = find_place(a), find_place(b)
    if pa is None or pb is None:
        raise CalcError(f"do not know the time zone of {a if pa is None else b!r}")
    ta = now.astimezone(zoneinfo.ZoneInfo(pa[0]))
    tb = now.astimezone(zoneinfo.ZoneInfo(pb[0]))
    diff = ((tb.utcoffset() or timedelta(0)) - (ta.utcoffset() or timedelta(0))).total_seconds()
    hours = abs(diff) / 3600
    amount = f"{hours:g} hour{'s' if hours != 1 else ''}"
    rel = "the same time as" if diff == 0 else \
        f"{amount} {'ahead of' if diff > 0 else 'behind'}"
    return (f"{pb[1]} is {rel} {pa[1]} (now {ta.strftime('%H:%M')} in {pa[1]}, "
            f"{tb.strftime('%H:%M')} in {pb[1]})")


def _offset(t: datetime) -> str:
    off = t.utcoffset() or timedelta(0)
    sign = "+" if off >= timedelta(0) else "-"
    minutes = abs(int(off.total_seconds())) // 60
    return f"UTC{sign}{minutes // 60:02d}:{minutes % 60:02d}"


# ------------------------------------------------------------- recognition ----

_SPAN_UNITS = "milliseconds|seconds|minutes|hours|days|weeks|months|years"
_UNTIL = re.compile(
    r"\bhow (?:long|much time|many\s+(?P<unit>" + _SPAN_UNITS + r"))"
    # "how long it's till Halloween?" as Whisper wrote it: the LLM said 35 days, not 10
    #
    r"(?:\s+(?:is it|it is|it['\u2019]s|is there|are there|do we have|have we got))?"
    r"(?:\s+(?:left|remain|to go))?\s*(?:until|till|til|to|before)\s+(?P<target>.+)|"
    r"\bile\s+(?:(?P<unit_pl>minut|godzin|dni|tygodni)\s+)?(?:(?:zostało|jeszcze|jest)\s+)?"
    r"do\s+(?P<target_pl>.+)", re.I)
# the short forms — "Time to Halloween.", "days till Christmas?", "countdown to Friday",
# "how far away is Halloween?" — only for a moment parse_target reads ("time to go" is
# none): the LLM said 45 days to Halloween, not 5
_UNTIL_SHORT = re.compile(
    r"^\W*(?:(?:and|so|ok(?:ay)?|hey|mowca|well)\W+)*(?:(?:how much|the|any)\s+)?"
    r"(?:(?P<unit>" + _SPAN_UNITS + r")|time)\s+(?:left\s+|remaining\s+|to go\s+)?"
    r"(?:until|till|til|to|before)\s+(?P<target>[^?!]+?)\W*$|"
    r"\bcount\s?down\s+(?:to|until|till)\s+(?P<target2>[^?!]+?)\W*$|"
    r"\bhow (?:far(?: away| off)?|soon) is\s+(?P<target3>[^?!]+?)\W*$", re.I)
_SINCE = re.compile(
    r"\bhow (?:long|much time|many\s+(?P<unit>" + _SPAN_UNITS + r"))\s+(?:has it been\s+|is it\s+|"
    r"has passed\s+|have passed\s+)?(?:since|od)\s+(?P<target>.+)", re.I)
# "how many days ago was Christmas?" — Qwen answered it with the days *until*
# Christmas (336); the real answer was 279
_AGO = re.compile(
    r"\bhow (?:long|much time|many\s+(?P<unit>" + _SPAN_UNITS + r"))\s+ago\s+(?:was|were|is|did)\s+"
    r"(?P<target>.+)|\bile\s+(?:(?P<unit_pl>minut|godzin|dni|tygodni)\s+)?temu\s+(?:było|był|"
    r"była)\s+(?P<target_pl>.+)", re.I)
# A clock time plus (or minus) a span: "leave at ten past eight, the drive takes an hour
# and forty — when do I get there?", "starts at 8:30 pm and runs 2 hours 15, when does it
# end?", "be there at 9 am, a 40-minute drive, when do I leave?". Qwen, with the tools
# offered and told to use them, said 10:10 and 10:15 PM for 9:50.
_SPOKEN_CLOCK = re.compile(
    r"\b(?:(?P<past>\d{1,2}|half|quarter)\s+(?P<dir>past|to)\s+(?P<h>\d{1,2})"
    r"|(?P<h2>\d{1,2})(?:[:.](?P<m2>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?|o'?clock)"
    r"|(?P<h3>\d{1,2})[:.](?P<m3>\d{2})"
    r"|(?P<noon>noon|midday|midnight)"
    r"|at\s+(?P<h4>\d{1,2})(?![:.]\d|\s*(?:a\.?m|p\.?m|o'?clock|hours?|minutes?|past|to\b|%)))\b"
    r"(?:\s*(?P<ap2>a\.?m\.?|p\.?m\.?))?", re.I)
_SPAN = re.compile(
    r"\b(?:(?P<hs>\d+|an?)[\s-]*(?:hours?|hrs?|h)(?:\s*(?:and\s+)?(?:(?P<half>a half)|"
    r"(?P<ms>\d+)\s*(?:minutes?|mins?)?))?|(?P<mo>\d+)[\s-]*(?:minutes?|mins?))\b", re.I)
_ARRIVE = re.compile(
    r"\b(?:when (?:do|will|would|does|should|am|are|is)|what time (?:do|will|would|does|is|"
    r"am|are)|how late)\b.*\b(?:get (?:there|home|in|back)|arrive|be (?:there|home|back|done|"
    r"finished|over|ready)|end|finish|land|be it)", re.I)
_LEAVE = re.compile(r"\b(?:when|what time) (?:do|should|must|would) (?:i|we) (?:have to |need "
                    r"to )?(?:leave|start|set off|go|head off)\b", re.I)


def clock_plus(text: str) -> str | None:
    """A clock time with a span added (arriving) or taken off (leaving) — "8:10 plus 1
    hour 40 minutes = 9:50"; with am/pm or a 24-hour time the result in words too."""
    low = words_to_digits(text).lower()
    arrive, leave = _ARRIVE.search(low), _LEAVE.search(low)
    if not (arrive or leave):
        return None
    c = _SPOKEN_CLOCK.search(low)
    if c is None:
        return None
    spans = [s for s in _SPAN.finditer(low) if s.start() >= c.end() or s.end() <= c.start()]
    if not spans:
        return None
    ap = (c.group("ap") or c.group("ap2") or "").replace(".", "").lower()
    sure = bool(ap) or c.group("noon") is not None
    if c.group("past"):
        word = c.group("past")
        m = 30 if word == "half" else 15 if word == "quarter" else int(word)
        h = int(c.group("h"))
        if c.group("dir") == "to":
            h, m = h - 1, 60 - m
    elif c.group("noon"):
        h, m = (0, 0) if c.group("noon") == "midnight" else (12, 0)
    else:
        h = int(c.group("h2") or c.group("h3") or c.group("h4"))
        m = int(c.group("m2") or c.group("m3") or 0)
        sure = sure or h > 12 or (c.group("h3") is not None and h == 0)
    if h > 23 or m > 59:
        return None
    if ap.startswith("p") and h < 12:
        h += 12
    if ap.startswith("a") and h == 12:
        h = 0
    s = spans[0]
    if s.group("mo"):
        span = int(s.group("mo"))
    else:
        hs = s.group("hs")
        span = 60 * (1 if hs in ("a", "an") else int(hs))
        span += 30 if s.group("half") else int(s.group("ms") or 0)
    if span <= 0:
        return None
    sign = 1 if arrive or not leave else -1
    total = (h * 60 + m + sign * span) % 1440
    eh, em = divmod(total, 60)
    span_text = speak_span(timedelta(minutes=span))
    if sure:
        return (f"{h:02d}:{m:02d} {'plus' if sign > 0 else 'minus'} {span_text} = "
                f"{eh:02d}:{em:02d} ({time_in_words(eh, em)})")
    start = f"{h % 12 or 12}:{m:02d}"
    return f"{start} {'plus' if sign > 0 else 'minus'} {span_text} = {eh % 12 or 12}:{em:02d}"


_DOW = re.compile(r"\b(?:what day(?: of the week)?|jaki dzień(?: tygodnia)?)\s+(?:is|was|will"
                  r"|jest|będzie|wypada|wypadnie)?\s*(?:be\s+)?(?P<target>.+)", re.I)
# "When is Thanksgiving this year?", "when do the clocks go back?", "kiedy jest Dzień
# Babci?" — a named day only (parse_target): "when is the next bus?" is not one
_WHEN_IS = re.compile(r"^\W*(?:(?:and|so|ok(?:ay)?|hey|mowca)\W+)*(?:(?:do you know|tell me) )?"
                      r"(?:when(?:'s| is| will be| was| do| does)|what(?:'s| is) the date of|"
                      r"what date is|which day is|kiedy (?:jest|będzie|wypada|wypadnie|"
                      r"przypada|są|mamy)|kiedy)\s+(?P<target>[^?]+?)\W*$", re.I)
_AFTER = re.compile(
    r"\b(?:what(?:'s| is| will be)?(?: the)? date|what day|jaka (?:będzie )?data|jaki (?:będzie )?"
    r"dzień)\b.*?\b(?:in|za)\s+(?P<n>\d+)\s+(?P<unit>days?|weeks?|months?|dni|tygodni|"
    r"tygodnie|miesięcy|miesiące)\b|\b(?P<n2>\d+)\s+(?P<unit2>days?|weeks?|months?)\s+"
    r"(?:from (?:now|today)|time)\b", re.I)
_WORLD = re.compile(r"\b(what time is it|what's the time|what is the time|time is it|time in|"
                    r"current time|która (?:jest )?godzina|jaki jest czas|what time)\b"
                    r"|^\W*time,? please\W*$|^\W*(?:and |so )?the time\W*$", re.I)
# "What time is it?" with no place: the time here, already in words — from the
# stamp "20:52" Qwen said "twenty past eight"
_NOW_ASKED = re.compile(r"\b(what time is it|what's the time|what is the time|time is it|"
                        r"current time|the time now|time right now|która (?:jest )?godzina|"
                        r"jaka (?:jest )?godzina|jaki jest czas)\b"
                        # just "What time?", "and the time?", "time please"
                        # ("What time?" got no note, and Qwen read 20:08 as "twenty past")
                        r"|^\W*(?:and |so |ok(?:ay)?,? )?(?:what|the) time"
                        r"(?: now| please| exactly| is it now)?\W*$"
                        r"|^\W*time,? please\W*$|\bwhat time now\b", re.I)
_DIFFERENCE = re.compile(r"\b(?:time difference|difference in time|how many hours ahead|"
                         r"how far ahead|how many hours behind|różnica czasu|różnica czasowa)\b",
                         re.I)
_ASKED_IN = re.compile(r"\b(?:what time (?:is it|will it be|would it be|is that|is this)|"
                       r"what's the time|what is the time|time is it|która (?:jest )?godzina|"
                       r"która będzie)\s+(?:then\s+|there\s+)?(?:in|w|we)\s+(?P<place>" +
                       _PLACE_RE.pattern[3:-3] + r")\b", re.I)
_HERE = re.compile(r"\b(here|irish time|our time|local time|in ireland|tutaj|u nas|"
                   r"czasu irlandzkiego|czasu polskiego)\b", re.I)


_ONES = ("", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
         "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
         "eighteen", "nineteen")
_TENS = ("", "", "twenty", "thirty", "forty", "fifty")


def _word(n: int) -> str:
    return _ONES[n] if n < 20 else _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")


def time_in_words(h: int, m: int) -> str:
    """ "eight fifty-two in the evening", "half past seven in the morning", "midnight"."""
    if (h, m) == (0, 0):
        return "midnight"
    if (h, m) == (12, 0):
        return "noon"
    part = ("in the morning" if h < 12 else "in the afternoon" if h < 18
            else "in the evening" if h < 22 else "at night")
    twelve = h % 12 or 12
    if m == 0:
        spoken = f"{_word(twelve)} o'clock"
    elif m == 15:
        spoken = f"quarter past {_word(twelve)}"
    elif m == 30:
        spoken = f"half past {_word(twelve)}"
    elif m == 45:
        spoken = f"quarter to {_word(h % 12 + 1)}"
    else:
        spoken = f"{_word(twelve)} {'oh-' + _word(m) if m < 10 else _word(m)}"
    return f"{spoken} {part}"


def local_time(now: datetime) -> str:
    return (f"the time here is {now:%H:%M} ({now.strftime('%-I:%M %p').lower()}), in words: "
            f"{time_in_words(now.hour, now.minute)}, {now:%A %-d %B %Y}")


def calculate_from_text(text: str, now: datetime | None = None,
                        spec: dict | None = None) -> tuple[str, str] | None:
    """(kind, result line) for a message that asks for a calculation; kind "none"
    means it clearly asks but could not be worked out. None: not a calculation.
    spec, if given, is filled with what was calculated — for follow-ups."""
    now = now or now_local()
    spec = spec if spec is not None else {}
    said = words_to_digits(text.strip())
    low = said.lower()
    try:
        found = _base_from_text(low, spec)
        if found:
            return found
        m = _COMPOUND.search(low)
        if m:
            joined = " and " if " and " in m.group(0) else (", " if "," in m.group(0) else " ")
            line, result, unit = convert_compound(
                float(m.group("v1")), m.group("a1"), float(m.group("v2")), m.group("a2"),
                m.group("b"), joined)
            spec.update(kind="units", value=result, a=unit, b=unit)
            return "units", line
        m = _CONVERT.search(low) or _HOW_MANY.search(low) or _HOW_MANY_PL.search(low)
        if m:
            v = m.group("v")
            value = float(v) if v and v[0] in "-0123456789" else 1.0
            line = convert_units(value, m.group("a"), m.group("b"))
            spec.update(kind="units", value=value, a=m.group("a"), b=m.group("b"))
            return "units", line
        places = [p for p in _PLACE_RE.findall(low)]
        m = _DIFFERENCE.search(low)
        if m and len(places) >= 2:
            return "zones", time_difference(places[0], places[1], now)
        timed = re.search(r"\d\s*(?:am|pm|a\.m\.|p\.m\.)|\d:\d\d", low)
        if _WORLD.search(low) or (places and timed):
            clock = _CLOCK.search(re.sub(r"\b(?:in|w)\s+\d+\s+(?:days?|hours?)", "", low))
            at = clock.group(0) if clock and (clock.group("m") or clock.group("ap")) else None
            if places:
                # which place is asked about ("what time is it in X") and which one the
                # given time belongs to ("6 pm in X", "X at 6 pm", "their time")
                dest = _ASKED_IN.search(low)
                dest = dest.group("place") if dest and dest.group("place") in places else None
                if at is None:
                    line = world_time(dest or places[0], None, None, now)
                    spec.update(kind="zones", place=dest or places[0], at=None, src=None)
                    return "zones", line
                others = [p for p in places if p != dest]
                if dest:
                    src = others[0] if others else None
                elif len(places) >= 2:
                    dest, src = places[1], places[0]
                else:
                    dest, src = str(now.tzinfo), places[0]            # T there -> here
                line = world_time(dest, at, src, now)
                spec.update(kind="zones", place=dest, at=at, src=src)
                return "zones", line
            if re.search(r"\b(?:in|w|we)\s+[A-ZŁŚŻ][a-ząćęłńóśźż]+", said):
                return "none", "that place's time zone is not known"
            if _NOW_ASKED.search(low):
                spec.update(kind="time")
                return "time", local_time(now)
        m = _AGO.search(low)
        if m:
            unit = m.group("unit") or {"minut": "minutes", "godzin": "hours", "dni": "days",
                                       "tygodni": "weeks"}.get(m.group("unit_pl") or "")
            target = m.group("target") or m.group("target_pl")
            line = time_since(target, unit, now)
            spec.update(kind="since", target=target, unit=unit)
            return "dates", line
        m = _SINCE.search(low)
        if m:
            line = time_since(m.group("target"), m.group("unit"), now)
            spec.update(kind="since", target=m.group("target"), unit=m.group("unit"))
            return "dates", line
        m = _UNTIL.search(low)
        if m:
            unit = m.group("unit") or {"minut": "minutes", "godzin": "hours", "dni": "days",
                                       "tygodni": "weeks"}.get(m.group("unit_pl") or "")
            target = m.group("target") or m.group("target_pl")
            line = time_until(target, unit, now)
            spec.update(kind="until", target=target, unit=unit)
            return "dates", line
        m = _UNTIL_SHORT.search(low)
        target = m and (m.group("target") or m.group("target2") or m.group("target3"))
        if target and parse_target(target, now):
            line = time_until(target, m.group("unit"), now)
            spec.update(kind="until", target=target, unit=m.group("unit"))
            return "dates", line
        m = _AFTER.search(low)
        if m:
            n, unit = (m.group("n"), m.group("unit")) if m.group("n") else \
                (m.group("n2"), m.group("unit2"))
            spec.update(kind="after")
            return "dates", date_after(int(n), unit, now)
        m = _WHEN_IS.search(low)
        if m and _NAMED_HIT.search(m.group("target")) and \
                parse_target(m.group("target"), now):
            spec.update(kind="when")
            return "dates", when_is(m.group("target"), now)
        m = _DOW.search(low)
        if m and parse_target(m.group("target"), now):
            spec.update(kind="dow")
            return "dates", day_of_week(m.group("target"), now)
        line = clock_plus(low)
        if line:
            spec.update(kind="clock")
            return "time", line
        # or a sum said bare: "339 divided by 11." (spoken_expression takes
        # nothing but the sum and the fillers)
        if _ARITH_LEAD.search(low) or re.search(r"\d\s*[-+*/×÷^]\s*\d", low) \
                or re.search(r"\d", low):
            expr = spoken_expression(_ARITH_LEAD.sub(" ", low))
            if expr:
                line = calculate(expr)
                spec.update(kind="arithmetic", value=evaluate(expr))
                return "arithmetic", line
    except CalcError as exc:
        return "none", str(exc)
    if _UNTIL.search(low) or _SINCE.search(low) or _AGO.search(low):
        return "none", "the date or time asked about could not be read"
    return None


# ------------------------------------------------------------- follow-ups ----
# A short message right after a calculation that changes one part of it: "and in
# US pints?", "what about 20?", "in hours?", "and Halloween?", "divided by 2?",
# "In Beijing?", "and at 9 am?". Without these Qwen extrapolated — five wrong
# world times in a row after "In Beijing?".

_LEAD = re.compile(r"^(?:(?:and|what about|how about|ok(?:ay)?|so|now|then|a co z|a|i|oraz)"
                   r"\b[\s,]*)+")
_UNITS_Q = re.compile(r"(?:how (?:many|much)\s+(?P<b>[\w .'-]+?)\s+(?:is that|is it|would "
                      r"that be|are there)|(?:in|into|to|as|w|na)\s+(?P<b2>[\w .'-]+))")
_NUMBER_Q = re.compile(r"(?:for\s+)?(?P<v>-?[\d.,]+)\s*(?P<a>[a-z][\w .'-]*)?")
_SPAN_Q = re.compile(r"(?:in|how many)\s+(?P<u>" + _SPAN_UNITS + r")(?:\s+(?:is that|is it))?")
_OP_Q = re.compile(r"(?P<op>plus|minus|times|multiplied by|divided by|over|to the power of|"
                   r"\+|-|\*|x|/|×|÷)\s*(?P<n>-?[\d.]+)")
_PERCENT_Q = re.compile(r"(?P<p>[\d.]+)\s*(?:%|percent|per cent) of (?:that|it|this)")
_POWER_Q = {"squared": "^2", "cubed": "^3", "half of that": "/2", "half of it": "/2",
            "double that": "*2", "double it": "*2", "twice that": "*2"}
_AT_Q = re.compile(r"(?:at\s+)?(?P<c>\d{1,2}(?:[:.]\d\d)?\s*(?:am|pm|a\.m\.|p\.m\.)?|noon|"
                   r"midnight|midday)")


def calculate_follow_up(text: str, last: dict, now: datetime | None = None,
                        spec: dict | None = None) -> tuple[str, str] | None:
    """The last calculation (its spec from calculate_from_text) with one part
    changed by a short follow-up; None when the message is not one."""
    now = now or now_local()
    spec = spec if spec is not None else {}
    said = words_to_digits(text.strip())
    low = said.lower().strip(" ?.!")
    if not low or len(low.split()) > 7:
        return None
    body = _LEAD.sub("", low).strip(" ,?.!")
    kind = last.get("kind")
    try:
        if kind == "base":                           # "and in binary?", "and 1024?"
            m = re.fullmatch(rf"(?:in |to |as |na )?(?P<b>{_BASE_RE})", body, re.I)
            if m:
                return _base_from_text(f"{last['n']} to {m.group('b')}", spec)
            m = re.fullmatch(rf"(?:and |for )?(?P<v>{_BASE_NUM})", body, re.I)
            if m:
                return _base_from_text(
                    f"{_BASE_NAME[last['src']]} {m.group('v')} to {_BASE_NAME[last['to']]}", spec)
        elif kind == "units":
            m = _UNITS_Q.fullmatch(body)
            if m:
                b = (m.group("b") or m.group("b2")).strip()
                spec.update(last, b=b)
                return "units", convert_units(last["value"], last["a"], b)
            m = _NUMBER_Q.fullmatch(body)
            if m:
                value = float(m.group("v").replace(",", ""))
                a = (m.group("a") or last["a"]).strip()
                spec.update(last, value=value, a=a)
                return "units", convert_units(value, a, last["b"])
        elif kind in ("until", "since"):
            m = _SPAN_Q.fullmatch(body)
            target, unit = last["target"], last.get("unit")
            if m:
                unit = m.group("u")
            elif parse_target(body, now, past=kind == "since"):
                target = body
            else:
                return None
            spec.update(last, target=target, unit=unit)
            fn = time_until if kind == "until" else time_since
            return "dates", fn(target, unit, now)
        elif kind == "dow":
            if parse_target(body, now):
                spec.update(last)
                return "dates", day_of_week(body, now)
        elif kind == "arithmetic":
            value = last["value"]
            expr = None
            m = _PERCENT_Q.fullmatch(body)
            if m:
                expr = spoken_expression(f"{m.group('p')} percent of {value:g}")
            elif body in _POWER_Q:
                expr = f"({value:g}){_POWER_Q[body]}"
            elif (m := _OP_Q.fullmatch(body)):
                expr = spoken_expression(f"{value:g} {m.group('op')} {m.group('n')}")
            if expr:
                spec.update(kind="arithmetic", value=evaluate(expr))
                return "arithmetic", calculate(expr)
        elif kind in ("zones", "time"):
            place = re.sub(r"^(?:in|w|we)\s+", "", body)
            m = _AT_Q.fullmatch(body)
            if kind == "zones" and last.get("place") and m:          # "and at 9 am?"
                spec.update(last, at=m.group("c"))
                return "zones", world_time(last["place"], m.group("c"), last.get("src"), now)
            if find_place(place):
                at = last.get("at") if kind == "zones" else None
                src = last.get("src") if at else None
                spec.update(kind="zones", place=place, at=at, src=src)
                return "zones", world_time(place, at, src, now)
            # an unknown place said like one ("In Cupertino?"): say so, never guess
            if (body != place or all(w[:1].isupper() for w in _LEAD.sub("", said.strip(
                    " ?.!")).split())) and len(place.split()) <= 3:
                return ("none", f"{place!r} is not a place Mowca knows the time zone of; ask "
                                f"for a nearby big city")
    except CalcError as exc:
        return "none", str(exc)
    return None


# ------------------------------------------------------------------ marks ----
# "Please record this moment, I'll have a follow-up later today": nothing recorded
# it — Qwen only said so, then answered "1 minute 3 seconds" for 4 minutes.
# Marks are kept on disk, to the second, past the conversation's end.

MARKS_KEEP_S = 7 * 86400
_MARK = re.compile(
    r"\b(?:record|mark|note|remember|save|store|log|keep)\s+(?:down\s+)?(?:this|the|that|"
    r"the current|the exact)?\s*(?:moment|time|exact time|point in time|timestamp)\b|"
    r"\bstart (?:a |the )?(?:timer|stopwatch)\b|\bzapamiętaj (?:ten |tę |obecny )?"
    r"(?:moment|czas|godzinę)|\bzanotuj (?:czas|godzinę|moment)", re.I)
_SINCE_MARK = re.compile(
    r"\b(?:since|from)\s+(?:i|we)\s+(?:asked|told)\s+you\s+to\s+(?:record|mark|note|remember|"
    r"save|store|log|keep)|\bsince (?:the|my|that) (?:mark|timer|stopwatch|recorded (?:time|"
    r"moment)|moment you recorded)|\b(?:how long|how much time).{0,30}\b(?:timer|stopwatch)\b|"
    r"\bod (?:kiedy|momentu).{0,40}(?:zapamięt|zanotow)", re.I)
_WHEN_MARK = re.compile(
    r"\b(?:what|which) time (?:did|was) .{0,30}(?:record|mark|note|save|store)\w*|\bwhen did "
    r"i ask you to (?:record|mark|note)|\bwhat (?:time|moment) did you (?:record|mark|note)|"
    # asking ABOUT a recording records nothing: "Did I ask you earlier to record the time?",
    # "Do you remember when I asked you to record the time?" (it recorded a new one)
    r"\b(?:did|have|has) (?:i|we|you)\b.{0,30}\b(?:record|mark|note|save|store|remember)\w*|"
    r"\bwhen (?:i|we) (?:asked|told) you to (?:record|mark|note|save|store|remember|keep)|"
    r"\b(?:remember|recall)\b.{0,30}\b(?:recorded|marked|noted) (?:time|moment)|"
    r"\bkiedy (?:prosiłem|prosiłam|kazałem|kazałam) (?:cię |ci )?(?:zapamięta|zanotowa)",
    re.I)


def marks_path() -> Path:
    from mowca.announce import MOWCA_DIR
    return MOWCA_DIR / "time-marks.json"


def load_marks(path: Path | None = None, now: float | None = None) -> list[dict]:
    """The moments recorded in the last week before `now` (the clock, by default — a
    test with a fixed date aged past the week on its own)."""
    try:
        marks = json.loads((path or marks_path()).read_text())
    except (OSError, ValueError):
        return []
    now = time.time() if now is None else now
    return [m for m in marks if now - m.get("ts", 0) < MARKS_KEEP_S]


def save_marks(marks: list[dict], path: Path | None = None) -> None:
    with contextlib.suppress(OSError):
        (path or marks_path()).write_text(json.dumps(marks[-20:]))


def span_seconds(seconds: float) -> str:
    """ "4 minutes 12 seconds", "2 hours 5 minutes 3 seconds", "38 seconds"."""
    s = round(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    parts = [f"{n} {u}{'s' if n != 1 else ''}"
             for n, u in ((d, "day"), (h, "hour"), (m, "minute"), (s, "second")) if n]
    return " ".join(parts) or "0 seconds"


def time_mark(text: str, now: datetime, path: Path | None = None) -> tuple[str, str] | None:
    """Record a moment, or say how long since the last one / when it was."""
    if _SINCE_MARK.search(text) or _WHEN_MARK.search(text):
        marks = load_marks(path, now.timestamp())
        if not marks:  # a fact, not a failed sum: "no, you haven't"
            return ("mark", "no moment has been recorded (Mowca keeps recorded moments for a "
                            "week) — say so; do not estimate")
        then = datetime.fromtimestamp(marks[-1]["ts"], now.tzinfo)
        when = f"{then:%A %-d %B %Y, %H:%M:%S}"
        if _WHEN_MARK.search(text) and not _SINCE_MARK.search(text):
            today = [datetime.fromtimestamp(m["ts"], now.tzinfo) for m in marks
                     if now.timestamp() - m["ts"] < 86400]
            if len(today) > 1:      # "no, the earlier one": all of today's, oldest first
                return "mark", ("the moments recorded in the last 24 hours, oldest first: "
                                + "; ".join(f"{t:%A %H:%M:%S}" for t in today[-5:]))
            return "mark", f"the moment recorded: {when}"
        return "mark", (f"from the moment recorded ({when}) until now ({now:%H:%M:%S}): "
                        f"{span_seconds((now - then).total_seconds())}")
    if _MARK.search(text):
        marks = load_marks(path, now.timestamp())
        marks.append({"ts": now.timestamp(), "said": text[:120]})
        save_marks(marks, path)
        return "mark", (f"recorded exactly: {now:%A %-d %B %Y, %H:%M:%S} — kept by Mowca, also "
                        f"after this conversation ends")
    return None


# ------------------------------------------------------------ the tool nudge ----
# A question with numbers and units, or clock times and a span, that no rule above
# worked out. Told "never do arithmetic in your head: use the tools", Qwen did it in
# its head anyway and got it wrong (375 g for 3 cups of flour, 0.003003 t
# for 3 litres and 3 kilograms, 19.9 kg for 3 stone 7) — it calls a tool for what it
# can't do itself (a kanji), not for what it believes it can. A note in the message
# naming the tool is an instruction it follows.
_QUANTITY = re.compile(rf"(?<![\w.])\d+(?:\.\d+)?\s*(?:{_UNIT_RE})\b", re.I)
_UNIT_WORD = re.compile(rf"\b(?:{_UNIT_RE})\b", re.I)
_ASKS_HOW = re.compile(r"\b(?:how (?:many|much|long|far|heavy|tall|big)|what(?:'s| is| would| "
                       r"does)(?: that| it| this)? (?:in|come to|make|equal)|convert|"
                       r"(?:in|to) (?:metric|imperial)|ile to|przelicz)\b", re.I)
_CLOCKISH = re.compile(r"\b(?:\d{1,2}(?:[:.]\d\d)?\s*(?:am|pm|a\.m\.|p\.m\.|o'?clock)|"
                       r"(?:half|quarter|\d{1,2}) (?:past|to) \d{1,2}|\d{1,2}[:.]\d\d|noon|"
                       r"midnight|midday)\b", re.I)
_SPAN_WORD = re.compile(r"\b(?:hours?|minutes?|hrs?|mins?|and a half|godzin\w*|minut\w*)\b", re.I)
_TIME_ASK = re.compile(r"\b(?:when (?:do|will|would|does|should|did|am|are)|what time|how long|"
                       r"by what time|get there|get home|be (?:there|back|home)|arrive|land|"
                       r"o której|kiedy)\b", re.I)


def needs_tool(text: str) -> str | None:
    """Which calculation tool a message no rule worked out still calls for — numbers
    with units and a question of amount ("3 cups of flour, how many grams is that?",
    "I'm 6 foot 2 and 13 stone, what's that in metric?"), or clock times with a span
    ("leave at ten past eight, the drive takes an hour and forty — when do I get
    there?"); None when the message is not asking for a figure."""
    low = words_to_digits(text).lower()
    if _BASE_ANY.search(low) and re.search(rf"\b{_BASE_NUM}\b", low):
        return "number_base"
    if _QUANTITY.search(low):
        units = {m.group(0).lower() for m in _UNIT_WORD.finditer(low)}
        if _ASKS_HOW.search(low) or len(units) >= 2:
            return "convert_units or calculate"
    if _CLOCKISH.search(low) and _SPAN_WORD.search(low) and _TIME_ASK.search(low):
        return "calculate (clock times as minutes) or time_until"
    return None


TOOL_NOTE = ("[This asks for an exact figure and no note here gives it: call the {} tool "
             "first and say its result — never work it out in your head.]")
RESULT_NOTE = "[Calculated exactly for this question — use as given, do not recompute: {}]"
BASE_SHOWN = (" The screen shows {}. Say the one asked for, hex as its letters and digits "
              "(0xFF: \"hex F F\"), binary as its digits; do not spell out the others.")
BASE_UNSHOWN = (" It is too long for the screen, so nothing is shown. Say the one asked for, "
                "hex as its letters and digits, binary as its digits.")


def base_screen(lines: dict[int, str], asked: int) -> tuple[list[str], str] | None:
    """What the screen shows for a number in its bases: all three when they fit, else the
    one asked for (wrapped over lines if it must), else nothing — (lines, what to say)."""
    from mowca.panel import render_lines

    three = [lines[10], lines[16], lines[2]]
    if render_lines(three) is not None:
        return three, "it in decimal, hex and binary"
    one = lines[asked]
    wrapped = [one[:2] + one[2:][:8], *(one[2:][i:i + 8] for i in range(8, len(one) - 2, 8))] \
        if one[:2] in _PREFIX and len(one) > 10 else [one]
    if render_lines(wrapped) is not None:
        return wrapped, f"only the {_BASE_NAME[asked]}"
    return None
NO_RESULT_NOTE = ("[This asks for an exact calculation, but it could not be worked out ({}). "
                  "Say you can't calculate that reliably and ask them to rephrase — do not "
                  "guess a number.]")
INSTRUCTION = ("Never do arithmetic, unit conversions, time-zone or date calculations in your "
               "head: use a [Calculated exactly …] note when the message has one, otherwise "
               "the calculation tools; say the result naturally.")


try:
    from mowca.inject import ContextInjector

    class CalcInjector(ContextInjector):
        """A message that clearly asks for a calculation gets the exact result."""

        marks = ("[Calculated exactly", "[This asks for an exact calculation",
                 "[This asks for an exact figure")

        def __init__(self, clock: Callable[[], float] = time.time,
                     log: Callable[[str], None] | None = None,
                     marks: Path | None = None, show: Callable | None = None) -> None:
            super().__init__()
            self._clock, self._log = clock, log
            self._last: dict = {}  # what was last calculated: follow-ups change one part
            self._marks = marks      # where recorded moments are kept (None: ~/.mowca)
            self._show = show        # display.show_text: a number in its bases, on the screen

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca import sun
            from mowca.clock import unstamp

            said = unstamp(text).split("\n")[0]
            # the newest message alone first, the pieces before it joined only when it
            # says nothing alone: "what time is it now?" was answered for Poland, from the
            # TV's "Here's how Poland line up." in a piece before it
            content = messages[-1].get("content") if messages else None
            own = unstamp(content).split("\n")[0] if isinstance(content, str) else said
            now = now_local(self._clock)
            spec: dict = {}
            found = time_mark(said, now, self._marks)
            if found is None and self._last and self._follows_a_calculation(messages):
                # first: "squared?" alone is also a (failing) sum on its own
                found = calculate_follow_up(said, self._last, now, spec)
            if found is None and own != said:
                spec = {}
                found = calculate_from_text(own, now, spec)
            if found is None:
                spec = {}
                found = calculate_from_text(said, now, spec)
            if found is None:
                tool = needs_tool(said)
                if tool is None:
                    return None
                if self._log:
                    self._log(f"calc: no rule — the LLM told to call {tool}")
                return TOOL_NOTE.format(tool)
            kind, line = found
            if kind == "none" and sun.asks(said):
                # "how much time till sunset?": the sun rule has it ("it sets in 7 h 51
                # min") — this note made the LLM say "I can't calculate that reliably"
                # with the answer on the screen
                if self._log:
                    self._log(f"calc: none — {line}; left to the sun rule")
                return None
            if spec:
                self._last = spec
            if self._log:
                self._log(f"calc: {kind} — {line}")
            if kind == "base" and self._show is not None:
                line += self._show_bases(spec)
            return (NO_RESULT_NOTE if kind == "none" else RESULT_NOTE).format(line)

        def _show_bases(self, spec: dict) -> str:
            """The number on the screen in decimal, hex and binary — or the one asked for
            when the three do not fit; the words for the note."""
            import time as _time

            from mowca import glyphs
            from mowca.panel import render_lines

            fit = base_screen(spec["lines"], spec["to"])
            if fit is None:
                return BASE_UNSHOWN
            lines, said = fit
            pixels = render_lines(lines)
            if pixels is None:                      # the fonts are not here
                return BASE_UNSHOWN
            text = " ".join(lines)
            self._show(text, pixels, None)
            glyphs.SHOWN_AT[0], glyphs.LAST_SHOWN[0], glyphs.LAST_TEXT[0] = \
                _time.monotonic(), "text", text
            glyphs.LAST_ABOUT[0] = "the number in decimal, hex and binary"
            if self._log:
                self._log(f"calc: screen — {text}")
            return BASE_SHOWN.format(said)

        @staticmethod
        def _follows_a_calculation(messages: list[dict]) -> bool:
            """The person's previous message got an exact result."""
            earlier = [m.get("content") for m in messages[:-1] if m.get("role") == "user"
                       and isinstance(m.get("content"), str)]
            # a result, or one that could not be worked out ("In Cupertino?"): the
            # chain goes on from the last good calculation
            return bool(earlier) and ("[Calculated exactly" in earlier[-1]
                                      or "[This asks for an exact calculation" in earlier[-1])


except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    CalcInjector = None  # type: ignore[assignment,misc]
