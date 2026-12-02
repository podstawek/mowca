"""Places in Ireland, for "what's the weather in Dingle?" (weather.py).

The coordinates come from GeoNames (geonames.org, CC BY 4.0): towns and villages,
headlands, islands, mountains, peninsulas, beaches, bays, lakes, valleys, localities
and parishes — built once into data/ie-places.tsv (`python -m mowca.places build`), so
a question never goes to an online map. Names repeat (two Mizen Heads, eight
Kilmores), so the fast LLM says which place is meant and its county ("Mizen" ->
"Mizen Head | Cork"), and the file gives that place's coordinates — never the LLM.
"""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

DATA = Path(__file__).parent / "data" / "ie-places.tsv"
GEONAMES = "https://download.geonames.org/export/dump/"
# what a weather question is asked about: places people go, not hotels or houses
KEEP = {"P": None, "T": {"CAPE", "HDLD", "ISL", "ISLS", "MT", "MTS", "PEN", "PT", "BCH",
                         "PASS", "VAL", "HLL"},
        "H": {"BAY", "LK", "COVE", "STRT", "INLT"}, "L": {"LCTY", "PRK"}, "A": {"PRSH"}}
RANK = {"P": 0, "T": 1, "H": 2, "L": 3, "A": 4}     # towns first, then nature, then areas


@dataclass(frozen=True)
class Place:
    name: str
    county: str
    lat: float
    lon: float
    kind: str           # GeoNames class.code: P.PPL, T.CAPE, …
    population: int
    names: tuple[str, ...] = ()   # its other names: Irish ("Cionn tSáile"), old, foreign


def norm(name: str) -> str:
    """Lower case, no accents or punctuation: "Dún Laoghaire" -> "dun laoghaire"."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
    return re.sub(r"\s+", " ", re.sub(r"^(the|county|co) ", "", text.strip())).strip()


def county_of(text: str) -> str:
    return norm(text).removesuffix(" county").strip()


class Gazetteer:
    def __init__(self, path: Path = DATA) -> None:
        self.by_name: dict[str, list[Place]] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line or line.startswith("#"):
                continue
            name, ascii_name, county, lat, lon, kind, pop, *alt = line.split("\t")
            names = tuple(a for a in (alt[0].split(",") if alt else []) if a)
            place = Place(name, county, float(lat), float(lon), kind, int(pop or 0), names)
            keys = {norm(name), norm(ascii_name)} | {norm(a) for a in names}
            for key in keys - {""}:
                self.by_name.setdefault(key, []).append(place)

    def towns(self, min_population: int = 5000) -> list[Place]:
        """The towns and cities (populated places, not districts) of at least
        `min_population`, the biggest first — for a quiz (trivia.py)."""
        seen: set[tuple[str, str]] = set()
        out = []
        for found in self.by_name.values():
            for p in found:
                if p.kind in ("P.PPL", "P.PPLA", "P.PPLA2", "P.PPLC") \
                        and p.population >= min_population and (p.name, p.county) not in seen:
                    seen.add((p.name, p.county))
                    out.append(p)
        return sorted(out, key=lambda p: (-p.population, p.name))

    def all(self, name: str) -> list[Place]:
        found = sorted(self.by_name.get(norm(name), []),
                       key=lambda p: (RANK.get(p.kind[0], 9), -p.population))
        return found

    def find(self, name: str, county: str = "") -> Place | None:
        """The place by its name (or one starting with it: "Mizen" -> "Mizen Head"), in
        the county if given; towns before headlands before localities, bigger first."""
        key = norm(name)
        if not key:
            return None
        found = list(self.by_name.get(key, []))
        if not found:
            found = [p for k, ps in self.by_name.items() if k.startswith(key + " ") for p in ps]
        if county:
            want = county_of(county)
            found = [p for p in found if county_of(p.county) == want]
        found.sort(key=lambda p: (RANK.get(p.kind[0], 9), -p.population))
        return found[0] if found else None


PICK_PROMPT = (
    "Which place in Ireland (the Republic) is meant? Reply with its usual name and its "
    "county, exactly like: Mizen Head | Cork — the famous or nearby one when the name is "
    "ambiguous, the whole name when only part is said (Mizen: Mizen Head). If it is not "
    "a place in Ireland, reply: ?")


def ask_which(base_url: str, model: str, said: str, home: str = "Cork",
              timeout: float = 4.0) -> tuple[str, str] | None:
    """(name, county) from the fast LLM, or None."""
    body = {"model": model, "max_tokens": 24, "temperature": 0,
            "messages": [{"role": "system", "content": PICK_PROMPT + f" The house is in "
                                                                     f"County {home}."},
                         {"role": "user", "content": said}]}
    request = urllib.request.Request(base_url.rstrip("/") + "/chat/completions",
                                     json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            text = json.load(response)["choices"][0]["message"].get("content") or ""
    except (OSError, ValueError, KeyError, IndexError):
        return None
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip().strip("`\"'")
    name, _, county = text.partition("|")
    name, county = name.strip(), county.strip().removeprefix("County ").strip()
    return (name, county) if name and name != "?" and county else None


def resolve(said: str, gazetteer: Gazetteer, which: Callable[[str], tuple[str, str] | None]
            ) -> Place | None:
    """The place a person named: the LLM's reading, checked against the gazetteer."""
    picked = which(said)
    if not picked:
        return None
    name, county = picked
    plain = _GENERIC.sub("", name).strip()            # "Inch Beach" is "Inch"
    for n in dict.fromkeys((name, said, plain)):
        if n and (found := gazetteer.find(n, county)):
            return found
    # the LLM's county wrong (Carrauntoohil "in Cork"): a name found in one county only
    for n in dict.fromkeys((name, plain)):
        everywhere = gazetteer.all(n)
        if everywhere and len({county_of(p.county) for p in everywhere}) == 1:
            return everywhere[0]
    return None


