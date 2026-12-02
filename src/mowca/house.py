"""House facts: quick facts about the Pi and the LAN
machines — is gpubox up, how full is bigpool, how hot is the Pi.

Every command comes from the allow-list in `tools.toml` (hosts + facts); the
LLM never composes one. Two routes, so a turn never waits on anything slow:

- **background collector** (route A): each fact's command runs every `every_s`
  on its host — locally, or over SSH with a kept-open connection (~30-50 ms per
  command) — and the parsed one-liner is kept in a HouseStore;
- **in-turn lookup** (route B): HouseInjector, after the TimeStamper, appends the
  relevant readings to a message whose words mention a machine or a topic
  ("disk", "GPU", "bigpool", "how are the machines?"). A reading older than
  `fresh_s` is refreshed first under a hard `budget_ms`; a refresh that misses
  the budget finishes in the background and the turn goes ahead without it.

Problems (disk or pool nearly full, pool not healthy, hot GPU or Pi, a watched
host not answering) need two readings in a row, then are told unprompted like
LAN job problems — at the next pause, or with the arrival greeting — once per problem,
restarts included (~/.mowca/house-announced.json); once it clears, a recurrence
is news again.
"""

from __future__ import annotations

import asyncio
import os
import re
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mowca.announce import MOWCA_DIR, Announced, when

REPO = Path(__file__).resolve().parents[2]
SSH_OPTIONS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
               "-o", "ControlMaster=auto", "-o", "ControlPath=~/.ssh/cm-%C",
               "-o", "ControlPersist=600")
# Mowca's own key and account on each machine (deploy/hosts): everything it runs
# there once that is set up; only mowca-exec's checked commands get through.
EXEC_KEY = MOWCA_DIR / "ssh" / "id_ed25519"
EXEC_OPTIONS = ("-i", str(EXEC_KEY), "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none",
                "-o", "BatchMode=yes", "-o", "ConnectTimeout=3", "-o", "ControlMaster=auto",
                "-o", f"ControlPath={MOWCA_DIR}/ssh/cm-%C", "-o", "ControlPersist=600")
REFUSED = 126         # mowca-exec said no (the reason is on stderr)
UNREACHABLE = 255     # ssh's own exit code: no connection (down, refused, host key)
COMMAND_TIMEOUT_S = 10.0
CONFIRM = 2           # readings in a row before a problem is real
MAX_OUTPUT = 4096

# Words that ask about the machines in general: every fact is attached.
GENERAL_WORDS = ("machines", "computers", "servers", "komputer*", "maszyn*", "status",
                 "everything ok", "all ok", "how is everything", "house status",
                 # "check my LAN if everything is healthy" got "I'll check — one moment"
                 # and nothing checked
                 "lan", "network", "everything healthy", "all healthy", "everything up",
                 "everything fine", "anything wrong", "all systems", "sieć", "sieci")


@dataclass
class Host:
    name: str
    label: str
    ssh: str | None = None          # ~/.ssh/config alias; None = the Pi itself
    words: tuple[str, ...] = ()
    watch_down: bool = False        # announce when it stops answering
    account: str | None = None      # Mowca's read-only account there (deploy/hosts)
    exec_ready: bool = False        # that account answered mowca-info (explore.py)
    auto: bool = False              # adopted from the machine registry once its account
    #                                 answered (explore.adopt): only ever through that account

    @property
    def exec_target(self) -> str:
        return self.ssh or "localhost"  # the Pi: its own mowca account, over SSH too


@dataclass
class Fact:
    name: str
    host: str
    command: str
    parse: str
    every_s: float = 60.0
    warn: float | None = None
    words: tuple[str, ...] = ()
    label: str | None = None        # how the parser names the thing ("RTX 4090 GPU")


# ------------------------------------------------------------------ parsers ----
# Each turns a command's output into (one short spoken line, problem or None);
# a problem is (kind, line). Degrees are spelled out: the line may be read aloud.


