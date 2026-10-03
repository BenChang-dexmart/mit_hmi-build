"""Operator-only bench steps (docs/ACCEPTANCE.md part B). These steps can energize the motor or change
drive settings. Only the operator runs this, in their own terminal, with the motor unloaded and clear.

Usage:
    env -u PYTHONPATH .venv/bin/python scripts/bench_operator.py --node 6 --model PJI106 <step>
    env -u PYTHONPATH .venv/bin/python scripts/bench_operator.py --mock --yes <step>   # offline rehearsal

Run `candump -L can0 > bench_evidence/<name>.log` in another terminal during every step.
Each step prints what it will send and waits for "YES" (unless --yes). Results go to bench_evidence/.

The model's verified_firmware in src/dexmart/data/models.json must list the drive's exact firmware first;
otherwise every step stops with SafetyError before anything is sent.
"""

import argparse
import json
import sys
import time
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dexmart import Controller  # noqa: E402

STEPS = {}


def step(name, summary):
    def register(fn):
        STEPS[name] = (fn, summary)
        return fn

    return register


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


@step("prepare", "B1: prepare() only: SDO reads of 01-11 and 07-23..25. Sends nothing that moves the motor.")
def s_prepare(m, log, args):
    log["limits"] = m.prepare()


@step("enable-zero", "B2/B5: enable, one MIT frame with kp=kd=tau=0 at the current position, then disable.")
def s_enable_zero(m, log, args):
    m.prepare()
    m.enable()
    log["after_enable"] = _feedback(m, 0, 0.3)
    seq = (
        log["after_enable"]["seq"]
        if isinstance(log["after_enable"], dict) and "seq" in log["after_enable"]
        else 0
    )
    pos = (
        log["after_enable"]["pos"]
        if isinstance(log["after_enable"], dict) and "pos" in log["after_enable"]
        else 0.0
    )
    m.send_mit(pos, 0.0, 0.0, 0.0, 0.0)
    log["after_mit"] = _feedback(m, seq, 0.3)
    m.disable()
    log["after_disable"] = _feedback(m, 0, 0.3)


@step(
    "disabled-mit",
    "B4: without enable, send one MIT frame with kp=kd=tau=0; record whether the drive answers.",
)
def s_disabled_mit(m, log, args):
    m.prepare()
    m.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)
    log["feedback"] = _feedback(m, 0, 0.5)
    m.disable()


@step(
    "hold", "B3: enable, hold the current position for --seconds at --rate Hz with --kp/--kd, then disable."
)
def s_hold(m, log, args):
    m.prepare()
    m.enable()
    first = _current_state(m)
    target, seq, samples = first.pos, first.seq, []
    period = 1.0 / args.rate
    try:
        end = time.monotonic() + args.seconds
        while time.monotonic() < end:
            m.send_mit(target, 0.0, args.kp, args.kd, 0.0)
            state = m.wait_state(period * 2, after_seq=seq)
            seq = state.seq
            samples.append([round(state.pos, 5), round(state.vel, 4), round(state.tau, 4), state.error_code])
            time.sleep(max(0.0, period - 0.001))
    finally:
        m.disable()
    log["target"] = target
    log["samples"] = samples


@step(
    "comm-timeout", "B7: enable, one zero-gain MIT frame, then silence; poll monitor and EMCY for error 0xD."
)
def s_comm_timeout(m, log, args):
    m.prepare()
    m.enable()
    m.send_mit(_current_state(m).pos, 0.0, 0.0, 0.0, 0.0)
    t0 = time.monotonic()
    polls = []
    try:
        while time.monotonic() - t0 < args.seconds:
            polls.append([round(time.monotonic() - t0, 3), m.read_monitor()["Data02"].value])
            time.sleep(0.05)
    finally:
        m.disable()
    log["alarm_polls"] = polls  # Data02 = M1 alarm state (OMS2 .ddi2)


