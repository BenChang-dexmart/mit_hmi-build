"""Read-only HMI check: connect, let every page update, switch pages and languages, disconnect.

Drives the real window without clicks. It sends SDO reads only, plus FD on disconnect
(Controller.close). Use --mock to list every frame the HMI sent and check that claim.

    python scripts/hmi_readonly_check.py --mock
    python scripts/hmi_readonly_check.py --channel can0 --node 6
    python scripts/hmi_readonly_check.py --backend soulde_serial --channel /dev/ttyACM0@2 --node 6
    (--channel also takes /dev/ttyACM0@1+2: both CAN channels, one Controller)

soulde_serial writes to a serial port, which candump and the CAN guard cannot see. Here every
frame is logged at the transport, and anything but an SDO upload request / client abort to the node or FD
is refused (OSError). The App runs with auto_preop False, so no NMT is sent at open; send_on_channel (the
NMT path) is filtered the same way, so a future NMT would be refused, not sent.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

ap = argparse.ArgumentParser()
ap.add_argument("--mock", action="store_true")
ap.add_argument("--backend", choices=["socketcan", "soulde_serial"], default="socketcan")
ap.add_argument("--channel", default="can0")
ap.add_argument("--node", type=int, default=6)
ap.add_argument("--out")
args = ap.parse_args()

from dexmart import mit  # noqa: E402
from dexmart.transport.mock import MockTransport  # noqa: E402
from dexmart.transport.soulde_serial import SouldeSerialTransport  # noqa: E402
from dexmart_hmi.app import App  # noqa: E402

sent = []
refused = []
if args.mock:
    orig = MockTransport.send

    def send(self, frame):
        sent.append((frame.can_id, bytes(frame.data).hex()))
        return orig(self, frame)

    MockTransport.send = send
elif args.backend == "soulde_serial":
    orig_serial = SouldeSerialTransport.send
    orig_serial_channel = SouldeSerialTransport.send_on_channel

    def read_only(frame) -> bool:
        if frame.can_id == 0x600 + args.node:
            return len(frame.data) == 8 and frame.data[0] in (0x40, 0x60, 0x70, 0x80)  # upload / abort
        return frame.can_id == args.node and bytes(frame.data) == mit.EXIT_MOTOR_MODE

    def send_serial(self, frame):
        sent.append((frame.can_id, bytes(frame.data).hex()))
        if not read_only(frame):
            refused.append((frame.can_id, bytes(frame.data).hex()))
            raise OSError(f"hmi_readonly_check refused {frame.can_id:#x} {bytes(frame.data).hex()}")
        return orig_serial(self, frame)

    def send_serial_channel(self, frame, channel):  # the NMT Pre-operational path: node 0 is never read-only
        sent.append((frame.can_id, bytes(frame.data).hex()))
        if not read_only(frame):
            refused.append((frame.can_id, bytes(frame.data).hex()))
            raise OSError(f"hmi_readonly_check refused {frame.can_id:#x} {bytes(frame.data).hex()}")
        return orig_serial_channel(self, frame, channel)

    SouldeSerialTransport.send = send_serial
    SouldeSerialTransport.send_on_channel = send_serial_channel

app = App(
    {
        "backend": "mock" if args.mock else args.backend,
        "channel": args.channel,
        "bitrate": 1_000_000,
        "nodes": str(args.node),
        "current": None,
        "model": "PJI106",
        "sdo_timeout": 1.0,
        "auto_preop": False,  # no NMT Pre-operational at open on soulde_serial: this check is read-only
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

if args.mock or args.backend == "soulde_serial":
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
