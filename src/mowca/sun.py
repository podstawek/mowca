"""Sunrise and sunset, worked out here — so Mowca knows whether it is light or dark out.

20:15, Cork: the greeting said "it's still light out, though not for long".
The sun had set at 18:44. The LLM had the clock and the sky ("clear") and guessed the
rest. Nothing on a turn's path may reach the network, and this needs none: the NOAA
solar equations give the day's sunrise and sunset to within a minute or two from the
house's latitude and longitude (`[sun]` in config.toml; Cork Airport by default).

Where it reaches:
- the arrival greeting (`greeting_note`): "dark out — the sun set at 18:44", so the
  greeting cannot say otherwise;
- the weather ("what's the weather?") carries the same line for today;
- asked outright — "when does the sun set?", "is it dark out?", "is it still light?",
  "how long till sunrise?" — `SunInjector` gives the LLM the figures (`note`) to answer
  from, and nothing else;
- the screensaver (mowca/saver.py): a moon after sunset and before sunrise, a sun
  between, instead of fixed hours.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

LATITUDE, LONGITUDE = 51.8413, -8.4911      # Cork Airport
ZENITH = 90.833                             # the sun's centre at the horizon, refraction in
MARKS = ("[Sun",)
NOTE = ("[Sun, {place}: {facts}. Answer from these figures only — the time now is in the "
        "stamp — and say whether it is light or dark out from them, never from the sky or "
        "the clock alone.]")


@dataclass(frozen=True)
class Day:
    """One day's sun, in local time; None for either when it does not rise or set."""
    day: date
    rise: datetime | None
    set: datetime | None


@dataclass(frozen=True)
class Light:
    """Whether it is dark out now, since when, and until when."""
    dark: bool
    since: datetime | None
    until: datetime | None


def _times(day: date, lat: float, lon: float) -> tuple[datetime | None, datetime | None]:
    """The NOAA solar calculator: sunrise and sunset on `day` as aware UTC datetimes;
    None when the sun stays up or down all day (polar latitudes)."""
    jd = day.toordinal() + 1721424.5 - 2451545.0          # Julian day from J2000, at 0h
    out = []
    for rising in (True, False):
        t = jd / 36525.0                                   # Julian centuries
        for _ in range(2):                                 # refine with the event's own time
            l0 = (280.46646 + t * (36000.76983 + 0.0003032 * t)) % 360
            m = 357.52911 + t * (35999.05029 - 0.0001537 * t)
            mr = math.radians(m)
            c = (math.sin(mr) * (1.914602 - t * (0.004817 + 0.000014 * t))
                 + math.sin(2 * mr) * (0.019993 - 0.000101 * t) + math.sin(3 * mr) * 0.000289)
            true_long = l0 + c
            omega = 125.04 - 1934.136 * t
            app_long = true_long - 0.00569 - 0.00478 * math.sin(math.radians(omega))
            e0 = 23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60
            obliq = e0 + 0.00256 * math.cos(math.radians(omega))
            decl = math.degrees(math.asin(math.sin(math.radians(obliq))
                                          * math.sin(math.radians(app_long))))
            y = math.tan(math.radians(obliq / 2)) ** 2
            l0r, ecc = math.radians(l0), 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
            eqtime = 4 * math.degrees(
                y * math.sin(2 * l0r) - 2 * ecc * math.sin(mr) + 4 * ecc * y * math.sin(mr)
                * math.cos(2 * l0r) - 0.5 * y * y * math.sin(4 * l0r) - 1.25 * ecc * ecc
                * math.sin(2 * mr))
            cos_ha = ((math.cos(math.radians(ZENITH))
                       / (math.cos(math.radians(lat)) * math.cos(math.radians(decl))))
                      - math.tan(math.radians(lat)) * math.tan(math.radians(decl)))
            if not -1.0 <= cos_ha <= 1.0:
                out.append(None)
                break
            ha = math.degrees(math.acos(cos_ha)) * (1 if rising else -1)
            minutes = 720 - 4 * (lon + ha) - eqtime     # UTC minutes after midnight
            t = (jd + minutes / 1440.0) / 36525.0
        else:
            out.append(datetime(day.year, day.month, day.day, tzinfo=UTC)
                       + timedelta(minutes=minutes))
    return out[0], out[1]


