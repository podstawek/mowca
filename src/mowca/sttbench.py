"""Which recogniser hears Polish best — on the household's own voices.

Whisper large-v3-turbo on gpubox made "jedenastu tepa", "jaki joj ovać" of Sam's
Polish. No published test covers Polish children, so:

1. **Record:** `python -m mowca --language pl --record-in ~/.mowca/heard-pl` keeps each
   turn as Whisper got it — `<time>.wav`, and a line in `heard.tsv` (the file, what was
   heard). Only under `--language pl`; nothing leaves the Pi.
2. **Say what was said:** `python -m mowca.sttbench prepare ~/.mowca/heard-pl` writes
   `truth.tsv` from `heard.tsv`; correct its second column by hand (a line left empty is
   skipped; `#` at the start skips it too).
3. **Compare:** `python -m mowca.sttbench run ~/.mowca/heard-pl` — every candidate on
   every recording: word error rate against the truth, and the time each took from here.

The candidates: today's [stt] (gpubox's turbo), and on macbox (deploy/stt/)
Whisper large-v3, large-v3-turbo and Parakeet TDT 0.6B v3 (MLX).
"""

from __future__ import annotations

import json
import re
import statistics
import sys
import time
import unicodedata
import urllib.request
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

MAC_STT = "http://192.168.1.20:8007/v1"
CANDIDATES = [
    ("macbox large-v3", MAC_STT, "mlx-community/whisper-large-v3-mlx"),
    ("macbox turbo", MAC_STT, "mlx-community/whisper-large-v3-turbo"),
    ("macbox parakeet v3", MAC_STT, "mlx-community/parakeet-tdt-0.6b-v3"),
]


# ------------------------------------------------------------------ recording ----

def record(stt, folder: str | Path, model: str, log: Callable[[str], None] = print) -> Path:
    """Each utterance the recogniser gets, kept: the WAV as sent, and what it heard."""
    root = Path(folder).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    index = root / "heard.tsv"
    transcribe = stt._transcribe

    async def _transcribe(audio: bytes):
        result = await transcribe(audio)
        name = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3] + ".wav"
        try:
            (root / name).write_bytes(audio)
            heard = " ".join((getattr(result, "text", "") or "").split())
            with index.open("a", encoding="utf-8") as f:
                f.write(f"{name}\t{heard}\t{model}\n")
        except OSError as exc:  # a full disk must not stop the hearing
            log(f"sttbench: not recorded — {exc!r}")
        return result

    stt._transcribe = _transcribe
    log(f"sttbench: recording each turn heard into {root}")
    return root


# ------------------------------------------------------------------- scoring ----

def norm(text: str) -> list[str]:
    """Words to compare: lower case, no punctuation; "dziękuję" and "dziekuje" differ."""
    text = unicodedata.normalize("NFC", text.lower())
    return re.findall(r"[\w']+", text)


# numbers: Whisper writes "21" for "dwudziestego pierwszego", Parakeet may not — the same
# words heard, two errors; a second score leaves them out on both sides
_NUMBER = re.compile(r"^(?:\d[\d.,:]*|(?:jed|dw|trz|czter|pię|pięć|sześ|sze|siedem|siedm|osiem|"
                     r"ośm|dziewię|dziesię|sto|set|tysi|milion|pierwsz|drug|trzec|zer)\w*|"
                     r"\w*(?:naście|nasty|nastu|nastego|dzieści|dziesiąt|dziesty|dziestu|"
                     r"dziestego|kroć|set)\w*)$")


def without_numbers(words: list[str]) -> list[str]:
    return [w for w in words if not _NUMBER.match(w)]


def errors(truth: list[str], heard: list[str]) -> int:
    """Word edits (substitutions, insertions, deletions) from the truth to what was heard."""
    row = list(range(len(heard) + 1))
    for i, t in enumerate(truth, 1):
        prev, row[0] = row[0], i
        for j, h in enumerate(heard, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (t != h))
    return row[-1]


def wer(pairs: list[tuple[str, str]], numbers: bool = True) -> float:
    def words(text: str) -> list[str]:
        return norm(text) if numbers else without_numbers(norm(text))
    total = sum(len(words(t)) for t, _ in pairs)
    return sum(errors(words(t), words(h)) for t, h in pairs) / max(total, 1)


# ------------------------------------------------------------------- running ----