@step("ram-write", "B8: write RAM 07-23 to its current value + 1, read back, then restore the original.")
def s_ram_write(m, log, args):
    original = m.read_raw("07-23", "ram")
    log["original"] = original
    log["written"] = m.write_raw("07-23", original + 1, "ram")
    log["readback"] = m.read_raw("07-23", "ram")
    log["eep_unchanged"] = m.read_raw("07-23", "eep")
    log["restored"] = m.write_raw("07-23", original, "ram")


class Refused(Exception):
    """A pre-check found a reason not to send anything."""


def _require_ram_equals_eep(m, log, allowed=("09-17",)):
    """Configure's direction (EEP->RAM or RAM->EEP) is UNKNOWN. Either way it is harmless only if RAM and EEP
    already agree, so refuse when any parameter other than `allowed` differs (e.g. 01-11 = 6 in RAM only)."""
    diff = [d for d in m.read_all("eep").diff(m.read_all("ram")) if d[0] not in allowed]
    log["ram_eep_differences"] = diff
    if diff:
        raise Refused(f"RAM and EEP differ at {[d[0] for d in diff]}; nothing sent. Resolve these first.")


@step("configure", "B10: RAM 09-17 = 1 (Apply C), read RAM/EEP, configure(), read again, restore 09-17 = 0.")
def s_configure(m, log, args):
    _require_ram_equals_eep(m, log)
    log["before"] = {t: m.read_raw("09-17", t) for t in ("ram", "eep")}
    m.write_raw("09-17", 1, "ram")
    log["after_ram_write"] = {t: m.read_raw("09-17", t) for t in ("ram", "eep")}
    m.configure(confirm=True)
    time.sleep(0.5)
    log["after_configure"] = {t: m.read_raw("09-17", t) for t in ("ram", "eep")}
    m.write_raw("09-17", log["before"]["ram"], "ram")
    log["restored_ram"] = m.read_raw("09-17", "ram")


@step("eep-readback", "B12: EEP 09-17 = 1 (confirm), read back immediately, then restore EEP 09-17.")
def s_eep_readback(m, log, args):
    _require_ram_equals_eep(m, log)
    original = m.read_raw("09-17", "eep")
    log["original"] = original
    try:
        log["written"] = m.write_raw("09-17", 1 if original != 1 else 0, "eep", confirm=True)
    except Exception as exc:  # a read-back mismatch is a finding here, not a crash
        log["write_error"] = f"{type(exc).__name__}: {exc}"
    log["readback_after_0_5s"] = (time.sleep(0.5), m.read_raw("09-17", "eep"))[1]
    m.write_raw("09-17", original, "eep", confirm=True)


@step("dynamic", "B13: read_dynamic(0..3) (writes RAM 09-17), then set 09-17 back to its original value.")
def s_dynamic(m, log, args):
    original = m.read_raw("09-17", "ram")
    log["pages"] = {page: m.read_dynamic(page) for page in range(4)}
    m.write_raw("09-17", original, "ram")


@step("alarm-reset", "B14: alarm_reset() and read the monitor alarm word before and after.")
def s_alarm_reset(m, log, args):
    log["before"] = m.read_monitor()["Data02"].value
    m.alarm_reset()
    time.sleep(0.2)
    log["after"] = m.read_monitor()["Data02"].value


