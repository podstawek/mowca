"""The screensaver: when Mowca has been idle a while, the time on the left half of the
matrix and the weather on the right — the temperature outside and an icon for the sky
(sun or moon, cloud, rain, thunder, snow, fog), from Met Éireann's latest observation
(mowca/weather.py); the forecast's symbol stands in when the observation says nothing.

Idle: no turn open on the status strip and nothing asked for on the screen (an answer,
a colour, writing) for [display] saver_after_s. Anything happening takes the screen
back at once; the saver returns after the same quiet. Nothing it shows is noted to the
LLM — the system prompt says the screen shows the time and the weather when idle.

Layout (docs/DISPLAY.md): one block — the time in 6x13B on the left, a gap, the icon
(13x13) over the temperature on the right — centred in the 64x30, and drifting: it
moves a pixel every second or two and bounces off the edges, so no LED is lit in one
place for hours (burn-in). Without any weather the time alone, the same way. Colours
are kept soft.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

from mowca.panel import SCREEN, WIDTH, Frame, font

# (temperature °C, the sky in words[, dark out — mowca/sun.py; None: by the hour])
Reading = tuple[float | None, str | None] | tuple[float | None, str | None, bool | None]
Provider = Callable[[], Reading]

TIME_FONT, TEMP_FONT = "6x13B", "6x10"
TIME_COLOUR = (150, 150, 150)
TEMP_COLOUR = (175, 175, 175)                   # a touch brighter than the time
NIGHT = (21, 7)                                 # a moon, not a sun, from 21:00 to 07:00 —
#                                                 only when the sun's own times are not given
GAP = 5                                         # between the time and the weather column
SPEED = (0.6, 0.45)                             # the block's drift, pixels per second (x, y)

# the sky in words (an observation's weather_text, or a forecast symbol) -> an icon
_THUNDER = re.compile(r"thunder|lightning|burz", re.I)
_SNOW = re.compile(r"snow|sleet|hail|blizzard|śnieg|grad", re.I)
_RAIN = re.compile(r"rain|shower|drizzle|wet|deszcz|mżaw", re.I)
_FOG = re.compile(r"fog|mist|haze|mgł", re.I)
_CLOUD = re.compile(r"overcast|cloudy|cloud|dull|greycloud|zachmurz|chmur", re.I)
_PARTLY = re.compile(r"fair|partly|scattered|light.?cloud|sun.?with|przejaśnieni", re.I)
_CLEAR = re.compile(r"sun|clear|bright|fine|słoń|bezchmurn", re.I)


def kind(words: str | None, hour: int | None = None, dark: bool | None = None) -> str | None:
    """The icon for the sky in words; None when the words say nothing ("--"). A moon
    rather than a sun when `dark` (sunset to sunrise, mowca/sun.py), else by the hour."""
    text = (words or "").strip()
    if not text or text == "--":
        return None
    night = dark if dark is not None else (
        hour is not None and (hour >= NIGHT[0] or hour < NIGHT[1]))
    if _THUNDER.search(text):
        return "thunder"
    if _SNOW.search(text):
        return "snow"
    if _RAIN.search(text):
        return "rain"
    if _FOG.search(text):
        return "fog"
    if _PARTLY.search(text):                    # before "cloud": "scattered clouds"
        return "partly-night" if night else "partly"
    if _CLOUD.search(text):
        return "cloud"
    if _CLEAR.search(text):
        return "moon" if night else "sun"
    return None


# 13x13 icons; each letter a colour, "." off
_C = {
    "Y": (255, 170, 0),       # sun
    "y": (120, 80, 0),        # the sun's rays, dimmer
    "M": (210, 210, 150),     # moon
    "W": (190, 190, 190),     # cloud, lit side
    "G": (90, 90, 90),        # cloud, shade; fog
    "B": (50, 110, 255),      # rain
    "T": (255, 230, 0),       # lightning
    "S": (225, 225, 255),     # snow
}
ICONS = {
    "sun": (
        "......y......",
        "..y...Y...y..",
        "...y.YYY.y...",
        "....YYYYY....",
        "...YYYYYYY...",
        ".Y.YYYYYYY.Y.",
        "yYYYYYYYYYYYy",
        ".Y.YYYYYYY.Y.",
        "...YYYYYYY...",
        "....YYYYY....",
        "...y.YYY.y...",
        "..y...Y...y..",
        "......y......",
    ),
    "moon": (
        ".....MMMM....",
        "...MMMMMM....",
        "..MMMMM......",
        ".MMMMM.......",
        ".MMMM........",
        "MMMM.........",
        "MMMM.........",
        "MMMM.........",
        ".MMMM........",
        ".MMMMM.......",
        "..MMMMM......",
        "...MMMMMM....",
        ".....MMMM....",
    ),
    "partly": (
        "....Y........",
        "..Y.YYY.Y....",
        "...YYYYY.....",
        ".YYYYYYYY....",
        "...YYYYYWWW..",
        "..YYYYWWWWWW.",
        "...YYWWWWWWWW",
        "..YWWWWWWWWWW",
        "..WWWWWWWWWWW",
        ".WWWWWWWWWWWW",
        ".WWWWWWWWWWWW",
        "..GGGGGGGGGG.",
        ".............",
    ),
    "partly-night": (
        "....MM.......",
        "..MMMM.......",
        ".MMMM........",
        ".MMM.........",
        ".MMM....WWW..",
        ".MMMM.WWWWWW.",
        "..MMMWWWWWWWW",
        "...WWWWWWWWWW",
        "..WWWWWWWWWWW",
        ".WWWWWWWWWWWW",
        ".WWWWWWWWWWWW",
        "..GGGGGGGGGG.",
        ".............",
    ),
    "cloud": (
        ".............",
        ".............",
        "....WWWW.....",
        "...WWWWWW....",
        "..WWWWWWWWW..",
        ".WWWWWWWWWWW.",
        "WWWWWWWWWWWWW",
        "WWWWWWWWWWWWW",
        "WWWWWWWWWWWWW",
        ".GGGGGGGGGGG.",
        ".............",
        ".............",
        ".............",
    ),
    "rain": (
        "....WWWW.....",
        "...WWWWWW....",
        "..WWWWWWWWW..",
        ".WWWWWWWWWWW.",
        "WWWWWWWWWWWWW",
        "WWWWWWWWWWWWW",
        ".GGGGGGGGGGG.",
        ".............",
        "..B...B...B..",
        ".B...B...B...",
        "....B...B....",
        "...B...B...B.",
        "..B...B...B..",
    ),
    "thunder": (
        "....WWWW.....",
        "...WWWWWW....",
        "..WWWWWWWWW..",
        ".WWWWWWWWWWW.",
        "WWWWWWWWWWWWW",
        "WWWWWWWWWWWWW",
        ".GGGGGGGGGGG.",
        "......TT.....",
        ".....TT......",
        "....TTTT.....",
        "......TT.....",
        ".....TT......",
        "....T........",
    ),
    "snow": (
        "....WWWW.....",
        "...WWWWWW....",
        "..WWWWWWWWW..",
        ".WWWWWWWWWWW.",
        "WWWWWWWWWWWWW",
        "WWWWWWWWWWWWW",
        ".GGGGGGGGGGG.",
        ".............",
        "..S...S...S..",
        ".............",
        "....S...S....",
        ".............",
        "..S...S...S..",
    ),
    "fog": (
        ".............",
        ".............",
        "..GGGGGGGGG..",
        ".............",
        "GGGGGGGGGGGGG",
        ".............",
        "...GGGGGGGGGG",
        ".............",
        ".GGGGGGGGGGG.",
        ".............",
        "....GGGGGGG..",
        ".............",
        ".............",
    ),
    # a timer running out, an alarm come (panel.Painter._ringing); drawn in one colour
    "hourglass": (
        ".WWWWWWWWWWW.",
        ".W.........W.",
        "..W.......W..",
        "..W.WWWWW.W..",
        "...W.WWW.W...",
        "....W.W.W....",
        ".....WWW.....",
        "....W.W.W....",
        "...W..W..W...",
        "..W..WWW..W..",
        "..W.WWWWW.W..",
        ".W.WWWWWWW.W.",
        ".WWWWWWWWWWW.",
    ),
    "bell": (
        "......W......",
        ".....WWW.....",
        "....WWWWW....",
        "...WWWWWWW...",
        "...WWWWWWW...",
        "...WWWWWWW...",
        "...WWWWWWW...",
        "..WWWWWWWWW..",
        "..WWWWWWWWW..",
        ".WWWWWWWWWWW.",
        "WWWWWWWWWWWWW",
        ".....WWW.....",
        "......W......",
    ),
}
ICON = 13
# small marks on the saver while timers or alarms are set (7x7): an hourglass, a bell
SMALL = {
    "timer": (
        "WWWWWWW",
        ".W...W.",
        "..W.W..",
        "...W...",
        "..W.W..",
        ".WWWWW.",
        "WWWWWWW",
    ),
    "alarm": (
        "...W...",
        "..WWW..",
        ".WWWWW.",
        ".WWWWW.",
        ".WWWWW.",
        "WWWWWWW",
        "...W...",
    ),
}
SMALL_SIZE = 7
SMALL_COLOUR = (200, 150, 60)


def provider(desk, sun=None) -> Provider:
    """The weather for the saver from a WeatherDesk: the station's latest temperature
    and sky; the county forecast's symbol for today when the observation has no words;
    with `sun` (mowca/sun.py), whether it is dark out — a moon after sunset."""
    def reading() -> Reading:
        temp = words = None
        dark = sun.dark() if sun is not None else None
        if desk is not None and desk.obs:
            obs = desk.obs[0]
            try:
                temp = float(str((obs.get("temp") or {}).get("value")).strip())
            except (TypeError, ValueError):
                temp = None
            text = (obs.get("weather_text") or "").strip()
            words = text if text and text != "--" else None
        if words is None and desk is not None and desk.days:
            words = (desk.days[0].get("weather") or "").replace("_", " ") or None
        return temp, words, dark
    return reading


def _bounce(t: float, room: int) -> int:
    """Where along `room` spare pixels a point going back and forth at one pixel per
    unit of t is now — a triangle wave: 0 .. room .. 0."""
    if room <= 0:
        return 0
    phase = t % (2 * room)
    return int(phase if phase <= room else 2 * room - phase)


def draw(frame: Frame, now: time.struct_time, reading: Reading, t: float = 0.0,
         icons: tuple[str, ...] = ()) -> None:
    """The saver's picture into the frame's 64x30: the time and the weather as one block,
    centred, drifted by where the bounce has got to at time t (seconds); `icons` ("timer",
    "alarm") are small marks stacked at the block's left — timers or alarms are set."""
    temp, words, *rest = reading
    icon = kind(words, now.tm_hour, rest[0] if rest else None)
    clock = f"{now.tm_hour:02d}:{now.tm_min:02d}"
    f, tf = font(TIME_FONT), font(TEMP_FONT)
    label = f"{round(temp):d}°" if temp is not None else ""
    time_w = f.width_of(clock) if f is not None else 0
    time_h = f.height if f is not None else 0
    text_h = tf.height if (tf is not None and label) else 0
    text_w = tf.width_of(label) if (tf is not None and label) else 0
    col_w = max(ICON if icon is not None else 0, text_w)
    col_h = (ICON if icon is not None else 0) + (text_h + 1 if text_h and icon else text_h)
    marks = [m for m in icons if m in SMALL]
    marks_w = SMALL_SIZE + 2 if marks else 0
    marks_h = len(marks) * (SMALL_SIZE + 1) - 1 if marks else 0
    block_w = marks_w + time_w + (GAP + col_w if col_w else 0)
    block_h = max(time_h, col_h, marks_h)
    room_x, room_y = max(0, WIDTH - block_w), max(0, SCREEN[1] - block_h)
    x0 = _bounce(t * SPEED[0] + room_x / 2, room_x)       # centred at t = 0, then away
    y0 = _bounce(t * SPEED[1] + room_y / 2, room_y)
    my = y0 + (block_h - marks_h) // 2
    for mark in marks:
        for dy, row in enumerate(SMALL[mark]):
            for dx, ch in enumerate(row):
                if ch != ".":
                    frame.set(x0 + dx, my + dy, SMALL_COLOUR)
        my += SMALL_SIZE + 1
    x0 += marks_w
    if f is not None:
        f.draw(frame, x0, y0 + (block_h - time_h) // 2 + f.baseline, TIME_COLOUR, clock)
    cx, cy = x0 + time_w + GAP, y0 + (block_h - col_h) // 2
    if icon is not None:
        ix = cx + (col_w - ICON) // 2
        for dy, row in enumerate(ICONS[icon]):
            for dx, ch in enumerate(row):
                if ch != ".":
                    frame.set(ix + dx, cy + dy, _C[ch])
        cy += ICON + 1
    if tf is not None and label:
        tf.draw(frame, cx + (col_w - text_w) // 2, cy + tf.baseline, TEMP_COLOUR, label)
