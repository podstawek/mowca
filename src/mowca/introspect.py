"""Mowca about itself: its body, its software, and how it is doing right now.

Asked "what's inside you?", "how do you hear me?", "what model are you?", "how hot is
your processor?", Mowca answers from facts, not from the LLM's guesses about voice
assistants: the hardware and how it works from self.toml (kept in step with BOM.md and
docs/WIRING.md), and live readings taken when asked — the Pi's temperature, uptime,
memory and power warnings, the software versions and the models in use, the battery,
the screen and the sensor.

A rule adds the note when a question about Mowca names a topic (screen, microphones,
amplifier, computer, battery and power, sensors, software, architecture, libraries); the
LLM can also call about_myself for what the rule misses. Nothing of it is in the system
prompt: a note costs context only in the turn that asks.

"What runs where?" is read from the config each time (architecture_now): each stage, its
model and the machine it runs on, by self.toml's [machines]; "what libraries do you
use?" from the code's own imports, read once at start (libraries_now: ~1 s on the Pi).
"""

from __future__ import annotations

import ast
import importlib.metadata
import os
import platform
import re
import shlex
import subprocess
import sys
import threading
import time
import tomllib
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parents[2]
SELF = REPO / "self.toml"
TOPICS = ("overview", "body", "age", "abilities", "display", "audio", "computer", "power",
          "sensors", "software", "architecture", "libraries", "launch", "sources")
# asked for detail about how it runs: these three together, in full
DETAIL = ("launch", "architecture", "software")
_DETAILED = re.compile(r"\b(?:in (?:full )?detail|details?|detailed|everything|all about|"
                       r"in full|thorough(?:ly)?|exactly|precisely|specifics?|elaborate|"
                       r"the whole|each|every)\b", re.I)

# about Mowca: "you", "your", "yourself", its name
_SELF = re.compile(r"\b(you|your|yours|yourself|mowca|mówca)\b", re.I)
# asking how it is made or works, not "can you hear me?"
_ASKS = re.compile(r"\b(what|which|how|when|tell me|describe|explain|who|where|why|is there|"
                   r"show me your (?:mouth|face)|do you have|are you|have you got|inside|"
                   r"made of|built|run(?:ning)? on|"
                   r"powered|introduce|is your|are your|were you|do you use)\b", re.I)
# "can you tell me…", "could you explain…": the "you" is politeness, not the subject
_POLITE = re.compile(r"\b(?:can|could|would|will|do) you (?:please )?(?:tell me|tell us|say|"
                     r"explain|describe|show me|remind me)\b", re.I)
# "this kanji", "that character", "how is it built": about the thing on the screen or
# just spoken of, not about Mowca ("how this kanji is built? what parts does it consist
# of?" got Mowca's own parts)
_THIS_THING = re.compile(r"\b(?:this|that|the) (?:kanji|character|word|symbol|letter|sign|"
                         r"glyph|emoji|flag|one)\b|\b(?:is|does|was) (?:it|this|that)\b", re.I)
# the battery's state is power.py's ("how's your battery?"); its make is ours
_BATTERY_STATE = re.compile(r"\b(level|percent|charging|charged|left|how'?s your battery|"
                            r"how is your battery|running low|flat)\b", re.I)


def _toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def load(path: Path = SELF) -> dict[str, dict]:
    return {name: t for name, t in _toml(path).get("topics", {}).items()
            if isinstance(t, dict) and t.get("facts")}


