"""Telling things unprompted — the helpers every teller shares.

The voice loop's announcer (pipeline.py) speaks news nobody asked for at the next
pause of an active session, or with the arrival greeting: LAN job problems
(lan_jobs.py), house warnings (house.py), battery warnings (power.py) and deep
answers (deep.py). Each teller keeps what it already told in an Announced list,
so nothing is said twice — restarts included.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path

MOWCA_DIR = Path(os.environ.get("MOWCA_DIR", os.path.expanduser("~/.mowca")))


def when(ts: float, now: float) -> str:
    """A spoken-friendly time: "today 17:04", "yesterday 03:33", "Sat 05:12"."""
    then, today = time.localtime(ts), time.localtime(now)
    clock = time.strftime("%H:%M", then)
    days = (datetime(*today[:3]) - datetime(*then[:3])).days
    if days == 0:
        return f"today {clock}"
    if days == 1:
        return f"yesterday {clock}"
    if days < 7:
        return f"{time.strftime('%a', then)} {clock}"
    return time.strftime("%d %b %H:%M", then)


class Announced:
    """Keys of problems already told, kept across restarts (a JSON list, newest
    500). Used by LAN jobs (lan_jobs.py) and house warnings (house.py)."""

    def __init__(self, path: Path | None = None):
        self._path = path
        self._lock = threading.Lock()
        self._keys: list[str] = self._load()

    def done(self) -> set[str]:
        with self._lock:
            return set(self._keys)

    def add(self, keys: list[str]) -> None:
        current = self.done_list()
        self._write(current + [k for k in keys if k not in current])

    def forget(self, prefix: str) -> None:
        """A problem that cleared: its next occurrence is news again."""
        with self._lock:
            if not any(k.startswith(prefix) for k in self._keys):
                return
        self._write([k for k in self.done_list() if not k.startswith(prefix)])

    def done_list(self) -> list[str]:
        with self._lock:
            return list(self._keys)

    def _write(self, keys: list[str]) -> None:
        with self._lock:
            self._keys = keys[-500:]
            snapshot = list(self._keys)
        if self._path is not None:
            with contextlib.suppress(OSError):
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_suffix(".tmp")
                tmp.write_text(json.dumps(snapshot))
                os.replace(tmp, self._path)

    def _load(self) -> list[str]:
        if self._path is None:
            return []
        try:
            data = json.loads(self._path.read_text())
            return [str(k) for k in data] if isinstance(data, list) else []
        except (OSError, ValueError):
            return []


def announcement_prompt(lines: list[str], about: str) -> str:
    return (f"[News from {about}, not from the person. Tell them "
            "briefly and plainly, in one or two spoken sentences, then stop: "
            + "; ".join(lines) + "]")


def greeting_addendum(lines: list[str], about: str) -> str:
    return (f" Right after the greeting, also tell them this news from {about}, "
            "in one short sentence: " + "; ".join(lines) + ".")