def _num(text: str) -> float | None:
    try:
        return float(text.strip().rstrip("%"))
    except ValueError:
        return None


def _size(kib: float) -> str:
    for unit, div in (("TB", 1024 ** 3), ("GB", 1024 ** 2), ("MB", 1024)):
        if kib >= div:
            value = kib / div
            return f"{value:.1f} {unit}" if value < 10 else f"{value:.0f} {unit}"
    return f"{kib:.0f} KB"


def parse_uptime(out: str, fact: Fact):
    """`uptime` on Linux and macOS."""
    up = re.search(r"up\s+(.*?),\s+(?:\d+ users?|load)", out)
    load = re.search(r"load averages?:\s*([\d.]+)", out)
    parts = []
    if up:
        span = re.sub(r"\s+", " ", up.group(1))
        if days := re.search(r"(\d+) days?", span):
            parts.append(f"up {days.group(1)} days" if days.group(1) != "1" else "up 1 day")
        elif hm := re.search(r"(\d+):(\d+)", span):
            parts.append(f"up {int(hm.group(1))} h {int(hm.group(2))} min")
        else:
            parts.append(f"up {span}")
    if load:
        parts.append(f"load {float(load.group(1)):.1f}")
    return ", ".join(parts) or None, None


# Mounts that are the system's plumbing, not disks anyone asks about.
_SYSTEM_MOUNTS = re.compile(r"^/(boot|run|dev|sys|proc|snap|var/lib/docker)(/|$)"
                            r"|^/System/Volumes/(?!Data$)")


def parse_df(out: str, fact: Fact):
    """`df -Pk [mount]`: every disk listed, named by its mount's last part
    ("archivedisk"); the root is "disk", or "system disk" beside others.
    The fullest one over `warn` is the problem."""
    disks = []
    for row in out.splitlines()[1:]:
        cols = row.split()
        if len(cols) < 6 or (pct := _num(cols[-2])) is None or (free := _num(cols[-3])) is None:
            continue
        mount = cols[-1]
        if not _SYSTEM_MOUNTS.search(mount):
            disks.append((mount in ("/", "/System/Volumes/Data"), mount, pct, free))
    lines, problem, worst = [], None, -1.0
    for root, mount, pct, free in disks:
        where = (("disk" if len(disks) == 1 else "system disk") if root
                 else mount.rstrip("/").rsplit("/", 1)[-1])
        lines.append(f"{where} {pct:.0f}% used, {_size(free)} free")
        if fact.warn is not None and pct >= fact.warn and pct > worst:
            worst, problem = pct, ("full", f"{where} {pct:.0f}% full, {_size(free)} free")
    return "; ".join(lines) or None, problem


def parse_nvidia(out: str, fact: Fact):
    """nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu
    --format=csv,noheader,nounits (fields may be [N/A], e.g. on unified memory)."""
    cols = [c.strip() for c in out.strip().splitlines()[0].split(",")] if out.strip() else []
    if len(cols) < 4:
        return None, None
    busy, used, total, temp = (_num(c) for c in cols[:4])
    name = fact.label or "GPU"
    parts = []
    if busy is not None:
        parts.append(f"{name} {busy:.0f}% busy")
    if used is not None and total:
        parts.append(f"{used / 1024:.1f} of {total / 1024:.1f} GB memory used")
    if temp is not None:
        parts.append(f"{temp:.0f} degrees")
    problem = None
    if temp is not None and fact.warn is not None and temp >= fact.warn:
        problem = ("hot", f"{name} hot, {temp:.0f} degrees")
    return ", ".join(parts) or None, problem


def parse_zpool(out: str, fact: Fact):
    """`zpool list -H -o name,health,capacity`."""
    lines, problem = [], None
    for row in out.splitlines():
        cols = row.split()
        if len(cols) < 3:
            continue
        name, health, cap = cols[0], cols[1], _num(cols[2])
        state = "healthy" if health == "ONLINE" else health
        lines.append(f"pool {name} {state}" + (f", {cap:.0f}% full" if cap is not None else ""))
        if problem is None and health != "ONLINE":
            problem = ("health", f"pool {name} is {health}")
        elif problem is None and cap is not None and fact.warn is not None and cap >= fact.warn:
            problem = ("full", f"pool {name} {cap:.0f}% full")
    return "; ".join(lines) or None, problem


