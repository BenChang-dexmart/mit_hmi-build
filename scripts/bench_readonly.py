"""Read-only bench check (docs/ACCEPTANCE.md part A). Sends SDO read requests only; never writes.

Usage:
    env -u PYTHONPATH .venv/bin/python scripts/bench_readonly.py --channel can0 --node 6
    env -u PYTHONPATH .venv/bin/python scripts/bench_readonly.py --mock          # offline smoke test

Output: <out>/<timestamp>-node<N>/readonly.json and current.PELB. Every section records its own error,
so one failing read does not hide the others.
"""

import argparse
import json
import sys
import time
import traceback
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dexmart import Controller, save_pelb  # noqa: E402
from dexmart.params import READ_TARGETS  # noqa: E402

# MIT-related parameters worth reading on their own (ACCEPTANCE A.3)
KEY_PARAMS = (
    "01-11",
    "01-29",
    "01-30",
    "01-31",
    "03-05",
    "05-30",
    "07-23",
    "07-24",
    "07-25",
    "09-17",
    "09-19",
    "09-26",  # PDO mapping choice
    "09-27",  # TPDO trigger type
    "09-29",  # heartbeat time loaded into 1017h at power-on
)


def _key(key):
    """JSON keys must be strings: (0x3046, 5) becomes '3046h:05h'."""
    if isinstance(key, tuple) and len(key) == 2 and all(isinstance(k, int) for k in key):
        return f"{key[0]:04X}h:{key[1]:02X}h"
    return key


def _plain(value):
    if is_dataclass(value):
        return _plain(asdict(value))
    if isinstance(value, dict):
        return {_key(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def run(controller: Controller, node: int, out: Path) -> dict:
    report: dict = {"node": node, "started": datetime.now().isoformat(timespec="seconds")}
    motor = controller.add_motor(node)

    def section(name, fn):
        t0 = time.monotonic()
        try:
            report[name] = _plain(fn())
            status = "ok"
        except Exception as exc:  # record and continue: this is a survey, not a gate
            report[name] = {"error": f"{type(exc).__name__}: {exc}", "trace": traceback.format_exc(limit=3)}
            status = "ERROR"
        print(f"  {name:<22} {status}  ({time.monotonic() - t0:.2f}s)")

    section("identity", lambda: motor.identity)
    section(
        "driver_file",
        lambda: (
            None
            if motor.driver is None
            else f"{motor.driver.model}{motor.driver.fw}_V{motor.driver.version:04d}"
        ),
    )
    section(
        "key_params",
        lambda: {pid: {t: motor.read_raw(pid, t) for t in ("ram", "eep")} for pid in KEY_PARAMS},
    )
    snapshots = {}

    def read_target(target):
        snapshots[target] = motor.read_all(target)
        return snapshots[target].values

    for target in READ_TARGETS:
        section(f"all_{target}", lambda t=target: read_target(t))
    if len(snapshots) == len(READ_TARGETS):
        section("pelb", lambda: str(save_pelb(out / "current.PELB", snapshots) or out / "current.PELB"))
    for name in (
        "read_monitor",
        "read_monitor_engineer",
        "read_alarm_history",
        "read_com_error_history",
        "read_warning_history_raw",
        "read_diagnosis",
        "read_net_io",
        "read_error_register",
        "read_error_history",
        "read_heartbeat_time",
        "read_all_pdo",
    ):
        section(name, getattr(motor, name))

    def listen(seconds=2.0):
        """Passive: send nothing; report the EMCY/heartbeat frames that arrived during these seconds only."""
        hb_before = motor.heartbeat.seq if motor.heartbeat else 0
        emcy_before = motor.last_emcy.seq if motor.last_emcy else 0
        time.sleep(seconds)
        hb = motor.heartbeat
        return {
            "heartbeat": hb if hb and hb.seq > hb_before else None,
            "emcy_events": [e for e in motor.emcy_events if e.seq > emcy_before],
        }

    section("listen_2s", listen)
    # CiA 402 factor group (608Fh..6097h): SDO reads only; may abort outside CiA 402 mode, which is a finding too
    section("cia402_factors", lambda: motor.cia402().read_factors())
    # 605Ah quick stop option (decides whether quick_stop_active keeps torque), 6075h rated current (6071h base),
    # 6072h max torque (the SDK's cap for every 6071h)
    section(
        "cia402_extra",
        lambda: {
            "605Ah": motor._sdo.read_u16(0x605A, 0),
            "6075h": motor.cia402().read_object(0x6075),
            "6072h": motor.cia402().read_object(0x6072),
        },
    )
    report["finished"] = datetime.now().isoformat(timespec="seconds")
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--channel", default="can0")
    ap.add_argument("--node", type=int, default=6)
    ap.add_argument("--sdo-timeout", type=float, default=1.0)
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "bench_evidence")
    ap.add_argument("--mock", action="store_true", help="use the in-process mock drive instead of CAN")
    args = ap.parse_args(argv)

    out = args.out / f"{datetime.now():%Y%m%d-%H%M%S}-node{args.node}{'-mock' if args.mock else ''}"
    out.mkdir(parents=True, exist_ok=True)
    if args.mock:
        from dexmart import MockDrive

        controller = Controller.mock(MockDrive(args.node), sdo_timeout=args.sdo_timeout)
    else:
        controller = Controller.socketcan(args.channel, sdo_timeout=args.sdo_timeout)
    print(f"read-only survey: {'mock' if args.mock else args.channel} node {args.node} -> {out}")
    with controller:
        report = run(controller, args.node, out)
        report["dropped_frames"] = controller.session.dropped
    (out / "readonly.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    errors = [k for k, v in report.items() if isinstance(v, dict) and "error" in v]
    print(f"saved {out / 'readonly.json'}; sections with errors: {errors or 'none'}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
