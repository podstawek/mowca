"""Exact calculations: the rules, the numbers, the formats (mowca/calc.py)."""

from __future__ import annotations

import asyncio
import re
from datetime import date, datetime

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import calc

TZ = calc.local_zone()
NOW = datetime(2026, 9, 30, 11, 32, tzinfo=TZ)          # Wednesday, Irish summer time


def ask(text, now=NOW):
    return calc.calculate_from_text(text, now)


@pytest.mark.parametrize(("question", "kind", "expected"), [
    # arithmetic, spoken or typed, English and Polish
    ("What's 17 times 23?", "arithmetic", "17 × 23 = 391"),
    ("What is twenty three plus nineteen?", "arithmetic", "23 + 19 = 42"),
    ("What is 15 percent of 80?", "arithmetic", "15% of 80 = 12"),
    ("what's the square root of 2", "arithmetic", "√(2) = about 1.414"),
    ("Hey Mowca, what's 12 times 12 please?", "arithmetic", "12 × 12 = 144"),
    ("What's 5 plus 5 plus 5?", "arithmetic", "5 + 5 + 5 = 15"),
    ("What's (3 + 4) * 2?", "arithmetic", "(3 + 4) × 2 = 14"),
    ("What is 2 to the power of 10?", "arithmetic", "2 ^ 10 = 1024"),
    ("What's 100 divided by 3?", "arithmetic", "100 ÷ 3 = about 33.33"),
    ("What is 7 squared?", "arithmetic", "7 ^ 2 = 49"),
    ("What's 1,250 minus 375?", "arithmetic", "1250 - 375 = 875"),
    ("What is three point five times two?", "arithmetic", "3.5 × 2 = 7"),
    ("Ile to jest 7 razy 8?", "arithmetic", "7 × 8 = 56"),
    ("Ile jest dwadzieścia trzy dodać siedem?", "arithmetic", "23 + 7 = 30"),
    ("Oblicz 3,5 razy 2", "arithmetic", "3.5 × 2 = 7"),
    # units, Irish defaults
    ("Convert 5 miles to km", "units", "5 miles = about 8.047 km"),
    ("How many ml in 2 cups?", "units", "2 cups = 500 ml"),
    ("180 fahrenheit in celsius", "units", "180 fahrenheit = about 82.22 celsius"),
    ("10 stone in kg", "units", "10 stone = about 63.5 kg"),
    ("how many litres in a gallon", "units", "1 gallon = about 4.546 litres"),
    ("how many ml in a pint", "units", "1 pint = about 568.3 ml"),
    ("2 us cups in ml", "units", "2 us cups = about 473.2 ml"),
    ("100 km/h in mph", "units", "100 km/h = about 62.14 mph"),
    ("20 degrees celsius in fahrenheit", "units", "20 celsius = 68 fahrenheit"),
    ("5 kilometrów na mile", "units", "5 kilometrów = about 3.107 mile"),
    # compound quantities (the ounces alone were converted, Qwen added
    # the stones itself and said 19.9 kg) and "in metric"
    ("How much is 3 stones and 7 ounces in kilograms", "units",
     "3 stones and 7 ounces = about 19.25 kilograms"),
    ("6 foot 2 in cm", "units", "6 foot 2 = about 188 cm"),
    ("five feet eleven inches in metres", "units", "5 feet 11 inches = about 1.803 metres"),
    ("I'm six foot two, what's that in metric?", "units", "6 foot 2 = about 188 centimetres"),
    ("3 stones and 7 ounces, what is that in kilograms?", "units",
     "3 stones and 7 ounces = about 19.25 kilograms"),
    ("13 stone in metric", "units", "13 stone = about 82.55 kilograms"),
    ("2 hours 40 minutes in minutes", "units", "2 hours 40 minutes = 160 minutes"),
    ("3 litres and 3 kilograms in metric tons", "none",
     "litres and kilograms measure different things"),
    # number bases: the one given, the one asked for, then the rest
    ("What's 255 in hex?", "base", "255 (decimal) = 0xFF (hex) = 0b11111111 (binary)"),
    ("convert 1010 binary to decimal", "base",
     "0b1010 (binary) = 10 (decimal) = 0xA (hex)"),
    ("what is 1010 in decimal", "base", "0b1010 (binary) = 10 (decimal) = 0xA (hex)"),
    ("0xFF to binary", "base", "0xFF (hex) = 0b11111111 (binary) = 255 (decimal)"),
    ("hex FF in decimal", "base", "0xFF (hex) = 255 (decimal) = 0b11111111 (binary)"),
    ("FF in decimal", "base", "0xFF (hex) = 255 (decimal) = 0b11111111 (binary)"),
    ("the binary for 42", "base", "42 (decimal) = 0b101010 (binary) = 0x2A (hex)"),
    ("hex value of 4096", "base", "4096 (decimal) = 0x1000 (hex) = 0b1000000000000 (binary)"),
    ("what's 1000 in binary", "base", "1000 (decimal) = 0b1111101000 (binary) = 0x3E8 (hex)"),
    ("255 in octal", "base",
     "255 (decimal) = 0o377 (octal) = 0xFF (hex) = 0b11111111 (binary)"),
    ("255 na szesnastkowo", "base", "255 (decimal) = 0xFF (hex) = 0b11111111 (binary)"),
    ("convert face to decimal", "none",
     "'face' reads as a word, not a hex number — say 'hex face'"),
    ("1010 in binary to hex", "base", "0b1010 (binary) = 0xA (hex) = 10 (decimal)"),
    ("what's 1019 in binary to decimal", "none", "'1019' is not a binary number"),
    # a clock time plus or minus a span (Qwen said 10:10 and 10:15 PM)
    ("If I leave at ten past eight and the drive takes an hour and forty, when do I get there?",
     "time", "8:10 plus 1 hour 40 minutes = 9:50"),
    ("the film starts at 8:30 pm and runs 2 hours 15, what time does it end?", "time",
     "20:30 plus 2 hours 15 minutes = 22:45 (quarter to eleven at night)"),
    ("I have to be there at 9 am and the drive is 40 minutes, when do I need to leave?", "time",
     "09:00 minus 40 minutes = 08:20 (eight twenty in the morning)"),
    ("we set off at half past two, it's a 3-hour drive, when do we arrive?", "time",
     "2:30 plus 3 hours = 5:30"),
    ("the meeting is at 14:00 and lasts an hour and a half, when will it be over?", "time",
     "14:00 plus 1 hour 30 minutes = 15:30 (half past three in the afternoon)"),
    # world time
    ("What time is it in Tokyo?", "zones", "now in Tokyo: Wednesday 19:32 (UTC+09:00)"),
    ("What's the time in New York?", "zones", "now in New York: Wednesday 06:32 (UTC-04:00)"),
    ("What time is it in America?", "zones",
     "now in America (New York time, assumed): Wednesday 06:32 (UTC-04:00)"),
    ("When it's 9 am here what time is it in Warsaw?", "zones", "09:00 here is 10:00 in Warsaw"),
    ("3 pm in New York in Irish time", "zones", "15:00 New York is 20:00 in Irish time"),
    ("Która godzina w Tokio?", "zones", "now in Tokio: Wednesday 19:32 (UTC+09:00)"),
    ("What time is it in Kraków?", "zones", "now in Kraków: Wednesday 12:32 (UTC+02:00)"),
    ("If my flight lands in New York at 6 pm their time, what time is that for my wife back "
     "home?", "zones", "18:00 New York is 23:00 in Irish time"),       # the time is THERE
    ("What time is it in Tokyo when it's 8 pm in London?", "zones",
     "20:00 London is 04:00 the next day in Tokyo"),
    ("when it's 5 pm in Sydney what time is it here?", "zones",
     "17:00 Sydney is 08:00 in Irish time"),
    ("What's the time difference between Dublin and Tokyo?", "zones",
     "Tokyo is 8 hours ahead of Dublin (now 11:32 in Dublin, 19:32 in Tokyo)"),
    ("How much is a pint in litres?", "units", "1 pint = about 0.5683 litres"),
    ("Roughly how many seconds are there in a week?", "units", "1 week = 604800 seconds"),
    ("How many hours in 3 days?", "units", "3 days = 72 hours"),
    ("Ile sekund jest w dobie?", "units", "1 dobie = 86400 sekund"),
    # dates and durations
    ("How many hours until 10 PM?", "dates",
     "from now (Wednesday 11:32) until 10 PM today: 10 hours 28 minutes"),
    ("How long until midnight?", "dates",
     "from now (Wednesday 11:32) until midnight tomorrow: 12 hours 28 minutes"),
    ("How long till Halloween?", "dates",
     "from now (Wednesday 11:32) until Halloween, Saturday 31 October 2026: 31 days"),
    # as Whisper wrote it; the LLM said 35 days on 21 Oct
    ("How long it's till Halloween?", "dates",
     "from now (Wednesday 11:32) until Halloween, Saturday 31 October 2026: 31 days"),
    ("How many days do we have till Christmas?", "dates",
     "from now (Wednesday 11:32) until Christmas Day, Friday 25 December 2026: 86 days"),
    ("How many days until Christmas?", "dates",
     "from now (Wednesday 11:32) until Christmas Day, Friday 25 December 2026: 86 days"),
    # the short forms: "Time to Halloween." got the LLM's 45 days, not 5
    ("Time to Halloween.", "dates",
     "from now (Wednesday 11:32) until Halloween, Saturday 31 October 2026: 31 days"),
    ("Days till Christmas?", "dates",
     "from now (Wednesday 11:32) until Christmas Day, Friday 25 December 2026: 86 days"),
    ("Countdown to Halloween", "dates",
     "from now (Wednesday 11:32) until Halloween, Saturday 31 October 2026: 31 days"),
    ("How far away is Christmas?", "dates",
     "from now (Wednesday 11:32) until Christmas Day, Friday 25 December 2026: 86 days"),
    ("Hours until 11:33?", "dates",
     "from now (Wednesday 11:32) until 11:33 AM today: 0 hours 1 minute"),
    ("How many days until Friday?", "dates",
     "from now (Wednesday 11:32) until Friday 2 October: 2 days"),
    ("How long since Easter?", "dates",
     "since Easter Sunday, Sunday 5 April 2026 until now (Wednesday 11:32): 178 days"),
    ("Ile dni do Wigilii?", "dates",
     "from now (Wednesday 11:32) until Christmas Eve (Wigilia), Thursday 24 December 2026: "
     "85 days"),
    ("Ile godzin do północy?", "dates",
     "from now (Wednesday 11:32) until midnight tomorrow: 12 hours 28 minutes"),
    ("What day is Christmas?", "dates", "Christmas Day, 25 December 2026, is a Friday"),
    ("What day of the week is 31 October?", "dates", "31 October 2026, is a Saturday"),
    ("What's the date in 3 weeks?", "dates",
     "3 weeks from today (Wednesday 30 September) is Wednesday 21 October 2026"),
    ("How many weeks until St Patrick's Day?", "dates",
     "from now (Wednesday 11:32) until St Patrick's Day, Wednesday 17 March 2027: 24 weeks"),
])
def test_questions(question, kind, expected):
    got_kind, line = ask(question)
    # times also come spelled out ("…, in words: seven thirty-two in the evening")
    assert (got_kind, re.split(r",? \(?in words: ", line)[0]) == (kind, expected)


