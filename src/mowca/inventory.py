"""The house's machine inventory, read from a machine registry folder ([house] inventory).

Mowca's own list (tools.toml) holds only the machines it takes readings from, so a
machine added to the network stayed unknown to it: "do you see a machine named
jetson?" — "No". A registry of everything on the network fixes that:

    <folder>/machines.yaml        machines: [{name, aliases, kind, ip, hardware, os,
                                  ram, status, location, last_seen, notes}, …]
    <folder>/fleet/facts.json     optional: the latest findings per machine from
                                  monitoring scripts ({"machines": {name: [{skill,
                                  label, status, text}]}})

Keep it wherever your inventory lives (a script, a synced folder) and point [house]
inventory at it. This module reads both (again whenever a file changes) for:
- a note when the machines are asked about ("what computers are on my network?",
  "what is jetson?") — InventoryInjector;
- the machine_inventory tool, for what the rule misses;
- names for addresses in pings and sweeps (explore.py);
- telling, once, of a computer new to the registry (Teller in pipeline.py).

Read only. Operator notes (firewall rules, quirks) are left out of what the LLM is
given — they are for the people who keep the registry, not talk.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover — pip install -e ".[inventory]"
    yaml = None

DEFAULT_DIR = "~/fleet/registry"   # an example; [house] inventory sets it
MARKS = ("[The house's machine inventory",)
ABOUT = "the house's machine inventory"
COMPUTERS = frozenset({"computer", "nas"})
# names and aliases that are everyday words, or Mowca itself: not a machine being named
COMMON = frozenset({"watch", "router", "iphone", "mowca", "localhost", "imac", "media",
                    "purple", "home", "station", "phone", "unknown", "spark"})
STATUS_ORDER = {"active": 0, "unknown": 1, "unconfirmed": 1, "inactive": 2}

_ASKS = re.compile(
    r"\b(?:computers?|machines?|devices?|boxes|hosts?|servers?|nodes?|gadgets?)\b[^.?!]*"
    r"\b(?:network|lan|wi-?fi|house|home|have|own|are there|online|connected|know)\b"
    r"|\b(?:what(?:'s| is)|who(?:'s| is)) (?:on|connected to) (?:my|the|our) "
    r"(?:network|lan|wi-?fi)\b"
    r"|\b(?:machine|device|network) inventory\b"
    r"|\bhow many (?:computers|machines|devices)\b"
    r"|\b(?:new|unknown|another|other) (?:computers?|machines?|devices?)\b", re.I)


# what a machine is, rather than how it is doing (that is the house readings')
_IDENTITY = re.compile(r"\b(?:what(?:'s| is| are)|which|tell me (?:about|more)|where(?:'s| is)|"
                       r"describe|know (?:about|anything)|see|heard of|kind of|type of|"
                       r"what sort|inventory|registry|alias|also called|plugged)\b", re.I)

# what a machine is made of — the registry has it, the house readings do not: "What's the
# RAM memory though?" about macbox got "128 gigabytes", then "the note says 128" with
# no note at all (it has 64)
_SPECS = re.compile(r"\b(?:ram|memory|cpus?|cores?|gpus?|graphics|chip|processor|specs?|"
                    r"specifications?|hardware|model|arch\w*|operating system|os|"
                    r"how (?:big|powerful|fast|much memory))\b", re.I)


def _when(value) -> str:
    return str(value or "")[:10]


class Inventory:
    """machines.yaml and fleet/facts.json, read again whenever either changes."""

    def __init__(self, directory: str | Path = DEFAULT_DIR,
                 log: Callable[[str], None] | None = None) -> None:
        self.dir = Path(os.path.expanduser(str(directory)))
        self._log = log or (lambda m: None)
        self._stamp: tuple = ()
        self.machines: list[dict] = []
        self.facts: dict[str, list[dict]] = {}
        self.facts_at = ""
        self.readable_ips: set[str] = set()   # machines Mowca takes live readings from
        self._readable_at = 0.0

    async def refresh_readable(self, hosts, every_s: float = 600.0) -> set[str]:
        """The addresses of the tools.toml hosts (house.Host), resolved at most every
        `every_s`: a machine there gets live readings, the rest only the registry."""
        import time

        from mowca import explore
        if hosts and time.monotonic() - self._readable_at >= every_s:
            import asyncio
            found = await asyncio.gather(*(explore.ssh_address(h.ssh) for h in hosts if h.ssh))
            ips = {ip for ip in found if ip}
            ips |= {ip for ip in await explore.local_addresses() if not ip.startswith("127.")}
            self.readable_ips, self._readable_at = ips, time.monotonic()
        return self.readable_ips

    def readable(self, ip: str) -> bool:
        return ip in self.readable_ips

    @property
    def path(self) -> Path:
        return self.dir / "machines.yaml"

    def available(self) -> bool:
        return yaml is not None and self.path.is_file()

    def load(self) -> list[dict]:
        """The machines, read again if a file changed; [] when the registry is missing
        or broken (the last good copy is kept)."""
        if not self.available():
            return self.machines
        facts = self.dir / "fleet" / "facts.json"
        stamp = tuple(p.stat().st_mtime if p.is_file() else 0 for p in (self.path, facts))
        if stamp == self._stamp:
            return self.machines
        try:
            loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)    # libyaml: ~10x faster
            data = yaml.load(self.path.read_text(), Loader=loader)
            machines = [m for m in (data or {}).get("machines", []) if m.get("name")]
        except (OSError, yaml.YAMLError) as exc:
            self._log(f"inventory: could not read {self.path}: {exc}")
            return self.machines
        try:
            raw = json.loads(facts.read_text()) if facts.is_file() else {}
        except (OSError, ValueError):
            raw = {}
        self.machines = machines
        self.facts = raw.get("machines", {}) if isinstance(raw, dict) else {}
        self.facts_at = _when(raw.get("generated_at")) if isinstance(raw, dict) else ""
        self._stamp = stamp
        self._log(f"inventory: {len(machines)} machine(s) from {self.path} "
                  f"({sum(m.get('kind') in COMPUTERS for m in machines)} computers)")
        return machines

    # -- lookups -----------------------------------------------------------
    def computers(self) -> list[dict]:
        return [m for m in self.load() if m.get("kind") in COMPUTERS]

    def names_by_ip(self) -> dict[str, str]:
        return {str(m["ip"]): m["name"] for m in self.load() if m.get("ip")}

    def spoken_names(self, machine: dict) -> list[str]:
        """How a machine may be said: its name and aliases, hyphens as spaces
        ("raspberrypi-2" → "raspberrypi 34"). Left out: short ones, everyday words,
        and the 7-letter Syncthing device codes ("ABCD123")."""
        out = set()
        for name in [machine["name"], *(machine.get("aliases") or [])]:
            name = str(name)
            if re.fullmatch(r"[A-Z0-9]{7}", name):
                continue
            for said in (name.lower(), name.lower().replace("-", " ")):
                if len(said) >= 4 and said not in COMMON:
                    out.add(said)
        return sorted(out, key=len, reverse=True)

    def named_in(self, text: str) -> list[dict]:
        """The machines `text` names, by name or alias."""
        low = text.lower()
        found = []
        for m in self.load():
            for said in self.spoken_names(m):
                if re.search(rf"(?<![\w-]){re.escape(said)}(?![\w-])", low):
                    found.append(m)
                    break
        return found

    def find(self, name: str) -> dict | None:
        key = name.strip().lower()
        for m in self.load():
            if key in {str(n).lower() for n in [m["name"], *(m.get("aliases") or [])]}:
                return m
        hits = self.named_in(name)
        return hits[0] if len(hits) == 1 else None

    # -- words -------------------------------------------------------------
    def line(self, m: dict, short: bool = False) -> str:
        """One machine in a line: what, where, address, up or not (`short`: what,
        address and status only)."""
        parts = [m["name"]]
        what = m.get("hardware") or m.get("kind") or ""
        if what:
            parts.append(str(what))
        if m.get("os") and not short:
            parts.append(str(m["os"]))
        if m.get("location") and not short:
            parts.append(f"at: {m['location']}")
        if m.get("ip"):
            parts.append(f"{m['ip']}" + (f" ({m['connection']})" if m.get("connection") else ""))
        status = m.get("status") or "unknown"
        seen = _when(m.get("last_seen"))
        parts.append(f"{status}" + (f", usually {m['presence']}" if m.get("presence") else "")
                     + (f", last seen {seen}" if seen else ""))
        return " — ".join(parts)

    def detail(self, m: dict) -> str:
        """One machine in full: the line, its aliases, and what the skills last found."""
        text = self.line(m)
        aliases = [str(a) for a in (m.get("aliases") or [])]
        if aliases:
            text += f". Also called: {', '.join(aliases)}"
        for key in ("ram", "arch", "owner"):
            if m.get(key):
                text += f". {key}: {m[key]}"
        found = [f"{f.get('label') or f.get('skill')}: {f.get('text')} ({f.get('status')})"
                 for f in self.facts.get(m["name"], []) if f.get("text")]
        if found:
            text += ". The skills last found" + (f" ({self.facts_at})" if self.facts_at
                                                 else "") + ": " + "; ".join(found)
        return text

    def listing(self, computers_only: bool = True) -> str:
        machines = self.computers() if computers_only else self.load()
        machines = sorted(machines, key=lambda m: (STATUS_ORDER.get(m.get("status"), 1),
                                                   m["name"]))
        text = "; ".join(self.line(m, short=True) for m in machines)
        if computers_only:
            others = [m for m in self.load() if m.get("kind") not in COMPUTERS]
            if others:
                kinds = sorted({str(m.get("kind") or "unknown") for m in others})
                text += (f". Besides the computers, {len(others)} other devices "
                         f"({', '.join(kinds)}): " + ", ".join(m["name"] for m in others))
        return text

    def note(self, text: str, earlier: list[str] = ()) -> str | None:
        """The note for a question about the machines, or None when it is not one.
        `earlier`: the conversation's last messages, newest first — "what's the RAM on
        that machine?" means the one just talked of."""
        if not self.available():
            return None
        named = self.named_in(text)
        specs = bool(_SPECS.search(text))
        if not named and specs:
            named = next((found for said in earlier if (found := self.named_in(said))), [])
        if not named and not _ASKS.search(text):
            return None
        if named and not _ASKS.search(text) and not _IDENTITY.search(text) and not specs \
                and all(m.get("ip") and self.readable(str(m["ip"])) for m in named):
            return None                     # "is gpubox up?": the house readings answer
        if not self.load():
            return None
        head = f"{MARKS[0]} — the fleet skills' registry on gpubox, {_mtime(self.path)}"
        if named:
            body = " | ".join(self.detail(m) + (
                ". Mowca takes live readings (uptime, disks) from it" if m.get("ip")
                and self.readable(str(m["ip"])) else
                ". Mowca has no live readings from it — only this registry")
                for m in named[:3])
        else:
            body = "Computers: " + self.listing(computers_only=True)
        return (f"{head}: {body}. Answer from this; for live uptime or disk use, only "
                f"the house readings count. 'active' is the registry's word, not a ping "
                f"just now. A machine's memory, processor or other hardware is only what "
                f"this says — a figure it does not give, you do not know.]")

    # -- new computers, told once -----------------------------------------
    def new_computers(self, known: set[str]) -> list[dict]:
        return [m for m in self.computers() if m["name"] not in known]


