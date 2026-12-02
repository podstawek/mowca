#!/usr/bin/env python3
"""The hot cache on the GPU server's NVMe: what Mowca reads, copied one way from the disks
that hold it, so that everyday use does not spin them up.

    ~/bigpool/music        ->  /var/cache/mowca/music        (MP3s only)
    ~/archivedisk/wikipedia ->  /var/cache/mowca/wikipedia    (newest ZIMs)

The paths are examples: set MUSIC_SOURCE, WIKI_SOURCE and their mounts below to yours.

The disks stay the authority; the cache can be deleted at any time and the next run
rebuilds it. Run nightly from cron, just after mowca-index has woken both disks, so a run
costs no spin-up of its own (see README.md). Standard library and rsync only: this runs on
gpubox's system python.

    sync.py [--dry-run] [--only music|wikipedia]

Exit 0: the cache is as good as the sources allow; a download still running is not a
failure, it is copied on a later night. Exit 1: something needs looking at (the last line,
"SUMMARY: ...", is what mqtt-report passes on to Mowca).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
MUSIC_SOURCE = HOME / "bigpool/music"
MUSIC_MOUNT = HOME / "bigpool"
WIKI_SOURCE = HOME / "archivedisk/wikipedia"
WIKI_MOUNT = HOME / "archivedisk"
CACHE = Path("/var/cache/mowca")
KIWIX_RUN = Path(__file__).resolve().parent.parent / "kiwix" / "run.sh"
DOWNLOAD_JOB = "downloadWikipedia.sh"

MAX_DELETE = 500             # more gone in one night than this is a fault, not a clear-out
RSYNC_VANISHED = 24          # a file went while being read: the next run has it
FREE_MARGIN = 10 * 1024**3   # left on the NVMe after a ZIM has been copied
CHECKSUM_POS = 72            # in a ZIM's header: where its MD5, the file's last 16 bytes, is
ZIM = re.compile(r"^wikipedia_(?P<lang>en|pl)_all_maxi_(?P<month>\d{4}-\d{2})\.zim$")


class Trouble(Exception):
    """This part of the cache could not be brought up to date."""


def counted(stats: str, label: str) -> int:
    m = re.search(re.escape(label) + r":\s*([\d,]+)", stats)
    return int(m.group(1).replace(",", "")) if m else 0


def check_source(source: Path, mount: Path) -> None:
    """A disk that is not mounted looks like an empty folder, and --delete would then
    empty the cache to match."""
    if not os.path.ismount(mount):
        raise Trouble(f"{mount} is not mounted")
    try:
        if next(os.scandir(source), None) is None:
            raise Trouble(f"{source} is empty")
    except OSError as exc:
        raise Trouble(f"{source} cannot be read ({exc})") from exc


def sync_music(source: Path = MUSIC_SOURCE, target: Path = CACHE / "music",
               mount: Path = MUSIC_MOUNT, dry_run: bool = False) -> str:
    check_source(source, mount)
    if not dry_run:
        target.mkdir(parents=True, exist_ok=True)
    cmd = ["rsync", "-a", "--delete", "--delete-delay", f"--max-delete={MAX_DELETE}",
           "--prune-empty-dirs", "--include=*/", "--include=*.[mM][pP]3", "--exclude=*",
           "--stats"]
    if dry_run:
        cmd.append("--dry-run")
    done = subprocess.run([*cmd, f"{source}/", f"{target}/"], capture_output=True, text=True,
                          errors="replace")
    if done.returncode not in (0, RSYNC_VANISHED):
        raise Trouble(f"rsync exit {done.returncode}: {done.stderr.strip()[-200:]}")
    return (f"music: {counted(done.stdout, 'Number of regular files transferred')} copied, "
            f"{counted(done.stdout, 'Number of deleted files')} removed")


def complete(path: Path) -> bool:
    """Is this ZIM whole? The download writes straight to the final name (wget -c), so a
    name proves nothing. The header says where the checksum is, and the checksum is the
    file's last 16 bytes: the size must match exactly."""
    try:
        with open(path, "rb") as f:
            head = f.read(CHECKSUM_POS + 8)
        if len(head) < CHECKSUM_POS + 8 or head[:4] != b"ZIM\x04":
            return False
        return struct.unpack_from("<Q", head, CHECKSUM_POS)[0] + 16 == path.stat().st_size
    except OSError:
        return False


def books(folder: Path) -> dict[str, list[Path]]:
    """language -> its ZIMs in the folder, oldest month first."""
    found: dict[str, list[Path]] = {}
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name)
    except OSError:
        return found
    for path in entries:
        m = ZIM.match(path.name)
        if m:
            found.setdefault(m.group("lang"), []).append(path)
    return found