class Sun:
    """The sun over the house: today's times, and whether it is dark out."""

    def __init__(self, latitude: float = LATITUDE, longitude: float = LONGITUDE,
                 place: str = "Cork", clock=time.time) -> None:
        self.lat, self.lon, self.place, self._clock = latitude, longitude, place, clock

    def day(self, when: date | None = None) -> Day:
        when = when or self._now().date()
        rise, set_ = _times(when, self.lat, self.lon)
        return Day(when, rise.astimezone() if rise else None, set_.astimezone() if set_ else None)

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self._clock()).astimezone()

    def light(self, now: datetime | None = None) -> Light:
        now = now or self._now()
        today, yesterday, tomorrow = (self.day(now.date()), self.day(now.date() - timedelta(1)),
                                      self.day(now.date() + timedelta(1)))
        if today.rise is None or today.set is None:         # polar day or night
            dark = today.rise is None and today.set is None and (
                self.lat > 0) == (now.month in (11, 12, 1, 2))
            return Light(dark, None, None)
        if now < today.rise:
            return Light(True, yesterday.set, today.rise)
        if now < today.set:
            return Light(False, today.rise, today.set)
        return Light(True, today.set, tomorrow.rise)

    def dark(self) -> bool:
        return self.light().dark

    # -- words ------------------------------------------------------------------------
    def brief(self, now: datetime | None = None) -> str:
        """For the greeting: "dark out — the sun set at 18:44" / "light out — the sun sets
        at 18:44"."""
        now = now or self._now()
        light = self.light(now)
        if light.dark:
            when = ("the sun set at " + _hm(light.since) if light.since
                    and light.since.date() == now.date() else
                    "the sun rises at " + _hm(light.until) if light.until else "polar night")
            return "dark out — " + when
        return "light out — " + ("the sun sets at " + _hm(light.until) if light.until
                                 else "the sun does not set today")

    def facts(self, now: datetime | None = None) -> str:
        """For the note and the weather: "the sun rose at 07:50 and set at 18:44; now 20:15,
        dark out for 1 h 31 min; it rises at 07:52 tomorrow"."""
        now = now or self._now()
        today, light = self.day(now.date()), self.light(now)
        if today.rise is None or today.set is None:
            return ("the sun does not " + ("rise" if light.dark else "set") + " today here; "
                    + ("dark" if light.dark else "light") + " out all day")
        rose = ("rose" if now >= today.rise else "rises") + " at " + _hm(today.rise)
        sets = ("set" if now >= today.set else "sets") + " at " + _hm(today.set)
        parts = [f"the sun {rose} and {sets} today", f"now {_hm(now)}, "
                 + ("dark" if light.dark else "light") + " out"
                 + (f" for {_span(now - light.since)}" if light.since else "")]
        if light.until is not None:
            if light.dark:
                parts.append(f"it rises at {_hm(light.until)}"
                             + (" tomorrow" if light.until.date() != now.date() else "")
                             + f", in {_span(light.until - now)}")
            else:
                parts.append(f"it sets in {_span(light.until - now)}")
        return "; ".join(parts)

    def greeting_note(self) -> str:
        return f"[It is {self.brief()}: do not say otherwise.]"

    def note(self) -> str:
        return NOTE.format(place=self.place, facts=self.facts())


def _hm(when: datetime | None) -> str:
    return when.strftime("%H:%M") if when else "—"


def _span(delta: timedelta) -> str:
    minutes = max(0, round(delta.total_seconds() / 60))
    h, m = divmod(minutes, 60)
    if h and m:
        return f"{h} h {m} min"
    return f"{h} h" if h else f"{m} min"


_ASKS = re.compile(
    r"\b(?:sunset|sunrise|sun ?down|sun ?up|dawn|dusk|nightfall|daylight|daybreak|golden hour|"
    r"(?:the )?sun (?:go(?:es|ing)? down|come(?:s|ing)? up|rise|rises|set|sets|up|down)|"
    r"(?:is|was|isn't|it's|it is|still|already|get(?:s|ting)?|got|be|become) (?:it )?"
    r"(?:dark|light|bright)(?: out| outside| yet| already| now)?\b|"
    r"(?:dark|light) (?:out|outside)|how long (?:till|until|before) (?:dark|sunset|sunrise|"
    r"it gets dark|it's dark|daylight)|"
    r"zach[óo]d|wsch[óo]d|zachodzi|wschodzi|ciemno|jasno|zmierzch|świt)\b", re.I)
_NOT = re.compile(r"\b(?:screen|brightness|dim|brighter|night mode|light on|lights?\b.*\b(?:on|"
                  r"off)|timer|alarm|weather|song|music|sunday|sun cream|sunglass|sunburn|"
                  r"sunflower|sunshine coast)\b", re.I)


def asks(said: str) -> bool:
    """A question about the sun or the light outside — not the screen's light, the
    weather (which carries the sun line itself), or a word that merely contains "sun"."""
    return bool(_ASKS.search(said)) and not _NOT.search(said)


try:
    from mowca.inject import ContextInjector

    class SunInjector(ContextInjector):
        """"When does the sun set?", "is it dark out?": the figures, for the LLM to
        word — never a guess from the clock."""

        marks = MARKS

        def __init__(self, sun: Sun, log=None) -> None:
            super().__init__()
            self._sun, self._log = sun, log or (lambda m: None)

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp
            said = unstamp(messages[-1]["content"]).split("\n")[0]
            if not asks(said):
                return None
            note = self._sun.note()
            self._log(f"sun: {note[:120]}")
            return note
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    SunInjector = None  # type: ignore[assignment,misc]