def _mtime(path: Path) -> str:
    import time
    return "updated " + time.strftime("%d %b %Y", time.localtime(path.stat().st_mtime))


def tool(inv: Inventory):
    """machine_inventory, for the LLM's own calls."""
    from mowca.tools import Tool

    def run(name: str = "", which: str = "computers") -> str:
        if not inv.load():
            return "the machine inventory is not available"
        if name:
            m = inv.find(name)
            if m is None:
                return (f"no machine called {name!r} in the inventory. Known: "
                        + ", ".join(x["name"] for x in inv.computers()))
            return inv.detail(m) + (". Mowca takes live readings from it"
                                    if m.get("ip") and inv.readable(str(m["ip"])) else "")
        return inv.listing(computers_only=which != "all")

    return Tool("machine_inventory",
                "Every computer (or every device) on Alex's network from the house's machine "
                "registry, kept by the fleet skills: what it is, where, its address, whether "
                "it is up, when last seen, and the skills' latest findings; or one machine "
                "by name. For 'what computers do I have', 'what is jetson'. Not live "
                "readings: uptime and disks come from house_facts.",
                {"name": {"type": "string", "description": "One machine, if asked about"},
                 "which": {"type": "string", "enum": ["computers", "all"]}},
                [], run)


class NewComputers:
    """A teller (pipeline.Teller): a computer that appears in the registry is told of
    once. The first time, everything already there counts as known."""

    def __init__(self, inv: Inventory, announced) -> None:
        self.inv, self._announced = inv, announced
        if not announced.done() and inv.load():
            announced.add([self._key(m) for m in inv.computers()])

    @staticmethod
    def _key(m: dict) -> str:
        return f"inventory/{m['name']}"

    def unannounced(self, now: float) -> list[tuple[str, str]]:
        if not self.inv.available():
            return []
        done = self._announced.done()
        return [(self._key(m), "a new computer in the house's machine inventory: "
                 + self.inv.line(m)) for m in self.inv.computers() if self._key(m) not in done]

    def mark_announced(self, keys: list[str]) -> None:
        self._announced.add(keys)