def parse_vcgencmd_temp(out: str, fact: Fact):
    """`vcgencmd measure_temp` -> temp=51.6'C"""
    m = re.search(r"temp=([\d.]+)", out)
    if not m:
        return None, None
    temp = float(m.group(1))
    problem = (("hot", f"running hot, {temp:.0f} degrees")
               if fact.warn is not None and temp >= fact.warn else None)
    return f"{temp:.0f} degrees", problem


PARSERS: dict[str, Callable[[str, Fact], tuple[str | None, tuple[str, str] | None]]] = {
    "uptime": parse_uptime, "df": parse_df, "nvidia": parse_nvidia,
    "zpool": parse_zpool, "vcgencmd_temp": parse_vcgencmd_temp,
}


# ------------------------------------------------------------------ registry ----


def load_registry(path: Path) -> tuple[dict[str, Host], list[Fact]]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    hosts = {name: Host(name, h.get("label", name), h.get("ssh"), tuple(h.get("words", ())),
                        bool(h.get("watch_down", False)), h.get("account"))
             for name, h in data.get("hosts", {}).items()}
    facts = []
    for f in data.get("facts", []):
        if f["host"] not in hosts:
            raise ValueError(f"{path}: fact {f['name']} on unknown host {f['host']}")
        if f["parse"] not in PARSERS:
            raise ValueError(f"{path}: fact {f['name']}: no parser {f['parse']!r} "
                             f"(have: {', '.join(PARSERS)})")
        facts.append(Fact(f["name"], f["host"], f["command"], f["parse"],
                          float(f.get("every_s", 60)), f.get("warn"), tuple(f.get("words", ())),
                          f.get("label")))
    return hosts, facts


# the readings a machine adopted from the registry gets (explore.adopt), as tools.toml
# gives the machines listed there: up/load and its disks
UPTIME_WORDS = ("uptime", "load", "busy", "reboot*", "restart*", "obciąż*")
DISK_WORDS = ("disk*", "disc*", "dysk*", "disk space", "free space", "storage",
              "miejsc* na dysku")
LINUX_DF = "df -Pkl -x tmpfs -x devtmpfs -x efivarfs -x squashfs -x overlay"
MAC_DF = "df -Pk /System/Volumes/Data"


def default_facts(host: str, os_name: str | None) -> list[Fact]:
    """Uptime and disks for a machine of that OS (mowca-info's "os": Linux, Darwin)."""
    df = MAC_DF if (os_name or "").lower() == "darwin" else LINUX_DF
    return [Fact(f"{host}.up", host, "uptime", "uptime", 60.0, None, UPTIME_WORDS),
            Fact(f"{host}.disk", host, df, "df", 300.0, 90, DISK_WORDS)]


def _words_re(words) -> re.Pattern | None:
    """Whole words; a trailing * matches any ending (Polish inflection)."""
    alts = [re.escape(w[:-1]) + r"\w*" if w.endswith("*") else re.escape(w) for w in words]
    return re.compile(r"\b(?:" + "|".join(alts) + r")\b") if alts else None


# ------------------------------------------------------------------ store ----


@dataclass
class Reading:
    at: float                        # when the command finished
    text: str | None                 # the spoken one-liner (None = no usable output)
    problem: tuple[str, str] | None  # (kind, line)


@dataclass
class _Streak:
    """A problem seen in consecutive readings."""
    kind: str
    line: str
    since: float
    count: int = 1


@dataclass
class _HostState:
    fails: int = 0
    down_since: float | None = None
    error: str = ""
    hung_since: float | None = None   # logs in, but its commands time out
    tried_at: float | None = None     # the last answer or failure