@pytest.mark.parametrize("question", [
    "Tell me a joke", "How long is the Howth cliff walk?",
    "What is the capital of Australia?", "I have 3 kids and 2 dogs",
    "What's a good 2-3 hour walk?", "Is 2-3 days enough for Dublin?", "What's COVID-19?",
    "How are you today?", "Should I get a heat pump?", "Czy możesz mi opowiedzieć dowcip?",
    "Time to go.", "Time to eat dinner", "How far is Cork?", "Is it time to go?",
])
def test_not_calculations(question):
    assert ask(question) is None


@pytest.mark.parametrize("question", [
    "What's 5 divided by 0?", "How long until the Grand Brexit Day?",
    "What time is it in Narnia?",
])
def test_clearly_asked_but_not_computable_says_so(question):
    kind, _ = ask(question)
    assert kind == "none"


def test_daylight_saving_is_counted():
    # clocks go back at 02:00 on Sunday 25 October 2026: that night has 25 hours
    evening = datetime(2026, 10, 24, 22, 0, tzinfo=TZ)
    assert calc.time_until("26 October", "hours", evening).endswith(": 27 hours")
    assert calc.world_time("New York", now=datetime(2026, 12, 1, 12, 0, tzinfo=TZ)) \
        .split(", in words")[0].endswith("07:00 (UTC-05:00)")    # both on winter time