def topics_in(said: str, known: dict[str, dict]) -> list[str]:
    """The topics a question about Mowca asks about, or [] (not about Mowca's make)."""
    bare = _POLITE.sub(" ", said)
    if not _SELF.search(bare) or not _ASKS.search(said):
        return []
    if _THIS_THING.search(bare) and not re.search(r"\b(?:you|your)\b.{0,12}\b(?:made|built|"
                                                   r"consist|parts|inside)\b|\b(?:made|built)"
                                                   r"\b.{0,8}\byou\b|\byou (?:use|run|have)\b",
                                                   bare, re.I):
        # ("which model do you use for speech recognition, and where does it run?": the
        # model's — "does it" had made it the thing just spoken of)
        return []                      # the kanji's parts, not Mowca's
    low = said.lower()
    found = [name for name, t in known.items()
             if any(re.search(rf"\b{re.escape(w)}\b", low) for w in t.get("words", ()))]
    if "power" in found and _BATTERY_STATE.search(said):
        return []                                     # "how's your battery?": power.py
    if re.search(r"\bwho are you\b|\bwhat are you\b|\babout yourself\b", low) \
            and "overview" not in found:
        found.insert(0, "overview")
    return found


# ------------------------------------------------------------------ live readings ----

def _read(path: str) -> str:
    try:
        return Path(path).read_text().strip().strip("\x00")
    except OSError:
        return ""