_GENERIC = re.compile(r"\s+(beach|strand|pier|harbour|village|town|city|island|bay|lake|"
                      r"mountain|peninsula)$", re.I)


# ------------------------------------------------------------------- building ----

def build(out: Path = DATA, log: Callable[[str], None] = print) -> int:
    """GeoNames' Ireland file -> data/ie-places.tsv (name, ascii, county, lat, lon, kind,
    population)."""
    import io
    import zipfile

    with urllib.request.urlopen(GEONAMES + "IE.zip", timeout=60) as r:
        rows = zipfile.ZipFile(io.BytesIO(r.read())).read("IE.txt").decode("utf-8")
    with urllib.request.urlopen(GEONAMES + "admin2Codes.txt", timeout=60) as r:
        counties = {}
        for line in r.read().decode("utf-8").splitlines():
            code, name, *_ = line.split("\t")
            if code.startswith("IE."):
                counties[code[3:]] = re.sub(r"^County ", "", name)
    picked, placed = [], []
    for line in rows.splitlines():
        f = line.split("\t")
        cls, code = f[6], f[7]
        if cls not in KEEP or (KEEP[cls] is not None and code not in KEEP[cls]):
            continue
        county = counties.get(f"{f[10]}.{f[11]}", "")
        lat, lon = float(f[4]), float(f[5])
        alternates = [a for a in f[3].split(",") if a and len(a) <= 40
                      and re.fullmatch(r"[A-Za-zÀ-ÿĀ-žḂ-ẓ' .-]+", a)][:8]
        picked.append([f[1], f[2], county, lat, lon, f"{cls}.{code}", f[14] or "0",
                       ",".join(alternates)])
        if county:
            placed.append((lat, lon, county))
    for row in picked:          # no county code (the parish of Glendalough): the nearest's
        if not row[2]:
            row[2] = min(placed, key=lambda c, r=row: (c[0] - r[3]) ** 2 + (c[1] - r[4]) ** 2)[2]
    kept = ["\t".join([r[0], r[1], r[2], f"{r[3]:.5f}", f"{r[4]:.5f}", r[5], r[6], r[7]])
            for r in picked]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("# Places in Ireland from GeoNames (geonames.org, CC BY 4.0), built by "
                   "`python -m mowca.places build`\n# name\tascii\tcounty\tlat\tlon\tkind\t"
                   "population\talternate names\n" + "\n".join(sorted(kept)) + "\n",
                   encoding="utf-8")
    log(f"places: {len(kept)} places written to {out}")
    return len(kept)


def main(argv: list[str] | None = None) -> None:
    import argparse

    p = argparse.ArgumentParser(prog="python -m mowca.places")
    p.add_argument("command", choices=["build", "find"])
    p.add_argument("name", nargs="?")
    p.add_argument("--county", default="")
    args = p.parse_args(argv)
    if args.command == "build":
        build()
        return
    place = Gazetteer().find(args.name or "", args.county)
    print(place or "not found")


if __name__ == "__main__":
    main()