def test_easter_dates():
    assert calc.easter(2026) == date(2026, 4, 5)
    assert calc.easter(2027) == date(2027, 3, 28)
    assert calc.easter(2024) == date(2024, 3, 31)


def test_safe_eval_refuses_python():
    for bad in ("__import__('os').system('x')", "open('f')", "2**1000", "[1,2]", "a+1"):
        with pytest.raises(calc.CalcError):
            calc.safe_eval(bad)


def test_words_to_digits():
    assert calc.words_to_digits("one hundred and five apples") == "105 apples"
    assert calc.words_to_digits("two thousand three hundred") == "2300"
    assert calc.words_to_digits("dwadzieścia trzy") == "23"


def test_injector_notes_and_no_result():
    stamp = "[Wednesday 30 September 2026, 11:32 IST (UTC+01:00)] "
    for text, mark in ((stamp + "What's 17 times 23?", "[Calculated exactly"),
                       (stamp + "What's 5 divided by 0?", "[This asks for an exact calculation"),
                       (stamp + "Tell me a joke", None)):
        context = LLMContext(messages=[{"role": "user", "content": text}])
        asyncio.run(run_test(calc.CalcInjector(clock=lambda: NOW.timestamp()),
                             frames_to_send=[LLMContextFrame(context=context)]))
        content = context.get_messages()[0]["content"]
        assert (mark in content) if mark else content == text