@step(
    "nmt-cycle", "B16: heartbeat 100 ms, NMT pre-op -> start -> pre-op, record each new heartbeat, restore."
)
def s_nmt_cycle(m, log, args):
    controller = args.controller
    original = m.read_heartbeat_time()
    log["heartbeat_time_before"] = original
    m.set_heartbeat_time(100, confirm=True)
    beats = []
    try:
        first = m.wait_heartbeat(1.0)
        beats.append(["initial", first.name, first.seq])
        seq = first.seq
        for name, command in (
            ("pre-op", controller.nmt_pre_operational),
            ("start", controller.nmt_start),
            ("pre-op", controller.nmt_pre_operational),
        ):
            command(m.node, confirm=True)
            time.sleep(0.25)  # let a heartbeat sent before the command go by
            hb = m.wait_heartbeat(1.0, after_seq=seq)
            hb = m.wait_heartbeat(1.0, after_seq=hb.seq)  # the next one reflects the new state
            beats.append([name, hb.name, hb.seq])
            seq = hb.seq
    finally:
        log["heartbeats"] = beats
        for what, action in (
            ("final_pre_op", lambda: controller.nmt_pre_operational(m.node, confirm=True)),
            ("restore_1017h", lambda: m.set_heartbeat_time(original, confirm=True)),
        ):
            try:
                action()
                log[what] = "ok"
            except Exception as exc:  # recorded, never masks the step's own error
                log[what] = f"{type(exc).__name__}: {exc}"


@step(
    "reset-node", "B17: NMT reset node (drive restarts, torque released), wait for the boot-up message (00h)."
)
def s_reset_node(m, log, args):
    before = m.heartbeat
    seq = before.seq if before else 0
    args.controller.nmt_reset_node(m.node, confirm=True)
    deadline = time.monotonic() + 5.0
    seen = []
    while time.monotonic() < deadline:
        try:
            hb = m.wait_heartbeat(deadline - time.monotonic(), after_seq=seq)
        except Exception:
            break
        seen.append([hb.state, hb.seq])
        seq = hb.seq
        if hb.state == 0x00:
            break
    log["heartbeats_after_reset"] = seen
    log["boot_up_seen"] = any(state == 0x00 for state, _ in seen)


@step(
    "pdo-echo",
    "C (optional, needs 01-11 = 0/1/2): read RPDO1/TPDO1, NMT start, Multi-Drive NULL, record TPDO1, pre-op.",
)
def s_pdo_echo(m, log, args):
    from dexmart.multidrive import MULTI_DRIVE_MAPPING

    controller = args.controller
    mode = m.read_raw("01-11", "ram")
    log["control_mode"] = mode
    if mode not in (0, 1, 2):
        raise Refused(f"01-11 = {mode}: the MultiCMD PDO mapping applies to modes 0/1/2 only (§16)")
    log["rpdo1"] = m.read_pdo("rpdo", 1)
    log["tpdo1"] = m.read_pdo("tpdo", 1)
    if log["rpdo1"].mapping != MULTI_DRIVE_MAPPING:
        raise Refused("RPDO1 is not the §16.1 Multi-Drive mapping; value 99 could land in another object")
    before = m.tpdo(1)
    try:
        controller.nmt_start(m.node, confirm=True)
        m.send_rpdo(1, [99, 0, 0], confirm=True)  # NULL: no action, asks for the echo (§15.1)
        log["echo"] = m.wait_tpdo(1, 1.0, after_seq=before.seq if before else 0)
    finally:
        try:
            controller.nmt_pre_operational(m.node, confirm=True)
            log["final_pre_op"] = "ok"
        except Exception as exc:  # recorded, never masks the step's own error
            log["final_pre_op"] = f"{type(exc).__name__}: {exc}"


@step(
    "multidrive-jog",
    "D (optional, needs 01-11 = 0/2): NMT start, NULL, SVON, JG +/-60 r/min 1 s each, ISTOP, FREE.",
)
def s_multidrive_jog(m, log, args):
    controller = args.controller
    md = m.multidrive()
    log["rpdo"] = md.prepare()
    controller.nmt_start(m.node, confirm=True)
    echoes = []
    try:
        for label, action in (
            ("null", lambda: md.null()),
            ("svon", lambda: md.svon(confirm=True)),
            ("jog+60", lambda: md.jog(60, confirm=True)),
            ("jog-60", lambda: md.jog(-60, confirm=True)),
            ("istop", lambda: md.istop()),
        ):
            seq = m.tpdo(md.rpdo).seq if m.tpdo(md.rpdo) else 0
            action()
            try:
                echoes.append([label, _plain(md.wait_echo(0.5, after_seq=seq))])
            except Exception as exc:
                echoes.append([label, f"{type(exc).__name__}: {exc}"])
            if label.startswith("jog"):
                time.sleep(1.0)
    finally:
        md.free()
        controller.nmt_pre_operational(m.node, confirm=True)
        log["echoes"] = echoes


