#!/usr/bin/env python3
"""mowca-exec: the only program Mowca's SSH key may run on this machine.

Installed by setup-host.sh as /usr/local/bin/mowca-exec and named in the
key's authorized_keys line (`restrict,command="… mowca-exec --config …"`),
so whatever Mowca sends arrives here as $SSH_ORIGINAL_COMMAND. Nothing reaches
a shell. The command is split into words (shlex); each stage is checked; the
stages run directly, piped into one another:

- one program from PROGRAMS, then at most three read-only filters after `|`
  (head, tail, sort, uniq, wc, grep, cut, tr, column);
- no `;`, `&&`, `||`, `&`, redirections or subshells (refused, not escaped —
  and with no shell, `$(…)`, backticks and `$VAR` are only ever text);
- per-program rules: nothing that writes, deletes, follows a log, loops
  forever, runs another program (find -exec, sort --compress-program) or reads
  a file of arguments;
- every path must be absolute and lie under a folder named in the config's
  "read" list (or /proc, /sys, the index), after resolving symlinks and `..`;
  "deny" wins over "read";
- a time limit, an output cap, low priority; each request is logged.

The account's Unix permissions are the second wall: it owns nothing, belongs
to no group, and cannot read private folders, whatever this script allows.

Also:
    mowca-exec --config F --check 'du -sk /x'   # print the verdict, run nothing
    mowca-exec --config F --reindex             # nightly: folder sizes of "index"
and the command `mowca-info` (sent by Mowca) prints this machine's policy as JSON.

Python 3.8+ (macOS ships 3.9; Synology DSM 3.8), standard library only.
"""

from __future__ import annotations

import contextlib
import glob
import json
import os
import platform
import re
import shlex
import signal
import socket
import subprocess
import sys
import time

VERSION = 1
SEARCH_PATH = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin",
               "/usr/syno/bin", "/usr/syno/sbin")
SYSTEM_READ = ("/proc", "/sys", "/etc/os-release", "/etc/hostname", "/etc.defaults/VERSION")
DENY_ALWAYS = re.compile(r"^/proc/[^/]+/(environ|mem|pagemap|map_files)(/|$)|^/proc/kcore$")
FILTERS = ("head", "tail", "sort", "uniq", "wc", "grep", "cut", "tr", "column")
MAX_STAGES = 4
MAX_OUTPUT = 64 * 1024
MAX_GLOB = 500
CIDR = re.compile(r"^\d{1,3}(\.\d{1,3}){3}(/\d{1,2})?$")
PRIVATE = re.compile(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.|169\.254\.)")
LAN_NAME = re.compile(r"^[A-Za-z][\w-]*(\.(local|lan|home\.arpa|internal))?$")
REFUSED = 126


class Refused(Exception):
    """Not allowed; the message says why (Mowca passes it to its LLM)."""


# ------------------------------------------------------------------ helpers ----


def _short(args: list[str]) -> str:
    """All short-option letters, clustered or not: -bn2 -> 'bn2'."""
    return "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))


def _long(args: list[str]) -> list[str]:
    return [a.split("=", 1)[0] for a in args if a.startswith("--")]


def _forbid(args: list[str], longs: tuple = (), shorts: str = "", words: tuple = ()) -> None:
    for name in _long(args):
        if any(name == x or (x.endswith("*") and name.startswith(x[:-1])) for x in longs):
            raise Refused(f"option {name} is not allowed")
    letters = _short([a for a in args if not a[1:2].isdigit()])
    for letter in shorts:
        if letter in letters:
            raise Refused(f"option -{letter} is not allowed")
    for a in args:
        if a in words:
            raise Refused(f"{a} is not allowed")


def _value(args: list[str], flag: str) -> str | None:
    """The value of a short option: -n 5, -n5 or -bn5."""
    letter = flag[1]
    for i, a in enumerate(args):
        if a.startswith("-") and not a.startswith("--") and letter in a[1:]:
            rest = a[a.index(letter, 1) + 1:]
            if rest:
                return rest
            return args[i + 1] if i + 1 < len(args) else None
    return None


