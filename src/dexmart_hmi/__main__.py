"""python -m dexmart_hmi [--backend socketcan|gs_usb|uart|mock|mock-uart] [--channel can0 | COM3 | /dev/ttyUSB0]
[--node 6 | --nodes 1-4,6] [--baud 115200] [--protocol rtu|ascii] [--slave 255 | --rs232] [--model PJI106]

Options given here win over the settings saved by the last session; the others come from that file."""

import argparse
import sys

from .theme import BITRATES, baud, bitrate, monitor_ms, sdo_timeout, slave

# Saved connection values are used only when they have the right type and a sane range (a hand-edited
# settings.json must not crash the start-up, nor block the worker for 1e9 s on the first SDO).
_TYPES = {"backend": str, "channel": str, "bitrate": int, "nodes": str, "current": int, "offline_eds": str}
BACKENDS = ("socketcan", "gs_usb", "uart", "mock", "mock-uart")
_UART_CHOICES = {
    "protocol": ("rtu", "ascii"),
    "bytesize": (8, 7),
    "parity": ("N", "E", "O"),
    "stopbits": (1, 2),
    "rs485": (True, False),
}


def merge_settings(defaults: dict, saved: dict, args: dict) -> dict:
    """defaults, then the saved connection (validated), then the command line (already typed by argparse)."""
    connection = saved.get("connection") if isinstance(saved, dict) else None
    connection = dict(connection) if isinstance(connection, dict) else {}
    if (
        connection.get("backend", BACKENDS[0]) not in BACKENDS
    ):  # e.g. a backend that was removed: keep the defaults
        connection = {}
    if "nodes" not in connection and isinstance(connection.get("node"), int):  # saved before multi-motor
        connection["nodes"] = str(connection["node"])
    settings = dict(defaults)
    for key, value in connection.items():
        if key == "sdo_timeout":
            if isinstance(value, (int, float)) and not isinstance(value, bool) and 0.05 <= value <= 10:
                settings[key] = float(value)
        elif key == "bitrate":
            if value in BITRATES and not isinstance(value, bool):
                settings[key] = value
        elif key in ("baud", "slave", "monitor_ms"):
            if isinstance(value, int) and not isinstance(value, bool):
                try:
                    settings[key] = {"baud": baud, "slave": slave, "monitor_ms": monitor_ms}[key](value)
                except ValueError:
                    pass
        elif key == "od":  # 檢視 → OD
            if isinstance(value, bool):
                settings[key] = value
        elif key in _UART_CHOICES:
            if value in _UART_CHOICES[key] and type(value) is type(_UART_CHOICES[key][0]):
                settings[key] = value
        elif (
            key in _TYPES
            and (value is None if key == "current" else False)
            or (key in _TYPES and isinstance(value, _TYPES[key]) and not isinstance(value, bool))
        ):
            settings[key] = value
    # A saved "model" (the old connection dialog) or "drive_model" (進階設定 of 2026-11-12) is ignored: the
    # motor model comes from the 1008h device name, or from --model for this run.
    settings.update({k: v for k, v in args.items() if k in defaults and v is not None})
    return settings


def main(argv=None) -> int:
    default_backend = "gs_usb" if sys.platform == "win32" else "socketcan"
    defaults = {
        "backend": default_backend,
        "channel": "0" if default_backend == "gs_usb" else "can0",
        "bitrate": 1_000_000,
        "nodes": "6",
        **{k: v[0] for k, v in _UART_CHOICES.items()},
        "baud": 115200,
        "slave": 255,
        "current": None,
        "model": "Auto",
        "sdo_timeout": 1.0,
    }
    ap = argparse.ArgumentParser(prog="dexmart_hmi", description=__doc__)
    ap.add_argument("--backend", choices=BACKENDS)
    ap.add_argument("--channel")
    ap.add_argument("--bitrate", type=bitrate, help="gs_usb only; SocketCAN keeps its own")
    ap.add_argument("--node", "--nodes", dest="nodes", help="node ids, e.g. 6 or 1-4,6")
    ap.add_argument("--baud", type=baud, help="UART only; default 115200")
    ap.add_argument("--slave", type=slave, help="UART only: Modbus slave id 1..255; default 255")
    ap.add_argument("--protocol", choices=_UART_CHOICES["protocol"], help="UART only; default rtu")
    ap.add_argument(
        "--rs232", dest="rs485", action="store_const", const=False, help="UART: slave id 17 (A_HMI)"
    )
    ap.add_argument("--model", help="for a drive whose device name no model lists; default Auto")
    ap.add_argument("--sdo-timeout", type=sdo_timeout, dest="sdo_timeout", help="seconds, 0.05..10")
    ap.add_argument("--lang", choices=["zh_TW", "en"])
    args = vars(ap.parse_args(argv))
    from . import theme
    from .app import App

    saved = theme.load_settings()
    settings = merge_settings(defaults, saved, args)
    if args["lang"]:
        theme.save_settings({**saved, "lang": args["lang"]})
    lock = theme.instance_lock()  # held until the process ends
    app = App(settings)  # no connect at start-up (user 2026-11-17): the operator presses ✔
    if lock is False:
        app.after(300, app.warn_second_instance)
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
