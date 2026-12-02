"""The weather, from Met Éireann (via weather.apis.ie) — never made up.

Asked "hello", the LLM once answered "The weather in Cork is sunny with a high of
18°C" from nothing at all. Now the weather is a curated external source
(external.toml [sources.weather]): Met Éireann's data through weather.apis.ie, a GraphQL
service read with fixed queries that only Mowca builds — the LLM never writes one.

- **Read every 30 minutes**, so asking never waits for the Internet: the forecast for
  the region in words (today, tonight, tomorrow — Munster), the county's four days
  (temperatures, conditions, wind, rain in mm — Cork), and the latest hourly
  observation at the nearest station (Cork Airport). Where: [weather] in config.toml.
- **Asked** — "what's the weather?", "will it rain tomorrow?", "do I need an umbrella?",
  "how cold is it outside?", "weather for the weekend", "jaka jest pogoda?" — the
  matching part goes into a note with the figures as Met Éireann gives them; knots are
  turned into km/h here, not by the LLM. The LLM can call weather too.
- **Honest:** an old copy is said "as of …"; no copy at all is said plainly.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta

from mowca.external import Unavailable

SOURCE = "weather"
POINT = "metpoint"            # Met Éireann's point forecast, for places asked about by name
TELL = (" Tell them in one to three spoken sentences, in your own words, keeping the figures "
        "as given here; call the place {place} — never a weather station — and don't say "
        "where the forecast comes from.")
POINT_KEEP_S = 1800.0         # a place's forecast is kept this long
TZ = "Europe/Dublin"
REFRESH_S = 1800.0
STALE_S = 3 * 3600            # older observations are said "as of"
COUNTIES = ("DUBLIN", "WEXFORD", "CORK", "KERRY", "GALWAY", "OFFALY", "MAYO", "DONEGAL",
            "KILDARE", "KILKENNY", "CARLOW", "MONAGHAN", "CAVAN", "WESTMEATH", "CLARE", "MEATH",
            "SLIGO", "LAOIS", "LOUTH", "WATERFORD", "TIPPERARY", "ROSCOMMON", "WICKLOW",
            "LONGFORD", "LEITRIM", "LIMERICK")
REGIONS = ("CONNAUGHT", "ULSTER", "LEINSTER", "MUNSTER", "DUBLIN")


def queries(county: str, region: str) -> dict[str, str]:
    """The only queries Mowca sends: built from checked names, nothing else."""
    county, region = county.upper(), region.upper()
    if county not in COUNTIES or region not in REGIONS:
        raise ValueError(f"[weather] county {county!r} / region {region!r} not known")
    return {
        "regional": f"{{ regionalForecast(region: {region}) {{ region issued today tonight "
                    f"tomorrow }} }}",
        "county": f"{{ countyForecast(counties: [{county}]) {{ issued counties {{ name days "
                  f"{{ date min_temp max_temp weather wind_dir rainfall_6_18 rainfall_18_6 }} }} "
                  f"}} }}",
        "observations": "{ presentObservations { time stations { name county temp { value } "
                        "weather_text wind_speed { value } wind_direction humidity { value } "
                        "rainfall { value } } } }",
    }


def _num(value) -> float | None:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def conditions(code: str) -> str:
    """ "sun_with_light_cloud" -> "sun with light cloud"; "greycloud" -> "grey cloud"."""
    words = code.replace("_", " ").replace("greycloud", "grey cloud").strip()
    return re.sub(r"\s+", " ", words)


def observation(stations: list[dict], name: str) -> dict | None:
    want = name.lower().replace(" ", "_")
    return next((s for s in stations if (s.get("name") or "").lower() == want), None)


def describe_observation(obs: dict, at: str, now: float, place: str = "") -> str:
    """ "Cork Airport at 05:00: 7 °C, recent fog, wind 6 km/h from the east, humidity
    96%, no rain" — knots to km/h here."""
    parts = []
    t = _num((obs.get("temp") or {}).get("value"))
    if t is not None:
        parts.append(f"{t:g} °C")
    text = (obs.get("weather_text") or "").strip()
    if text and text != "--":
        parts.append(text.lower())
    kts = _num((obs.get("wind_speed") or {}).get("value"))
    direction = {"N": "north", "S": "south", "E": "east", "W": "west", "NE": "north-east",
                 "NW": "north-west", "SE": "south-east", "SW": "south-west"}.get(
        (obs.get("wind_direction") or "").strip().upper(), "")
    if kts is not None:
        parts.append("calm" if kts < 1 else f"wind {round(kts * 1.852)} km/h"
                     + (f" from the {direction}" if direction else ""))
    hum = _num((obs.get("humidity") or {}).get("value"))
    if hum is not None:
        parts.append(f"humidity {hum:g}%")
    rain = _num((obs.get("rainfall") or {}).get("value"))
    if rain is not None:
        parts.append("no rain" if rain == 0 else f"rain {rain:g} mm in the last hour")
    when = ""
    try:
        stamp = datetime.fromisoformat(at)
        when = f" at {stamp:%H:%M}"
        if now - stamp.timestamp() > STALE_S:
            when = f" as of {stamp:%a %H:%M}"
    except (TypeError, ValueError):
        pass
    # the place ("in Cork"), not the station: "13 degrees at Cork Airport" was more than
    # anyone asked for
    label = f"in {place}" if place else (obs.get("name") or "the station").replace("_", " ")
    return f"{label}{when}: " + ", ".join(parts)