def _duration(seconds: float) -> str:
    days, rest = divmod(int(seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    if days:
        return f"{days} day{'s' * (days != 1)} {hours} hour{'s' * (hours != 1)}"
    if hours:
        return f"{hours} hour{'s' * (hours != 1)} {minutes} minutes"
    return f"{minutes} minutes"


def computer_now() -> str:
    parts = []
    model = _read("/proc/device-tree/model")
    if model:
        parts.append(model)
    temp = _read("/sys/class/thermal/thermal_zone0/temp")
    if temp.isdigit():
        parts.append(f"processor at {int(temp) / 1000:.0f} °C")
    uptime = _read("/proc/uptime").split()
    if uptime:
        parts.append(f"the Pi up for {_duration(float(uptime[0]))}")
    load = _read("/proc/loadavg").split()
    if load:
        parts.append(f"load {load[0]} on 4 cores")
    mem = dict(re.findall(r"^(\w+):\s+(\d+)", _read("/proc/meminfo"), re.M))
    if "MemTotal" in mem and "MemAvailable" in mem:
        parts.append(f"{int(mem['MemAvailable']) / 1048576:.1f} of "
                     f"{int(mem['MemTotal']) / 1048576:.1f} GB memory free")
    try:
        out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True,
                             timeout=2).stdout
        flags = int(out.split("=")[1], 16) if "=" in out else None
        if flags is not None:
            parts.append("no power or heat warnings since boot" if flags == 0 else
                         f"power or heat warnings since boot (throttled=0x{flags:x})")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    os_name = re.search(r'^PRETTY_NAME="([^"]+)"', _read("/etc/os-release"), re.M)
    if os_name:
        parts.append(f"{os_name.group(1)}, kernel {platform.release()}")
    return "; ".join(parts)


def _version(package: str) -> str:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return ""


def _commit() -> str:
    try:
        out = subprocess.run(["git", "-C", str(REPO), "log", "-1", "--format=%h %cd",
                              "--date=format:%-d %b %Y"], capture_output=True, text=True,
                             timeout=2).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if not out:
        return ""
    commit, _, when = out.partition(" ")
    return f"code version {commit}" + (f" ({when})" if when else "")


def _short(model: str) -> str:
    """A model's name as said: ".../Qwen3-30B-A3B-Instruct-2507-UD-Q4_K_XL.gguf" ->
    "Qwen3-30B-A3B-Instruct-2507 (4-bit)", "...whisper-large-v3-turbo-ct2" -> without -ct2."""
    name = re.sub(r"\.gguf$", "", model.rsplit("/", 1)[-1])
    m = re.search(r"[-_.](?:UD[-_])?(?:I?Q(\d)(?:_\w+)?|F16|BF16)$", name, re.I)
    if m:
        bits = f"{m.group(1)}-bit" if m.group(1) else "16-bit"
        name = f"{name[:m.start()]} ({bits})"
    return re.sub(r"[-_](ct2|onnx|fp16)$", "", name, flags=re.I)


def voice_now(config: dict, machines: dict[str, str]) -> str:
    """The voice speaking in this run, from the config with its flags folded in."""
    if LAUNCH.get("text"):
        return "no voice: I'm running in text mode, typed to and printed"
    tts = config.get("tts", {})
    engine = tts.get("engine", "")
    table = tts.get(engine) or {}
    if not engine:
        return ""
    voices = ", ".join(f"{v} ({lang})" for lang, v in table.get("voices", {}).items())
    model = table.get("model", "")
    others = [n.title() for n, t in tts.items() if isinstance(t, dict) and n != engine]
    # by the engine's own name: "chatterbox-turbo" alone read as not Chatterbox
    # ("Are you using Chatterbox?" — "No, I'm running chatterbox-turbo")
    return (f"in this run my voice is {engine.title()}"
            + (f" (model {model})" if model and model != engine else "")
            + (f", voice {voices}" if voices else "")
            + f", on {_where(table.get('base_url') or tts.get('base_url', ''), machines)}"
            + (f" — not {' or '.join(others)}" if others else ""))


def software_now(config: dict, machines: dict[str, str] | None = None) -> str:
    parts = [f"Python {platform.python_version()}", f"Pipecat {_version('pipecat-ai')}"]
    if commit := _commit():
        parts.append(commit)
    stt, llm = config.get("stt", {}), config.get("llm", {})
    if llm.get("model"):
        parts.append(f"language model {_short(llm['model'])}")
    if stt.get("model"):
        parts.append(f"speech recognition {_short(stt['model'])}"
                     + (f" ({stt.get('language', 'en')})" if not stt.get("auto_language")
                        else ""))
    if voice := voice_now(config, machines or {}):
        parts.append(voice)
    turn = config.get("turn", {}).get("detector")
    if turn:
        parts.append(f"end of turn: {turn.replace('_', ' ')}")
    deep = config.get("deep", {})
    if deep.get("enabled"):
        parts.append(f"careful thinking: {deep.get('model', '')} on the DGX Spark")
    on = [name for name, key in (("house facts", "house"), ("exploring the machines",
                                                            "explore"),
                                 ("tool calling", "tools"), ("calculations", "calc"),
                                 ("the news archive", "news"),
                                 ("curated Internet sources", "external"))
          if config.get(key, {}).get("enabled")]
    if on:
        parts.append("on: " + ", ".join(on))
    return "; ".join(parts)


def _where(url: str, machines: dict[str, str]) -> str:
    """The machine a URL or host name points at, in words: "gpubox (an RTX 4090 PC)"."""
    host = (urlparse(url).hostname if "//" in url else url) or ""
    if host in ("localhost", "127.0.0.1", ""):
        return "the Pi itself"
    return machines.get(host) or machines.get(host.split(".")[0]) or host


def architecture_now(config: dict, machines: dict[str, str]) -> str:
    """Each stage of a turn, its model and where it runs — from the config in use; each
    machine described the first time only ("gpubox, a PC with an RTX 4090", then
    "gpubox")."""
    named: set[str] = set()

    def at(url: str) -> str:
        where = _where(url, machines)
        short = where.split(",")[0]
        if short in named:
            return short
        named.add(short)
        return where
    parts = []
    if voice := voice_now(config, machines):         # first: what speaks in this run
        parts.append(voice)
        tts = config.get("tts", {})
        at((tts.get(tts.get("engine", "")) or {}).get("base_url") or tts.get("base_url", ""))
    parts.append("on the Pi: Silero voice activity detection")
    turn = config.get("turn", {}).get("detector")
    if turn:
        parts[-1] += (", Smart Turn v3.2 for the end of a turn" if turn == "smart_turn" else
                      f", a fixed pause for the end of a turn ({turn})")
    if config.get("voices", {}).get("enabled"):
        model = Path(config["voices"].get("model", "")).stem
        parts[-1] += f", speaker recognition with sherpa-onnx ({model or 'TitaNet'})"
    if config.get("address", {}).get("enabled"):
        parts[-1] += ", the check that a turn is meant for me"
    parts[-1] += ", the rules and tools, the screen, the sensor and the battery gauge"
    stt, llm, tts = config.get("stt", {}), config.get("llm", {}), config.get("tts", {})
    if stt.get("model"):
        parts.append(f"speech recognition: {_short(stt['model'])} in speaches, on "
                     f"{at(stt.get('base_url', ''))}")
    if llm.get("model"):
        parts.append(f"language model: {_short(llm['model'])} in llama.cpp's llama-server, "
                     f"on {at(llm.get('base_url', ''))}")
    engine = tts.get("engine", "")
    for name, table in tts.items():
        if not isinstance(table, dict) or not table.get("voices"):
            continue
        voices = ", ".join(f"{v} ({lang})" for lang, v in table["voices"].items())
        role = "my voice" if name == engine else "the voice for a language mine lacks" \
            if any(lang not in (tts.get(engine) or {}).get("voices", {})
                   for lang in table["voices"]) else "a voice I can be started with instead"
        model = _short(table.get("model", ""))
        label = f"{name.title()} ({model})" if model else name.title()
        parts.append(f"{role}: {label}, {voices}, on "
                     f"{at(table.get('base_url') or tts.get('base_url', ''))}")
    deep = config.get("deep", {})
    if deep.get("enabled"):
        parts.append(f"careful thinking and research: {deep.get('model', '')} on "
                     f"{at(deep.get('base_url', ''))}"
                     + (", searching the web when it needs to" if deep.get("web") else ""))
    vv = config.get("voicevox", {})
    if vv.get("enabled"):
        from mowca.voicevox import credit
        parts.append(f"Japanese said in a Japanese voice: the VOICEVOX Engine on "
                     f"{at(vv.get('base_url', ''))}, {credit(vv.get('speaker', 14))}")
    music = config.get("music", {})
    if music.get("enabled") and music.get("host"):
        parts.append(f"music: files decoded on {at(music['host'])} and mixed into my voice "
                     "on the Pi")
    jobs = config.get("lan_jobs", {})
    if jobs.get("backend") == "mqtt":
        parts.append(f"the house's job reports: the MQTT broker on {at(jobs.get('broker', ''))}")
    return "; ".join(parts)


# what each library is for, as said; any other is named with its version only
_FOR = {"pipecat-ai": "my voice pipeline", "numpy": "sound and numbers",
        "loguru": "my logs", "pillow": "drawing the screen", "Pint": "units in sums",
        "paho-mqtt": "the house's job reports", "sherpa-onnx-core": "telling voices apart",
        "sherpa_onnx": "telling voices apart", "soundfile": "sound files",
        "soxr": "resampling sound", "PyAudio": "the microphones while enrolling a voice",
        "pyusb": "the microphone board", "smbus2": "the battery gauge and the sensor",
        "vl53l1x": "the distance sensor", "rgbmatrix": "driving the LED matrix",
        "CairoSVG": "drawing the flags, once"}
_LIBRARIES: list[str] = []
_READING = threading.Lock()


def libraries_now(src: Path = REPO / "src" / "mowca") -> str:
    """The third-party libraries the code imports, with their versions and what for
    (kept after the first call: reading the code takes ~1 s on the Pi, so the pipeline
    reads it at start, in a thread)."""
    with _READING:
        if not _LIBRARIES:
            _LIBRARIES.extend(_libraries(src))
    return "Python libraries: " + "; ".join(x for x in _LIBRARIES if x)


def _libraries(src: Path) -> list[str]:
    out: list[str] = []
    mods: set[str] = set()
    for f in src.rglob("*.py"):
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                mods |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                mods.add(n.module.split(".")[0])
    dists = importlib.metadata.packages_distributions()
    seen = set()
    for m in sorted(mods - set(sys.stdlib_module_names) - {"mowca"}, key=str.lower):
        for d in dists.get(m, [])[:1]:
            if d in seen:
                continue
            seen.add(d)
            what = _FOR.get(d)
            out.append(f"{d} {_version(d)}" + (f" ({what})" if what else ""))
    if "lgpio" in mods:
        out.append("lgpio from the system (the sensor's reset pin)")
    return out


def display_now(config: dict) -> str:
    d = config.get("display", {})
    backend = d.get("backend", "null")
    if backend != "hub75":
        return f"the LED matrix is not in use right now (display: {backend})"
    return f"the LED matrix is on, at {d.get('brightness', 40)} percent brightness"


def sensors_now(config: dict) -> str:
    p = config.get("presence", {})
    backend = p.get("backend", "null")
    if backend in ("null", ""):
        return "the presence sensor is off: I listen all the time"
    return (f"presence sensor {backend}, listening to someone within "
            f"{p.get('distance_m', 3):g} metres"
            + (" — and from anywhere when called by name"
               if config.get("address", {}).get("enabled") else ""))


_ABOUT_MOUTH = re.compile(r"\b(?:mouth|face|smil\w*|grin\w*|express\w*|look\w* like|screen|"
                          r"display|matrix|mood|frown\w*|smirk\w*|happy|sad|angry)\b", re.I)


# ------------------------------------------------------------------ its age ----

# Mowca's birthday (Alex): "as old as humanity" was too vague an answer to
# "how old are you?". BCE years have no year 0: 43,223 BCE is astronomical year -43,222.
BORN = (-43222, 5, 30)


def age_now(today: date | None = None) -> str:
    """The exact age today, worked out — never left to the LLM's arithmetic."""
    today = today or date.today()
    year, month, day = BORN
    years = today.year - year - ((today.month, today.day) < (month, day))
    last = date(today.year - ((today.month, today.day) < (month, day)), month, day)
    following = date(last.year + 1, month, day)
    since, until = (today - last).days, (following - today).days
    return (f"born 30 May 43,223 BCE, so today I'm {years:,} years and {since} "
            f"day{'s' * (since != 1)} old" + (" — it's my birthday today" if since == 0 else
            f"; my next birthday, my {_ordinal(years + 1)}, is in {until} day{'s' * (until != 1)}"))


def _ordinal(n: int) -> str:
    suffix = "th" if n % 100 in (11, 12, 13) else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n:,}{suffix}"


