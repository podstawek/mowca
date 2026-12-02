"""Before a push: nothing private in the tracked files.

    python tools/leak_check.py            # the files git tracks (or every file, outside git)

Built-in checks: LAN addresses other than the documented examples (192.168.1.10/.20/.30
and the .40s), home folders other than /home/pi and /Users/you, and e-mail addresses
other than example ones. Your own words — host names, people's names, a street, a
client id — go one per line in `.leakwords` (git-ignored, so the list itself is never
published); lines starting with # are comments. Exit status 1 when anything is found.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = ("src/mowca/data/",)                       # public datasets (GeoNames, flags)
ALLOWED_IPS = re.compile(r"192\.168\.1\.(?:0|1|10|20|30|4\d|255)(?!\d)|10\.0\.0\.1")
LAN_IP = re.compile(r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b")
HOME = re.compile(r"/home/(?!(?:pi|ubuntu|[a-z])\b)[a-z_][a-z0-9_-]*"
                  r"|/Users/(?!you\b|Shared\b)[A-Za-z0-9_-]+")
EMAIL = re.compile(r"\b[\w.+-]+@(?!example\.(?:com|org)\b)[\w-]+\.[\w.]+\b")
EMAIL_OK = re.compile(r"git@github\.com|noreply@|@[\w.-]*\.(?:png|svg|jpg)\b")


def tracked() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True,
                             check=True).stdout.decode()
        return [ROOT / p for p in out.split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts
                and "venv" not in p.parts and "__pycache__" not in p.parts]


def words() -> list[re.Pattern]:
    path = ROOT / ".leakwords"
    if not path.exists():
        return []
    lines = [w.strip() for w in path.read_text(encoding="utf-8").splitlines()]
    return [re.compile(r"(?<![\w])" + re.escape(w) + r"(?![\w])", re.I)
            for w in lines if w and not w.startswith("#")]


def check(paths: list[Path], own: list[re.Pattern]) -> list[str]:
    found = []
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(SKIP) or rel == ".leakwords" or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            hits = [m.group(0) for m in LAN_IP.finditer(line)
                    if not ALLOWED_IPS.fullmatch(m.group(0))]
            hits += [m.group(0) for m in HOME.finditer(line)]
            hits += [m.group(0) for m in EMAIL.finditer(line) if not EMAIL_OK.search(m.group(0))]
            hits += [m.group(0) for rx in own for m in rx.finditer(line)]
            found += [f"{rel}:{n}: {h}" for h in hits]
    return found


def main() -> int:
    found = check(tracked(), words())
    for f in found:
        print(f)
    print(f"leak_check: {len(found)} finding(s)" if found else "leak_check: clean")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