def _at_most(value: str | None, limit: float, what: str, required: bool = True) -> None:
    if value is None:
        if required:
            raise Refused(f"{what} must be given (at most {limit:g})")
        return
    try:
        number = float(value)
    except ValueError:
        raise Refused(f"{what} must be a number") from None
    if not 0 < number <= limit:
        raise Refused(f"{what} must be between 1 and {limit:g}")


def _positionals(args: list[str]) -> list[str]:
    return [a for a in args if not a.startswith("-")]


def _first_word(args: list[str], allowed: tuple, what: str) -> None:
    words = _positionals(args)
    if not words or words[0] not in allowed:
        raise Refused(f"{what}: only {', '.join(allowed)}")


def _counted(args: list[str], limit: int = 5) -> None:
    """vmstat/iostat/zpool iostat: an interval needs a count, so it ends."""
    numbers = [a for a in _positionals(args) if a.replace(".", "", 1).isdigit()]
    if len(numbers) == 1:
        raise Refused("an interval needs a count too (e.g. 1 3)")
    if len(numbers) >= 2:
        _at_most(numbers[1], limit, "the count")


# ---------------------------------------------------------------- programs ----
# name -> (check(args, first_stage), reads_content). check raises Refused.


def _no_rule(args, first):
    return None


def _top(args, first):
    if platform.system() == "Darwin":
        _at_most(_value(args, "-l"), 5, "top -l (samples)")
    else:
        if "b" not in _short(args):
            raise Refused("top needs -b (batch mode)")
        _at_most(_value(args, "-n"), 5, "top -n (iterations)")


def _lan_targets(args: list[str]) -> None:
    """Hosts on the LAN only: nothing Mowca runs may reach the Internet (not even
    a DNS lookup of a public name) — the investigator once pinged
    api.wikipedia.org from the Pi."""
    for a in _positionals(args):
        if re.match(r"^[\d.]+$", a) and not CIDR.match(a):
            continue                                   # an option's number
        if CIDR.match(a):
            if not PRIVATE.match(a):
                raise Refused(f"{a} is not on the LAN")
        elif not LAN_NAME.match(a):
            raise Refused(f"{a} is not a LAN name (a plain name, or .local / .lan)")


def _ping(args, first):
    _forbid(args, shorts="fl")
    _at_most(_value(args, "-c"), 10, "ping -c (count)")
    _lan_targets(args)


def _fping(args, first):
    _forbid(args, longs=("--loop", "--file"), shorts="lf")
    for flag in ("-c", "-C"):
        _at_most(_value(args, flag), 10, f"fping {flag}", required=False)
    _lan_targets(args)


def _nmap(args, first):
    allowed = {"-sn", "-n", "-T3", "-T4"}
    if "-sn" not in args:
        raise Refused("nmap: only host discovery (-sn)")
    for a in args:
        if a.startswith("-") and a not in allowed:
            raise Refused(f"nmap option {a} is not allowed")
    _lan_targets(args)


def _ip(args, first):
    _forbid(args, words=("netns", "exec", "-b", "-batch", "-force"),
            longs=("--batch", "--force"))
    objects = ("addr", "address", "a", "route", "r", "neigh", "neighbour", "n", "link", "l")
    words = _positionals(args)
    if not words or words[0] not in objects:
        raise Refused(f"ip: only {', '.join(objects[::2])}")
    if len(words) > 1 and words[1] not in ("show", "list", "ls", "dev") and not CIDR.match(
            words[1]):
        raise Refused("ip: only show/list")


def _systemctl(args, first):
    _forbid(args, longs=("--host", "--machine", "--root", "--image"), shorts="HM")
    _first_word(args, ("status", "is-active", "is-enabled", "is-failed", "list-units",
                       "list-timers", "list-unit-files", "show"), "systemctl")


