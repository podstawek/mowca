"""The weather from Met Éireann (mowca/weather.py) — asked for, and never made up
("The weather in Cork is sunny with a high of 18°C" answered "Hello")."""

from __future__ import annotations

import asyncio
from datetime import date, datetime

import pytest
from pipecat.frames.frames import LLMContextFrame
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.tests.utils import run_test

from mowca import weather
from mowca.external import Unavailable

NOW = datetime(2026, 10, 3, 7, 30).timestamp()
TODAY = date(2026, 10, 3)
STAMP = "[Saturday 3 October 2026, 07:30 IST (UTC+01:00)] "

ANSWERS = {
    "regional": {"data": {"regionalForecast": {
        "region": "Munster", "issued": "2026-10-03T06:00:00+01:00",
        "today": "Saturday will be a pleasant day with spells of autumn sunshine. Highs 14 to "
                 "17 degrees.",
        "tonight": "Mostly dry and clear early tonight. Lows 5 to 11 degrees.",
        "tomorrow": "Sunday will be cloudy and breezy with patchy rain. Highs 16 to 19."}}},
    "county": {"data": {"countyForecast": {"issued": "2026-10-02T21:00:00", "counties": [{
        "name": "CORK", "days": [
            {"date": "2026-10-03T00:00:00", "min_temp": 10, "max_temp": 14,
             "weather": "sun_with_light_cloud", "wind_dir": "SE", "rainfall_6_18": 0,
             "rainfall_18_6": 0},
            {"date": "2026-10-04T00:00:00", "min_temp": 15, "max_temp": 18,
             "weather": "greycloud", "wind_dir": "SW", "rainfall_6_18": 0.3,
             "rainfall_18_6": 0.2},
            {"date": "2026-10-05T00:00:00", "min_temp": 13, "max_temp": 18,
             "weather": "medium_rain_showers", "wind_dir": "SW", "rainfall_6_18": 1.5,
             "rainfall_18_6": 0}]}]}}},
    "observations": {"data": {"presentObservations": {
        "time": "2026-10-03T07:00:00+01:00", "stations": [
            {"name": "Athenry", "county": "Galway", "temp": {"value": "8"}},
            {"name": "Cork_Airport", "county": "Cork", "temp": {"value": "7"},
             "weather_text": "RECENT FOG", "wind_speed": {"value": "03 "},
             "wind_direction": " E ", "humidity": {"value": " 96 "},
             "rainfall": {"value": " 0.0 "}}]}}},
}


class FakeExt:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    async def aget_json(self, sid, endpoint, fallback=True, **params):
        self.calls.append(params["query"])
        if self.fail:
            raise Unavailable("weather.apis.ie is not reachable right now")
        query = params["query"]
        key = ("regional" if "regionalForecast" in query else "county"
               if "countyForecast" in query else "observations")
        return ANSWERS[key], 0.0


def desk(fail=False):
    d = weather.WeatherDesk(FakeExt(fail), clock=lambda: NOW, log=lambda m: None)
    asyncio.run(d.refresh())
    return d


def test_only_fixed_queries_from_checked_names():
    q = weather.queries("cork", "munster")
    assert "regionalForecast(region: MUNSTER)" in q["regional"]
    assert "countyForecast(counties: [CORK])" in q["county"]
    with pytest.raises(ValueError):
        weather.queries("CORK) { __schema", "MUNSTER")


@pytest.mark.parametrize("said,when", [
    ("What's the weather?", "now"), ("Will it rain tomorrow?", "tomorrow"),
    ("Do I need an umbrella?", "now"), ("How cold is it outside?", "now"),
    ("What's the weather for the weekend?", "days"), ("Will it rain tonight?", "tonight"),
    ("Jaka jest pogoda?", "now"), ("Will it rain on Monday?", "2026-10-05"),
])
def test_asked(said, when):
    assert weather.asks(said) and weather.when_asked(said, TODAY) == when


@pytest.mark.parametrize("said", ["Hello", "How hot is your processor?",
                                  "How's your battery?", "Tell me a joke"])
def test_not_asked(said):
    assert not weather.asks(said)


def test_now_has_the_observation_today_and_the_county():
    note = desk().note("now")
    assert note.startswith("[Weather for Cork, issued Sat 06:00:")
    assert "in Cork at 07:00: 7 °C, recent fog, wind 6 km/h from the east" in note
    assert "Cork Airport" not in note and "Met Éireann" not in note      # the place, no source
    assert "humidity 96%, no rain" in note
    assert "Today (Munster): Saturday will be a pleasant day" in note
    assert "today (Sat 3 Oct): 10 to 14 °C, sun with light cloud" in note
    assert "keeping the figures as given here" in note


