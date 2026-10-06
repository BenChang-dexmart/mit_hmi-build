#!/usr/bin/env bash
# Dexmart HMI on Linux (SocketCAN). The CAN interface must be up already, e.g.
#   sudo ip link set can0 type can bitrate 1000000 && sudo ip link set can0 up
# Extra arguments pass through: scripts/hmi_linux.sh --channel can1 --node 6
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
[ -x "$PY" ] || PY=python3
# Tk talks XIM to the input method on every widget; with ibus this made start-up and a language switch take
# 20+ s on the bench PC (0.5 s without). Numbers need no input method. HMI_IME=1 keeps the desktop setting.
[ "${HMI_IME:-0}" = 1 ] || export XMODIFIERS=@im=none
exec env -u PYTHONPATH PYTHONPATH=src "$PY" -m dexmart_hmi --backend socketcan "$@"