# ------------------------------------------------------------------ this run ----

LAUNCH: dict = {}   # set once by pipeline.main (launched): how this run was started


def launched(argv: list[str], files: list[str], given: list[str], text: bool = False,
             clock: Callable[[], float] = time.time) -> None:
    LAUNCH.update(argv=list(argv), files=list(files), given=list(given), text=text,
                  at=clock(), pid=os.getpid())


def _parent() -> str:
    """What started this process: "zsh", "systemd", "tmux: server"…"""
    name = _read(f"/proc/{os.getppid()}/comm")
    return {"systemd": "systemd, as a service"}.get(name, name)


def launch_now(clock: Callable[[], float] = time.time) -> str:
    """How this run was started, from the moment it was: the command line, the mode, the
    config files, each flag with what the file would have given, when, and for how long."""
    if not LAUNCH:
        return ""
    parts = ["command line: " + shlex.join(["mowca", *LAUNCH["argv"]]),
             "text mode — typed to and printed, no microphone, voice or sensor"
             if LAUNCH["text"] else "voice mode — microphones, speakers and the sensor"]
    parts.append("config read from " + " then ".join(LAUNCH["files"]))
    parts.append("flags over the config file: " + "; ".join(LAUNCH["given"])
                 if LAUNCH["given"] else "no flags: everything as the config file says")
    started = datetime.fromtimestamp(LAUNCH["at"])
    parts.append(f"started {started:%A %-d %B at %H:%M}, running for "
                 f"{_duration(clock() - LAUNCH['at'])}")
    parts.append(f"process {LAUNCH['pid']} on {platform.node()}"
                 + (f", started from {p}" if (p := _parent()) else "")
                 + f", Python {sys.executable}")
    return "; ".join(parts)


