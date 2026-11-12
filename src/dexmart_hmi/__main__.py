"""python -m dexmart_hmi [--backend socketcan|gs_usb|mock] [--channel can0] [--node 6 | --nodes 1-4,6] [--model PJI106]

Options given here win over the settings saved by the last session; the others come from that file."""

import argparse
import sys

from .theme import BITRATES, bitrate, sdo_timeout

# Saved connection values are used only when they have the right type and a sane range (a hand-edited
# settings.json must not crash the start-up, nor block the worker for 1e9 s on the first SDO).
_TYPES = {"backend": str, "channel": str, "bitrate": int, "nodes": str, "current": int}
BACKENDS = ("socketcan", "gs_usb", "mock")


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
        elif (
            key in _TYPES
            and (value is None if key == "current" else False)
            or (key in _TYPES and isinstance(value, _TYPES[key]) and not isinstance(value, bool))
        ):
            settings[key] = value
    # 驅動器型號 of 進階設定. A "model" saved before 2026-11-12 was the connection dialog's default, not a choice:
    # it is ignored, so every drive starts on Auto (the 1008h device name).
    if isinstance(connection.get("drive_model"), str):
        settings["model"] = connection["drive_model"]
    settings.update({k: v for k, v in args.items() if k in defaults and v is not None})
    return settings


def main(argv=None) -> int:
    default_backend = "gs_usb" if sys.platform == "win32" else "socketcan"
    defaults = {
        "backend": default_backend,
        "channel": "0" if default_backend == "gs_usb" else "can0",
        "bitrate": 1_000_000,
        "nodes": "6",
        "current": None,
        "model": "Auto",
        "sdo_timeout": 1.0,
    }
    ap = argparse.ArgumentParser(prog="dexmart_hmi", description=__doc__)
    ap.add_argument("--backend", choices=BACKENDS)
    ap.add_argument("--channel")
    ap.add_argument("--bitrate", type=bitrate, help="gs_usb only; SocketCAN keeps its own")
    ap.add_argument("--node", "--nodes", dest="nodes", help="node ids, e.g. 6 or 1-4,6")
    ap.add_argument("--model", help="for a drive whose device name no model lists; default Auto")
    ap.add_argument("--sdo-timeout", type=sdo_timeout, dest="sdo_timeout", help="seconds, 0.05..10")
    ap.add_argument("--lang", choices=["zh_TW", "zh_CN", "en"])
    args = vars(ap.parse_args(argv))
    from . import theme
    from .app import App

    saved = theme.load_settings()
    settings = merge_settings(defaults, saved, args)
    if args["lang"]:
        theme.save_settings({**saved, "lang": args["lang"]})
    # start-up scan and connect, unless the command line names the bus (scripts and explicit setups)
    lock = theme.instance_lock()  # held until the process ends
    app = App(settings, auto_connect=args["channel"] is None and args["nodes"] is None)
    if lock is False:
        app.after(300, app.warn_second_instance)
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