def describe_day(day: dict, today: date) -> str:
    d = date.fromisoformat(day["date"][:10])
    label = "today" if d == today else "tomorrow" if d == today + timedelta(1) else f"{d:%A}"
    rain = (_num(day.get("rainfall_6_18")) or 0) + (_num(day.get("rainfall_18_6")) or 0)
    return (f"{label} ({d:%a %-d %b}): {day.get('min_temp')} to {day.get('max_temp')} °C, "
            f"{conditions(day.get('weather') or '')}, wind from the {day.get('wind_dir')}, "
            + ("no rain to speak of" if rain < 0.2 else f"about {rain:.1f} mm of rain"))


# ------------------------------------------------------------------ the words ----

# Words that only ever ask about the weather …
_WEATHER = re.compile(
    r"\b(weather|forecast|umbrella|temperature outside|how (?:cold|warm|hot) (?:is it|will it "
    r"be)|(?:cold|warm|hot|chilly|nice) (?:outside|out there)|need a (?:coat|jacket)|pogod\w*|"
    r"parasol\w*|prognoz\w*)\b", re.I)
# … and words that may only be mentioned: "That's just the wind." / "Wish." and the book
# "Stormbreaker" each had the forecast read out — these need a question
_WEATHER_WORD = re.compile(
    r"\b(rain(?:s|ing|y|fall)?|showers?|drizzl(?:e|ing)|sunny|sunshine|fog(?:gy)?|frost(?:y)?|"
    r"snow(?:s|ing|y)?|storms?|stormy|wind(?:s|y)?|gales?|hail|cold|warm|hot|chilly|"
    r"deszcz\w*|śnieg\w*|wiatr\w*|burz[ay]\w*|mgł\w*|zimno|ciepło|słonecz\w*)\b", re.I)
_QUESTION = re.compile(
    r"\?\W*$|^\W*(?:(?:okay|ok|so|and|hey|mowca|tell me)\W+)*(?:will|is|are|was|does|do|"
    r"did|has|any|what|how|when|should|could|can|czy|będzie|jak|kiedy|ile)\b", re.I)
# not the weather: the house's machines and Mowca's own parts run hot too; and a word
# wanted in another language — "Good weather in Japanese." got "did you mean a town in
# Ireland?"
_NOT_WEATHER = re.compile(r"\b(processor|cpu|gpu|disk|battery|pi|machine|server|network|"
                          r"brainstorm\w*|windows|rainbow six)\b|\b(?:in|into|as)\s+(?:japanese|"
                          r"irish|gaelic|polish|french|german|spanish|italian|chinese|latin)\b|"
                          r"\bpo (?:japońsku|irlandzku|angielsku|francusku|niemiecku)\b", re.I)


# a greeting: the LLM likes to add the weather to it, and made it up ("Hello" ->
# "mild with scattered clouds") — so it gets the real one, in one line
_GREETING = re.compile(r"^\W*(hello|hi|hey|hiya|good (?:morning|afternoon|evening)|morning|"
                       r"howdy|dzień dobry|cześć|witaj|hej)\b[\w\s,!.']{0,30}$", re.I)


def greets(said: str) -> bool:
    return bool(_GREETING.match(said))


def asks(said: str) -> bool:
    """A question about the weather — not a weather word said in passing."""
    if _NOT_WEATHER.search(said):
        return False
    return bool(_WEATHER.search(said)
                or (_WEATHER_WORD.search(said) and _QUESTION.search(said)))


