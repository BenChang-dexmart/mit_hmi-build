"""python -m dexmart_hmi [--backend socketcan|gs_usb|mock] [--channel can0] [--node 6 | --nodes 1-4,6] [--model PJI106]

Options given here win over the settings saved by the last session; the others come from that file."""

import argparse
import sys


def main(argv=None) -> int:
    default_backend = "gs_usb" if sys.platform == "win32" else "socketcan"
    defaults = {
        "backend": default_backend,
        "channel": "0" if default_backend == "gs_usb" else "can0",
        "bitrate": 1_000_000,
        "nodes": "6",
        "current": None,
        "model": "PJI106",
        "sdo_timeout": 1.0,
    }
    ap = argparse.ArgumentParser(prog="dexmart_hmi", description=__doc__)
    ap.add_argument("--backend", choices=["socketcan", "gs_usb", "mock"])
    ap.add_argument("--channel")
    ap.add_argument("--bitrate", type=int, help="gs_usb only; SocketCAN keeps its own")
    ap.add_argument("--node", "--nodes", dest="nodes", help="node ids, e.g. 6 or 1-4,6")
    ap.add_argument("--model")
    ap.add_argument("--sdo-timeout", type=float, dest="sdo_timeout")
    ap.add_argument("--lang", choices=["zh_TW", "zh_CN", "en"])
    args = vars(ap.parse_args(argv))
    from . import theme
    from .app import App

    saved = theme.load_settings()
    connection = dict(saved.get("connection", {}))
    if "nodes" not in connection and "node" in connection:  # settings saved before multi-motor
        connection["nodes"] = str(connection["node"])
    settings = {**defaults, **{k: v for k, v in connection.items() if k in defaults}}
    settings.update({k: v for k, v in args.items() if k in defaults and v is not None})
    if args["lang"]:
        theme.save_settings({**saved, "lang": args["lang"]})
    App(settings).mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