try:
    from mowca.inject import ContextInjector

    class InventoryInjector(ContextInjector):
        """ "What computers are on my network?", "what is jetson?" — the registry."""

        marks = MARKS

        def __init__(self, inv: Inventory, hosts=(),
                     log: Callable[[str], None] | None = None) -> None:
            super().__init__()
            self._inv, self._hosts, self._log = inv, hosts, log   # hosts: the live dict
            self._refresh = None

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp
            said = unstamp(text).split("\n")[0]
            if not self._inv.available():
                return None
            if self._hosts and (self._refresh is None or self._refresh.done()):
                import asyncio  # which machines Mowca reads live: resolved off the turn's
                self._refresh = asyncio.ensure_future(  # path, every 10 min at most
                    self._inv.refresh_readable(list(self._hosts.values())))
            from mowca.clock import unstamp as plain
            earlier = [plain(m["content"]).split("\n")[0] for m in reversed(messages[-5:-1])
                       if isinstance(m.get("content"), str)]
            note = self._inv.note(said, earlier)
            if note is None:
                return None
            if self._hosts and not self._inv.readable_ips:  # a machine question first of all
                await self._refresh
                note = self._inv.note(said, earlier)
            if note and self._log:
                named = [m["name"] for m in self._inv.named_in(said)]
                self._log(f"inventory: asked — {', '.join(named) or 'the list'}")
            return note
except ImportError:  # pipecat not installed: the rest still works
    pass
