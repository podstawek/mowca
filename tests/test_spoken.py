"""Units and long numbers in words for the voice (mowca/spoken.py)."""

from __future__ import annotations

import asyncio

import pytest

from mowca.spoken import for_voice, number_words, say_names, say_numbers, say_units


@pytest.mark.parametrize(("text", "said"), [
    ("58 degrees, 171 GB free.", "58 degrees, 171 gigabytes free."),     # "G-bay"
    ("at a steady 60 km/h", "at a steady 60 kilometres an hour"),        # "km slash h"
    ("speeds of 95 km/h or more", "speeds of 95 kilometres an hour or more"),
    ("1 GB left", "1 gigabyte left"),
    ("260 km by road, up the M8", "260 kilometres by road, up the M8"),
    ("12 °C with drizzle", "12 degrees with drizzle"),
    ("11 W, 13.5 V, 2.9 A in", "11 watts, 13.5 volts, 2.9 amps in"),
    ("5 m tall, 20 s left", "5 metres tall, 20 seconds left"),
    ("1,024 MB", "1,024 megabytes"),
])
def test_units_after_a_number_in_words(text, said):
    assert say_units(text) == said


@pytest.mark.parametrize("text", ["7:55 am", "the 1990s", "the A road", "room 4A",
                                  "a 5G phone", "Give me 5 minutes"])
def test_what_is_no_unit_is_left_alone(text):
    assert say_units(text) == text


@pytest.mark.parametrize(("text", "said"), [
    # 11!, read by Chatterbox as odd syllables, with or without commas
    ("39916800.", "thirty-nine million, nine hundred and sixteen thousand, eight hundred."),
    ("It's 39,916,800, right?",
     "It's thirty-nine million, nine hundred and sixteen thousand, eight hundred, right?"),
    ("1,000 people", "one thousand people"),
    ("100005", "one hundred thousand and five"),
    ("12345.67", "twelve thousand, three hundred and forty-five point six seven"),
    ("€1,250,000", "one million, two hundred and fifty thousand euro"),
    ("20! is 2432902008176640000", "20! is about 2.4 quintillion"),
])
def test_long_numbers_in_words(text, said):
    assert say_numbers(text) == said


@pytest.mark.parametrize("text", ["In 1985 and 2026", "1100 divided by 94", "about 74.09",
                                  "192.168.1.42", "version 3.10.12345", "IMG_12345",
                                  "0012345", "1,2345"])
def test_years_short_numbers_and_codes_stay_digits(text):
    assert say_numbers(text) == text


def test_number_words_past_the_named_scales():
    assert number_words(10 ** 40) == "about 1 times ten to the power of 40"
    assert number_words(0) == "zero"


def test_the_voice_gets_units_and_numbers_together():
    said = asyncio.run(for_voice()("171,000 GB free", None))
    assert said == "one hundred and seventy-one thousand gigabytes free"


def test_names_said_as_their_words():
    # "fleythearth"
    assert say_names("The voice runs on macbox.") == "The voice runs on Mac box."
    assert say_names("MacBox's GPU, macbox.station") == "Mac box's GPU, Mac box.station"
    assert say_names("the mac box theory, macboxers") == "the mac box theory, macboxers"
    assert asyncio.run(for_voice()("macbox has 64 GB", None)) == "Mac box has 64 gigabytes"