@step(
    "cia402-velocity",
    "E (optional, needs 01-11 = 5): PV mode, enable, +v then -v for 1 s each (--velocity, drive units), 0, disable.",
)
def s_cia402_velocity(m, log, args):
    if args.velocity is None:
        raise Refused(
            "pass --velocity explicitly: PV units depend on the factor group (6096h), not known yet"
        )
    c = m.cia402()
    log["state_before"] = c.prepare()
    log["factors"] = c.read_factors()
    c.set_mode(3, confirm=True)
    samples = []
    try:
        c.enable_operation(confirm=True)
        for v in (args.velocity, -args.velocity, 0):
            c.set_velocity(v, confirm=True)
            time.sleep(1.0 if v else 0.3)
            samples.append([v, c.velocity(), c.state()])
    finally:
        c.disable_voltage()
        log["state_after"] = c.state()
        log["samples"] = samples


def _current_state(m):
    """Feedback after enable. Whether the drive answers enable is UNKNOWN, so fall back to one zero-gain frame."""
    try:
        return m.wait_state(0.3)
    except Exception:
        m.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)  # kp = kd = tau = 0: no torque whatever the position
        return m.wait_state(0.5)


def _feedback(m, after_seq, timeout):
    try:
        return asdict(m.wait_state(timeout, after_seq=after_seq))
    except Exception as exc:
        return {"no_feedback": f"{type(exc).__name__}: {exc}"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=sorted(STEPS))
    ap.add_argument("--channel", default="can0")
    ap.add_argument("--node", type=int, default=6)
    ap.add_argument("--model", default="PJI106")
    ap.add_argument("--kp", type=float, default=5.0)
    ap.add_argument("--kd", type=float, default=0.5)
    ap.add_argument("--rate", type=float, default=100.0)
    ap.add_argument("--seconds", type=float, default=2.0)
    ap.add_argument(
        "--velocity", type=int, default=None, help="cia402-velocity only: PV target in drive units"
    )
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "bench_evidence")
    ap.add_argument("--mock", action="store_true", help="rehearse against the in-process mock drive")
    ap.add_argument("--yes", action="store_true", help="skip the YES prompt (rehearsal only)")
    args = ap.parse_args(argv)
    fn, summary = STEPS[args.step]

    print(f"step {args.step}: {summary}")
    print(f"target: {'mock' if args.mock else args.channel} node {args.node} model {args.model}")
    if not args.yes and input('motor unloaded and clear? type "YES" to send: ').strip() != "YES":
        print("cancelled; nothing sent")
        return 2

    if args.mock:
        from dexmart import MockDrive, ModelSpec

        drive = MockDrive(args.node)
        controller = Controller.mock(drive)
        model = ModelSpec(name="MOCK", peak_torque_nm=10.0, verified_firmware=(drive.strings[0x100A],))
    else:
        controller = Controller.socketcan(args.channel)
        model = args.model
    log: dict = {
        "step": args.step,
        "node": args.node,
        "started": datetime.now().isoformat(timespec="seconds"),
    }
    with controller:
        m = controller.add_motor(args.node, model)
        args.controller = controller
        log["identity"] = asdict(m.identity)
        try:
            fn(m, log, args)
            log["result"] = "completed"
        except Exception as exc:
            log["result"] = f"{type(exc).__name__}: {exc}"
    args.out.mkdir(parents=True, exist_ok=True)
    path = (
        args.out
        / f"{datetime.now():%Y%m%d-%H%M%S}-op-{args.step}-node{args.node}{'-mock' if args.mock else ''}.json"
    )
    path.write_text(json.dumps(_plain(log), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"{log['result']}; saved {path}")
    return 0 if log["result"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
