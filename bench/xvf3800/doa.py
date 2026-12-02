"""Where is the voice coming from? The XVF3800's direction of arrival, live.

    python bench/xvf3800/doa.py                 # print the direction while someone speaks
    python bench/xvf3800/doa.py --matrix        # …and point at it on the LED matrix
    python bench/xvf3800/doa.py --all           # print every reading, speech or not

The board computes the direction itself; the host only asks, over USB vendor
control requests on endpoint 0, separate from the audio stream, so this works
while Mowca is listening. Commands, from Seeed's python_control/xvf_host.py
(reSpeaker_XVF3800_USB_4MIC_ARRAY, cloned to ~/code/vendor):

  DOA_VALUE (resid 20, cmd 18)        2 x uint16: angle 0-359, speech detected 0/1
  AUDIO_MGR_SELECTED_AZIMUTHS (35, 11) 2 x float radians: processed DoA (from the
                                       speech energy of the fixed beams; NaN when no
                                       speech), and the auto-selected beam's DoA
  AEC_SPENERGY_VALUES (33, 80)        4 x float: speech energy per beam (> 0 = speech)

Needs write access to the USB device (control requests): a udev rule, see
bench/xvf3800/README.md. Angle 0 is the board's reference direction, marked on
its silkscreen; which way it points in the box is found by walking around it.
"""

from __future__ import annotations

import argparse
import math
import struct
import time

import usb.core
import usb.util

VID, PID = 0x2886, 0x001A
CONTROL_SUCCESS, RETRY = 0, 64
COMMANDS = {  # name: (resid, cmdid, count, format)
    "DOA_VALUE": (20, 18, 2, "H"),
    "AUDIO_MGR_SELECTED_AZIMUTHS": (35, 11, 2, "f"),
    "AEC_SPENERGY_VALUES": (33, 80, 4, "f"),
}


class XVF3800:
    def __init__(self) -> None:
        self.dev = usb.core.find(idVendor=VID, idProduct=PID)
        if self.dev is None:
            raise SystemExit("reSpeaker XVF3800 (2886:001a) not found on USB")

    def read(self, name: str) -> tuple:
        resid, cmdid, count, fmt = COMMANDS[name]
        length = count * struct.calcsize(fmt) + 1          # + 1 status byte
        for _ in range(20):
            try:
                reply = self.dev.ctrl_transfer(
                    usb.util.CTRL_IN | usb.util.CTRL_TYPE_VENDOR | usb.util.CTRL_RECIPIENT_DEVICE,
                    0, 0x80 | cmdid, resid, length, 1000)
            except usb.core.USBError as exc:
                if exc.errno == 13:
                    raise SystemExit("no permission for the USB device — add the udev rule "
                                     "(bench/xvf3800/README.md), then replug the board") from None
                raise
            if reply[0] == CONTROL_SUCCESS:
                return struct.unpack("<" + fmt * count, bytes(reply[1:length]))
            if reply[0] != RETRY:
                raise RuntimeError(f"{name}: status {reply[0]}")
            time.sleep(0.005)
        raise RuntimeError(f"{name}: the board stayed busy")

    def close(self) -> None:
        usb.util.dispose_resources(self.dev)


def edge_point(angle: float, w: int = 64, h: int = 32) -> tuple[int, int]:
    """Where a ray from the centre at `angle` (0 = up, clockwise) leaves the panel."""
    rad = math.radians(angle)
    dx, dy = math.sin(rad), -math.cos(rad)
    cx, cy = (w - 1) / 2, (h - 1) / 2
    t = min((cx / abs(dx)) if dx else math.inf, (cy / abs(dy)) if dy else math.inf)
    return round(cx + dx * t), round(cy + dy * t)


def matrix_view(brightness: int):
    from rgbmatrix import RGBMatrix, RGBMatrixOptions

    o = RGBMatrixOptions()
    o.rows, o.cols, o.hardware_mapping = 32, 64, "regular"
    o.brightness, o.drop_privileges, o.disable_hardware_pulsing = brightness, False, True
    m = RGBMatrix(options=o)
    canvas = [m.CreateFrameCanvas()]

    def draw(angle: float | None, speech: bool) -> None:
        c = canvas[0]
        c.Clear()
        c.SetPixel(31, 15, 30, 30, 30)                        # the board, in the middle
        if angle is not None:
            x, y = edge_point(angle)
            colour = (0, 255, 80) if speech else (40, 40, 40)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if 0 <= x + dx < 64 and 0 <= y + dy < 32:
                        c.SetPixel(x + dx, y + dy, *colour)
            if speech:                                        # a line from the centre
                for i in range(1, 12):
                    px = round(31.5 + (x - 31.5) * i / 12)
                    py = round(15.5 + (y - 15.5) * i / 12)
                    c.SetPixel(px, py, 0, 90, 30)
        canvas[0] = m.SwapOnVSync(c)

    return m, draw


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--matrix", action="store_true", help="point at the voice on the matrix")
    p.add_argument("--all", action="store_true", help="print every reading")
    p.add_argument("--rate", type=float, default=10.0, help="readings per second")
    p.add_argument("--brightness", type=int, default=40)
    args = p.parse_args()
    board = XVF3800()
    m, draw = matrix_view(args.brightness) if args.matrix else (None, None)
    last = None
    try:
        while True:
            angle, speech = board.read("DOA_VALUE")
            processed, _auto = board.read("AUDIO_MGR_SELECTED_AZIMUTHS")
            energy = board.read("AEC_SPENERGY_VALUES")
            if speech or args.all:
                proc = "-" if math.isnan(processed) else f"{math.degrees(processed) % 360:5.0f}°"
                print(f"{time.strftime('%H:%M:%S')}  doa {angle:3d}°  speech {speech}  "
                      f"processed {proc}  energy {max(energy):8.1f}", flush=True)
            if draw:
                last = angle if speech else last
                draw(last, bool(speech))
            time.sleep(1 / args.rate)
    except KeyboardInterrupt:
        pass
    finally:
        board.close()
        if m:
            m.Clear()


if __name__ == "__main__":
    main()
