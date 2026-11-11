"""Read-only HMI check: connect, let every page update, switch pages and languages, disconnect.

Drives the real window without clicks. It sends SDO reads only, plus FD on disconnect
(Controller.close). Use --mock to list every frame the HMI sent and check that claim.

    python scripts/hmi_readonly_check.py --mock
    python scripts/hmi_readonly_check.py --channel can0 --node 6
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

ap = argparse.ArgumentParser()
ap.add_argument("--mock", action="store_true")
ap.add_argument("--channel", default="can0")
ap.add_argument("--node", type=int, default=6)
ap.add_argument("--out")
args = ap.parse_args()

from dexmart.transport.mock import MockTransport  # noqa: E402
from dexmart_hmi.app import App  # noqa: E402

sent = []
refused = []
if args.mock:
    orig = MockTransport.send

    def send(self, frame):
        sent.append((frame.can_id, bytes(frame.data).hex()))
        return orig(self, frame)

    MockTransport.send = send

app = App(
    {
        "backend": "mock" if args.mock else "socketcan",
        "channel": args.channel,
        "bitrate": 1_000_000,
        "nodes": str(args.node),
        "current": None,
        "model": "PJI106",
        "sdo_timeout": 1.0,
    }
)


def pump(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.02)


report = {}
app.connect()
pump(6)
report["status_after_connect"] = app.status_label.cget("text")
report["connection"] = app.conn_text.cget("text")
params = app.pages["params"].tree
rows = [r for r in params.get_children() if params.set(r, "ram") not in ("", None)]
report["param_rows_with_ram"] = len(rows)
report["param_01_11"] = (
    {k: params.set("01-11", k) for k in ("eep", "ram")} if params.exists("01-11") else None
)
for key in ("monitor", "diag"):
    app.notebook.select(app.pages[key])
    pump(4)
    tree = app.pages[key].tree
    report[f"{key}_rows"] = len(tree.get_children())
    first = [tree.item(r, "values") for r in tree.get_children()[:40]]
    pump(2)
    second = [tree.item(r, "values") for r in tree.get_children()[:40]]
    report[f"{key}_sample"] = first[:8]
    report[f"{key}_changed_rows_in_2s"] = sum(a != b for a, b in zip(first, second, strict=False))
app.notebook.select(app.pages["params"])
for code in ("en", "zh_CN", "zh_TW"):
    app.set_language(code)
    pump(3)
    report[f"lang_{code}"] = {
        "menu0": app.nametowidget(app["menu"]).entrycget(0, "label"),
        "tab0": app.notebook.tab(0, "text"),
        "status": app.status_label.cget("text"),
        "connected": app.motor is not None,
    }
app.disconnect()
pump(2)
report["status_after_disconnect"] = app.status_label.cget("text")
app.destroy()

if args.mock:
    report["frames_refused"] = refused
    node = args.node
    kinds = {}
    for can_id, data in sent:
        if can_id == 0x600 + node:
            kind = f"SDO cmd {data[:2]}"
        elif can_id == node and data == "fffffffffffffffd":
            kind = "FD"
        else:
            kind = f"{can_id:#x} {data}"
        kinds[kind] = kinds.get(kind, 0) + 1
    report["frames_sent"] = kinds
text = json.dumps(report, ensure_ascii=False, indent=2)
print(text)
if args.out:
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(text + "\n")
sys.exit(0)