# asked to look again ("try again", "check again", "it should be reachable"): a fresh
# check, waited for up to AGAIN_BUDGET_S — a failed connection shows in 3 s
_AGAIN = re.compile(r"\b(?:again|re-?check|retry|once more|right now|definitely|should be "
                    r"(?:reachable|up|on|running|online)|is (?:reachable|up|on|running|online)|"
                    r"(?:it'?s|it is) (?:not|definitely) (?:down|off)|sprawdź jeszcze|"
                    r"jeszcze raz)\b", re.I)
AGAIN_BUDGET_S = 5.0


# the number, not the computer: "And what's the number Pi?" got the Pi's temperature and
# its free disk said with it
_NUMBER_PI = re.compile(r"\b(?:the )?number pi\b|\bpi (?:number|to \d+|digits?)\b|"
                        r"\b(?:value|digits?|decimals?) of pi\b|\bpi (?:equals|is about|"
                        r"approximately)\b|\b(?:calculate|compute) pi\b", re.I)


class HouseStore:
    """Latest reading per fact, host reachability, and problems to tell."""

    def __init__(self, hosts: dict[str, Host], facts: list[Fact],
                 announced_path: Path | None = None):
        self.hosts, self.facts = hosts, facts
        self.readings: dict[str, Reading] = {}
        self._streaks: dict[str, _Streak] = {}
        self._host_state = {name: _HostState() for name in hosts}
        self._announced = Announced(announced_path)
        self._general = _words_re(GENERAL_WORDS)
        self._host_words = {n: _words_re(h.words) for n, h in hosts.items()}
        self._fact_words = {f.name: _words_re(f.words) for f in facts}

    def add(self, host: Host, facts: list[Fact]) -> None:
        """A machine taken on while running (explore.adopt): the collector reads its
        facts from the next second, and questions name it."""
        self.hosts[host.name] = host
        self._host_state.setdefault(host.name, _HostState())
        self._host_words[host.name] = _words_re(host.words)
        for fact in facts:
            if all(f.name != fact.name for f in self.facts):
                self.facts.append(fact)
                self._fact_words[fact.name] = _words_re(fact.words)

    # -- incoming ---------------------------------------------------------
    def record(self, fact: Fact, code: int, out: str, at: float) -> None:
        state = self._host_state[fact.host]
        state.tried_at = at
        if code == 124 and self.hosts[fact.host].ssh:
            # connected, logged in, and nothing back: nasbox answered ping
            # and took the key, then hung on "uptime" — up, but busy or stuck, not "gone dark"
            if state.down_since is not None:
                self._announced.forget(f"house/{fact.host}/down")
            state.fails, state.down_since = 0, None
            state.error = "connected, but the command did not finish"
            if state.hung_since is None:
                state.hung_since = at
            return
        if code == UNREACHABLE and self.hosts[fact.host].ssh:
            state.fails += 1
            state.error = out.strip().splitlines()[-1] if out.strip() else "no connection"
            if state.down_since is None:
                state.down_since = at
            return
        if state.down_since is not None:
            self._announced.forget(f"house/{fact.host}/down")
        state.fails, state.down_since, state.error, state.hung_since = 0, None, "", None
        text, problem = (PARSERS[fact.parse](out, fact) if code == 0 else (None, None))
        self.readings[fact.name] = Reading(at, text, problem)
        streak = self._streaks.get(fact.name)
        if problem is None:
            if self._streaks.pop(fact.name, None) is not None:
                self._announced.forget(f"house/{fact.name}/")
        elif streak and streak.kind == problem[0]:
            streak.count, streak.line = streak.count + 1, problem[1]
        else:
            self._streaks[fact.name] = _Streak(problem[0], problem[1], at)

    def host_down(self, host: str) -> float | None:
        """Since when the host has not answered (CONFIRM failures in a row)."""
        state = self._host_state[host]
        return state.down_since if state.fails >= CONFIRM else None

    def host_error(self, host: str) -> str:
        return self._host_state[host].error

    # -- questions --------------------------------------------------------
    def hosts_named(self, text: str) -> list[str]:
        """The machines a message names ("nasbox", "the NAS")."""
        text = text.lower()
        return [n for n, r in self._host_words.items() if r and r.search(text)]

    def select(self, text: str) -> list[Fact] | None:
        """The facts a message asks about, or None when it is not about the machines."""
        from mowca import legend
        if legend.asks(text) is not None:   # "status" is a general word here, but "your
            return None                     # status bar" is the screen's
        text = _NUMBER_PI.sub(" ", text.lower())   # "what's the number pi?": not the Pi
        general = bool(self._general and self._general.search(text))
        hosts = {n for n, r in self._host_words.items() if r and r.search(text)}
        topics = {f.name for f in self.facts
                  if (r := self._fact_words[f.name]) and r.search(text)}
        if general:
            return list(self.facts)
        if hosts and topics:
            both = [f for f in self.facts if f.host in hosts and f.name in topics]
            return both or [f for f in self.facts if f.host in hosts]
        if hosts:
            return [f for f in self.facts if f.host in hosts]
        if topics:
            return [f for f in self.facts if f.name in topics]
        return None

    def digest(self, facts: list[Fact], now: float) -> str:
        """One line per host: its readings, or that it is not answering."""
        lines = []
        for host in dict.fromkeys(f.host for f in facts):
            label = self.hosts[host].label
            state = self._host_state[host]
            tried = (f", last tried {when(state.tried_at, now)}"
                     if state.tried_at is not None else "")
            if (since := self.host_down(host)) is not None:
                lines.append(f"{label}: not reachable — no connection since "
                             f"{when(since, now)}{tried} ({state.error})")
                continue
            if state.hung_since is not None:
                lines.append(f"{label}: on the network and it lets me log in, but its commands "
                             f"have not finished since {when(state.hung_since, now)}{tried} — "
                             "it is up but busy or stuck, NOT unreachable; no fresh readings")
                continue
            parts = []
            for fact in (f for f in facts if f.host == host):
                reading = self.readings.get(fact.name)
                if reading is None or reading.text is None:
                    continue
                stale = now - reading.at > 3 * fact.every_s
                # over its warning threshold: said as such ("99% full" came out as
                # "a bit low")
                flag = f" — WARNING, {reading.problem[1]}" if reading.problem else ""
                parts.append(reading.text + flag
                             + (f" (as of {when(reading.at, now)})" if stale else ""))
            lines.append(f"{label}: " + ("; ".join(parts) if parts else "no reading yet"))
        return " | ".join(lines)

    # -- unprompted -------------------------------------------------------
    def problems(self) -> list[tuple[str, str]]:
        found = []
        for name, host in self.hosts.items():
            if host.watch_down and self.host_down(name) is not None:
                found.append((f"house/{name}/down",
                              f"{host.label} is not answering"))
        by_name = {f.name: f for f in self.facts}
        for name, streak in self._streaks.items():
            if streak.count >= CONFIRM and self.host_down(by_name[name].host) is None:
                label = self.hosts[by_name[name].host].label
                found.append((f"house/{name}/{streak.kind}",
                              f"{label}: {streak.line}"))
        return found

    def unannounced(self, now: float) -> list[tuple[str, str]]:
        done = self._announced.done()
        return [p for p in self.problems() if p[0] not in done]

    def mark_announced(self, keys: list[str]) -> None:
        self._announced.add(keys)


