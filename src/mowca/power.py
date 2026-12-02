"""Mowca's own battery in the voice loop.

The battery daemon (`python -m mowca.battery daemon`, a systemd user service)
owns the LTC2944 gauge and persists its estimate every 10 s; the voice loop only
reads that file — one owner of the gauge, and the estimate keeps running while
the voice loop is off. BatteryWatch polls it and

- answers: a message about the battery ("how's your battery?", "ile masz
  baterii?") gets the level, what it is doing and how long it will last,
  appended once (BatteryInjector — append-only, like the other injectors);
- warns unprompted through the shared announcer: low (`[battery] low_percent`),
  then almost empty (`critical_percent`), once each per discharge, and confirms
  "fully charged" once per charge (the engine's top anchor: a sustained charger
  taper, not a voltage);
- drives the display's battery gauge per `[battery] display`: always,
  on_demand (after a battery question, and whenever charging or low) or
  low_only.
"""

from __future__ import annotations

import math
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

from mowca import battery

VOLTAGE_MARGIN = 0.4    # volts above the cutoff: the counter's "empty" is not the pack's
STALE_S = 60.0          # a state file older than this = the daemon is not running
SHOW_AFTER_ASK_S = 30.0  # on_demand: how long the gauge stays up after a question
REARM_MARGIN = 5.0       # percent above a threshold before its warning re-arms
FULL_REARM = 95.0        # "fully charged" re-arms once the level drops below this

_WORDS = re.compile(
    r"\b(battery|battery's|bateri\w*|akumulator\w*|charg\w*|ładow\w*|naładow\w*|power left|"
    r"run(?:ning)? out|keep (?:running|going)|how long (?:can|will|do) you (?:\w+ )?"
    r"(?:run|last|go)|how much longer|zasilani\w*|rozładow\w*|plugged|unplugged|mains|"
    r"power supply|podłącz\w*|zasilacz\w*)")


# Batteries in general are not Mowca's: "tell me more about the solid-state batteries"
# got Mowca's own battery note.
_OTHER = re.compile(r"\b(solid[- ]state|lithium|li-ion|sodium|car|phone|laptop|ev|electric|"
                    r"aa|aaa|nuclear|lead[- ]acid)\s+batter", re.I)
_MINE = re.compile(r"\b(your|you|twoj\w*|twój|twoja|mowca)\b", re.I)


# "How are you doing?" had no note, and Qwen said "Battery's at 87%" — it was at 15 %,
# three hours left: asked how Mowca is, it gets its real state. "How is
# stuff?" got the same invented 87 % while the pack was full: the small
# talk that asks after Mowca's state takes many shapes.
_HOW_ARE_YOU = re.compile(
    r"\b(how are you(?: doing| feeling| holding up| today)?|how(?:'s| is) it going|how do you "
    r"feel|are you (?:ok|okay|alright|all right|well)|how have you been|you (?:ok|okay|alright)|"
    r"how(?:'s| is| are) (?:stuff|things|everything|life|it all)(?: (?:going|with you|"
    r"over there|today))?(?!\s+(?:in|at|on|with the)\b)|how goes it|how are we doing|"
    r"everything (?:ok|okay|alright|all right|fine|good)|all (?:good|well|fine)|what's up|"
    r"status report|how's the box|"
    r"jak się (?:masz|czujesz)|co u ciebie|jak leci|wszystko w porządku|wszystko (?:ok|okej|"
    r"dobrze)|co słychać|jak tam|co tam|jak sprawy|jak (?:się )?sprawy mają)\b", re.I)

# The LLM's own earlier number outlives the reading: told "100 percent, fully charged"
# it still said "87% — not fully charged" because it had said 87 % a turn before.
# The note names that earlier figure as a slip to take back.
_FIGURE = re.compile(r"(\d{1,3})\s*(?:%|percent|procent)", re.I)


def asks_how_mowca_is(text: str) -> bool:
    return bool(_HOW_ARE_YOU.search(text))


def earlier_figure(messages: list[dict], percent: float | None) -> int | None:
    """The percentage Mowca itself gave in its last reply, when it is not the
    reading — the figure to take back; None when there is none or it agrees."""
    if percent is None:
        return None
    for m in reversed(messages[:-1]):
        if m.get("role") != "assistant" or not isinstance(m.get("content"), str):
            continue
        for found in _FIGURE.finditer(m["content"]):
            said = int(found.group(1))
            if said <= 100 and said != round(percent):
                return said
        return None
    return None


def mentions_battery(text: str) -> bool:
    """The person asks about Mowca's battery (whose words, inject.py decides)."""
    low = text.lower()
    if _OTHER.search(low) and not _MINE.search(low):
        return False
    return bool(_WORDS.search(low))


