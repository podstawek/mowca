"""Currency conversion at the European Central Bank's reference rates — "how much is 37
złoty in euro?", "$50 in euro", "what's the pound to euro rate?" (asked;
the fast LLM had answered "37 PLN is about 8.60 euros" from memory, a stale guess).

The rates come from frankfurter.app (external.toml [sources.frankfurter]): the ECB's
daily reference rates, about thirty currencies against the euro, published on working
days around 16:00 CET — so on a Monday morning the rates are Friday's, and that is
right. A RatesDesk reads them at start and every REFRESH_S and keeps the last good copy
(the external client's cache survives a restart). The answer is the amount, said plainly;
the source and the rates' date are not said with it — "where do
you get your rates?" is answered by introspect.py from external.toml's `about` — except
that rates more than a day older than they should be (offline) are said to be a few days
old. Without rates at all Mowca says it can't, and does not guess.

A rule (CurrencyInjector) catches the clear phrasings before the LLM and appends a
[Calculated exactly …] note — the same mark as calc.py's, so the calc rule leaves the
message alone (no "pounds to kilograms"); the convert_currency tool is for the rest.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from datetime import date

from mowca.external import Unavailable

SOURCE = "frankfurter"
REFRESH_S = 3 * 3600.0          # the ECB publishes once a working day; checked every 3 h
BASE = "EUR"

NAMES = {"AUD": "Australian dollar", "BRL": "Brazilian real", "CAD": "Canadian dollar",
         "CHF": "Swiss franc", "CNY": "Chinese yuan", "CZK": "Czech koruna",
         "DKK": "Danish krone", "EUR": "euro", "GBP": "British pound", "HKD": "Hong Kong dollar",
         "HUF": "Hungarian forint", "IDR": "Indonesian rupiah", "ILS": "Israeli shekel",
         "INR": "Indian rupee", "ISK": "Icelandic króna", "JPY": "Japanese yen",
         "KRW": "South Korean won", "MXN": "Mexican peso", "MYR": "Malaysian ringgit",
         "NOK": "Norwegian krone", "NZD": "New Zealand dollar", "PHP": "Philippine peso",
         "PLN": "Polish złoty", "RON": "Romanian leu", "SEK": "Swedish krona",
         "SGD": "Singapore dollar", "THB": "Thai baht", "TRY": "Turkish lira",
         "USD": "US dollar", "ZAR": "South African rand"}

# how people say them (English and Polish), longest first when matching
_WORDS: dict[str, str] = {
    "EUR": r"euros?|eur|€|euro|eurach|eurem",
    "USD": r"(?:us|u\.s\.|american|united states) dollars?|usd|\$|bucks?|dollars?|dolar\w*|"
           r"dolców|dolce",
    "GBP": r"(?:british |uk |english )?pounds? sterling|pounds?|gbp|£|quid|sterling|funt\w*",
    "PLN": r"polish z[łl]ot\w*|z[łl]oty\w*|z[łl]ote|z[łl]otych|z[łl]ot[óo]wk\w*|z[łl]|pln",
    "CHF": r"swiss francs?|francs?|chf|frank\w*",
    "JPY": r"(?:japanese )?yen|jpy|jen\w*",
    "CNY": r"(?:chinese )?yuan|renminbi|cny|rmb|juan\w*",
    "CZK": r"czech (?:koruna|crowns?|korun\w*)|koruna|czk|koron\w* czesk\w*",
    "SEK": r"swedish (?:krona|kronor|crowns?)|kronor|sek|koron\w* szwedzk\w*",
    "NOK": r"norwegian (?:krone|kroner|crowns?)|nok|koron\w* norwesk\w*",
    "DKK": r"danish (?:krone|kroner|crowns?)|dkk|koron\w* du[ńn]sk\w*",
    "ISK": r"icelandic (?:kr[óo]na|crowns?)|isk|koron\w* islandzk\w*",
    "HUF": r"(?:hungarian )?forints?|huf|forint\w*",
    "RON": r"(?:romanian )?le[ui]|ron|lej\w*",
    "TRY": r"(?:turkish )?lira|try|lir\w*",
    "INR": r"(?:indian )?rupees?|inr|rupi\w*",
    "IDR": r"(?:indonesian )?rupiahs?|idr",
    "ZAR": r"(?:south african )?rand|zar",
    "BRL": r"(?:brazilian )?rea(?:l|is)|brl",
    "MXN": r"mexican pesos?|mxn",
    "PHP": r"philippine pesos?|php",
    "ILS": r"(?:israeli )?(?:new )?shekels?|ils|szekl\w*",
    "KRW": r"(?:south )?korean won|won|krw",
    "THB": r"(?:thai )?baht|thb",
    "MYR": r"(?:malaysian )?ringgit|myr",
    "CAD": r"canadian dollars?|cad|dolar\w* kanadyjsk\w*",
    "AUD": r"australian dollars?|aud|dolar\w* australijsk\w*",
    "NZD": r"new zealand dollars?|nzd",
    "HKD": r"hong kong dollars?|hkd",
    "SGD": r"singapore dollars?|sgd",
}
# the specific dollars before the plain one, "pound sterling" before "pound"
_ORDER = ["CAD", "AUD", "NZD", "HKD", "SGD", "MXN", "PHP", *[c for c in _WORDS
                                                             if c not in ("CAD", "AUD", "NZD",
                                                                          "HKD", "SGD", "MXN",
                                                                          "PHP")]]
_MENTION = re.compile("|".join(f"(?P<{c}>\\b(?:{_WORDS[c]})\\b|(?<=\\d)(?:{_WORDS[c]})\\b)"
                               if c not in ("EUR", "USD", "GBP", "PLN") else
                               f"(?P<{c}>(?:{_WORDS[c]})(?![a-ząćęłńóśźż]))"
                               for c in _ORDER), re.I)
_AMOUNT = re.compile(r"(?P<n>\d+(?:[.,]\d+)*)\s*(?P<scale>k\b|thousand|million|tys\.?|mln)?",
                     re.I)
_ASKS = re.compile(r"\b(?:how (?:much|many)|what(?:'s| is| are| would)|convert|in|to|into|"
                   r"worth|rate|exchange|cost|equals?|make|get|ile|na|w|po|kurs\w*|przelicz\w*|"
                   r"zamie[ńn]\w*|wart\w*)\b|->|=", re.I)
_RATE = re.compile(r"\b(?:rate|exchange|kurs\w*|worth|stands?|at the moment|today|now|"
                   r"dzisiaj|teraz)\b", re.I)
_NOT = re.compile(r"\b(?:kg|kilo\w*|gram\w*|stone|ounce\w*|lbs?|weigh\w*|heavy|pressure|"
                  r"psi|cake|flour|butter|sugar|meat|beef|potato\w*)\b", re.I)


def _clean(text: str) -> str:
    """Numbers before symbols and codes touch them in speech: "$ 50", "50 zł" → one token."""
    return re.sub(r"(?<=\d)\s+(?=(?:zł|pln|eur|usd|gbp)\b)", "", text)


def mentions(text: str) -> list[tuple[int, int, str]]:
    """(start, end, code) of every currency named, in order."""
    out = []
    for m in _MENTION.finditer(text):
        code = m.lastgroup
        if code:
            out.append((m.start(), m.end(), code))
    return out


def _amount_before(text: str, start: int) -> float | None:
    """The number just before a currency word ("37 pln", "€20": the symbol first)."""
    head = text[:start].rstrip()
    m = re.search(r"(?P<n>\d+(?:[.,]\d+)*)\s*(?P<scale>k|thousand|million|tys\.?|mln)?\s*$",
                  head, re.I)
    if not m:
        return None
    return _number(m.group("n"), m.group("scale"))


def _amount_after(text: str, end: int) -> float | None:
    """"$50", "€20", "£5": the symbol, then the number."""
    m = re.match(r"\s*(?P<n>\d+(?:[.,]\d+)*)\s*(?P<scale>k\b|thousand|million)?", text[end:], re.I)
    return _number(m.group("n"), m.group("scale")) if m else None


def _number(n: str, scale: str | None) -> float:
    s = n
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+", s):            # 1,250 — thousands
        s = s.replace(",", "")
    elif s.count(",") == 1 and "." not in s:               # 3,50 — a decimal comma
        s = s.replace(",", ".")
    value = float(s.replace(",", ""))
    scale = (scale or "").lower().rstrip(".")
    if scale in ("k", "thousand", "tys"):
        value *= 1000
    elif scale in ("million", "mln"):
        value *= 1_000_000
    return value


def parse(text: str) -> tuple[float | None, str, str | None] | None:
    """(amount, from, to) for a conversion — "37 pln in euro" → (37, "PLN", "EUR"), "$50
    in euro" → (50, "USD", "EUR"), "how much euro is 100 dollars" → (100, "USD", "EUR");
    a rate question — "the pound to euro rate" → (None, "GBP", "EUR"), "euro rate" →
    (None, "EUR", None). None when the message is not about money changing hands."""
    from mowca.calc import words_to_digits

    low = _clean(words_to_digits(text)).lower()
    found = mentions(low)
    if not found or (_NOT.search(low) and len(found) < 2):
        return None
    if len(found) >= 2:
        if not _ASKS.search(low):
            return None
        (s1, e1, c1), (s2, e2, c2) = found[0], found[1]
        if c1 == c2:
            return None
        a1 = _amount_before(low, s1) if low[s1] not in "$€£" else _amount_after(low, e1)
        a2 = _amount_before(low, s2) if low[s2] not in "$€£" else _amount_after(low, e2)
        if a1 is not None and a2 is not None:
            return None                                  # two sums: not a conversion
        if a2 is not None:
            return a2, c2, c1
        return a1, c1, c2
    s, e, code = found[0]
    if not _RATE.search(low):
        return None
    if _amount_before(low, s) is not None or (low[s] in "$€£" and _amount_after(low, e)):
        return None                                      # "€50 today" is not a rate question
    return None if code == BASE else (None, code, BASE)


def asks_rates(text: str) -> bool:
    """ "What's the euro rate?", "kurs euro" — the euro against the main currencies."""
    low = text.lower()
    found = mentions(low)
    return (len(found) == 1 and found[0][2] == BASE and bool(_RATE.search(low))
            and not re.search(r"\d", low))


def _money(value: float) -> str:
    if value >= 1000:
        return f"{value:,.2f}".rstrip("0").rstrip(".") if value == int(value) else f"{value:,.2f}"
    if value >= 1:
        return f"{value:.2f}"
    return f"{value:.4g}"


def _day(iso: str) -> str:
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return iso
    return d.strftime("%A %-d %B")


class RatesDesk:
    """The ECB's reference rates against the euro, refreshed in the background."""

    def __init__(self, ext, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.ext, self._clock, self._log = ext, clock, log
        self.rates: dict[str, float] = {}
        self.date = ""                          # the rates' own date (ISO)
        self.fetched_at = 0.0                   # when they were read fresh
        self.age_s = 0.0                        # a kept copy's age (0: fresh)
        self.why_not = "not read yet"

    async def refresh(self) -> bool:
        try:
            data, age = await self.ext.aget_json(SOURCE, "latest")
        except Unavailable as exc:
            self.why_not = str(exc)
            self._log(f"currency: {exc}")
            return False
        rates = (data or {}).get("rates") or {}
        if not rates or (data or {}).get("base") != BASE:
            self.why_not = "the rates came back empty"
            self._log("currency: the rates came back empty")
            return False
        self.rates = {k: float(v) for k, v in rates.items()}
        self.rates[BASE] = 1.0
        self.date = str(data.get("date") or "")
        self.age_s = age
        if not age:
            self.fetched_at = self._clock()
        self.why_not = ""
        return True

    async def run(self) -> None:
        while True:
            try:
                if await self.refresh():
                    self._log(f"currency: ECB rates of {self.date}, {len(self.rates) - 1} "
                              f"currencies" + (f" (a kept copy, {self.age_s / 3600:.0f} h old)"
                                               if self.age_s else ""))
            except Exception as exc:  # a bad answer must not stop the refreshing
                self._log(f"currency: refresh error ({type(exc).__name__}: {exc})")
            await asyncio.sleep(REFRESH_S)

    def rate(self, a: str, b: str) -> float:
        """How many b one a buys."""
        if a not in self.rates or b not in self.rates:
            missing = a if a not in self.rates else b
            raise LookupError(f"no rate for {missing} ({NAMES.get(missing, missing)})")
        return self.rates[b] / self.rates[a]

    def stale(self) -> str:
        """A caveat only when newer rates could not be fetched for over a day (offline):
        the rates' own date is otherwise not said — the ECB's Friday rates are the rates
        all weekend and until Monday afternoon."""
        if self.age_s <= 86400:
            return ""
        return (f" The rates are from {_day(self.date)} — newer ones could not be fetched: "
                f"say in a few words that the figure is a few days old.")

    def convert(self, amount: float, a: str, b: str) -> str:
        """"37 PLN (Polish złoty) = about 8.44 EUR (euro) (1 EUR = 4.383 PLN)"."""
        a, b = a.upper(), b.upper()
        rate = self.rate(a, b)
        result = amount * rate
        one = f"1 {a} = {rate:.4g} {b}" if rate >= 1 else f"1 {b} = {1 / rate:.4g} {a}"
        return (f"{_money(amount)} {a} ({NAMES.get(a, a)}) = about {_money(result)} {b} "
                f"({NAMES.get(b, b)}) ({one})")

    def rate_line(self, a: str, b: str | None = None) -> str:
        a = a.upper()
        if b is None:                                   # the euro against the main ones
            others = [c for c in ("USD", "GBP", "PLN", "CHF") if c in self.rates and c != a]
            return f"1 {a} = " + ", ".join(f"{self.rate(a, c):.4g} {c}" for c in others)
        b = b.upper()
        rate = self.rate(a, b)
        return (f"1 {a} ({NAMES.get(a, a)}) = {rate:.4g} {b} ({NAMES.get(b, b)}); "
                f"1 {b} = {1 / rate:.4g} {a}")


# the source and the rate's date are not said with the answer: "where do you
# get your rates?" is answered by introspect.py from external.toml's `about`
RESULT_NOTE = ("[Calculated exactly for this question — use as given, do not recompute: {}. "
               "Say the amount naturally, in one sentence; the rate itself only if they asked "
               "for the rate; never name the source or the rates' date unless asked where the "
               "figure comes from.{}]")
NO_RATES_NOTE = ("[This asks for an exact calculation — a currency conversion — but no "
                 "exchange rates are available right now ({}). Say you can't give the rate at "
                 "the moment — do not guess a number.]")
NO_SUCH_NOTE = ("[This asks for an exact calculation — a currency conversion — but {}: the "
                "rates Mowca has are the ECB's thirty or so currencies. Say so — do not guess "
                "a number.]")


def answer(desk: RatesDesk, text: str) -> str | None:
    """The note for a message about money changing hands, or None."""
    parsed = parse(text)
    rates_only = parsed is None and asks_rates(text)
    if parsed is None and not rates_only:
        return None
    if not desk.rates:
        return NO_RATES_NOTE.format(desk.why_not or "never read")
    try:
        if rates_only:
            return RESULT_NOTE.format(desk.rate_line(BASE), desk.stale())
        amount, a, b = parsed
        if amount is None:
            return RESULT_NOTE.format(desk.rate_line(a, b), desk.stale())
        return RESULT_NOTE.format(desk.convert(amount, a, b or BASE), desk.stale())
    except LookupError as exc:
        return NO_SUCH_NOTE.format(exc)


def tool(desk: RatesDesk):
    from mowca.tools import Tool

    def run(amount: float, from_currency: str, to_currency: str) -> str:
        a = _code(from_currency)
        b = _code(to_currency)
        if a is None or b is None:
            return (f"no rate for {from_currency if a is None else to_currency}: the ECB's "
                    f"rates cover " + ", ".join(sorted(NAMES)))
        if not desk.rates:
            return f"no exchange rates are available right now ({desk.why_not})"
        try:
            return desk.convert(float(amount), a, b) + desk.stale()
        except LookupError as exc:
            return str(exc)

    return Tool("convert_currency", "Convert money between currencies at the European "
                "Central Bank's reference rate (about thirty currencies). Never give an "
                "exchange rate from memory.",
                {"amount": {"type": "number"},
                 "from_currency": {"type": "string", "description": "e.g. PLN, euro, dollars"},
                 "to_currency": {"type": "string", "description": "e.g. EUR, złoty, pounds"}},
                ["amount", "from_currency", "to_currency"], run)


def _code(word: str) -> str | None:
    w = word.strip()
    if w.upper() in NAMES:
        return w.upper()
    found = mentions(w.lower())
    return found[0][2] if found else None


try:
    from mowca.inject import ContextInjector

    class CurrencyInjector(ContextInjector):
        """ "How much is 37 złoty in euro?": the ECB's rate, before the LLM."""

        marks = ("[Calculated exactly", "[This asks for an exact calculation")

        def __init__(self, desk: RatesDesk, log: Callable[[str], None] | None = None):
            super().__init__()
            self._desk, self._log = desk, log or (lambda m: None)

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp

            said = unstamp(messages[-1]["content"]).split("\n")[0]
            if not mentions(_clean(said.lower())):
                return None
            if not self._desk.rates and not self._desk.why_not.startswith("the rates"):
                await self._desk.refresh()          # asked before the first refresh
            note = answer(self._desk, said)
            if note:
                self._log(f"currency: {note[:160]}")
            return note
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    CurrencyInjector = None  # type: ignore[assignment,misc]