# ------------------------------------------------------------------ the note ----

class Self:
    """The facts and the live readings, as a note for the LLM."""

    def __init__(self, config: dict, battery: Callable[[], str] | None = None,
                 path: Path = SELF, sources: Callable[[], str] | None = None):
        self.config, self.battery, self.topics = config, battery, load(path)
        self.sources = sources
        self._asked = ""                  # the question being answered (note), if known
        self.machines = {str(k): str(v) for k, v in _toml(path).get("machines", {}).items()}
        if "architecture" in self.topics:   # "are you using Chatterbox?", "is golding on?"
            tts = config.get("tts", {})
            names = {n for n, t in tts.items() if isinstance(t, dict)} | {
                v for t in tts.values() if isinstance(t, dict)
                for v in t.get("voices", {}).values()}
            words = self.topics["architecture"].setdefault("words", [])
            words.extend(sorted(n.lower() for n in names if n.lower() not in words))

    def live(self, topic: str) -> str:
        try:
            if topic == "age":
                return age_now()
            if topic == "body":
                return self._mouth()
            if topic == "computer":
                return computer_now()
            if topic == "software":
                return software_now(self.config, self.machines)
            if topic == "launch":
                return launch_now()
            if topic == "architecture":
                return architecture_now(self.config, self.machines)
            if topic == "libraries":
                return libraries_now()
            if topic == "display":
                return "; ".join(r for r in (display_now(self.config), self._mouth()) if r)
            if topic == "sensors":
                return sensors_now(self.config)
            if topic == "sources" and self.sources is not None:
                return self.sources()
            if topic == "power" and self.battery is not None:
                return "battery now: " + self.battery()
            if topic == "overview":
                up = _read("/proc/uptime").split()
                stt, llm = self.config.get("stt", {}), self.config.get("llm", {})
                where = [f"speech recognition on "
                         f"{_where(stt.get('base_url', ''), self.machines)}",
                         f"my language model on "
                         f"{_where(llm.get('base_url', ''), self.machines)}",
                         voice_now(self.config, self.machines)]
                return "; ".join([f"the Pi up for {_duration(float(up[0]))}" if up else "",
                                  *where]).strip("; ")
        except Exception:  # a reading that fails is left out, never guessed
            return ""
        return ""

    def _mouth(self) -> str:
        """The mouth on the screen this moment (mowca/mouth.py), when it is on at all and
        the question is about it: given with every "how big are you?" or "where's your
        switch?", Qwen told it each time ("Right now my mouth is sad")."""
        if LAUNCH.get("text") or not self.config.get("display", {}).get("mouth") \
                or (self._asked and not _ABOUT_MOUTH.search(self._asked)):
            return ""
        from mowca.mouth import now_shown

        return now_shown()

    def verdicts(self, said: str) -> str:
        """Asked about a voice or engine by name ("are you using Chatterbox?"): whether it
        speaks in this run, said outright — given only "my voice is Chatterbox", Qwen still
        began "No, I'm not using Chatterbox" two times in three."""
        if LAUNCH.get("text"):
            return ""
        tts, low, out = self.config.get("tts", {}), said.lower(), []
        engine = tts.get("engine", "")
        for name, table in tts.items():
            if not isinstance(table, dict):
                continue
            if re.search(rf"\b{re.escape(name.lower())}\b", low):
                out.append(f"{name.title()}: YES, it is my voice in this run" if name == engine
                           else f"{name.title()}: NO, not my voice in this run")
            for voice in table.get("voices", {}).values():
                if re.search(rf"\b{re.escape(voice.lower())}\b", low):
                    out.append(f"the voice {voice}: YES, speaking now" if name == engine and
                               voice in table["voices"].values() else
                               f"the voice {voice}: NO, not speaking in this run")
        return ("Asked by name — " + "; ".join(out) + ".") if out else ""

    def note(self, topics: list[str], detailed: bool = False, said: str = "") -> str:
        if detailed and set(topics) & set(DETAIL):   # "tell me in detail how you run"
            topics = list(dict.fromkeys([*topics, *DETAIL]))
        self._asked = said
        lines = [v] if said and (v := self.verdicts(said)) else []
        for name in topics[:len(DETAIL) + 2 if detailed else 3]:
            t = self.topics.get(name)
            if not t:
                continue
            lines.append(" ".join(t["facts"]))
            if live := self.live(name):
                lines.append(f"Right now: {live}.")
        if not lines:
            return ""
        how = ("They asked for detail: tell them every fact here that bears on it, "
               "specifically and in full — names, models, versions, machines, flags — in as "
               "many spoken sentences as it takes, no lists" if detailed else
               "Say just what was asked, in one to three spoken sentences unless they want "
               "more")
        return ("[About Mowca itself — you, the speaker: answer in the first person from "
                "these facts only, never from what voice assistants usually are, and add no "
                "judgements or comparisons of your own. What it says is right now is how "
                "you are running in this very run: where an earlier reply of yours said "
                f"otherwise, that reply was wrong — say so. {how}: "
                + " ".join(lines) + "]")


