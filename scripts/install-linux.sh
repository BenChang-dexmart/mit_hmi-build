#!/usr/bin/env bash
# One-time Linux setup for Dexmart HMI (asks for the sudo password once):
#  - SOULDE USB2CAN: serial port open to every user (no dialout group needed)
#  - gs_usb adapters: canN comes up at 1 Mbps on plug-in (no sudo ip link)
# Applies to adapters already plugged in; no replug needed. Run again after an update; it is idempotent.
#   bash install-linux.sh
set -euo pipefail
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
sudo install -m 644 "$here/99-dexmart-soulde.rules" "$here/99-dexmart-gsusb-can.rules" /etc/udev/rules.d/
sudo udevadm control --reload
# the gs_usb rule matches ACTION=="add": a plain trigger sends "change" and would not fire it
sudo udevadm trigger --action=add --subsystem-match=net --subsystem-match=tty
sudo udevadm settle
chmod +x "$here"/DexmartHMI-*-Linux 2>/dev/null || true
echo "Done. CAN interfaces:"
ip -br link show type can 2>/dev/null || true