def transcribe(base_url: str, model: str, wav: bytes, language: str = "pl",
               prompt: str = "", timeout: float = 120) -> tuple[str, float]:
    """(text, seconds) from an OpenAI-style /audio/transcriptions."""
    boundary = uuid.uuid4().hex
    fields = {"model": model, "language": language, "response_format": "json"}
    if prompt:
        fields["prompt"] = prompt
    body = b"".join(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n"
                    f"{v}\r\n".encode() for k, v in fields.items())
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
             f"filename=\"a.wav\"\r\nContent-Type: audio/wav\r\n\r\n").encode() + wav + \
        f"\r\n--{boundary}--\r\n".encode()
    request = urllib.request.Request(base_url.rstrip("/") + "/audio/transcriptions", body,
                                     {"Content-Type": f"multipart/form-data; boundary={boundary}"})
    started = time.perf_counter()
    with urllib.request.urlopen(request, timeout=timeout) as response:
        text = json.load(response).get("text", "")
    return " ".join(text.split()), time.perf_counter() - started


def read_tsv(path: Path) -> list[tuple[str, str]]:
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        name, _, rest = line.partition("\t")
        text = rest.split("\t")[0].strip()
        if text:
            out.append((name.strip(), text))
    return out


def run(folder: Path, candidates: list[tuple[str, str, str]], prompt: str = "",
        show: int = 5) -> str:
    truth = read_tsv(folder / "truth.tsv")
    if not truth:
        return f"no truth: python -m mowca.sttbench prepare {folder}, then correct truth.tsv"
    lines = [f"{len(truth)} recording(s), {sum(len(norm(t)) for _, t in truth)} words\n",
             f"{'':24} {'WER':>6} {'no nums':>8} {'median s':>9} {'max s':>6}"]
    worst: dict[str, list] = {}
    for name, url, model in candidates:
        pairs, times, misses = [], [], []
        for file, said in truth:
            try:
                heard, took = transcribe(url, model, (folder / file).read_bytes(), prompt=prompt)
            except Exception as exc:  # one down: said so, the rest go on
                lines.append(f"{name:24} failed — {exc!r}")
                break
            pairs.append((said, heard))
            times.append(took)
            misses.append((errors(norm(said), norm(heard)), file, said, heard))
        else:
            lines.append(f"{name:24} {wer(pairs) * 100:5.1f}% {wer(pairs, False) * 100:7.1f}% "
                         f"{statistics.median(times):9.2f} {max(times):6.2f}")
            worst[name] = sorted(misses, reverse=True)[:show]
    for name, misses in worst.items():
        lines.append(f"\n{name}, the worst:")
        lines += [f"  {n} — {f}\n    said:  {s}\n    heard: {h}" for n, f, s, h in misses if n]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    import argparse
    import tomllib

    p = argparse.ArgumentParser(prog="python -m mowca.sttbench",
                                description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="what", required=True)
    pr = sub.add_parser("prepare", help="truth.tsv from heard.tsv, to correct by hand")
    pr.add_argument("folder")
    r = sub.add_parser("run", help="every candidate on every recording")
    r.add_argument("folder")
    r.add_argument("--prompt", default="", help="the recogniser's prompt (Mowca's: its hint)")
    r.add_argument("--config", default=str(Path(__file__).resolve().parents[2] / "config.toml"))
    args = p.parse_args(argv)
    folder = Path(args.folder).expanduser()
    if args.what == "prepare":
        truth, heard = folder / "truth.tsv", folder / "heard.tsv"
        if truth.exists():
            print(f"{truth} is there already: not overwritten")
            return 1
        rows = [line.split("\t") for line in heard.read_text(encoding="utf-8").splitlines()
                if line.strip()]
        truth.write_text("# file<TAB>what was really said — correct the second column; "
                         "an empty one is skipped\n"
                         + "".join(f"{r[0]}\t{r[1] if len(r) > 1 else ''}\n" for r in rows),
                         encoding="utf-8")
        print(f"{truth}: {len(rows)} line(s) to check")
        return 0
    with open(args.config, "rb") as f:
        stt = tomllib.load(f)["stt"]
    candidates = [("gpubox (today's)", stt["base_url"], stt["model"]), *CANDIDATES]
    print(run(folder, candidates, args.prompt))
    return 0


if __name__ == "__main__":
    sys.exit(main())