def test_the_time_till_sunset_is_left_to_the_sun_rule():
    """calc's "could not be worked out" beside the sun rule's "it sets in
    7 h 51 min" — the voice said "I can't calculate that reliably", the screen 7 h 51."""
    stamp = "[Monday 26 October 2026, 09:26 GMT (UTC+00:00)] "
    for said in ("How much time till sunset?", "How long until sunrise?"):
        context = LLMContext(messages=[{"role": "user", "content": stamp + said}])
        asyncio.run(run_test(calc.CalcInjector(clock=lambda: NOW.timestamp()),
                             frames_to_send=[LLMContextFrame(context=context)]))
        assert context.get_messages()[0]["content"] == stamp + said


@pytest.mark.parametrize(("said", "tool"), [
    # answered in Qwen's head — 375 g, 0.003003 t, 19.9 kg — tools unused
    ("My recipe needs 3 cups of flour, how many grams is that roughly?", "convert_units"),
    ("I'm 6 foot 2 and weigh 13 stone. What's that in metric?", "convert_units"),
    ("it took 2 hours, how many minutes is that", "convert_units"),
    ("5 kg of potatoes cost 4 euro, how much per kg?", "convert_units"),
    ("we leave at 8:10 and the drive is an hour and forty, will we be there for 10?",
     "calculate"),                                   # the clock rule needs a "when": nudged
    ("could you write 255 as a hexadecimal number for me?", "number_base"),
    # not asking for a figure: nothing added
    ("I walked 5 km today", None),
    ("is 15 degrees celsius warm for October?", None),
    ("how many km did you say?", None),
    ("I'll be back at 6 pm", None),
    ("what's the weather like?", None),
    ("Tell me a joke", None),
])
def test_needs_tool(said, tool):
    got = calc.needs_tool(said)
    assert (got is None) if tool is None else (got and got.startswith(tool))
    if tool:
        assert ask(said) is None                        # the rules miss it: hence the nudge