# ------------------------------------------------------------------ running ----


_warm: set[str] = set()                    # kept-open SSH connections (target@user)
_opening: dict[str, asyncio.Lock] = {}


async def run_command(host: Host, command: str,
                      timeout: float = COMMAND_TIMEOUT_S) -> tuple[int, str]:
    """(exit code, output) of an allow-listed command; UNREACHABLE for no SSH
    connection (the output is then ssh's error), 124 for a timeout. Only stdout is
    parsed: ssh's own notices must not end up in a reading. Through Mowca's own
    account once it answers there (host.exec_ready); the Pi's own facts stay local."""
    restricted = host.exec_ready and bool(host.ssh)
    if host.auto and not restricted:          # adopted: never with anyone else's login
        return UNREACHABLE, f"Mowca's account on {host.label} does not answer"
    code, out, err = await run_restricted(host, command, timeout) if restricted \
        else await _connected(host, command, timeout, False)
    if restricted and code == UNREACHABLE and "Permission denied" in err:
        host.exec_ready = False  # the account was removed: back to the old way
        if host.auto:
            return UNREACHABLE, f"Mowca's account on {host.label} was removed"
        code, out, err = await _connected(host, command, timeout, False)
    return code, (err if code in (UNREACHABLE, 124, 127) else out)


