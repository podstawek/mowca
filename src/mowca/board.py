"""The reSpeaker XVF3800's settings, set by Mowca at every start (USB control requests).

Talking over Mowca stopped working: the board's processed output — the
channel Mowca reads — suppresses the room while Mowca plays, cutting a voice from ~2,000
RMS to ~15 (bench/xvf3800/bargein_test.py). Its ASR beam (echo cancelled and
beamformed, without that suppression) keeps the voice at its usual level, with Mowca's
own echo peaking ~300-900. So:

- `[audio] board_output = "asr"` routes the ASR beam (category 7, beam 3) to the left
  USB channel — the one ~/.asoundrc gives Mowca — instead of the processed output
  (category 8, the board's default); "processed" puts the default back; "" leaves it;
- `[audio] board_dtsensitive = 13`: the double-talk trade-off, 0 (the default: echo
  suppression first) to 5, or 10-15 with a near-end speech detector; it lowered the ASR
  beam's echo (max 542 -> 293); -1 leaves it.

The board forgets both when it loses power, so they are set at every start, and read
back. Needs pyusb and the udev rule (bench/xvf3800/usb-access.sh); without them Mowca
says so and carries on with whatever the board has.
"""

from __future__ import annotations

import struct
import time
from collections.abc import Callable

VID, PID = 0x2886, 0x001A
# name: (resid, cmdid, count, struct format) — from Seeed's python_control/xvf_host.py
PARAMS = {
    "AUDIO_MGR_OP_L": (35, 15, 2, "B"),
    "PP_DTSENSITIVE": (17, 31, 1, "i"),
}
OUTPUTS = {"asr": (7, 3), "processed": (8, 0)}


class BoardError(Exception):
    pass


class Board:
    def __init__(self, find: Callable | None = None) -> None:
        try:
            import usb.core
            import usb.util
        except ImportError as exc:
            raise BoardError("pyusb is not installed (pip install pyusb)") from exc
        self._usb, self._util = usb, usb.util
        self.dev = (find or usb.core.find)(idVendor=VID, idProduct=PID)
        if self.dev is None:
            raise BoardError("the reSpeaker XVF3800 (2886:001a) is not on USB")

    def _transfer(self, *args):
        try:
            return self.dev.ctrl_transfer(*args)
        except self._usb.core.USBError as exc:
            if exc.errno == 13:
                raise BoardError("no permission for the board's USB controls — sudo bash "
                                 "bench/xvf3800/usb-access.sh, then replug it") from None
            raise BoardError(f"USB error {exc.errno}: {exc}") from None

    def read(self, name: str) -> tuple:
        resid, cmdid, count, fmt = PARAMS[name]
        length = count * struct.calcsize(fmt) + 1           # + a status byte
        util = self._util
        for _ in range(50):
            reply = self._transfer(util.CTRL_IN | util.CTRL_TYPE_VENDOR
                                   | util.CTRL_RECIPIENT_DEVICE, 0, 0x80 | cmdid, resid,
                                   length, 1000)
            if reply[0] == 0:
                return struct.unpack("<" + fmt * count, bytes(reply[1:length]))
            time.sleep(0.005)
        raise BoardError(f"{name}: the board stayed busy")

    def write(self, name: str, *values) -> None:
        resid, cmdid, count, fmt = PARAMS[name]
        util = self._util
        self._transfer(util.CTRL_OUT | util.CTRL_TYPE_VENDOR | util.CTRL_RECIPIENT_DEVICE, 0,
                       cmdid, resid, struct.pack("<" + fmt * count, *values), 1000)
        time.sleep(0.05)


def apply(output: str, dtsensitive: int, board: Board | None = None) -> str:
    """Set the board as [audio] says; a line for the log, saying what it now has."""
    if output not in ("", *OUTPUTS):
        raise ValueError(f"[audio] board_output {output!r}: asr, processed or empty")
    if not output and dtsensitive < 0:
        return "board: left as it is"
    try:
        board = board or Board()
        done = []
        if output:
            if board.read("AUDIO_MGR_OP_L") != OUTPUTS[output]:
                board.write("AUDIO_MGR_OP_L", *OUTPUTS[output])
            got = board.read("AUDIO_MGR_OP_L")
            name = next((k for k, v in OUTPUTS.items() if v == got), str(got))
            done.append(f"Mowca hears the {'ASR beam' if name == 'asr' else name + ' output'}"
                        + ("" if got == OUTPUTS[output] else f" (asked for {output})"))
        if dtsensitive >= 0:
            if board.read("PP_DTSENSITIVE")[0] != dtsensitive:
                board.write("PP_DTSENSITIVE", dtsensitive)
            done.append(f"double-talk {board.read('PP_DTSENSITIVE')[0]}")
        return "board: " + ", ".join(done)
    except BoardError as exc:
        return f"board: not set — {exc}; barge-in may not work"