# "what are your sources for the weather?" is about Mowca, not a weather or news request:
# the weather rule read "for weather and news" as a place
ASKS_SOURCES = re.compile(r"\b(?:your|you|mowca)\b.*\b(?:sources?|where do you get|"
                          r"where does your|where do your|who tells you)\b|"
                          r"\b(?:sources?|where do you get|who tells you)\b.*\b(?:you|your)\b|"
                          r"\bwho tells you\b|\bskąd (?:wiesz|bierzesz)\b|\bźródł\w*", re.I)


def asks_sources(said: str) -> bool:
    """About Mowca's sources — in general ("what are your sources?"), or those of a
    recent answer ("what did you use for that?", provenance.py); the news, weather and
    headline rules leave both alone."""
    from mowca.provenance import asks_used

    return bool(ASKS_SOURCES.search(said)) or asks_used(said)


def outside_sources(ext) -> str:
    """The Internet sources switched on (external.toml), in plain words — "what are your
    sources for the news?" (never said with the news itself)."""
    if ext is None:
        return "nothing from the Internet: the outside sources are switched off"
    on = [s.meta.get("about") or s.title for s in ext.sources.values() if s.enabled]
    off = [s.title for s in ext.sources.values() if not s.enabled]
    text = "from the Internet: " + "; ".join(on) if on else "nothing from the Internet"
    return text + (f" (switched off: {', '.join(off)})" if off else "")