def _journalctl(args, first):
    _forbid(args, longs=("--follow", "--vacuum-*", "--rotate", "--flush", "--sync",
                         "--relinquish-var", "--smart-relinquish-var", "--setup-keys",
                         "--update-catalog", "--file", "--directory", "--root", "--image",
                         "--machine", "--cursor-file"), shorts="fDM")


def _nvidia(args, first):
    for a in args:
        if not (a in ("-L", "--list-gpus", "-q", "--query") or a.startswith(
                ("--query-gpu=", "--query-compute-apps=", "--format=", "-d", "--display="))):
            raise Refused(f"nvidia-smi: {a} is not a query")


def _zpool(args, first):
    _first_word(args, ("list", "status", "get", "iostat"), "zpool")
    _counted(args)


def _zfs(args, first):
    _first_word(args, ("list", "get"), "zfs")


def _stats(args, first):
    _counted(args)


def _vcgencmd(args, first):
    _first_word(args, ("measure_temp", "get_throttled", "measure_volts", "measure_clock"),
                "vcgencmd")


def _date(args, first):
    _forbid(args, longs=("--set", "--file"), shorts="sf")
    if any(not a.startswith(("-", "+")) for a in args):
        raise Refused("date: only a +FORMAT")


def _hostname(args, first):
    if _positionals(args):
        raise Refused("hostname takes no name")


def _diskutil(args, first):
    words = _positionals(args)
    if not words or words[0] not in ("list", "info", "apfs") or (
            words[0] == "apfs" and words[1:2] != ["list"]):
        raise Refused("diskutil: only list, info, apfs list")


def _sysctl(args, first):
    _forbid(args, shorts="wf")
    if any("=" in a for a in args):
        raise Refused("sysctl: reading only")


def _pmset(args, first):
    if not args or args[0] != "-g":
        raise Refused("pmset: only -g")


def _uniq(args, first):
    if _positionals(args):
        raise Refused("uniq: only as a filter, with flags")


PROGRAMS: dict = {
    # facts about the machine
    "uptime": (_no_rule, False), "free": (_no_rule, False), "uname": (_no_rule, False),
    "whoami": (_no_rule, False), "id": (_no_rule, False), "nproc": (_no_rule, False),
    "lscpu": (_no_rule, False), "lsblk": (_no_rule, False), "lsusb": (_no_rule, False),
    "lspci": (_no_rule, False), "sensors": (_no_rule, False), "who": (_no_rule, False),
    "w": (_no_rule, False), "sw_vers": (_no_rule, False),
    "last": (lambda a, f: _forbid(a, shorts="f"), False),
    "hostname": (_hostname, False), "date": (_date, False),
    "ps": (_no_rule, False), "top": (_top, False),
    "vmstat": (_stats, False), "iostat": (_stats, False), "mpstat": (_stats, False),
    "vm_stat": (_stats, False),
    "nvidia-smi": (_nvidia, False), "vcgencmd": (_vcgencmd, False),
    "zpool": (_zpool, False), "zfs": (_zfs, False),
    "diskutil": (_diskutil, False), "sysctl": (_sysctl, False), "pmset": (_pmset, False),
    "systemctl": (_systemctl, False), "journalctl": (_journalctl, False),
    # the network
    "ping": (_ping, False), "fping": (_fping, False), "nmap": (_nmap, False),
    "ip": (_ip, False), "ss": (lambda a, f: _forbid(a, longs=("--kill", "--diag", "--filter"),
                                                    shorts="KDF"), False),
    # files: sizes and names ...
    "df": (_no_rule, False),
    "du": (lambda a, f: _forbid(a, longs=("--dereference", "--dereference-args",
                                          "--files0-from", "--exclude-from"),
                                shorts="LDX"), False),
    "ls": (lambda a, f: _forbid(a, longs=("--dereference",), shorts="L"), False),
    "stat": (lambda a, f: _forbid(a, longs=("--dereference",), shorts="L"), False),
    "find": (lambda a, f: _forbid(a, words=("-exec", "-execdir", "-ok", "-okdir", "-delete",
                                            "-fprint", "-fprint0", "-fprintf", "-fls", "-L",
                                            "-follow", "-H", "-files0-from")), False),
    # ... and contents (inside the read folders only)
    "cat": (_no_rule, True), "file": (lambda a, f: _forbid(a, shorts="fmC"), True),
    "head": (_no_rule, True),
    "tail": (lambda a, f: _forbid(a, longs=("--follow", "--retry"), shorts="fF"), True),
    "wc": (lambda a, f: _forbid(a, longs=("--files0-from",)), True),
    "grep": (lambda a, f: _forbid(a, longs=("--dereference-recursive", "--file"),
                                  shorts="Rf"), True),
    "sort": (lambda a, f: _forbid(a, longs=("--output", "--temporary-directory",
                                            "--compress-program", "--files0-from"),
                                  shorts="oT"), True),
    "uniq": (_uniq, True), "cut": (_no_rule, True), "tr": (_no_rule, True),
    "column": (_no_rule, True),
}
PAGERLESS = ("systemctl", "journalctl")