async def run_restricted(host: Host, command: str, timeout: float = COMMAND_TIMEOUT_S
                         ) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of a command sent to mowca-exec on the host, with
    Mowca's own key. REFUSED (126) and the reason on stderr when the policy says no."""
    if not host.account:
        return REFUSED, "", f"Mowca has no read-only account on {host.label}"
    return await _connected(host, command, timeout, True)


async def _connected(host: Host, command: str, timeout: float, restricted: bool
                     ) -> tuple[int, str, str]:
    remote = restricted or host.ssh
    key = f"{host.exec_target}@{host.account if restricted else ''}"
    if remote and key not in _warm:
        # the first command opens the shared connection alone; racing ones would
        # each start their own ("ControlSocket … already exists")
        async with _opening.setdefault(key, asyncio.Lock()):
            if key not in _warm:
                result = await _run(host, command, timeout, restricted)
                if result[0] != UNREACHABLE:
                    _warm.add(key)
                return result
    result = await _run(host, command, timeout, restricted)
    if result[0] == UNREACHABLE:
        _warm.discard(key)
    return result


async def _run(host: Host, command: str, timeout: float, restricted: bool = False
               ) -> tuple[int, str, str]:
    if restricted:
        argv = ["ssh", *EXEC_OPTIONS, "-l", str(host.account), host.exec_target, command]
    elif host.ssh:
        argv = ["ssh", *SSH_OPTIONS, host.ssh, command]
    else:
        argv = ["sh", "-c", command]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
    except OSError as exc:
        return 127, "", str(exc)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", "timed out"
    limit = MAX_OUTPUT if not restricted else 64 * 1024
    return (proc.returncode or 0, out[:limit].decode(errors="replace"),
            err[:MAX_OUTPUT].decode(errors="replace"))


class Collector:
    """Keeps every fact fresh in the background; refreshes on demand."""

    def __init__(self, store: HouseStore, log: Callable[[str], None] = print,
                 runner=run_command, clock: Callable[[], float] = time.time):
        self.store, self._log, self._run, self._clock = store, log, runner, clock
        self._inflight: dict[str, asyncio.Task] = {}
        self._tried: dict[str, float] = {}
        self._reported_down: set[str] = set()

    def refresh(self, fact: Fact) -> asyncio.Task:
        task = self._inflight.get(fact.name)
        if task is None or task.done():
            task = asyncio.create_task(self._refresh(fact))
            self._inflight[fact.name] = task
        return task

    async def _refresh(self, fact: Fact) -> None:
        self._tried[fact.name] = self._clock()
        code, out = await self._run(self.store.hosts[fact.host], fact.command)
        self.store.record(fact, code, out, self._clock())
        down = self.store.host_down(fact.host) is not None
        if down and fact.host not in self._reported_down:
            self._reported_down.add(fact.host)
            self._log(f"house: {fact.host} not reachable ({self.store.host_error(fact.host)})")
        elif not down and fact.host in self._reported_down and code != UNREACHABLE:
            self._reported_down.discard(fact.host)
            self._log(f"house: {fact.host} reachable again"
                      + (" — but its commands time out" if code == 124 else ""))
        elif code == 124 and fact.host not in self._reported_down:
            self._log(f"house: {fact.host} lets me log in, but '{fact.command}' did not finish "
                      f"— up, but busy or stuck")

    async def lookup(self, facts: list[Fact], fresh_s: float, budget_s: float) -> set[str]:
        """Refresh the stale ones among `facts`, waiting at most budget_s. Stale =
        not *tried* for fresh_s, so a host that is down is not retried per question.
        Returns the hosts still being checked when the wait ran out."""
        now = self._clock()
        stale = [f for f in facts if now - self._tried.get(f.name, -1e18) > fresh_s]
        tasks = [(f.host, self.refresh(f)) for f in stale]
        if tasks:
            await asyncio.wait([t for _, t in tasks], timeout=budget_s)
        return {host for host, task in tasks if not task.done()}

    async def run(self) -> None:
        while True:
            now = self._clock()
            for fact in self.store.facts:
                if now - self._tried.get(fact.name, -1e18) >= fact.every_s:
                    self.refresh(fact)
            await asyncio.sleep(1)