def about_tool(me: Self):
    from mowca.tools import Tool

    def run(topic: str = "overview", detailed: bool = False) -> str:
        topic = topic if topic in me.topics else "overview"
        return me.note([topic], detailed=detailed) or "nothing known about that; say so"

    return Tool("about_myself", "Facts about Mowca itself — its hardware and software, and "
                "readings right now (temperature, uptime, versions, models, battery), which "
                "machine runs each part and with what model (architecture), the Python "
                "libraries it uses (libraries), and how this run was started: command line, "
                "flags, config files, mode, since when (launch). Use it for any question "
                "about what Mowca is, has, runs on or was started with; detailed=true when "
                "they ask for detail.",
                {"topic": {"type": "string", "enum": list(TOPICS)},
                 "detailed": {"type": "boolean"}}, [], run)


try:
    from mowca.inject import ContextInjector

    class SelfInjector(ContextInjector):
        """A question about how Mowca is made or works: its facts, before the LLM."""

        marks = ("[About Mowca itself",)

        def __init__(self, me: Self, log: Callable[[str], None] | None = None):
            super().__init__()
            self._me, self._log = me, log or (lambda m: None)

        async def note(self, text: str, messages: list[dict]) -> str | None:
            from mowca.clock import unstamp
            from mowca.provenance import asks_used

            said = unstamp(text).split("\n")[0]
            found = topics_in(said, self._me.topics)
            if "sources" in found and asks_used(said):
                found.remove("sources")       # a recent answer's sources: provenance.py
            if not found:
                return None
            note = self._me.note(found, detailed=bool(_DETAILED.search(said)), said=said)
            if note:
                self._log(f"introspect: {', '.join(found)} — {note[:120]}")
            return note or None
except (ModuleNotFoundError, TypeError):  # pragma: no cover — no pipecat
    SelfInjector = None  # type: ignore[assignment,misc]
