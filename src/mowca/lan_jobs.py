"""LAN jobs: what the house's scheduled jobs did.

Scheduled jobs (cron, systemd timers) report to the house MQTT broker — a small
wrapper around each job publishes — as retained JSON on
`home/jobs/<source>/<job>/status` (lifecycle: the fields the Job class below reads) and
`…/report` (a program's own result, e.g. backup_machine). JobSubscriber keeps
the latest of both in a JobStore; Mowca then

- answers job questions: when the person's words mention jobs ("did the backup
  work?", "any news?"), JobsInjector appends a compact job digest to that one
  message — append-only, so the llama.cpp prefix cache holds;
- reports problems unprompted: a failed run, a failed/partial report, or a run
  that is overdue (`every_s` x 1.5 + 15 min without a finish) — in the arrival
  greeting, or at the next pause mid-session (the voice loop's announcer).
  Announced problems are remembered in ~/.mowca/lan-jobs-announced.json
  (announce.Announced).

The subscriber runs in paho's own thread and reconnects by itself: a missing
broker never slows or stops the conversation.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from mowca.announce import MOWCA_DIR, Announced, when

ABOUT = "the house's scheduled jobs"  # how the announcer names these
STALE_FACTOR = 1.5  # overdue after every_s x this …
STALE_GRACE_S = 15 * 60  # … plus this

# Words that make a message about scheduled jobs (English + Polish), matched on
# whole-word prefixes of the lowercased message.
JOB_WORDS = (
    "backup", "back up", "backed up", "kopi", "wikipedia download", "wikipedia dump",
    "wikipedia job", "pobieranie wikipedii", "gutenberg", "cron", "job",
    "zadani", "scheduled", "overnight", "last night", "wczoraj w nocy", "archive",
    "archiwum", "mail triage", "ocr", "notes sync", "any news", "what's new", "whats new",
    "co nowego", "wiadomości", "everything ok", "all ok", "status",
    "mail refresh", "notes", "notatk", "distill", "task",
)
_JOB_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in JOB_WORDS) + r")")


def mentions_jobs(text: str) -> bool:
    return bool(_JOB_RE.search(text.lower()))


def _ts(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).timestamp()
    except ValueError:
        return None


@dataclass
class Job:
    source: str
    name: str
    status: dict = field(default_factory=dict)
    report: dict = field(default_factory=dict)

    @property
    def label(self) -> str:
        return self.name if self.source == "gpubox" else f"{self.name} on {self.source}"

    def finished_ts(self) -> float | None:
        return _ts(self.status.get("finished")) or _ts(self.report.get("at"))

    def state(self) -> str:
        """running / ok / partial / failed — the program's report wins for the
        same run (it knows partial vs ok), the wrapper covers crashes."""
        status = self.status.get("state")
        report = self.report.get("state")
        if status == "running":
            return "running"
        if report and (not status or (_ts(self.report.get("at")) or 0)
                       >= (_ts(self.status.get("started")) or 0) - 60):
            return "failed" if status == "failed" else report
        return status or report or "unknown"

    def summary(self) -> str:
        return self.report.get("summary") or self.status.get("summary") or ""

    def problem(self, now: float) -> tuple[str, str] | None:
        """(key, spoken line) when something needs attention, else None. The key
        changes with each new run, so every new failure is news once."""
        state = self.state()
        finished = self.finished_ts()
        if state in ("failed", "partial"):
            at = finished or now
            line = f"{self.label}: {state.upper()} {when(at, now)} — {self.summary()}"
            return f"{self.source}/{self.name}/{state}/{int(at)}", line.strip(" —")
        every = self.status.get("every_s")
        if every:
            last = (_ts(self.status.get("started")) if state == "running" else finished) or 0
            due = last + float(every) * STALE_FACTOR + STALE_GRACE_S
            if last and now > due:
                what = "still running since" if state == "running" else "no run since"
                return (f"{self.source}/{self.name}/overdue/{int(last)}",
                        f"{self.label}: overdue — {what} {when(last, now)}")
        return None


class JobStore:
    """The latest status + report per job; thread-safe (paho writes, the loop reads)."""

    def __init__(self, announced_path: Path | None = None, prefix: str = "home/jobs"):
        self.prefix = prefix.rstrip("/")
        self._jobs: dict[tuple[str, str], Job] = {}
        self._lock = threading.Lock()
        self._announced = Announced(announced_path)

    # -- incoming ---------------------------------------------------------
    def update(self, topic: str, payload: bytes | str) -> None:
        parts = topic[len(self.prefix) + 1:].split("/") if topic.startswith(self.prefix) else []
        if len(parts) != 3 or parts[2] not in ("status", "report"):
            return
        source, name, kind = parts
        try:
            data = json.loads(payload) if payload else {}
        except ValueError:
            return
        with self._lock:
            job = self._jobs.setdefault((source, name), Job(source, name))
            setattr(job, kind, data if isinstance(data, dict) else {})
            if not job.status and not job.report:  # cleared (an empty retained message)
                del self._jobs[(source, name)]

    # -- questions --------------------------------------------------------
    def jobs(self) -> list[Job]:
        with self._lock:
            return sorted(self._jobs.values(), key=lambda j: (j.source, j.name))

    def digest(self, now: float) -> str:
        """One compact line per job, problems with their summary (~10-15 tokens each)."""
        lines = []
        for job in self.jobs():
            problem = job.problem(now)
            if problem:
                lines.append(problem[1])
                continue
            state, finished = job.state(), job.finished_ts()
            at = f" {when(finished, now)}" if finished and state != "running" else ""
            lines.append(f"{job.label}: {state}{at}")
        return "; ".join(lines)

    # -- unprompted -------------------------------------------------------
    def unannounced(self, now: float) -> list[tuple[str, str]]:
        done = self._announced.done()
        return [p for job in self.jobs() if (p := job.problem(now)) and p[0] not in done]

    def mark_announced(self, keys: list[str]) -> None:
        self._announced.add(keys)


# ------------------------------------------------------------------ subscriber ----


class JobSubscriber:
    """paho-mqtt client in its own thread; feeds a JobStore; reconnects itself."""

    def __init__(self, store: JobStore, broker: str, port: int, username: str,
                 password: str, log: Callable[[str], None] = print):
        self.store, self.log = store, log
        self.connected = False
        self._client = None
        self._stopping = False
        self._args = (broker, int(port), username, password)

    def start(self) -> None:
        try:
            import paho.mqtt.client as mqtt
            from paho.mqtt.enums import CallbackAPIVersion
        except ModuleNotFoundError:
            self.log('jobs: paho-mqtt missing — pip install -e ".[lan-jobs]"; no LAN jobs')
            return
        broker, port, username, password = self._args
        client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id="")
        if username:
            client.username_pw_set(username, password)
        client.reconnect_delay_set(min_delay=2, max_delay=120)

        def on_connect(c, userdata, flags, reason, properties):
            self.connected = not reason.is_failure
            if self.connected:
                c.subscribe(f"{self.store.prefix}/#", qos=1)
                self.log(f"jobs: connected to {broker}:{port}")
            else:
                self.log(f"jobs: broker refused the connection ({reason})")

        def on_disconnect(c, userdata, flags, reason, properties):
            if self.connected and not self._stopping:
                self.log(f"jobs: lost the broker ({reason}); reconnecting")
            self.connected = False

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = lambda c, u, m: self.store.update(m.topic, m.payload)
        try:
            client.connect_async(broker, port, keepalive=60)
            client.loop_start()
        except (OSError, ValueError) as exc:
            self.log(f"jobs: cannot reach {broker}:{port} ({exc}); no LAN jobs")
            return
        self._client = client

    def stop(self) -> None:
        self._stopping = True
        if self._client is not None:
            with contextlib.suppress(Exception):
                self._client.loop_stop()
                self._client.disconnect()


def open_lan_jobs(cfg: dict, log: Callable[[str], None] = print
              ) -> tuple[JobStore, JobSubscriber | None]:
    """[lan_jobs] -> a store (always) and a started subscriber (backend "mqtt")."""
    path = MOWCA_DIR / "lan-jobs-announced.json"
    old = MOWCA_DIR / "news-announced.json"  # the name before the rename (Sep 2026)
    if old.exists() and not path.exists():
        with contextlib.suppress(OSError):
            old.rename(path)
    store = JobStore(path, cfg.get("prefix", "home/jobs"))
    if cfg.get("backend", "null") != "mqtt":
        return store, None
    password = ""
    if cfg.get("password_file"):
        try:
            password = Path(os.path.expanduser(cfg["password_file"])).read_text().strip()
        except OSError as exc:
            log(f"jobs: cannot read password_file ({exc}); connecting without it")
    subscriber = JobSubscriber(store, cfg.get("broker", "localhost"), cfg.get("port", 1883),
                                cfg.get("username", ""), password, log=log)
    subscriber.start()
    return store, subscriber


# ------------------------------------------------------------ pipeline pieces ----

try:
    from mowca.inject import ContextInjector

    class JobsInjector(ContextInjector):
        """A message that mentions jobs gets the job digest appended."""

        marks = ("[Scheduled jobs",)

        # said when nothing is known, so the LLM does not invent job results
        NO_REPORTS = ("NONE. No job has reported a single run yet (reporting started "
                      "today), so nothing is known about any job, including this one. "
                      "Say so; do not guess whether it worked")
        JOBS_OFF = ("NONE. LAN jobs are switched off in Mowca, so nothing is known about "
                    "any job. Say so; do not guess whether it worked")

        # Asked about "the migration job" (a kernel thread, migration/7), Qwen made one up
        # as "part of the backup" and invented a skipped "media folder with outdated
        # mappings" from this digest; the same line fixed the readings.
        ONLY_THESE = ("these are the only jobs and the only details known: a job not listed "
                      "is unknown, and never add a source, a reason or a detail that is not "
                      "written here")

        def __init__(self, store: JobStore, clock: Callable[[], float] = time.time,
                     enabled: bool = True, log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._store, self._clock, self._enabled = store, clock, enabled
            self._log = log

        async def note(self, text: str, messages: list[dict]) -> str | None:
            if not mentions_jobs(text):
                return None
            digest = (self._store.digest(self._clock()) or self.NO_REPORTS
                      if self._enabled else self.JOBS_OFF)
            if self._log:
                self._log(f"jobs: job digest added to the question — {digest[:120]}")
            return (f"{self.marks[0]}, latest runs (for answering; mention only what was "
                    f"asked): {digest} — {self.ONLY_THESE}]")
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    JobsInjector = None  # type: ignore[assignment,misc]