def test_tonight_tomorrow_days_and_a_day():
    d = desk()
    assert "Tonight (Munster): Mostly dry" in d.note("tonight")
    tomorrow = d.note("tomorrow")
    assert "Tomorrow (Munster): Sunday" in tomorrow and "15 to 18 °C, grey cloud" in tomorrow
    assert "about 0.5 mm of rain" in tomorrow
    assert d.note("days").count("°C") == 3
    assert "Monday (Mon 5 Oct): 13 to 18 °C, medium rain showers" in d.note("2026-10-05")
    assert "no forecast for that day yet" in d.note("2026-10-12")


def test_nothing_to_say_is_said_plainly():
    note = desk(fail=True).note("now")
    assert "can't be reached right now" in note and "never guess" in note


def test_an_old_observation_is_said_as_of():
    d = desk()
    d._clock = lambda: NOW + 5 * 3600
    assert "in Cork as of Sat 07:00" in d.note("now")


def test_the_rule_and_the_tool():
    d = desk()
    context = LLMContext(messages=[{"role": "user", "content": STAMP + "Will it rain tomorrow?"}])
    asyncio.run(run_test(weather.WeatherInjector(d),
                         frames_to_send=[LLMContextFrame(context=context)]))
    assert "Tomorrow (Munster)" in context.get_messages()[-1]["content"]
    hello = LLMContext(messages=[{"role": "user", "content": STAMP + "Hello"}])
    asyncio.run(run_test(weather.WeatherInjector(d),
                         frames_to_send=[LLMContextFrame(context=hello)]))
    greeted = hello.get_messages()[-1]["content"]
    assert "only if you mention the weather at all" in greeted        # the real one
    assert "7 °C and recent fog in Cork; today 10 to 14 °C" in greeted
    assert "Tonight (Munster)" in asyncio.run(weather.tool(d).run("tonight"))
    # with the sun (mowca/sun.py): the greeting and the weather now say light or dark out
    from types import SimpleNamespace
    the_sun = SimpleNamespace(greeting_note=lambda: "[It is dark out — the sun set at 18:38.]",
                              note=lambda: "[Sun, Cork: the sun rose at 08:00 and set at 18:38.]")
    hello = LLMContext(messages=[{"role": "user", "content": STAMP + "Hello"}])
    asyncio.run(run_test(weather.WeatherInjector(d, sun=the_sun),
                         frames_to_send=[LLMContextFrame(context=hello)]))
    assert hello.get_messages()[-1]["content"].endswith("[It is dark out — the sun set at 18:38.]")
    now = LLMContext(messages=[{"role": "user", "content": STAMP + "What's the weather like?"}])
    asyncio.run(run_test(weather.WeatherInjector(d, sun=the_sun),
                         frames_to_send=[LLMContextFrame(context=now)]))
    assert now.get_messages()[-1]["content"].endswith("\n[Sun, Cork: the sun rose at 08:00 and "
                                                      "set at 18:38.]")
    later = LLMContext(messages=[{"role": "user", "content": STAMP + "Will it rain tomorrow?"}])
    asyncio.run(run_test(weather.WeatherInjector(d, sun=the_sun),
                         frames_to_send=[LLMContextFrame(context=later)]))
    assert "[Sun" not in later.get_messages()[-1]["content"]     # tomorrow: not about now
    assert "Monday" in asyncio.run(weather.tool(d).run("monday"))


def test_the_real_allow_list_has_the_weather():
    from pathlib import Path

    from mowca import external

    sources = external.load_sources(Path(__file__).parents[1] / "external.toml")
    ext = external.External(sources)
    url = ext.url("weather", "graphql", query=weather.queries("CORK", "MUNSTER")["regional"])
    assert url.startswith("https://weather.apis.ie/weather/api?query=%7B")


def test_greetings_get_the_real_weather_line():
    assert weather.greets("Hello") and weather.greets("Good morning, Mowca!")
    assert not weather.greets("Hello, can you tell me how full bigpool is right now please")
    assert "do not mention the weather" in desk(fail=True).greeting_note()


@pytest.mark.parametrize("said", [
    "Stormbreaker", "That's just the wind. Wish.", "It is cold in here", "The rain is loud",
    "My hands are warm", "Rain",
])
def test_a_weather_word_said_in_passing_is_not_a_question(said):
    """"That's just the wind." and the book "Stormbreaker" each had the forecast read out.
    """
    assert not weather.asks(said)


@pytest.mark.parametrize("said", [
    "Is it windy?", "Any snow this week?", "Is it going to be sunny?", "Okay, will it rain later",
    "Czy będzie padać deszcz?", "It is raining?",
])
def test_a_weather_word_in_a_question_is(said):
    assert weather.asks(said)