# ------------------------------------------------------------------ policy ----


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg.setdefault("read", [])
    cfg.setdefault("deny", [])
    cfg.setdefault("index", [])
    cfg.setdefault("index_dir", "/var/lib/mowca/index")
    cfg.setdefault("index_depth", 4)
    cfg.setdefault("timeout_s", 60)
    cfg.setdefault("long_timeout_s", 900)   # du and find: sizes of big folders
    return cfg


def _roots(cfg: dict) -> list[str]:
    return [os.path.realpath(r) for r in (*cfg["read"], *SYSTEM_READ, cfg["index_dir"])]


def _under(path: str, roots) -> bool:
    return any(path == r or path.startswith(r.rstrip("/") + "/") for r in roots)


def is_path(arg: str) -> bool:
    return arg.startswith(("/", "~", ".")) or "/.." in arg


def check_path(arg: str, program: str, cfg: dict) -> None:
    if arg.startswith("~") or not arg.startswith("/"):
        raise Refused(f"{arg}: paths must be absolute")
    if program == "df":
        return
    real = os.path.realpath(arg)
    if DENY_ALWAYS.search(real) or _under(real, [os.path.realpath(d) for d in cfg["deny"]]):
        raise Refused(f"{arg} is off limits")
    if not _under(real, _roots(cfg)):
        raise Refused(f"{arg} is outside the folders Mowca may read "
                      f"({', '.join(cfg['read']) or 'none on this machine'})")


def _expand(args: list[str], program: str, cfg: dict) -> list[str]:
    """Globs, as a shell would expand them — minus matches outside the read
    folders (a symlink in a listing must not refuse the whole command)."""
    out = []
    for a in args:
        if a.startswith("/") and any(c in a for c in "*?["):
            matches = sorted(glob.glob(a))
            if len(matches) > MAX_GLOB:
                raise Refused(f"{a} matches more than {MAX_GLOB} paths")
            kept = []
            for m in matches:
                try:
                    check_path(m, program, cfg)
                    kept.append(m)
                except Refused:
                    pass
            out += kept or [a]
        else:
            out.append(a)
    return out