def test_base_follow_ups():
    notes = chain("What's 255 in hex?", "and in binary?", "and 1024?", "in octal", "thanks")
    assert "0xFF (hex)" in notes[0]
    assert notes[1].startswith("[Calculated exactly") and "0b11111111 (binary)" in notes[1]
    assert "1024 (decimal) = 0b10000000000 (binary)" in notes[2]
    assert "0o2000 (octal)" in notes[3]
    assert notes[4] == ""


def test_convert_base_tool():
    assert calc.convert_base("255", "hex") == "255 (decimal) = 0xFF (hex) = 0b11111111 (binary)"
    assert calc.convert_base("ff", "binary", "hex").startswith("0xFF (hex) = 0b11111111")
    assert calc.convert_base("1010", "decimal") == "0b1010 (binary) = 10 (decimal) = 0xA (hex)"
    assert calc.convert_base("1010", "hex", "decimal").startswith("1010 (decimal) = 0x3F2")
    with pytest.raises(calc.CalcError):
        calc.convert_base("255", "roman")
    with pytest.raises(calc.CalcError):
        calc.convert_base("12", "decimal", "binary")


def have_fonts() -> bool:
    from mowca import panel
    return panel.font("5x7") is not None and panel.font("4x6") is not None


def test_base_screen_three_when_they_fit_else_the_one_asked_for():
    if not have_fonts():
        pytest.skip("the panel fonts are not here")
    from mowca import panel
    lines = calc.base_lines(255)
    assert calc.base_screen(lines, 16) == (["255", "0xFF", "0b11111111"],
                                           "it in decimal, hex and binary")
    lines = calc.base_lines(65535)                            # 18-char binary: not all three
    shown, said = calc.base_screen(lines, 16)
    assert shown == ["0xFFFF"] and said == "only the hex"
    shown, said = calc.base_screen(lines, 2)                  # the binary, wrapped by bytes
    assert shown == ["0b11111111", "11111111"] and said == "only the binary"
    pixels = panel.render_lines(["255", "0xFF", "0b11111111"])
    assert pixels and max(y for _, y in pixels) < panel.SCREEN[1] \
        and min(x for x, _ in pixels) >= 0 and max(x for x, _ in pixels) < panel.WIDTH
    assert calc.base_screen(calc.base_lines(2 ** 64), 2) is None   # 66 digits: nothing


def test_injector_shows_the_bases_on_the_screen():
    if not have_fonts():
        pytest.skip("the panel fonts are not here")
    shown = []
    stamp = "[Monday 12 October 2026, 14:00 IST (UTC+01:00)] "
    text = stamp + "What's 255 in hex?"
    context = LLMContext(messages=[{"role": "user", "content": text}])
    asyncio.run(run_test(calc.CalcInjector(clock=lambda: NOW.timestamp(),
                                           show=lambda t, p, rgb=None: shown.append((t, p))),
                         frames_to_send=[LLMContextFrame(context=context)]))
    content = context.get_messages()[0]["content"]
    assert "0xFF (hex)" in content and "The screen shows it in decimal, hex and binary" in content
    assert shown and shown[0][0] == "255 0xFF 0b11111111" and len(shown[0][1]) > 50