def tools_path(cfg: dict) -> Path:
    path = Path(os.path.expanduser(cfg.get("tools", "tools.toml")))
    return path if path.is_absolute() or path.exists() else REPO / path


def open_house(cfg: dict, log: Callable[[str], None] = print
               ) -> tuple[HouseStore | None, Collector | None]:
    """(store, collector) per [house]; (None, None) when off or the registry is bad."""
    if not cfg.get("enabled", False):
        return None, None
    path = tools_path(cfg)
    try:
        hosts, facts = load_registry(path)
    except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError) as exc:
        log(f"house: cannot load {path} ({exc}); house facts off")
        return None, None
    store = HouseStore(hosts, facts, MOWCA_DIR / "house-announced.json")
    return store, Collector(store, log=log)


try:
    from mowca.inject import ContextInjector

    class HouseInjector(ContextInjector):
        """A message that asks about the machines gets their latest readings
        appended. Stale readings get budget_s to refresh, no more."""

        marks = ("[House machines",)

        def __init__(self, store: HouseStore, collector: Collector, fresh_s: float = 90.0,
                     budget_s: float = 0.08, clock: Callable[[], float] = time.time,
                     log: Callable[[str], None] | None = None, hint: str = "",
                     answered_by: tuple[str, ...] = ()) -> None:
            super().__init__()
            self._store, self._collector, self._hint = store, collector, hint
            # a message already answered by these notes gets no readings: next to
            # "how big is the books folder?" they made Qwen guess (bench/llm/whytools.py)
            self.marks = (*self.marks, *answered_by)
            self._fresh_s, self._budget_s, self._clock, self._log = fresh_s, budget_s, clock, log

        async def note(self, text: str, messages: list[dict]) -> str | None:
            facts = self._store.select(text)
            if not facts:
                return None
            started = time.monotonic()
            # "Nasbox should be reachable. Try again.": checked again now, waited for — it
            # had been given the 07:03 failure five minutes on, twice
            again = bool(_AGAIN.search(text.split("\n")[0]))
            pending = await self._collector.lookup(facts, 0.0 if again else self._fresh_s,
                                                   AGAIN_BUDGET_S if again else self._budget_s)
            digest = self._store.digest(facts, self._clock())
            if again:
                digest = ("checked again just now" + (
                    f" — {', '.join(sorted(pending))} still had not answered after "
                    f"{AGAIN_BUDGET_S:g} s" if pending else "") + ": " + digest)
            if self._log:
                self._log(f"house: readings added in "
                          f"{(time.monotonic() - started) * 1000:.0f} ms — {digest[:120]}")
            return (f"{self.marks[0]}, latest readings (for answering; mention only what was "
                    f"asked — but asked about a machine's disks or space, give each disk "
                    f"listed, not just the first, in plain spoken sentences, no list): {digest}"
                    + (f" — {self._hint}" if self._hint else "") + "]")
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    HouseInjector = None  # type: ignore[assignment,misc]