def downloading() -> bool:
    return subprocess.run(["pgrep", "-f", DOWNLOAD_JOB], capture_output=True).returncode == 0


def same_file(a: Path, b: Path) -> bool:
    try:
        x, y = a.stat(), b.stat()
    except OSError:
        return False
    return x.st_size == y.st_size and int(x.st_mtime) == int(y.st_mtime)


def copy_zim(zim: Path, target: Path, dry_run: bool) -> None:
    """Through rsync's hidden temporary name, renamed at the end: kiwix-serve's run.sh
    never sees half a ZIM here."""
    need = zim.stat().st_size + FREE_MARGIN
    if not dry_run and shutil.disk_usage(target).free < need:
        raise Trouble(f"no room for {zim.name} on the NVMe")
    print(f"wikipedia: copying {zim.name}", flush=True)
    if dry_run:
        return
    done = subprocess.run(["rsync", "-a", str(zim), f"{target}/"], capture_output=True, text=True,
                          errors="replace")
    copied = target / zim.name
    if done.returncode != 0:
        raise Trouble(f"rsync exit {done.returncode}: {done.stderr.strip()[-200:]}")
    if not complete(copied):
        copied.unlink(missing_ok=True)
        raise Trouble(f"the copy of {zim.name} is not whole")


def serving(name: str = "kiwix") -> tuple[str, set[str]]:
    """The folder and the files the Kiwix container serves now; ("", empty) when none."""
    done = subprocess.run(
        ["docker", "inspect", name, "--format",
         '{{range .Mounts}}{{.Source}}{{end}}|{{join .Config.Cmd " "}}'],
        capture_output=True, text=True)
    if done.returncode != 0:
        return "", set()
    folder, _, cmd = done.stdout.strip().partition("|")
    return folder, {os.path.basename(w) for w in cmd.split() if w.endswith(".zim")}


def serve(target: Path, run_sh: Path = KIWIX_RUN) -> None:
    done = subprocess.run([str(run_sh)], env={**os.environ, "WIKIPEDIA_DIR": str(target)},
                          capture_output=True, text=True)
    if done.returncode != 0:
        raise Trouble(f"kiwix did not start: {(done.stderr or done.stdout).strip()[-200:]}")


def sync_wikipedia(source: Path = WIKI_SOURCE, target: Path = CACHE / "wikipedia",
                   mount: Path = WIKI_MOUNT, dry_run: bool = False,
                   busy=downloading, now_serving=serving, start=serve) -> str:
    check_source(source, mount)
    if busy():
        return "wikipedia: a download is running, left for another night"
    if not dry_run:
        target.mkdir(parents=True, exist_ok=True)
        for leftover in target.glob(".wikipedia_*"):   # an rsync that was killed
            leftover.unlink()
    copied = []
    for _lang, zims in sorted(books(source).items()):
        whole = [z for z in zims if complete(z)]
        if not whole:
            continue
        zim = whole[-1]
        if not same_file(zim, target / zim.name):
            copy_zim(zim, target, dry_run)
            copied.append(zim.name)
    if dry_run:
        return f"wikipedia: {len(copied)} to copy"

    cached = books(target)
    newest = {zims[-1].name for zims in cached.values()}
    if not newest:
        raise Trouble(f"no whole ZIM in {source}")
    folder, files = now_serving()
    restarted = copied or folder != str(target) or files != newest
    if restarted:
        start(target)
    # only now: the old month is what Kiwix was serving until a moment ago
    removed = 0
    for zims in cached.values():
        for old in zims[:-1]:
            old.unlink()
            removed += 1
    return (f"wikipedia: {len(copied)} copied, {removed} removed"
            + (", Kiwix restarted" if restarted else ""))


def main() -> int:
    ap = argparse.ArgumentParser(description="Bring the NVMe hot cache up to date")
    ap.add_argument("--dry-run", action="store_true", help="say what would change, change nothing")
    ap.add_argument("--only", choices=("music", "wikipedia"))
    args = ap.parse_args()

    said, failed = [], False
    for name, sync in (("music", sync_music), ("wikipedia", sync_wikipedia)):
        if args.only not in (None, name):
            continue
        try:                                  # one failing leaves the other up to date
            said.append(sync(dry_run=args.dry_run))
        except (Trouble, OSError) as exc:
            said.append(f"{name} FAILED: {exc}")
            failed = True
    print("SUMMARY: " + "; ".join(said), flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