def test_injector_nudges_the_llm_to_a_tool():
    stamp = "[Monday 12 October 2026, 12:48 IST (UTC+01:00)] "
    text = stamp + "My recipe needs 3 cups of flour, how many grams is that roughly?"
    context = LLMContext(messages=[{"role": "user", "content": text}])
    asyncio.run(run_test(calc.CalcInjector(clock=lambda: NOW.timestamp()),
                         frames_to_send=[LLMContextFrame(context=context)]))
    content = context.get_messages()[0]["content"]
    assert "[This asks for an exact figure" in content and "convert_units" in content
    # once is enough: a second pass adds nothing
    asyncio.run(run_test(calc.CalcInjector(clock=lambda: NOW.timestamp()),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert context.get_messages()[0]["content"] == content


def test_the_time_here_in_words():
    from datetime import datetime

    from mowca import calc

    now = datetime(2026, 9, 30, 20, 52, tzinfo=calc.local_zone())
    kind, line = calc.calculate_from_text("What time is it?", now)
    assert kind == "time" and "20:52 (8:52 pm), in words: eight fifty-two in the evening" in line
    assert calc.time_in_words(7, 30) == "half past seven in the morning"
    assert calc.time_in_words(20, 45) == "quarter to nine in the evening"
    assert calc.time_in_words(9, 5) == "nine oh-five in the morning"
    assert calc.time_in_words(0, 0) == "midnight"
    assert calc.calculate_from_text("Która jest godzina?", now)[0] == "time"
    assert calc.calculate_from_text("What time is it in Tokyo?", now)[0] == "zones"
    assert calc.calculate_from_text("What time does the backup run?", now) is None


STAMP_FU = "[Wednesday 30 September 2026, 21:28 IST (UTC+01:00)] "


def chain(*questions):
    """Each question through CalcInjector in turn (a new one per run, carrying what it
    remembers — one processor cannot be reused across test pipelines)."""
    now = datetime(2026, 9, 30, 21, 28, tzinfo=calc.local_zone()).timestamp()
    last, messages, notes = {}, [], []
    for q in questions:
        injector = calc.CalcInjector(clock=lambda: now)
        injector._last = last
        messages.append({"role": "user", "content": STAMP_FU + q})
        ctx = LLMContext(messages=messages)
        asyncio.run(run_test(injector, frames_to_send=[LLMContextFrame(context=ctx)]))
        notes.append(ctx.get_messages()[-1]["content"][len(STAMP_FU + q):].strip())
        messages = [*ctx.get_messages(), {"role": "assistant", "content": "ok"}]
        last = injector._last
    return notes


def test_time_zone_follow_ups():
    """ "In Beijing?" after a time-zone answer — Qwen extrapolated five wrong ones."""
    notes = chain("What time is it in Japan now?", "In Beijing?", "And Moscow?",
                  "What about Warsaw?", "In Cupertino?", "Seoul?", "Tell me a joke", "thanks")
    assert "now in Beijing: Thursday 04:28" in notes[1]
    assert "now in Moscow: Wednesday 23:28" in notes[2]
    assert "now in Warsaw: Wednesday 22:28" in notes[3]
    assert "not a place Mowca knows" in notes[4]
    assert "now in Seoul: Thursday 05:28" in notes[5]            # the chain survives
    assert notes[6:] == ["", ""]


def test_follow_ups_for_every_kind():
    units = chain("What's 7.5 litres in pints?", "And in US pints?", "in millilitres?",
                  "How many gallons is that?", "thanks")
    assert "about 15.85 us pints" in units[1] and "7500 millilitres" in units[2]
    assert "about 1.65 gallons" in units[3] and units[4] == ""
    dates = chain("How many days until Christmas?", "in hours?", "And Halloween?")
    assert "2043 hours" in dates[1] and "until Halloween" in dates[2]
    sums = chain("What's 17 times 23?", "and divided by 2?", "plus 10", "and 15% of that?",
                 "squared?", "okay")
    assert sums[1].endswith("= 195.5]") and sums[2].endswith("= 205.5]")
    assert "15% of 205.5 = about 30.82" in sums[3]
    assert "^ 2 = about 950" in sums[4] and sums[5] == ""
    zones = chain("What time is it in Tokyo when it's 6 pm here?", "and at 9 am?",
                  "In Beijing?")
    assert "02:00 the next day in Tokyo" in zones[0] and "17:00 in Tokyo" in zones[1]
    assert "16:00 in Beijing" in zones[2]
    assert chain("What time is it?", "and in Tokyo?")[1].count("now in Tokyo: Thursday 05:28")
    assert chain("Tell me a joke", "In Beijing?")[1] == ""         # not after a calculation


def test_recorded_moments(tmp_path):
    """ "Record this moment" recorded nothing; "1 minute 3 seconds" was 4 minutes."""
    f = tmp_path / "marks.json"
    t0 = datetime(2026, 10, 2, 7, 13, 21, tzinfo=calc.local_zone())
    later = t0.replace(minute=17, second=33)
    assert "no moment has been recorded" in calc.time_mark(
        "How much time since I asked you to record the time?", t0, f)[1]
    assert "no moment has been recorded" in calc.time_mark(
        "Did I ask you earlier to record the time?", t0, f)[1]
    kind, line = calc.time_mark("Please record this moment of time and store it", t0, f)
    assert kind == "mark" and "07:13:21" in line
    kind, line = calc.time_mark("Okay how much time elapsed since I asked you to record time?",
                                later, f)
    assert line.endswith("until now (07:17:33): 4 minutes 12 seconds")
    assert "07:13:21" in calc.time_mark("What time did I ask you to record?", later, f)[1]
    assert calc.time_mark("What's the time?", later, f) is None
    assert calc.span_seconds(3725) == "1 hour 2 minutes 5 seconds"


def test_asking_about_a_recorded_moment_records_nothing(tmp_path):
    """"Do you remember when I asked you to record the time?" recorded a new moment and
    told that one."""
    f = tmp_path / "marks.json"
    t1 = datetime(2026, 10, 3, 18, 19, 24).astimezone()
    t2 = datetime(2026, 10, 3, 18, 26, 8).astimezone()
    calc.time_mark("okay, can you record this time?", t1, f)
    _, line = calc.time_mark("Do you remember when I asked you to record the time?", t2, f)
    assert line == "the moment recorded: Saturday 3 October 2026, 18:19:24"
    calc.time_mark("record the time again", t2, f)
    _, both = calc.time_mark("What time did I ask you to record?", t2, f)
    assert both.endswith("oldest first: Saturday 18:19:24; Saturday 18:26:08")


@pytest.mark.parametrize(("question", "expected"), [
    # the moving ones by their rule: "Thanksgiving isn't a fixed date"
    ("How many days till Thanksgiving?", "Thanksgiving (US), Thursday 26 November 2026: 31 days"),
    ("How long until Black Friday?", "Black Friday, Friday 27 November 2026: 32 days"),
    ("How many days to St Brigid's Day?", "St Brigid's Day (1 February), Monday 1 February "
     "2027: 98 days"),
    ("How many days to the St Brigid's Day bank holiday?",
     "the St Brigid's Day bank holiday, Monday 1 February 2027: 98 days"),
    ("How many days till Mother's Day?", "Mother's Day (Ireland), Sunday 7 March 2027: 132 days"),
    ("Ile dni do Andrzejek?", "Andrzejki, Monday 30 November 2026: 35 days"),
    ("Time to the October bank holiday?", "the October bank holiday (today): none — it is today"),
])
def test_holidays_that_move(question, expected):
    now = datetime(2026, 10, 26, 15, 58, tzinfo=TZ)        # the October bank holiday
    kind, line = calc.calculate_from_text(question, now)
    assert kind == "dates" and line.endswith(expected)


def test_nth_weekday():
    assert [calc.nth_weekday(y, 11, 3, 4).day for y in (2024, 2025, 2026, 2027)] == \
        [28, 27, 26, 25]
    assert calc.nth_weekday(2026, 10, 0, -1).day == 26
    assert calc.st_brigids(2026).day == 2 and calc.st_brigids(2030).day == 1   # a Friday



@pytest.mark.parametrize(("question", "expected"), [
    # Irish, American and Polish days
    ("Ile dni do Wigilii?", "Christmas Eve (Wigilia), Thursday 24 December 2026: 59 days"),
    ("How many days till Polish Christmas Eve?", "Thursday 24 December 2026: 59 days"),
    ("Ile dni do Dnia Babci?", "Dzień Babci (Grandma's Day), Thursday 21 January 2027: 87 days"),
    ("How long until Dzień Dziadka?", "Friday 22 January 2027: 88 days"),
    ("Ile dni do Dnia Ojca?", "Dzień Ojca (Polish Father's Day), Wednesday 23 June 2027: "
     "240 days"),
    ("How many days till Memorial Day?", "Memorial Day, Monday 31 May 2027: 217 days"),
    ("How many days until Election Day?", "Election Day (US), Tuesday 3 November 2026: 8 days"),
    ("Time to MLK Day", "Martin Luther King Jr. Day, Monday 18 January 2027: 84 days"),
    ("How many days until the Fourth of July?", "Independence Day (US), Sunday 4 July 2027: "
     "251 days"),
    ("How many days until the clocks change?", "Sunday 28 March 2027: 153 days"),
    ("Ile dni do Zaduszek?", "All Souls' Day, Monday 2 November 2026: 7 days"),
    ("How many days to Christmas next year?", "Christmas Day, Saturday 25 December 2027: "
     "425 days"),
    ("How many days till Thanksgiving this year?", "Thursday 26 November 2026: 31 days"),
])
def test_more_named_days(question, expected):
    now = datetime(2026, 10, 26, 15, 58, tzinfo=TZ)
    kind, line = calc.calculate_from_text(question, now)
    assert kind == "dates" and line.endswith(expected)


@pytest.mark.parametrize(("question", "expected"), [
    ("When is Thanksgiving this year?",
     "Thanksgiving (US) is on Thursday 26 November 2026 — in 31 days"),
    ("When do the clocks go forward?", "the clocks going forward (Ireland and Poland) is on "
     "Sunday 28 March 2027 — in 153 days"),
    ("Kiedy wypada Wielkanoc w przyszłym roku?",
     "Easter Sunday is on Sunday 28 March 2027 — in 153 days"),
    ("When is the October bank holiday?", "the October bank holiday is today, Monday 26 "
     "October 2026"),
    ("When is the next bus?", None),
    ("When is my birthday?", None),
])
def test_when_is_a_named_day(question, expected):
    now = datetime(2026, 10, 26, 15, 58, tzinfo=TZ)
    got = calc.calculate_from_text(question, now)
    assert (got[1] if got else None) == expected


def test_the_newest_message_alone_first():
    """"Can you tell me what time is it now?" got the time in Poland — the
    TV's "Here's how Poland line up." was a piece joined in front of it."""
    inj = calc.CalcInjector(clock=lambda: NOW.timestamp())
    messages = [{"role": "user", "content": "Here's how Poland line up."},
                {"role": "user", "content": "Can you tell me what time is it now?"}]
    note = asyncio.run(inj.note("Here's how Poland line up. Can you tell me what time is "
                                "it now?", messages))
    assert "the time here is 11:32" in note and "Poland" not in note
    messages = [{"role": "user", "content": "What time is it"},
                {"role": "user", "content": "in Tokyo?"}]   # split: the pieces joined
    assert "Tokyo" in asyncio.run(calc.CalcInjector(clock=lambda: NOW.timestamp()).note(
        "What time is it in Tokyo?", messages))


def test_a_sum_said_bare_or_after_a_word_to_the_last_answer():
    """neither reached the rule, and the LLM passed calculate() '34.09.'."""
    assert calc.calculate_from_text("Cool. Can you tell me how much is 375 divided by 11?") \
        == ("arithmetic", "375 ÷ 11 = about 34.09")
    assert calc.calculate_from_text("339 divided by 11.")[0] == "arithmetic"
    assert calc.calculate_from_text("I ran 5 km today") is None
    assert calc.calculate_from_text("Set a timer for 20 seconds") is None


def test_time_until_a_distance_says_how_to_work_out_a_journey():
    with pytest.raises(calc.CalcError, match="distance divided by the speed"):
        calc.time_until("31.07 miles")
