"""First light for the HUB75 matrix (Waveshare RGB-Matrix-P2.5-64x32, docs/WIRING.md).

    python bench/matrix/matrixtest.py                 # every test, 4 s each
    python bench/matrix/matrixtest.py corners         # one test
    python bench/matrix/matrixtest.py all --brightness 50 --slowdown 2

Driver: hzeller/rpi-rgb-led-matrix (Pi 5 via the RP1: RIO by default, --pio for
the PIO backend), built from ~/code/vendor/rpi-rgb-led-matrix into the venv.
Wiring = the library's "regular" mapping; 32 rows (1/16 scan), so E is unused.

Each test checks one part of the wiring — what you should see, and what it means
if you don't:

  corners  red top-left, green top-right, blue bottom-left, white bottom-right,
           dim border: orientation, size (64x32), all colours present
  halves   top half red, bottom half blue: R1 vs R2 (upper/lower data lines)
  bars     8 vertical bars — black red green blue yellow cyan magenta white:
           each colour line; a missing colour = its R/G/B wire (upper or lower half)
  rows     one lit row walking top to bottom, twice: the address lines A-D —
           two rows lighting together, or rows skipped, = an address wire
  text     "MOWCA" and "hello": everything together, readable
  battery  Mowca's battery icon (62 %, charging), as the display will draw it

Start at low brightness (default 30 %): the panel runs from its own 5V buck.
Ctrl-C stops it and blanks the panel.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))
FONTS = Path.home() / "code" / "vendor" / "rpi-rgb-led-matrix" / "fonts"

W, H = 64, 32
TESTS = ("corners", "halves", "bars", "rows", "text", "battery")


def _config_rgb_order() -> str:
    import tomllib
    try:
        cfg = tomllib.loads((REPO / "config.toml").read_text())
        return str(cfg.get("display", {}).get("rgb_order", "RGB")).upper()
    except (OSError, tomllib.TOMLDecodeError):
        return "RGB"


def matrix(args):
    from rgbmatrix import RGBMatrix, RGBMatrixOptions

    o = RGBMatrixOptions()
    o.rows, o.cols, o.chain_length, o.parallel = H, W, 1, 1
    o.hardware_mapping = "regular"
    o.brightness = args.brightness
    o.led_rgb_sequence = args.rgb_order
    o.gpio_slowdown = args.slowdown
    o.drop_privileges = False
    if args.pio:
        o.rp1_pio = True
    if os.geteuid() != 0:
        o.disable_hardware_pulsing = True     # hardware pulsing needs root
    return RGBMatrix(options=o)


def corners(m, c, args):
    for x in range(W):
        c.SetPixel(x, 0, 40, 40, 40)
        c.SetPixel(x, H - 1, 40, 40, 40)
    for y in range(H):
        c.SetPixel(0, y, 40, 40, 40)
        c.SetPixel(W - 1, y, 40, 40, 40)
    for (x, y), rgb in {(0, 0): (255, 0, 0), (W - 1, 0): (0, 255, 0),
                        (0, H - 1): (0, 0, 255), (W - 1, H - 1): (255, 255, 255)}.items():
        for dx in range(3):
            for dy in range(3):
                c.SetPixel(abs(x - dx), abs(y - dy), *rgb)
    return show(m, c, args)


def halves(m, c, args):
    for y in range(H):
        for x in range(W):
            c.SetPixel(x, y, *((255, 0, 0) if y < H // 2 else (0, 0, 255)))
    return show(m, c, args)


def bars(m, c, args):
    colours = [(0, 0, 0), (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0),
               (0, 255, 255), (255, 0, 255), (255, 255, 255)]
    for x in range(W):
        rgb = colours[x * len(colours) // W]
        for y in range(H):
            c.SetPixel(x, y, *rgb)
    return show(m, c, args)


def rows(m, c, args):
    step = max(0.05, args.seconds / H / 2)
    for _ in range(2):
        for y in range(H):
            c.Clear()
            for x in range(W):
                c.SetPixel(x, y, 0, 255, 0)
            c = m.SwapOnVSync(c)
            time.sleep(step)
    return c


def text(m, c, args):
    from rgbmatrix import graphics

    big, small = graphics.Font(), graphics.Font()
    big.LoadFont(str(FONTS / "7x13B.bdf"))
    small.LoadFont(str(FONTS / "5x7.bdf"))
    c.Clear()
    graphics.DrawText(c, big, 14, 14, graphics.Color(0, 200, 255), "MOWCA")
    graphics.DrawText(c, small, 20, 27, graphics.Color(255, 160, 0), "hello")
    return show(m, c, args)


def battery(m, c, args):
    from mowca.battery import battery_bitmap

    grid = battery_bitmap(0.62, charging=True)
    ox, oy = (W - 2 * len(grid[0])) // 2, (H - 2 * len(grid)) // 2
    c.Clear()
    for r, row in enumerate(grid):
        for col, on in enumerate(row):
            if on:
                for dx in (0, 1):
                    for dy in (0, 1):
                        c.SetPixel(ox + 2 * col + dx, oy + 2 * r + dy, 0, 220, 60)
    return show(m, c, args)


def show(m, c, args):
    c = m.SwapOnVSync(c)
    time.sleep(args.seconds)
    return c


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("test", nargs="?", default="all", choices=("all", *TESTS))
    p.add_argument("--brightness", type=int, default=30, help="percent (default 30)")
    p.add_argument("--slowdown", type=int, default=1,
                   help="gpio_slowdown: raise (2-4) if the image flickers or has noise")
    p.add_argument("--pio", action="store_true", help="the RP1's PIO backend (less CPU)")
    p.add_argument("--rgb-order", default=_config_rgb_order(),
                   help="colour line order (default: config.toml [display] rgb_order, else RGB)")
    p.add_argument("--seconds", type=float, default=4.0, help="per test (default 4)")
    args = p.parse_args()
    m = matrix(args)
    c = m.CreateFrameCanvas()
    try:
        for name in TESTS if args.test == "all" else (args.test,):
            what = next(line.split(None, 1)[1] for line in __doc__.splitlines()
                        if line.strip().startswith(name + " "))
            print(f"{name}: {what}", flush=True)
            c.Clear()
            c = globals()[name](m, c, args) or c   # draw on the canvas handed back
    except KeyboardInterrupt:
        pass
    finally:
        m.Clear()


if __name__ == "__main__":
    main()