# ---------------------------------------------------- a place anywhere in Ireland ----
from pathlib import Path  # noqa: E402

from mowca import places  # noqa: E402

DINGLE_XML = (Path(__file__).parent / "data" / "met-dingle.xml").read_text()


@pytest.mark.parametrize("said,place", [
    ("What's the weather in Mizen?", "Mizen"), ("Will it rain in Dingle tomorrow?", "Dingle"),
    ("What is the weather like at Mizen Head this weekend?", "Mizen Head"),
    ("Jaka jest pogoda w Dingle?", "Dingle"),
    ("Weather for Kilmore Quay on Sunday", "Kilmore Quay"),
    ("What's the weather?", None), ("Will it rain in the afternoon?", None),
    ("will it be sunny in the morning", None), ("how cold is it outside", None),
])
def test_the_place_a_weather_question_names(said, place):
    assert weather.place_in(said) == place


def test_the_gazetteer_finds_the_place_meant():
    g = places.Gazetteer()
    assert g.find("Mizen Head", "Cork").lat == pytest.approx(51.449, abs=0.01)   # not Wicklow's
    assert g.find("Mizen", "Cork").name == "Mizen Head"
    assert g.find("Glendalough", "Wicklow").county == "Wicklow"
    assert g.find("Lahinch", "Clare").name == "Lehinch"                          # by its alias
    # the LLM's county wrong: a name in one county only is still found
    assert places.resolve("Carrauntoohil", g, lambda s: ("Carrauntoohil", "Cork")).county == "Kerry"
    assert places.resolve("Inch beach", g, lambda s: ("Inch Beach", "Cork")).name == "Inch"
    assert places.resolve("Narnia", g, lambda s: None) is None


def test_the_point_forecast_is_read_and_told():
    from zoneinfo import ZoneInfo

    now = datetime(2026, 10, 3, 21, 5, tzinfo=ZoneInfo("Europe/Dublin"))
    instants, periods = weather.parse_point(DINGLE_XML)
    assert instants[0]["at"].hour == 21 and instants[0]["temp"] == 13.5 and periods
    [line] = weather.point_lines(DINGLE_XML, "now", now)
    assert line.startswith("Now (21:00): 14 °C, ") and "km/h" in line and "rain" in line
    [tomorrow] = weather.point_lines(DINGLE_XML, "tomorrow", now)
    assert tomorrow.startswith("Tomorrow (Sun 4 Oct, day): ") and "°C" in tomorrow
    assert "mm of rain" in tomorrow or "no rain to speak of" in tomorrow


class PointExt:
    def __init__(self):
        self.calls = []

    async def aget_text(self, sid, endpoint, polite=True, **params):
        self.calls.append((sid, params))
        return DINGLE_XML, 0.0

    async def aget_json(self, sid, endpoint, fallback=True, **params):
        return ANSWERS["county"], 0.0


def place_desk(ext, which=lambda s: ("Dingle", "Kerry")):
    from zoneinfo import ZoneInfo

    clock = datetime(2026, 10, 3, 21, 5, tzinfo=ZoneInfo("Europe/Dublin")).timestamp()
    return weather.PlaceWeather(ext, places.Gazetteer(), which, clock=lambda: clock,
                                log=lambda m: None)


def test_a_place_is_asked_once_and_kept():
    ext = PointExt()
    d = place_desk(ext)
    note = asyncio.run(d.note("Dingle", "now"))
    assert note.startswith("[Weather for Dingle (County Kerry): Now (21:00):")
    assert "call the place Dingle" in note and "Met Éireann" not in note
    asyncio.run(d.note("Dingle", "tomorrow"))                       # kept: no second request
    assert len(ext.calls) == 1 and ext.calls[0] == ("metpoint", {"lat": "52.1408",
                                                                 "long": "-10.2689"})


def test_a_region_gets_its_county_and_nowhere_gets_honesty():
    d = place_desk(PointExt(), which=lambda s: ("Connemara", "Galway") if s == "Connemara"
                   else None)
    assert "no single spot to forecast for, so County Galway's" in asyncio.run(
        d.note("Connemara", "now"))
    assert "not a place in Ireland" in asyncio.run(d.note("Narnia", "now"))


def test_the_rule_sends_a_named_place_to_the_point_forecast():
    d = desk()
    pw = place_desk(PointExt())
    for said, expect in (("What's the weather in Dingle?", "Weather for Dingle (County Kerry)"),
                         ("What's the weather in Cork?", "Weather for Cork, issued")):
        context = LLMContext(messages=[{"role": "user", "content": STAMP + said}])
        asyncio.run(run_test(weather.WeatherInjector(d, places=pw),
                             frames_to_send=[LLMContextFrame(context=context)]))
        assert expect in context.get_messages()[-1]["content"], said
