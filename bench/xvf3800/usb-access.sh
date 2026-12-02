#!/usr/bin/env bash
# Lets the plugdev group (Alex is in it) send control requests to the reSpeaker
# XVF3800 — needed to read its direction of arrival (doa.py). Run once:
#   sudo bash bench/xvf3800/usb-access.sh
set -euo pipefail
RULE=/etc/udev/rules.d/99-respeaker-xvf3800.rules
printf '%s\n' 'SUBSYSTEM=="usb", ATTR{idVendor}=="2886", ATTR{idProduct}=="001a", MODE="0660", GROUP="plugdev"' > "$RULE"
udevadm control --reload-rules
udevadm trigger --subsystem-match=usb --attr-match=idVendor=2886
sleep 1
echo "wrote $RULE"
ls -l /dev/bus/usb/*/* | grep plugdev || echo "(the device node will change group when replugged)"
