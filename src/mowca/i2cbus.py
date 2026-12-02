"""Freeing a stuck I2C bus (bus 1: SDA on BCM 2, SCL on BCM 3).

A chip on the bus that was cut off mid-transfer (a reboot, a brown-out) can hold SDA low
for good, waiting for clocks that never come: then nothing on the bus answers — the
LTC2944 battery gauge and the VL53L1X presence sensor both gave "[Errno 5] Input/output
error", and the kernel logged "SDA stuck at low". The LTC2944 is powered
from the battery side, so a reboot of the Pi does not reset it.

The standard way out (the I2C spec's bus clear): take the pins from the I2C controller,
clock SCL up to nine times until the chip lets SDA go, send a STOP, give the pins back.
Once the chip let go on the first clock. The pins are only ever pulled low or let
go to their pull-ups (an open-drain imitation) — never driven high — and nothing is done
unless SDA is low while the bus is idle, so a working bus (the battery daemon and Mowca
share it, in two processes) is never touched.

Uses `pinctrl` (Raspberry Pi OS; the user needs the `gpio` group, no root).
"""

from __future__ import annotations

import shutil
import subprocess
import time
from collections.abc import Callable

SDA, SCL = 2, 3              # bus 1
ALT = "a3"                   # their I2C function on the Pi 5 (RP1)
CLOCKS = 9


def _pinctrl(*args: str) -> str:
    return subprocess.run(["pinctrl", *args], capture_output=True, text=True, timeout=5,
                          check=True).stdout


def available() -> bool:
    return shutil.which("pinctrl") is not None


def stuck(bus: int = 1, reads: int = 3) -> bool:
    """SDA held low: read a few times, a moment apart, so a transfer under way is not
    taken for a stuck line."""
    if bus != 1 or not available():
        return False
    try:
        for i in range(reads):
            if i:
                time.sleep(0.01)
            if _pinctrl("lev", str(SDA)).strip() != "0":
                return False
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def recover(bus: int = 1, log: Callable[[str], None] = print) -> bool:
    """Clock a stuck bus free. True when SDA is high again afterwards; False when it
    was not stuck, cannot be freed here, or pinctrl is missing."""
    if not stuck(bus):
        return False
    try:
        _pinctrl("set", str(SDA), "ip", "pu")            # SDA: let go, read only
        _pinctrl("set", str(SCL), "ip", "pu")
        clocks = 0
        while clocks < CLOCKS:
            clocks += 1
            _pinctrl("set", str(SCL), "op", "dl")
            time.sleep(0.001)
            _pinctrl("set", str(SCL), "ip", "pu")
            time.sleep(0.001)
            if _pinctrl("lev", str(SDA)).strip() == "1":
                break
        # STOP: SDA low while SCL is low, SCL up, then SDA up
        _pinctrl("set", str(SCL), "op", "dl")
        _pinctrl("set", str(SDA), "op", "dl")
        time.sleep(0.001)
        _pinctrl("set", str(SCL), "ip", "pu")
        time.sleep(0.001)
        _pinctrl("set", str(SDA), "ip", "pu")
        time.sleep(0.001)
        free = _pinctrl("lev", str(SDA)).strip() == "1"
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"i2c: bus {bus} stuck, and freeing it failed: {exc}")
        free = False
        clocks = 0
    finally:
        try:                                             # back to the I2C controller
            _pinctrl("set", str(SDA), ALT, "pu")
            _pinctrl("set", str(SCL), ALT, "pu")
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"i2c: could not give bus {bus}'s pins back to I2C: {exc}")
    log(f"i2c: bus {bus} had SDA stuck low — "
        + (f"freed after {clocks} clock(s)" if free else "still stuck: power-cycle the "
           "sensors, or check the wiring and pull-ups"))
    return free
