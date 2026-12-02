"""Flags on the LED matrix: "show me the Irish flag", "flag of Poland" (glyphs.py).

No font draws a flag (Unifont has only the two letters a flag emoji is made of: 🇮🇪
came out as boxed I and E). So every flag is a small picture kept in the
repo: data/flags/<code>.png, 40x30 (the 4:3 versions), in its own colours, built once
from flag-icons (github.com/lipis/flag-icons, MIT — data/flags/LICENSE):

    pip install cairosvg && python -m mowca.flags build

Nothing is fetched while Mowca runs. A flag emoji is two regional-indicator letters
(🇮🇪 -> ie) or, for England, Scotland and Wales, a tag sequence (🏴 gb eng -> gb-eng).
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "data" / "flags"
SET = "v7.5.0"                       # flag-icons release (29 May 2025)
URL = f"https://github.com/lipis/flag-icons/archive/refs/tags/{SET}.zip"
SIZE = (40, 30)                      # the 4:3 flags, as tall as the screen
WIDTH, HEIGHT = 64, 30
DARK = (18, 18, 18)                  # black in a flag, still lit
UNKNOWN = "xx"                       # flag-icons' "unknown flag": not a country's


def code_of(emoji: str) -> str | None:
    """The flag-icons code of a flag emoji: 🇮🇪 -> "ie", 🏴 + tags gb eng -> "gb-eng"."""
    letters = [chr(ord(c) - 0x1F1E6 + ord("a")) for c in emoji if 0x1F1E6 <= ord(c) <= 0x1F1FF]
    if len(letters) == 2:
        return "".join(letters)
    tags = "".join(chr(ord(c) - 0xE0000) for c in emoji if 0xE0061 <= ord(c) <= 0xE007A)
    if len(tags) > 2:
        return f"{tags[:2]}-{tags[2:]}"
    return None


def emoji_of(code: str) -> str:
    """The flag emoji for a flag-icons code: "ie" -> 🇮🇪, "gb-sct" -> 🏴 + tags."""
    code = code.strip().lower()
    if len(code) == 2 and code.isalpha():
        return "".join(chr(0x1F1E6 + ord(c) - ord("a")) for c in code)
    tags = code.replace("-", "")
    return "\U0001F3F4" + "".join(chr(0xE0000 + ord(c)) for c in tags) + "\U000E007F"


def have(emoji: str) -> bool:
    code = code_of(emoji)
    return bool(code) and code != UNKNOWN and (DATA / f"{code}.png").exists()


@lru_cache(maxsize=64)
def pixels(emoji: str) -> list[tuple[int, int, tuple[int, int, int]]] | None:
    """The flag's lit pixels with their colours, centred in 64x30; None if not kept."""
    from PIL import Image

    code = code_of(emoji)
    path = DATA / f"{code}.png" if code and code != UNKNOWN else None
    if path is None or not path.exists():
        return None
    image = Image.open(path).convert("RGB")
    w, h = image.size
    left, top = (WIDTH - w) // 2, (HEIGHT - h) // 2
    data = image.load()
    out = []
    for y in range(h):
        for x in range(w):
            rgb = data[x, y]
            if max(rgb) < 24:                     # black LEDs are off: Germany's top stripe
                rgb = DARK                        # vanished — a dim grey keeps the flag whole
            out.append((left + x, top + y, rgb))
    return out


def build(out: Path = DATA, log: Callable[[str], None] = print) -> int:
    """flag-icons' 4:3 SVGs -> data/flags/<code>.png at 40x30; returns how many."""
    import io
    import urllib.request
    import zipfile

    import cairosvg
    from PIL import Image

    out.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(URL, timeout=60) as r:
        archive = zipfile.ZipFile(io.BytesIO(r.read()))
    n = 0
    for name in archive.namelist():
        parts = name.split("/")
        if len(parts) >= 3 and parts[-3:-1] == ["flags", "4x3"] and name.endswith(".svg"):
            png = cairosvg.svg2png(bytestring=archive.read(name), output_width=SIZE[0],
                                   output_height=SIZE[1])
            image = Image.open(io.BytesIO(png)).convert("RGBA")
            flat = Image.new("RGB", image.size)
            flat.paste(image, mask=image.getchannel("A"))
            flat.save(out / parts[-1].replace(".svg", ".png"), optimize=True)
            n += 1
        elif name.endswith("/LICENSE"):
            (out / "LICENSE").write_bytes(archive.read(name))
    log(f"flags: {n} flags from flag-icons {SET} in {out}")
    return n


if __name__ == "__main__":  # pragma: no cover
    if sys.argv[1:] == ["build"]:
        build()
    else:
        print("usage: python -m mowca.flags build")