def when_asked(said: str, today: date) -> str:
    """ "now" | "tonight" | "tomorrow" | an ISO date | "days" (the next few)."""
    t = said.lower()
    if re.search(r"\btonight|this evening|overnight|dziś wieczorem|w nocy\b", t):
        return "tonight"
    if re.search(r"\btomorrow|jutro\b", t):
        return "tomorrow"
    if re.search(r"\bweekend|week|next few days|coming days|days ahead|tydzień|weekend\b", t):
        return "days"
    for i, name in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday",
                              "saturday", "sunday")):
        if re.search(rf"\b{name}\b", t):
            return (today + timedelta((i - today.weekday()) % 7)).isoformat()
    return "now"


# ------------------------------------------------------------------ the desk ----

class WeatherDesk:
    """The latest forecast and observation, refreshed in the background."""

    def __init__(self, ext, county: str = "CORK", region: str = "MUNSTER",
                 station: str = "Cork_Airport", clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.ext, self.county, self.region, self.station = ext, county, region, station
        self._queries = queries(county, region)
        self._clock, self._log = clock, log
        self.regional: dict | None = None
        self.days: list[dict] = []
        self.obs: tuple[dict, str] | None = None     # (station, its time)
        self.fetched_at = 0.0

    async def refresh(self) -> bool:
        got = False
        for name, query in self._queries.items():
            try:
                data, age = await self.ext.aget_json(SOURCE, "graphql", query=query)
            except Unavailable as exc:
                self._log(f"weather: {name}: {exc}")
                continue
            body = (data or {}).get("data") or {}
            if name == "regional" and body.get("regionalForecast"):
                self.regional = body["regionalForecast"]
                got = True
            elif name == "county" and body.get("countyForecast"):
                counties = body["countyForecast"].get("counties") or []
                self.days = counties[0].get("days", []) if counties else []
                got = True
            elif name == "observations" and body.get("presentObservations"):
                block = body["presentObservations"]
                stations = block.get("stations") or []
                found = observation(stations if isinstance(stations, list) else [stations],
                                    self.station)
                if found:
                    self.obs = (found, block.get("time") or "")
                    got = True
            if got and not age:
                self.fetched_at = self._clock()
        return got

    async def run(self) -> None:
        while True:
            try:
                if await self.refresh():
                    self._log(f"weather: {self.county.title()} forecast and "
                              f"{self.station.replace('_', ' ')} observation read")
            except Exception as exc:  # a bad answer must not stop the refreshing
                self._log(f"weather: refresh error ({type(exc).__name__}: {exc})")
            await asyncio.sleep(REFRESH_S)

    def brief(self) -> str:
        """One line for a greeting: "7 °C and recent fog at Cork Airport; today 10 to 14
        °C, sun with light cloud" — or "" when nothing is known."""
        parts = []
        if self.obs:
            obs = self.obs[0]
            t = _num((obs.get("temp") or {}).get("value"))
            text = (obs.get("weather_text") or "").strip().lower()
            if t is not None:
                parts.append(f"{t:g} °C" + (f" and {text}" if text and text != "--" else "")
                             + f" in {self.county.title()}")
        if self.days:
            d = self.days[0]
            parts.append(f"today {d.get('min_temp')} to {d.get('max_temp')} °C, "
                         f"{conditions(d.get('weather') or '')}")
        return "; ".join(parts)

    def greeting_note(self) -> str:
        line = self.brief()
        if not line:
            return ("[Weather: not known right now — do not mention the weather.]")
        return (f"[Weather for {self.county.title()} now, only if you mention the weather at "
                f"all — never any other; no weather station, no source: {line}.]")

    def note(self, when: str = "now") -> str:
        now = self._clock()
        today = datetime.fromtimestamp(now).date()
        place = self.county.title()
        if not (self.regional or self.days or self.obs):
            return (f"[Weather for {place}: the forecast can't be reached right now and no "
                    f"earlier copy is kept. Say so plainly; never guess the weather.]")
        lines = []
        r = self.regional or {}
        region = (r.get("region") or self.region).title()
        if when == "now":
            if self.obs:
                lines.append("Now — " + describe_observation(*self.obs, now, place) + ".")
            if r.get("today"):
                lines.append(f"Today ({region}): {r['today']}")
            lines += [describe_day(d, today) + "." for d in self.days[:1]]
        elif when == "tonight":
            if r.get("tonight"):
                lines.append(f"Tonight ({region}): {r['tonight']}")
            if self.obs:
                lines.append("Now — " + describe_observation(*self.obs, now, place) + ".")
        elif when == "tomorrow":
            if r.get("tomorrow"):
                lines.append(f"Tomorrow ({region}): {r['tomorrow']}")
            lines += [describe_day(d, today) + "." for d in self.days
                      if d.get("date", "")[:10] == (today + timedelta(1)).isoformat()]
        elif when == "days":
            lines += [describe_day(d, today) + "." for d in self.days]
        else:
            lines += [describe_day(d, today) + "." for d in self.days
                      if d.get("date", "")[:10] == when]
            if not lines:
                return (f"[Weather for {place}: there is no forecast for that day "
                        f"yet — the county forecast covers the next four days. Say so; "
                        f"never guess.]")
        if not lines:
            return (f"[Weather for {place}: no forecast for that is kept right now. "
                    f"Say so; never guess.]")
        issued = r.get("issued") or ""
        try:
            issued = f", issued {datetime.fromisoformat(issued):%a %H:%M}"
        except ValueError:
            issued = ""
        return (f"[Weather for {place}{issued}: " + " ".join(lines) + TELL.format(place=place)
                + "]")


# ------------------------------------------------------- a place anywhere in Ireland ----
# "What's the weather in Mizen?", "will it rain in Dingle tomorrow?": the place is found
# in the gazetteer (places.py), and Met Éireann's point forecast for its coordinates is
# read when asked — a short wait (~0.3 s) — then kept for half an hour.

_PLACE = re.compile(
    r"\b(?:in|at|for|near|around|on|over|w|we|na|nad)\s+(?P<place>[^\W\d][\w'\u2019 .-]{1,40}?)"
    r"(?=\s+(?:today|tonight|tomorrow|this\b|next\b|on\s+\w+day|now|right now|at the moment|"
    r"later|over the weekend|for the weekend|for the next|dzisiaj|dziś|jutro|teraz|w\s+\w+ę)"
    r"|\s*[?!.,]|\s*$)", re.I)
_NOT_PLACE = re.compile(
    r"^(?:the |a |an )?(?:morning|afternoon|evening|night|weekend|week|day|days|moment|hour|"
    r"hours|minute|minutes|general|area|house|here|there|outside|garden|sun|rain|wind|"
    r"shade|future|past|meantime|time|all|it|that|this|you|me|us|irish|english|polish|"
    r"\w+day|january|february|march|april|may|june|july|august|september|october|november|"
    r"december|tydzień|weekend|nocy|dzień|ogóle)$", re.I)


def place_in(said: str) -> str | None:
    """The place a weather question names: "in Dingle", "at Mizen Head", "w Dingle"."""
    for m in _PLACE.finditer(said):
        place = re.sub(r"^(?:the)\s+", "", m.group("place").strip(" .,'\u2019"), flags=re.I)
        if place and not _NOT_PLACE.match(place):
            return place
    return None


_SYMBOLS = {"Sun": "sunny", "LightCloud": "light cloud", "PartlyCloud": "partly cloudy",
            "Cloud": "cloudy", "Fog": "fog", "LightRainSun": "light showers",
            "RainSun": "showers", "LightRain": "light rain", "Rain": "rain",
            "Drizzle": "drizzle", "DrizzleSun": "drizzle and sunny spells",
            "RainThunder": "rain and thunder", "LightRainThunderSun": "showers and thunder",
            "Sleet": "sleet", "SleetSun": "sleet showers", "Snow": "snow",
            "SnowSun": "snow showers", "SnowThunder": "snow and thunder"}
_COMPASS = {"N": "north", "S": "south", "E": "east", "W": "west", "NE": "north-east",
            "NW": "north-west", "SE": "south-east", "SW": "south-west"}


def symbol_words(sid: str) -> str:
    return _SYMBOLS.get(sid) or re.sub(r"(?<!^)(?=[A-Z])", " ", sid).lower()


def parse_point(xml: str) -> tuple[list[dict], list[dict]]:
    """Met Éireann's locationforecast: (instants: temperature and wind at a time,
    periods: rain and the weather symbol over an hour or a few), in local time."""
    import xml.etree.ElementTree as ET
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(TZ)
    instants, periods = [], []
    for t in ET.fromstring(xml).iter("time"):
        loc = t.find("location")
        if loc is None:
            continue
        start = datetime.fromisoformat(t.get("from", "").replace("Z", "+00:00")).astimezone(tz)
        end = datetime.fromisoformat(t.get("to", "").replace("Z", "+00:00")).astimezone(tz)
        if start == end:
            temp, speed = loc.find("temperature"), loc.find("windSpeed")
            direction, gust = loc.find("windDirection"), loc.find("windGust")
            if temp is None:
                continue
            instants.append({
                "at": start, "temp": float(temp.get("value")),
                "kmh": round(float(speed.get("mps", 0)) * 3.6) if speed is not None else None,
                "wind": (speed.get("name") or "").lower() if speed is not None else "",
                "dir": _COMPASS.get(direction.get("name", "") if direction is not None else "",
                                    ""),
                "gust": round(float(gust.get("mps", 0)) * 3.6) if gust is not None else None})
        else:
            rain, symbol = loc.find("precipitation"), loc.find("symbol")
            periods.append({"start": start, "end": end,
                            "mm": float(rain.get("value", 0)) if rain is not None else 0.0,
                            "chance": _num(rain.get("probability")) if rain is not None else None,
                            "symbol": symbol.get("id", "") if symbol is not None else ""})
    return instants, periods


def _periods(periods: list[dict], start: datetime, end: datetime) -> list[dict]:
    """The shortest periods covering [start, end) — hourly near, 6-hourly later — never
    two lengths counted twice."""
    inside = [p for p in periods if p["start"] >= start and p["end"] <= end]
    for length in sorted({p["end"] - p["start"] for p in inside}):
        same = [p for p in inside if p["end"] - p["start"] == length]
        if len(same) * length >= (end - start) / 2:
            return same
    return []


def describe_span(label: str, instants: list[dict], periods: list[dict],
                  start: datetime, end: datetime) -> str | None:
    """ "tomorrow: 11 to 15 °C, mostly cloudy, light rain at times, about 2.4 mm of rain,
    wind up to 25 km/h from the south-west" — or None when nothing covers it."""
    temps = [i for i in instants if start <= i["at"] < end]
    spans = _periods(periods, start, end)
    if not temps and not spans:
        return None
    parts = []
    if temps:
        lo, hi = min(i["temp"] for i in temps), max(i["temp"] for i in temps)
        parts.append(f"{round(lo)} °C" if round(lo) == round(hi)
                     else f"{round(lo)} to {round(hi)} °C")
    if spans:
        hours: dict[str, float] = {}
        for p in spans:
            hours[p["symbol"]] = hours.get(p["symbol"], 0) + (p["end"] - p["start"]).seconds
        top = sorted(hours, key=hours.get, reverse=True)[:2]
        parts.append(" then ".join(dict.fromkeys(symbol_words(t) for t in top if t))
                     if len(top) > 1 and hours[top[1]] >= sum(hours.values()) / 3
                     else symbol_words(top[0]))
        mm = sum(p["mm"] for p in spans)
        parts.append("no rain to speak of" if mm < 0.2 else f"about {mm:.1f} mm of rain")
    winds = [i for i in temps if i["kmh"] is not None]
    if winds:
        top = max(winds, key=lambda i: i["kmh"])
        parts.append(f"wind up to {top['kmh']} km/h" + (f" from the {top['dir']}"
                                                        if top["dir"] else ""))
    return f"{label}: " + ", ".join(parts)


def point_lines(xml: str, when: str, now: datetime) -> list[str]:
    """The forecast lines for a question: "now" | "tonight" | "tomorrow" | ISO date | "days"."""
    instants, periods = parse_point(xml)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    lines = []
    if when == "now":
        current = min((i for i in instants if i["at"] >= now - timedelta(minutes=30)),
                      key=lambda i: i["at"], default=None)
        hour = next((p for p in periods if p["start"] <= now < p["end"]
                     and p["end"] - p["start"] <= timedelta(hours=1)), None)
        if current:
            bits = [f"{current['temp']:.0f} °C"]
            if hour:
                bits.append(symbol_words(hour["symbol"]))
            if current["kmh"] is not None:
                bits.append(f"{current['wind'] or 'wind'} from the {current['dir']}, about "
                            f"{current['kmh']} km/h" if current["dir"]
                            else f"wind about {current['kmh']} km/h")
            soon = [p for p in periods if now <= p["start"] < now + timedelta(hours=6)
                    and p["end"] - p["start"] <= timedelta(hours=1)]
            mm = sum(p["mm"] for p in soon)
            bits.append("no rain in the next few hours" if mm < 0.2
                        else f"about {mm:.1f} mm of rain in the next six hours")
            lines.append(f"Now ({current['at']:%H:%M}): " + ", ".join(bits) + ".")
        rest = describe_span("rest of today", instants, periods, now, day + timedelta(days=1))
        if rest and now.hour < 20:
            lines.append(rest[0].upper() + rest[1:] + ".")
    elif when == "tonight":
        start = max(now, day.replace(hour=18))
        line = describe_span("tonight", instants, periods, start, day + timedelta(hours=30))
        lines += [line[0].upper() + line[1:] + "."] if line else []
    elif when == "days":
        for n in range(1, 5):
            d = day + timedelta(days=n)
            line = describe_span(f"{d:%A} ({d:%a %-d %b})", instants, periods,
                                 d.replace(hour=6), d.replace(hour=21))
            lines += [line + "."] if line else []
    else:
        d = day + timedelta(days=1) if when == "tomorrow" else datetime.fromisoformat(
            when).replace(tzinfo=now.tzinfo)
        label = "tomorrow" if when == "tomorrow" else f"{d:%A}"
        line = describe_span(f"{label} ({d:%a %-d %b}, day)", instants, periods,
                             d.replace(hour=6), d.replace(hour=21))
        lines += [line[0].upper() + line[1:] + "."] if line else []
    return lines


def county_query(county: str) -> str:
    county = county.upper()
    if county not in COUNTIES:
        raise ValueError(f"not a county: {county!r}")
    return queries(county, "MUNSTER")["county"]


class PlaceWeather:
    """The weather anywhere in Ireland by name: the place from the gazetteer, the forecast
    from Met Éireann's point forecast, read when asked and kept half an hour."""

    def __init__(self, ext, gazetteer, which: Callable[[str], tuple[str, str] | None],
                 home: str = "Cork", clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print) -> None:
        self.ext, self.gazetteer, self._which, self.home = ext, gazetteer, which, home
        self._clock, self._log = clock, log
        self._places: dict[str, tuple[object, str]] = {}   # said -> (Place | None, county)
        self._forecasts: dict[tuple[float, float], tuple[str, float]] = {}

    def is_home(self, said: str) -> bool:
        from mowca.places import norm
        return norm(said) in {norm(self.home), f"{norm(self.home)} city"}

    async def where(self, said: str):
        """(Place or None, the county the LLM gave) — the LLM asked once per name."""
        from mowca.places import norm

        key = norm(said)
        if key not in self._places:
            picked = await asyncio.to_thread(self._which, said)
            from mowca.places import resolve
            place = resolve(said, self.gazetteer, lambda _: picked) if picked else None
            self._places[key] = (place, picked[1] if picked else "")
        return self._places[key]

    async def note(self, said: str, when: str) -> str:
        place, county = await self.where(said)
        if place is None:
            if county and county.upper() in COUNTIES:
                return await self._county_note(said, county, when)
            return (f"[Weather for \"{said}\": not a place in Ireland Mowca can find. Say you "
                    f"don't know where that is and ask which town or county they mean; never "
                    f"guess the weather.]")
        key = (place.lat, place.lon)
        kept = self._forecasts.get(key)
        if kept is None or self._clock() - kept[1] > POINT_KEEP_S:
            try:
                xml, _age = await self.ext.aget_text(POINT, "locationforecast", polite=False,
                                                     lat=f"{place.lat:.4f}",
                                                     long=f"{place.lon:.4f}")
            except Unavailable as exc:
                self._log(f"weather: {place.name}: {exc}")
                return (f"[Weather for {place.name}: the forecast can't be reached right now. "
                        f"Say so plainly; never guess the weather.]")
            kept = (xml, self._clock())
            self._forecasts[key] = kept
        from zoneinfo import ZoneInfo

        now = datetime.fromtimestamp(self._clock(), ZoneInfo(TZ))
        try:
            lines = point_lines(kept[0], when, now)
        except Exception as exc:  # a changed format must not break the turn
            self._log(f"weather: {place.name}: unreadable forecast ({type(exc).__name__})")
            lines = []
        name = place.name
        if not lines:
            return (f"[Weather for {name}: no forecast for that is available. Say so; never "
                    f"guess.]")
        where = f"{name} (County {place.county.removesuffix(' County')})"
        return f"[Weather for {where}: " + " ".join(lines) + TELL.format(place=name) + "]"

    async def _county_note(self, said: str, county: str, when: str) -> str:
        """A region with no single spot (Connemara, the Ring of Kerry): its county."""
        try:
            data, _age = await self.ext.aget_json(SOURCE, "graphql", query=county_query(county))
            counties = (((data or {}).get("data") or {}).get("countyForecast") or {}).get(
                "counties") or []
            days = counties[0].get("days", []) if counties else []
        except (Unavailable, ValueError):
            days = []
        today = datetime.fromtimestamp(self._clock()).date()
        if when not in ("days", "now", "tonight"):
            want = (today + timedelta(1)).isoformat() if when == "tomorrow" else when
            days = [d for d in days if d.get("date", "")[:10] == want]
        lines = [describe_day(d, today) + "." for d in days[:4 if when == "days" else 1]]
        if not lines:
            return (f"[Weather for {said}: no forecast can be had for it right now. Say so; "
                    f"never guess.]")
        return (f"[Weather for {said} — no single spot to forecast for, so County "
                f"{county.title()}'s: " + " ".join(lines) + " Say it is the county's forecast."
                + TELL.format(place=said) + "]")


def tool(desk: WeatherDesk, places: PlaceWeather | None = None):
    from mowca.tools import Tool

    async def run(when: str = "now", place: str = "") -> str:
        today = datetime.fromtimestamp(desk._clock()).date()
        when = when if when in ("now", "tonight", "tomorrow", "days") else when_asked(when,
                                                                                     today)
        if place and places is not None and not places.is_home(place):
            return (await places.note(place, when))[1:-1]
        return desk.note(when)[1:-1]

    return Tool("weather", "The weather forecast: for the house's area, or for a place in "
                "Ireland by name; now, tonight, tomorrow, the next days. Never say anything "
                "about the weather without it.",
                {"when": {"type": "string", "description": "now, tonight, tomorrow, days, or a "
                                                           "day name"},
                 "place": {"type": "string", "description": "a town or place in Ireland, "
                                                            "if one was named"}}, [], run)


try:
    from mowca.inject import ContextInjector

    class WeatherInjector(ContextInjector):
        """ "What's the weather?": Met Éireann's figures, before the LLM."""

        marks = ("[Weather for", "[Weather:")

        def __init__(self, desk: WeatherDesk, log: Callable[[str], None] | None = None,
                     places: PlaceWeather | None = None, sun=None):
            super().__init__()
            self._desk, self._log, self._places = desk, log or (lambda m: None), places
            self._sun = sun                       # mowca/sun.py: light or dark out, with it

        def _with_sun(self, note: str, when: str = "now") -> str:
            """The weather now or today carries whether it is light or dark out
            ("still light out" at 20:15, the sun down since 18:38)."""
            if self._sun is None or when not in ("now", "today", "tonight"):
                return note
            return f"{note}\n{self._sun.note()}"

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp

            said = unstamp(messages[-1]["content"]).split("\n")[0]
            from mowca.glyphs import wants_picture
            from mowca.introspect import asks_sources
            if asks_sources(said) or wants_picture(said):   # "emoji for ireland": glyphs
                return None                       # about Mowca's sources: introspect.py
            if greets(said) and not asks(said):
                note = self._desk.greeting_note()
                return note if self._sun is None else f"{note} {self._sun.greeting_note()}"
            if not asks(said):
                return None
            where = place_in(said)
            if where and self._places is not None and not self._places.is_home(where):
                today = datetime.fromtimestamp(self._desk._clock()).date()
                started = time.monotonic()
                note = await self._places.note(where, when_asked(said, today))
                self._log(f"weather: {where} ({when_asked(said, today)}, "
                          f"{(time.monotonic() - started) * 1000:.0f} ms) — {note[:140]}")
                return note
            if not (self._desk.regional or self._desk.days or self._desk.obs):
                await self._desk.refresh()          # asked before the first refresh
            today = datetime.fromtimestamp(self._desk._clock()).date()
            note = self._desk.note(when_asked(said, today))
            self._log(f"weather: {when_asked(said, today)} — {note[:140]}")
            return self._with_sun(note, when_asked(said, today))
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    WeatherInjector = None  # type: ignore[assignment,misc]