def battery_config(config: dict) -> dict:
    """[battery] over the module defaults, paths expanded (as the daemon sees it)."""
    cfg = dict(battery.DEFAULTS)
    cfg.update({k: v for k, v in config.get("battery", {}).items() if k in cfg})
    for key in ("state_path", "history_path"):
        cfg[key] = os.path.expanduser(str(cfg[key]))
    return cfg


def read_daemon_state(cfg: dict, now: float) -> battery.BatteryStatus | None:
    """The daemon's latest estimate, or None if it is not running (no fresh file)."""
    path = Path(cfg["state_path"])
    if battery.state_age(path, now) > STALE_S:
        return None
    try:
        state = battery.EngineState.from_json(path.read_text(), cfg["capacity_ah"])
    except (OSError, ValueError):
        return None
    return battery.SocEngine(cfg, state).status("daemon", now)


def _minutes(seconds: float | None) -> str:
    if not seconds or seconds == math.inf:
        return ""
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} minutes"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} hour{'s' if hours > 1 else ''}" + (f" {minutes} minutes" if minutes else "")


AVERAGE_S = 600.0   # the time left is worked out from the draw over this long


class BatteryWatch:
    """The daemon's estimate as the voice loop needs it; the announcer's teller."""

    def __init__(self, cfg: dict, reader: Callable[[dict, float], object] = read_daemon_state,
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        self.cfg, self._read, self._clock, self._log = cfg, reader, clock, log
        self.status: battery.BatteryStatus | None = None
        self._armed = {"low": True, "critical": True, "full": True}
        self._missing_logged = False
        self._asked_at = -math.inf
        self._first = True  # a battery already full when Mowca starts is not news
        self._draw: list[tuple[float, float]] = []   # (time, amps) on battery, AVERAGE_S

    # -- polling --------------------------------------------------------------
    def poll(self) -> battery.BatteryStatus | None:
        now = self._clock()
        self.status = self._read(self.cfg, now)
        s = self.status
        if s is None or not s.available:
            if not self._missing_logged:
                self._missing_logged = True
                self._log("battery: no fresh estimate — is the daemon running? "
                          "(systemctl --user status mowca-battery)")
            return s
        if self._missing_logged:
            self._missing_logged = False
            self._log(f"battery: daemon estimate back — {s.speech()}")
        if self._first:
            self._first = False
            if s.state == "full":
                self._armed["full"] = False
        charging = (s.current_a or 0) > 0.05
        if (s.current_a or 0) < -0.05:
            self._draw = [(t, a) for t, a in self._draw if now - t <= AVERAGE_S]
            self._draw.append((now, s.current_a))
        else:
            self._draw = []
        pct = s.percent or 0.0
        if charging or pct > self.cfg["low_percent"] + REARM_MARGIN:
            self._armed["low"] = True
        if charging or pct > self.cfg["critical_percent"] + REARM_MARGIN:
            self._armed["critical"] = True
        if pct < FULL_REARM:
            self._armed["full"] = True
        return s

    def _discharging(self) -> bool:
        s = self.status
        return bool(s and s.available and (s.current_a or 0) < -0.05)

    def _ran_out_early(self) -> bool:
        """The charge counter says empty, but the voltage under load is still well
        above the cutoff: the pack holds more than the counter assumed
        ("2 percent, about three minutes left" — it ran for hours more)."""
        s = self.status
        return bool(self._discharging() and s.percent is not None and not s.shutdown_due
                    and s.percent <= self.cfg["critical_percent"] and s.v_bus
                    and s.v_bus > self.cfg["cutoff_v"] + VOLTAGE_MARGIN)

    def _left(self) -> str:
        """Until the cutoff, when discharging; nothing when the counter cannot know."""
        s = self.status
        if not self._discharging() or s.percent is None or not s.capacity_ah \
                or self._ran_out_early():
            return ""
        usable = max(0.0, s.percent / 100 - self.cfg["soc_floor"]) * s.capacity_ah
        # the draw over the last minutes, not this moment's: 8 W then 7 W made it "13 hours
        # 15 minutes" and, 14 s later, "14 hours 21 minutes"
        amps = (sum(a for _, a in self._draw) / len(self._draw)) if self._draw else s.current_a
        return _minutes(usable / -amps * 3600)

    # -- telling (the shared announcer's interface) ---------------------------
    def unannounced(self, now: float) -> list[tuple[str, str]]:
        s = self.status
        if s is None or not s.available or s.percent is None:
            return []
        p = round(s.percent)
        left = self._left()
        # "almost empty" when it is: the cutoff voltage reached, or the counter low and the
        # voltage agreeing — not spent early on a counter that ran out first
        if self._discharging() and self._armed["critical"] and \
                (s.shutdown_due or (s.percent <= self.cfg["critical_percent"]
                                    and not self._ran_out_early())):
            return [("battery/critical", f"my battery (Mowca's own) is almost empty, {p} percent"
                     + (f", about {left} left" if left else "")
                     + "; it will switch off soon unless the charger is plugged in")]
        if self._discharging() and self._armed["low"] and s.percent <= self.cfg["low_percent"]:
            return [("battery/low", f"my battery (Mowca's own) is low, {p} percent"
                     + (f", about {left} left" if left else "")
                     + "; plug in the charger")]
        if self._armed["full"] and s.state == "full":
            return [("battery/full", "my battery (Mowca's own) is fully charged; "
                     "the charger can be unplugged")]
        return []

    def mark_announced(self, keys: list[str]) -> None:
        for key in keys:
            kind = key.split("/", 1)[1]
            self._armed[kind] = False
            if kind == "critical":
                self._armed["low"] = False  # the worse news covers the milder one

    # -- answering ------------------------------------------------------------
    def digest(self) -> str:
        s = self.status
        if s is None or not s.available or s.percent is None:
            return ("unknown: the battery gauge daemon is not running (or has no reading), "
                    "so Mowca cannot tell its level right now")
        parts = [f"{round(s.percent)} percent"]
        if self._ran_out_early():
            parts[0] = (f"nearly empty — the charge counter shows {round(s.percent)} percent, "
                        f"but the voltage ({s.v_bus:.1f} V under load) is still above the "
                        f"{self.cfg['cutoff_v']:.1f} V cutoff, so a little charge is left; how "
                        f"long it lasts is not known")
        elif not s.calibrated:
            parts[0] = "about " + parts[0] + " (a guess from the voltage until the first " \
                                            "full charge calibrates it)"
        elif s.stale:
            parts[0] += " (unverified: it ran while unmonitored)"
        amps = s.current_a or 0.0
        watts = abs(amps) * (s.v_bus or 0.0)
        if s.state == "full":
            parts.append("fully charged")
        elif amps > 0.05:
            parts.append(f"CHARGING now (the charger is plugged in), {amps:.1f} A in")
            if s.min_until_full_s:
                parts.append(f"about {_minutes(s.min_until_full_s)} until full")
        elif amps < -0.05:
            parts.append(f"NOT charging: running on battery, using {watts:.0f} W")
            if left := self._left():
                parts.append(f"about {left} until it must switch off")
        else:
            parts.append("NOT charging, no current flowing")
        if s.v_bus:
            parts.append(f"{s.v_bus:.1f} V")
        return ", ".join(parts)

    def asked(self) -> None:
        self._asked_at = self._clock()

    # -- display --------------------------------------------------------------
    def gauge(self) -> tuple[float | None, bool, bool] | None:
        """(percent, charging, low) for the display's battery gauge, or None to
        hide it — per [battery] display: always | on_demand | low_only."""
        s = self.status
        if s is None or not s.available or s.percent is None:
            return None
        charging = (s.current_a or 0) > 0.05
        low = s.percent <= self.cfg["low_percent"]
        mode = self.cfg.get("display", "on_demand")
        show = (mode == "always" or low or
                (mode == "on_demand" and (charging or s.state == "full" or
                                          self._clock() - self._asked_at < SHOW_AFTER_ASK_S)))
        return (s.percent, charging, low) if show else None


try:
    from mowca.inject import ContextInjector

    class BatteryInjector(ContextInjector):
        """A message about the battery gets Mowca's battery line appended."""

        marks = ("[Your own battery",)

        def __init__(self, watch: BatteryWatch, log: Callable[[str], None] | None = None):
            super().__init__()
            self._watch, self._log = watch, log

        async def note(self, text: str, messages: list[dict]) -> str | None:
            asked = mentions_battery(text)
            if not asked and not asks_how_mowca_is(text):
                return None
            self._watch.poll()
            if asked:
                self._watch.asked()
            line = self._watch.digest()
            s = self._watch.status
            slip = earlier_figure(messages, s.percent if s is not None else None)
            if slip is not None:
                line += (f". You said '{slip}%' before — that was not a reading; take it "
                         f"back plainly and give this figure")
            if self._log:
                self._log(f"battery: added to the question — {line}")
            if not asked:  # "how are you?": the real state, mentioned only if it matters
                return (f"{self.marks[0]} — your real state, if you mention it at all (only "
                        f"if it matters, e.g. when low; never another figure): {line}]")
            return (f"{self.marks[0]} — the battery in the frame you, Mowca, live in, not the "
                    f"person's; speak of it as 'my battery'; this reading is the only true "
                    f"figure, whatever was said earlier: {line}]")
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    BatteryInjector = None  # type: ignore[assignment,misc]