def split(command: str) -> list[list[str]]:
    """Words per pipeline stage; anything shell-like but `|` is refused."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError as exc:
        raise Refused(f"cannot parse: {exc}") from None
    stages, stage = [], []
    for word in words:
        if word == "|":
            stages.append(stage)
            stage = []
        elif word and all(c in "();<>|&" for c in word):
            raise Refused(f"'{word}' is not allowed: one command, piped into filters only")
        else:
            stage.append(word)
    stages.append(stage)
    if any(not s for s in stages):
        raise Refused("empty command")
    if len(stages) > MAX_STAGES:
        raise Refused(f"at most {MAX_STAGES - 1} filters")
    return stages


def which(name: str) -> str | None:
    for d in SEARCH_PATH:
        path = os.path.join(d, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def _not_paths(name: str, args: list[str]) -> set[int]:
    """Arguments that are never paths: tr's sets, grep's pattern."""
    if name == "tr":
        return set(range(len(args)))
    if name != "grep":
        return set()
    skip, pattern_given = set(), False
    for i, a in enumerate(args):
        if i - 1 in skip and args[i - 1] in ("-e", "--regexp"):
            skip.add(i)
            pattern_given = True
        elif a in ("-e", "--regexp") or a.startswith("--regexp="):
            skip.add(i)
            pattern_given = pattern_given or "=" in a
    if not pattern_given:
        first = next((i for i, a in enumerate(args) if not a.startswith("-")), None)
        if first is not None:
            skip.add(first)
    return skip


def check(command: str, cfg: dict) -> list[list[str]]:
    """The argv of each stage, ready to run — or Refused."""
    stages = []
    for i, words in enumerate(split(command)):
        name = words[0]
        if "/" in name:
            raise Refused(f"{name}: name the program, not a path")
        if name not in PROGRAMS:
            raise Refused(f"{name} is not one of the allowed programs")
        if i > 0 and name not in FILTERS:
            raise Refused(f"only filters ({', '.join(FILTERS)}) may follow |")
        args = _expand(words[1:], name, cfg)
        rule, _content = PROGRAMS[name]
        rule(args, i == 0)
        skip = _not_paths(name, args)
        for n, a in enumerate(args):
            if n in skip:
                continue
            value = a.split("=", 1)[1] if a.startswith("--") and "=" in a else a
            if is_path(value) and not CIDR.match(value):
                if i > 0:
                    raise Refused("filters after | take no paths")
                check_path(value, name, cfg)
        path = which(name)
        if path is None:
            raise Refused(f"{name} is not installed here")
        if name in PAGERLESS and "--no-pager" not in args:
            args.append("--no-pager")
        stages.append([path, *args])
    return stages


# --------------------------------------------------------------------- run ----


def _quiet_child():
    os.setsid()
    with contextlib.suppress(OSError):
        os.nice(10)


def run(stages: list[list[str]], timeout: float, cwd: str = "/nonexistent"
        ) -> tuple[int, bytes, bytes]:
    """Runs in `cwd` — the index folder: a relative name can only mean a file
    there, never one in the account's home (on a NAS, the owner's)."""
    env = {"PATH": ":".join(SEARCH_PATH), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "SYSTEMD_PAGER": "cat", "PAGER": "cat", "COLUMNS": "200", "TERM": "dumb"}
    procs, previous = [], subprocess.DEVNULL
    for argv in stages:
        proc = subprocess.Popen(argv, stdin=previous, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, cwd=cwd, preexec_fn=_quiet_child)
        if procs:
            procs[-1].stdout.close()  # the next stage owns it now
        procs.append(proc)
        previous = proc.stdout
    try:
        out, err = procs[-1].communicate(timeout=timeout)
        errors = [p.stderr.read() for p in procs[:-1]]
        for p in procs[:-1]:
            p.wait(timeout=5)
    except subprocess.TimeoutExpired:
        for p in procs:
            with contextlib.suppress(OSError):
                os.killpg(p.pid, signal.SIGKILL)
        return 124, b"", f"mowca-exec: stopped after {timeout:g} s\n".encode()
    stderr = b"".join(errors) + err
    return procs[-1].returncode, out[:MAX_OUTPUT], stderr[:4096]


def _log(cfg: dict, command: str, verdict: str, started: float) -> None:
    path = cfg.get("log") or os.path.expanduser("~/mowca-exec.log")
    try:
        if os.path.exists(path) and os.path.getsize(path) > 1_000_000:
            os.replace(path, path + ".1")
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "command": command,
                                "result": verdict,
                                "ms": round((time.time() - started) * 1000)}) + "\n")
    except OSError:
        pass


# -------------------------------------------------------------- the index ----


def index_file(cfg: dict, root: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", root.strip("/")) or "root"
    return os.path.join(cfg["index_dir"], slug + ".du")


def reindex(cfg: dict) -> int:
    """Folder sizes of each "index" root to index_depth levels, one file each:
    `# root <path> at <epoch>`, then du's `<KiB>\\t<path>` lines, then `! <path>`
    for folders this account could not read (their sizes are too small)."""
    os.makedirs(cfg["index_dir"], exist_ok=True)
    status = 0
    for root in cfg["index"]:
        du = which("du") or "du"
        argv = [du, "-k", "-x", f"--max-depth={cfg['index_depth']}", root]
        if platform.system() == "Darwin":
            argv = [du, "-k", "-x", "-d", str(cfg["index_depth"]), root]
        ionice = which("ionice")
        if ionice:
            argv = [ionice, "-c3", *argv]
        started = time.time()
        proc = subprocess.run(argv, capture_output=True, preexec_fn=_quiet_child)
        unread = sorted(set(re.findall(r"cannot (?:read|access) directory '([^']+)'",
                                       proc.stderr.decode(errors="replace"))))
        target = index_file(cfg, root)
        with open(target + ".tmp", "w", encoding="utf-8") as f:
            f.write(f"# root {root} at {int(started)}\n")
            f.write(proc.stdout.decode(errors="replace"))
            f.writelines(f"! {p}\n" for p in unread)
        os.replace(target + ".tmp", target)
        print(f"{root}: {len(proc.stdout.splitlines())} folders, {len(unread)} unreadable, "
              f"{time.time() - started:.0f} s")
        status = status or (0 if proc.stdout else 1)
    return status


def info(cfg: dict) -> dict:
    indexes = []
    for root in cfg["index"]:
        path = index_file(cfg, root)
        at = None
        try:
            with open(path, encoding="utf-8") as f:
                at = int(f.readline().split(" at ")[1])
        except (OSError, IndexError, ValueError):
            pass
        indexes.append({"root": root, "file": path, "at": at})
    return {"version": VERSION, "os": platform.system(), "host": socket.gethostname(),
            "user": os.environ.get("USER") or os.environ.get("LOGNAME", ""),
            "read": cfg["read"], "index": indexes, "timeout_s": cfg["timeout_s"],
            "programs": sorted(p for p in PROGRAMS if which(p)), "filters": list(FILTERS)}


# -------------------------------------------------------------------- main ----


def main(argv: list[str]) -> int:
    config = "/etc/mowca-exec.json"
    if "--config" in argv:
        config = argv[argv.index("--config") + 1]
    cfg = load_config(config)
    if "--reindex" in argv:
        return reindex(cfg)
    if "--check" in argv:
        try:
            print(json.dumps(check(argv[argv.index("--check") + 1], cfg)))
            return 0
        except Refused as exc:
            print(f"refused: {exc}")
            return REFUSED
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "").strip()
    started = time.time()
    if command == "mowca-info":
        print(json.dumps(info(cfg)))
        return 0
    if not command:
        sys.stderr.write("mowca-exec: no command (this key only runs checked commands)\n")
        return REFUSED
    try:
        stages = check(command, cfg)
    except Refused as exc:
        _log(cfg, command, f"refused: {exc}", started)
        sys.stderr.write(f"mowca-exec: refused: {exc}\n")
        return REFUSED
    os.makedirs(cfg["index_dir"], exist_ok=True)
    slow = os.path.basename(stages[0][0]) in ("du", "find")
    code, out, err = run(stages, float(cfg["long_timeout_s" if slow else "timeout_s"]),
                         cfg["index_dir"])
    _log(cfg, command, f"exit {code}", started)
    sys.stdout.buffer.write(out)
    if len(out) >= MAX_OUTPUT:
        sys.stdout.write(f"\n[mowca-exec: output cut at {MAX_OUTPUT // 1024} KB]\n")
    sys.stderr.buffer.write(err)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
