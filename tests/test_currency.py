"""Currency conversion at the ECB's rates (mowca/currency.py) — asked for, dated, never
from memory ("37 PLN is about 8.60 euros", was a guess)."""

from __future__ import annotations

import asyncio

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import currency
from mowca.external import Unavailable

RATES = {"amount": 1.0, "base": "EUR", "date": "2026-10-09",
         "rates": {"AUD": 1.6052, "CAD": 1.5942, "CHF": 0.9313, "CZK": 24.369, "DKK": 7.4751,
                   "GBP": 0.84763, "HUF": 365.08, "JPY": 177.34, "NOK": 10.7155, "PLN": 4.3835,
                   "SEK": 11.1675, "USD": 1.1206}}
NOW = 1791900000.0


class FakeExt:
    def __init__(self, fail=False, age=0.0):
        self.fail, self.age, self.calls = fail, age, []

    async def aget_json(self, sid, endpoint, fallback=True, **params):
        self.calls.append((sid, endpoint, params))
        if self.fail:
            raise Unavailable("frankfurter.app (ECB exchange rates) is not reachable right now")
        return RATES, self.age


def desk(fail=False, age=0.0):
    d = currency.RatesDesk(FakeExt(fail, age), clock=lambda: NOW, log=lambda m: None)
    asyncio.run(d.refresh())
    return d


@pytest.mark.parametrize(("said", "want"), [
    ("how much euro is 37 pln", (37, "PLN", "EUR")),
    ("How much is 37 złoty in euro?", (37, "PLN", "EUR")),
    ("37 zł in euro", (37, "PLN", "EUR")),
    ("what's 30usd in eur", (30, "USD", "EUR")),
    ("$50 in euro", (50, "USD", "EUR")),
    ("€20 in pounds", (20, "EUR", "GBP")),
    ("convert 100 euros to złoty", (100, "EUR", "PLN")),
    ("how many dollars do I get for 250 euro?", (250, "EUR", "USD")),
    ("how much is a hundred pounds in euro", (100, "GBP", "EUR")),
    ("1,250 euro in dollars", (1250, "EUR", "USD")),
    ("3,50 euro in złoty", (3.5, "EUR", "PLN")),
    ("2k swiss francs in euro", (2000, "CHF", "EUR")),
    ("ile to jest 100 euro w złotówkach", (100, "EUR", "PLN")),
    ("przelicz 200 złotych na euro", (200, "PLN", "EUR")),
    ("what's the pound to euro rate?", (None, "GBP", "EUR")),
    ("euro to dollar exchange rate", (None, "EUR", "USD")),
    ("what's the złoty worth today?", (None, "PLN", "EUR")),
    ("kurs funta", (None, "GBP", "EUR")),
    ("how much is the dollar now", (None, "USD", "EUR")),
])
def test_parse(said, want):
    assert currency.parse(said) == want


@pytest.mark.parametrize("said", [
    "5 pounds in kg",                         # weight: the calc rule's
    "I weigh 13 stone, how many pounds is that",
    "I paid 20 euro for it",
    "it costs 50 dollars",
    "the dollar is strong",
    "5 euro and 3 dollars",                   # two sums: nothing to convert
    "what's the weather like?",
    "won the match",
])
def test_not_a_conversion(said):
    assert currency.parse(said) is None


def test_euro_rates_alone():
    assert currency.asks_rates("what's the euro rate?")
    assert currency.asks_rates("kurs euro")
    assert not currency.asks_rates("50 euro")
    note = currency.answer(desk(), "what's the euro rate today?")
    assert note.startswith("[Calculated exactly")
    assert "1 EUR = 1.121 USD, 0.8476 GBP, 4.383 PLN" in note


def test_convert_and_rate_lines():
    d = desk()
    line = d.convert(37, "PLN", "EUR")
    assert line == "37.00 PLN (Polish złoty) = about 8.44 EUR (euro) (1 EUR = 4.383 PLN)"
    assert d.convert(50, "USD", "EUR").startswith("50.00 USD (US dollar) = about 44.62 EUR")
    assert d.convert(1250, "EUR", "USD").startswith("1,250 EUR (euro) = about 1,400.75 USD")
    assert "1 GBP (British pound) = 1.18 EUR (euro); 1 EUR = 0.8476 GBP" in \
        d.rate_line("GBP", "EUR")
    with pytest.raises(LookupError):
        d.convert(1, "EUR", "XYZ")


def test_answer_notes():
    d = desk()
    note = currency.answer(d, "how much is 37 złoty in euro?")
    assert note.startswith("[Calculated exactly for this question")
    assert "about 8.44 EUR" in note and "never name the source" in note
    assert "October" not in note and "Central Bank" not in note    # the source: not said
    assert currency.answer(d, "tell me a joke") is None
    assert "1 GBP (British pound) = 1.18 EUR" in currency.answer(d, "the pound to euro rate")
    # a currency the ECB does not list
    assert currency.answer(d, "100 euro in rupees").startswith("[This asks for an exact")
    # no rates at all: say so, never guess
    note = currency.answer(desk(fail=True), "how much is 37 złoty in euro?")
    assert "no exchange rates are available" in note and "do not guess" in note
    # a kept copy, days older than it should be (offline): said, briefly
    old = desk(age=3 * 86400)
    assert "The rates are from Friday 9 October" in currency.answer(old, "37 pln in euro")
    assert "a few days old" in currency.tool(old).run(37, "pln", "euro")


def test_tool():
    t = currency.tool(desk())
    assert t.name == "convert_currency"
    assert t.run(37, "pln", "euro").startswith("37.00 PLN (Polish złoty) = about 8.44 EUR")
    assert t.run(10, "dollars", "złoty").startswith("10.00 USD (US dollar) = about 39.12 PLN")
    assert t.run(1, "EUR", "doubloons").startswith("no rate for doubloons")
    assert "no exchange rates are available" in currency.tool(desk(fail=True)).run(1, "EUR", "USD")


def test_injector_notes_before_the_calc_rule():
    from mowca import calc
    stamp = "[Monday 12 October 2026, 12:40 IST (UTC+01:00)] "
    for text, has in ((stamp + "how much euro is 37 pln", "about 8.44 EUR"),
                      (stamp + "5 pounds in kg", "2.268 kg"),           # weight: calc's
                      (stamp + "£5 in euro", "5.00 GBP (British pound) = about 5.90 EUR")):
        context = LLMContext(messages=[{"role": "user", "content": text}])
        asyncio.run(run_test(currency.CurrencyInjector(desk(), log=lambda m: None),
                             frames_to_send=[LLMContextFrame(context=context)]))
        asyncio.run(run_test(calc.CalcInjector(clock=lambda: NOW),
                             frames_to_send=[LLMContextFrame(context=context)]))
        content = context.get_messages()[0]["content"]
        assert has in content, content
        assert content.count("[Calculated exactly") == 1          # one note, not two
