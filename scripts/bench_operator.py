"""Operator-only bench steps (docs/ACCEPTANCE.md part B). These steps can energize the motor or change
drive settings. Only the operator runs this, in their own terminal, with the motor unloaded and clear.

Usage:
    env -u PYTHONPATH .venv/bin/python scripts/bench_operator.py --node 6 --model PJI106 <step>
    env -u PYTHONPATH .venv/bin/python scripts/bench_operator.py --mock --yes <step>   # offline rehearsal

Run `candump -L can0 > bench_evidence/<name>.log` in another terminal during every step.
Each step prints what it will send and waits for "YES". --yes skips that and is accepted only with --mock.
Results go to bench_evidence/.

Control steps pass Motor._require_control() first (firmware in verified_firmware, or the same model's .mdi2
and .ddi2 plus 1008h listed in the model's device_names); otherwise they stop with SafetyError before anything
that moves the motor is sent.
"""

import argparse
import json
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dexmart import Controller, cia402  # noqa: E402
from dexmart.motor import ENGINEER_LEVEL  # noqa: E402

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


# Data01 (ddi2 motor status) after an MIT disable, in operational and pre-operational (bench 2026-10-05)
SERVO_OFF = 6
MIT_ENABLED = 7  # Data01 while in motor mode (timeout-chain/timeout-poll, bench 2026-10-05)


def _verify_stopped(m, log):
    """After disable, Data01 must read 6 (Servo Off) within 0.5 s. Otherwise warn and raise. A read sent right
    after FD can still see 7: the drive answered the SDO before it handled the FD (mit-velocity, 2026-10-06)."""
    deadline = time.monotonic() + 0.5
    while True:
        status = log["status_after_disable"] = m.read_monitor()["Data01"].value
        if status == SERVO_OFF or time.monotonic() > deadline:
            break
        time.sleep(0.05)
    if status != SERVO_OFF:
        print(f"WARNING: Data01 = {status} after disable, not 6 (Servo Off). Cut power if the motor holds.")
        raise RuntimeError(f"drive not servo-off after disable: Data01 = {status}")


@contextmanager
def _disabled_after(m, log):
    """Disable and verify on the way out, also after an error; the step's own error stays in the log."""
    try:
        yield
    except Exception as exc:
        log["step_error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        m.disable()
        _verify_stopped(m, log)


@step("enable-zero", "B2/B5: enable, one MIT frame with kp=kd=tau=0 at the current position, then disable.")
def s_enable_zero(m, log, args):
    m.prepare()
    seq = 0
    with _disabled_after(m, log):
        m.enable()
        log["after_enable"] = fb = _feedback(m, 0, 0.3)
        seq = fb.get("seq", 0)
        m.send_mit(fb.get("pos", 0.0), 0.0, 0.0, 0.0, 0.0)
        log["after_mit"] = fb = _feedback(m, seq, 0.3)
        seq = fb.get("seq", seq)
    log["after_disable"] = _feedback(m, seq, 0.3)  # the reply to FD, not the cached MIT reply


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
    log["samples"] = samples = []
    period = 1.0 / args.rate
    with _disabled_after(m, log):
        m.enable()
        first = _current_state(m)
        log["target"] = target = first.pos
        seq = first.seq
        end = time.monotonic() + args.seconds
        while time.monotonic() < end:
            m.send_mit(target, 0.0, args.kp, args.kd, 0.0)
            state = m.wait_state(period * 2, after_seq=seq)
            seq = state.seq
            samples.append([round(state.pos, 5), round(state.vel, 4), round(state.tau, 4), state.error_code])
            time.sleep(max(0.0, period - 0.001))


@step(
    "watchdog-trip",
    "B3b: enable, zero-gain MIT at 50 Hz for 0.5 s, then stop sending; the SDK watchdog (0.1 s) must send FD.",
)
def s_watchdog_trip(m, log, args):
    m.prepare()
    m.set_watchdog(args.trip_watchdog)
    log["watchdog_s"] = args.trip_watchdog
    with _disabled_after(m, log):
        m.enable()
        target = _current_state(m).pos
        m.send_mit(target, 0.0, 0.0, 0.0, 0.0)  # kp=kd=tau=0: no torque; feeds the watchdog before the read
        log["status_while_enabled"] = status = m.read_monitor()["Data01"].value  # ~33 ms SDO on the bench
        if m.watchdog_tripped or status != MIT_ENABLED:  # otherwise the trip below would prove nothing
            raise RuntimeError(
                f"drive not in motor mode before the test: Data01={status}, tripped={m.watchdog_tripped}"
            )
        end = time.monotonic() + 0.5
        while time.monotonic() < end:
            m.send_mit(target, 0.0, 0.0, 0.0, 0.0)
            time.sleep(0.02)
        time.sleep(max(0.5, args.trip_watchdog * 5))  # no send_mit: the watchdog must trip by then
        log["watchdog_tripped"] = m.watchdog_tripped
        log["status_after_trip"] = status = m.read_monitor()["Data01"].value
        if not m.watchdog_tripped or status != SERVO_OFF:
            raise RuntimeError(
                f"watchdog did not stop the drive: tripped={m.watchdog_tripped}, Data01={status}"
            )


# MIT motion steps (operator decisions 2026-10-06: move 0.5 rad, velocity 1 rad/s, tau 1 Nm with kd 1, no set zero)
MOVE_RAD, MOVE_KP, MOVE_KD = 0.5, 20.0, 1.0
VEL_RAD_S, VEL_KD = 1.0, 1.0
TAU_NM, TAU_KD = 1.0, 1.0


def _track(m, samples, label, seconds, rate, pos, vel, kp, kd, tau, strict=True):
    """Send one MIT command at `rate` Hz for `seconds`, one feedback sample per frame. Returns the last state."""
    period = 1.0 / rate
    seq = m.state.seq if m.state else 0
    t0 = time.monotonic()
    state = None
    while time.monotonic() - t0 < seconds:
        m.send_mit(pos, vel, kp, kd, tau)
        state = m.wait_state(max(0.2, period * 2), after_seq=seq)  # Python RX can stall under CPU load
        seq = state.seq
        samples.append(
            [
                label,
                round(time.monotonic() - t0, 4),
                round(state.pos, 5),
                round(state.vel, 4),
                round(state.tau, 4),
                state.error_code,
            ]
        )
        if state.error_code and strict:
            raise RuntimeError(
                f"MIT feedback error {state.error_code:#x} ({state.error_name}) during {label}"
            )
        time.sleep(max(0.0, period - 0.001))
    return state


def _summary(samples, label, target):
    rows = [s for s in samples if s[0] == label]
    pos = [s[2] for s in rows]
    return {
        "frames": len(rows),
        "final_pos": pos[-1],
        "final_error": round(pos[-1] - target, 5),
        "max_overshoot": round(max((p - target) * (1 if target >= rows[0][2] else -1) for p in pos), 5),
        "mean_vel_last_half": round(
            sum(s[3] for s in rows[len(rows) // 2 :]) / max(1, len(rows) - len(rows) // 2), 4
        ),
        "mean_tau_last_half": round(
            sum(s[4] for s in rows[len(rows) // 2 :]) / max(1, len(rows) - len(rows) // 2), 4
        ),
    }


@step(
    "mit-move",
    "B3c (motor turns): enable, position steps +0.5 rad, back, -0.5 rad, back (kp 20, kd 1, 1.5 s each, "
    "200 Hz), then disable.",
)
def s_mit_move(m, log, args):
    limits = m.prepare()
    log["samples"] = samples = []
    with _disabled_after(m, log):
        m.enable()
        p0 = log["start_pos"] = _current_state(m).pos
        if abs(p0) + MOVE_RAD > limits.p_max - 0.5:
            raise Refused(f"position {p0:.3f} rad too close to the MIT range +/-{limits.p_max}")
        log["summary"] = summary = {}
        for label, target in (
            ("plus", p0 + MOVE_RAD),
            ("back1", p0),
            ("minus", p0 - MOVE_RAD),
            ("back2", p0),
        ):
            _track(m, samples, label, 1.5, 200, target, 0.0, MOVE_KP, MOVE_KD, 0.0)
            summary[label] = _summary(samples, label, target)


@step(
    "mit-velocity",
    "B3d (motor turns): enable, kp 0 / kd 1 velocity +1 rad/s then -1 rad/s (1.5 s each, 200 Hz) and 0, "
    "Data05 rpm read during each, then disable.",
)
def s_mit_velocity(m, log, args):
    m.prepare()
    log["samples"] = samples = []
    log["monitor"] = monitor = []
    with _disabled_after(m, log):
        m.enable()
        _current_state(m)
        for label, vel in (("plus", VEL_RAD_S), ("zero1", 0.0), ("minus", -VEL_RAD_S), ("zero", 0.0)):
            _track(m, samples, label, 1.0, 200, 0.0, vel, 0.0, VEL_KD, 0.0)
            monitor.append([label, _monitor(m)])  # ~33 ms SDO; the watchdog (--watchdog, 1 s) covers it
            _track(m, samples, label, 0.5, 200, 0.0, vel, 0.0, VEL_KD, 0.0)
        log["mean_vel"] = {
            label: round(
                sum(s[3] for s in samples if s[0] == label)
                / max(1, sum(1 for s in samples if s[0] == label)),
                4,
            )
            for label in ("plus", "minus", "zero")
        }


@step(
    "mit-torque",
    "B3e (motor turns): enable, kp 0 / kd 1 with tau +1 Nm then -1 Nm (0.5 s each, 200 Hz), then tau 0 for "
    "0.5 s, then disable. kd caps the speed near tau/kd = 1 rad/s.",
)
def s_mit_torque(m, log, args):
    m.prepare()
    log["samples"] = samples = []
    with _disabled_after(m, log):
        m.enable()
        _current_state(m)
        for label, tau in (("plus", TAU_NM), ("zero1", 0.0), ("minus", -TAU_NM), ("zero", 0.0)):
            _track(m, samples, label, 0.5, 200, 0.0, 0.0, 0.0, TAU_KD, tau)
        log["summary"] = {
            label: {
                "mean_vel_last_half": _summary(samples, label, 0.0)["mean_vel_last_half"],
                "mean_tau_last_half": _summary(samples, label, 0.0)["mean_tau_last_half"],
            }
            for label in ("plus", "minus", "zero")
        }


@step(
    "mit-rate",
    "B3f: enable, hold the current position (kp 5, kd 0.5) at 200, 500 and 1000 Hz for 2 s each; record "
    "frames sent, replies, reply latency and errors, then disable.",
)
def s_mit_rate(m, log, args):
    m.prepare()
    log["rates"] = rates = {}
    with _disabled_after(m, log):
        m.enable()
        target = _current_state(m).pos
        for rate in (200, 500, 1000):
            period = 1.0 / rate
            sent = replies = errors = 0
            latencies = []
            t0 = next_t = time.monotonic()
            while time.monotonic() - t0 < 2.0:
                seq = m.state.seq if m.state else 0
                t_send = time.monotonic()
                m.send_mit(target, 0.0, 5.0, 0.5, 0.0)
                sent += 1
                try:
                    st = m.wait_state(period * 3, after_seq=seq)
                    replies += 1
                    latencies.append(st.received_at - t_send)
                    errors += bool(st.error_code)
                except Exception:
                    pass
                next_t += period
                while time.monotonic() < next_t:
                    pass  # busy wait: time.sleep is too coarse at 1 kHz
            elapsed = time.monotonic() - t0
            latencies.sort()
            rates[rate] = {
                "sent": sent,
                "achieved_hz": round(sent / elapsed, 1),
                "replies": replies,
                "errors": errors,
                "latency_ms_median": round(latencies[len(latencies) // 2] * 1000, 3) if latencies else None,
                "latency_ms_p99": round(latencies[int(len(latencies) * 0.99)] * 1000, 3)
                if latencies
                else None,
                "latency_ms_max": round(latencies[-1] * 1000, 3) if latencies else None,
            }
            if errors:
                raise RuntimeError(f"MIT feedback errors at {rate} Hz: {rates[rate]}")
    log["dropped_frames"] = args.controller.session.dropped


# Medium amplitudes (operator decision 2026-10-06): output shaft 5 rad/s, tau 5 Nm, kp 100 / kd 3, one turn
MED_VEL, MED_TAU, MED_KP, MED_KD = 5.0, 5.0, 100.0, 3.0
RANGE_VEL, RANGE_KD, RANGE_PAST = 4.0, 3.0, 2.0  # mit-range: 4 rad/s, 2 rad past the +P_MAX boundary


def _ramp(m, samples, label, start, end, speed, kp, kd, rate=200):
    """Position ramp from start to end at `speed` rad/s with velocity feed-forward, then 1 s hold at end."""
    period = 1.0 / rate
    direction = 1.0 if end >= start else -1.0
    duration = abs(end - start) / speed
    seq = m.state.seq if m.state else 0
    t0 = time.monotonic()
    t = 0.0
    while True:
        t = min(time.monotonic() - t0, t + 2 * period)  # a stalled reply slows the ramp, never jumps it
        if t >= duration:
            break
        target = start + direction * speed * t
        m.send_mit(target, direction * speed, kp, kd, 0.0)
        state = m.wait_state(0.2, after_seq=seq)
        seq = state.seq
        samples.append(
            [
                label,
                round(t, 4),
                round(target, 5),
                round(state.pos, 5),
                round(state.vel, 4),
                round(state.tau, 4),
                state.error_code,
            ]
        )
        if state.error_code:
            raise RuntimeError(f"MIT feedback error {state.error_code:#x} during {label}")
        time.sleep(max(0.0, period - 0.001))
    _track(m, samples, label + "_hold", 1.0, rate, end, 0.0, kp, kd, 0.0)


def _ramp_summary(samples, label, end):
    rows = [s for s in samples if s[0] == label]
    hold = [s for s in samples if s[0] == label + "_hold"]
    return {
        "max_tracking_error": round(max(abs(s[3] - s[2]) for s in rows), 5) if rows else None,
        "max_tau": round(max(abs(s[5]) for s in rows), 4) if rows else None,
        "final_error": round(hold[-1][2] - end, 5) if hold else None,
    }


@step(
    "mit-range",
    "B3g (motor turns ~2 output turns): velocity mode (kp 0, kd 3) at 4 rad/s past +12.5 rad by 2 rad, record "
    "whether the feedback position saturates or wraps, then back to the start and stop.",
)
def s_mit_range(m, log, args):
    limits = m.prepare()
    log["samples"] = samples = []
    with _disabled_after(m, log):
        m.enable()
        p0 = log["start_pos"] = _current_state(m).pos
        if abs(p0) > limits.p_max - 0.5:
            raise Refused(f"start {p0:.2f} rad is at the MIT range edge: turn the shaft back toward 0 first")
        goal = (limits.p_max - p0) + RANGE_PAST  # output-shaft travel, integrated from the feedback velocity
        try:
            blocked = _range_run(m, samples, "out", RANGE_VEL, goal)
            log["out_blocked_s"] = blocked
            back_goal = (m.state.pos - p0) if blocked is not None else goal  # from the limit back to p0
            _track(m, samples, "out_stop", 0.5, 200, 0.0, 0.0, 0.0, RANGE_KD, 0.0, strict=False)
            log["back_goal"] = back_goal
            before_back = m.state.pos
            log["back_blocked_s"] = _range_run(m, samples, "back", -RANGE_VEL, back_goal)  # leaves the limit?
            log["back_moved"] = round(m.state.pos - before_back, 4)
            _track(m, samples, "back_stop", 0.5, 200, 0.0, 0.0, 0.0, RANGE_KD, 0.0, strict=False)
            if abs(log["back_moved"]) < 0.1:  # error 6 latched (bench 2026-10-06): does FD + FC clear it?
                m.disable()
                time.sleep(0.3)
                seq = m.state.seq if m.state else 0
                m.enable()
                before_back = m.wait_state(0.3, after_seq=seq).pos  # the FC reply, not the cached FD reply
                log["after_fd_fc_error"] = m.state.error_code
                log["back2_blocked_s"] = _range_run(m, samples, "back2", -RANGE_VEL, back_goal)
                log["back2_moved"] = round(m.state.pos - before_back, 4)
                _track(m, samples, "back2_stop", 0.5, 200, 0.0, 0.0, 0.0, RANGE_KD, 0.0, strict=False)
        except BaseException:
            print("WARNING: mit-range stopped early; the shaft may be past +12.5 rad. Turn it back by hand.")
            raise
        out = [s for s in samples if s[0] == "out"]
        log["max_pos_seen"] = max(s[3] for s in out)
        log["min_pos_seen"] = min(s[3] for s in out)
        log["errors_seen"] = sorted({s[5] for s in samples if s[5]})
        log["end_pos"] = m.state.pos
        if abs(log["end_pos"]) > limits.p_max - 0.5:
            print(
                "WARNING: the shaft is still at the +12.5 rad limit. Run reset-node, or turn it back by hand."
            )
        log["behaviour"] = (
            "wraps"
            if log["min_pos_seen"] < p0 - 1.0
            else "saturates"
            if log["max_pos_seen"] >= limits.p_max - 0.05
            else "unclear"
        )


def _range_run(m, samples, label, vel, travel_goal):
    """Run at `vel` until `travel_goal` rad are covered. Stops early once the drive has held the position
    protection (error 6, bench 2026-10-06) for 0.5 s; returns the time spent there."""
    period = 1.0 / 200
    travel, seq = 0.0, m.state.seq
    t0 = last = time.monotonic()
    blocked_since = None
    while travel < travel_goal:
        if blocked_since is not None and time.monotonic() - blocked_since > 0.5:
            return time.monotonic() - blocked_since
        if time.monotonic() - t0 > travel_goal / 1.0 + 3.0:  # MIT speed tops out near 1.75 (bench 2026-10-06)
            raise RuntimeError(f"{label}: travel {travel:.2f} of {travel_goal:.2f} rad, too slow")
        m.send_mit(0.0, vel, 0.0, RANGE_KD, 0.0)  # kp 0: the position word makes no torque
        state = m.wait_state(0.2, after_seq=seq)
        seq = state.seq
        now = time.monotonic()
        travel += abs(state.vel) * (now - last)
        last = now
        if state.error_code == 0x6:
            blocked_since = blocked_since or now
        else:
            blocked_since = None  # left the limit: keep going
        samples.append(
            [
                label,
                round(now - t0, 4),
                round(travel, 4),
                round(state.pos, 5),
                round(state.vel, 4),
                state.error_code,
                round(state.tau, 4),
            ]
        )
        time.sleep(max(0.0, period - 0.001))


@step(
    "mit-turn",
    "B3j (motor turns): ramp exactly one MIT turn (2 pi rad) toward 0 at 0.5 rad/s (kp 20, kd 1), then stop "
    "there. Mark the output shaft first and note how far it really turned.",
)
def s_mit_turn(m, log, args):
    import math

    limits = m.prepare()
    log["samples"] = samples = []
    with _disabled_after(m, log):
        m.enable()
        p0 = log["start_pos"] = _current_state(m).pos
        if abs(p0) > limits.p_max - 0.5:
            raise Refused(f"start {p0:.2f} rad is at the MIT range edge: turn the shaft back toward 0 first")
        end = p0 + 2 * math.pi * (-1.0 if p0 > 0 else 1.0)
        mon = []
        _ramp(m, samples, "turn", p0, end, 0.5, 20.0, 1.0)
        mon.append(_monitor(m))
        log["end_pos"] = m.state.pos
        log["monitor_after"] = mon
    print(f"MIT position moved {log['end_pos'] - p0:+.3f} rad. How far did the output shaft turn?")


@step(
    "mit-fc-only",
    "B3h: one MIT frame (target +0.3 rad, kp 20, kd 1) then FD at once; then FC only, no MIT for 0.8 s, FD. "
    "Does FC re-apply the last MIT command? Position from the FD replies.",
)
def s_mit_fc_only(m, log, args):
    m.prepare()
    with _disabled_after(m, log):
        m.enable()
        p0 = log["start_pos"] = _current_state(m).pos
        log["last_command_target"] = p0 + 0.3
        m.send_mit(p0 + 0.3, 0.0, 20.0, 1.0, 0.0)
        seq = m.state.seq
        m.disable()
        log["after_fd"] = fb = _feedback(m, seq, 0.3)
        time.sleep(0.3)
        seq = m.state.seq
        m.enable()  # FC only
        log["after_fc"] = _feedback(m, seq, 0.3)
        time.sleep(0.5)
        log["status_after_fc"] = m.read_monitor()["Data01"].value
        seq = m.state.seq
        m.disable()
        log["after_second_fd"] = fb2 = _feedback(m, seq, 0.3)
        moved = fb2.get("pos", 0.0) - fb.get("pos", 0.0)
        log["moved_rad"] = round(moved, 5)
        log["fc_reapplies_last_command"] = moved > 0.15


@step(
    "mit-large",
    "B3i (motor turns): medium amplitudes. Position ramp one MIT turn (2 pi) at 1.5 rad/s (kp 100, kd 3) and back; "
    "velocity +-5 rad/s (kp 0, kd 3) 1.5 s each; tau +-5 Nm (kd 3) 0.5 s each; zero between directions.",
)
def s_mit_large(m, log, args):
    import math

    limits = m.prepare()
    log["samples"] = samples = []
    with _disabled_after(m, log):
        m.enable()
        p0 = log["start_pos"] = _current_state(m).pos
        if abs(p0) > limits.p_max - 0.5:
            raise Refused(f"start {p0:.2f} rad is at the MIT range edge: turn the shaft back toward 0 first")
        turn = 2 * math.pi * (-1.0 if p0 > 0 else 1.0)  # toward the centre of the +-P_MAX range
        if abs(p0 + turn) > limits.p_max - 0.5:
            raise Refused(f"start {p0:.2f} rad: one turn would leave the MIT range")
        _ramp(m, samples, "turn", p0, p0 + turn, 1.5, MED_KP, MED_KD)  # below the ~1.75 MIT speed ceiling
        _ramp(m, samples, "turn_back", p0 + turn, p0, 1.5, MED_KP, MED_KD)
        log["position"] = {
            "turn": _ramp_summary(samples, "turn", p0 + turn),
            "turn_back": _ramp_summary(samples, "turn_back", p0),
        }
        first = -1.0 if m.state.pos > 0 else 1.0  # first velocity toward the centre, then back
        for label, vel in (
            ("vel1", first * MED_VEL),
            ("vel_zero1", 0.0),
            ("vel2", -first * MED_VEL),
            ("vel_zero2", 0.0),
        ):
            _track(m, samples, label, 1.5 if vel else 0.5, 200, 0.0, vel, 0.0, MED_KD, 0.0)
        for label, tau in (
            ("tau_plus", MED_TAU),
            ("tau_zero1", 0.0),
            ("tau_minus", -MED_TAU),
            ("tau_zero2", 0.0),
        ):
            _track(m, samples, label, 0.5, 200, 0.0, 0.0, 0.0, MED_KD, tau)
        log["summary"] = {
            label: _summary(samples, label, 0.0) for label in ("vel1", "vel2", "tau_plus", "tau_minus")
        }


def _zero_gain_pos(m):
    seq = m.state.seq if m.state else 0
    m.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)  # kp = kd = tau = 0: no torque whatever the position
    return _feedback(m, seq, 0.3).get("pos")


@step(
    "set-zero",
    "B9 (changes the zero; restored at the end): FE while disabled (and while enabled with zero gain if that "
    "did nothing), check after NMT reset node, then move back to the old zero (kp 100) and FE again.",
)
def s_set_zero(m, log, args):
    import math

    controller = args.controller
    limits = m.prepare()
    log["pos_before"] = p_old = _zero_gain_pos(m)
    m.disable()
    if p_old is None:
        raise Refused("no MIT feedback: position unknown, FE not sent")
    if abs(p_old) < 0.2:
        raise Refused(f"position {p_old:.3f} rad is too close to 0 to see FE work: turn the shaft away first")
    if abs(p_old) > min(2 * math.pi, limits.p_max - 0.5):
        raise Refused(f"position {p_old:.3f} rad: the restore would need more than one turn")
    m.set_zero(confirm=True)
    time.sleep(0.2)
    log["pos_after_fe_disabled"] = p_new = _zero_gain_pos(m)
    m.disable()
    log["fe_works_disabled"] = fe_disabled = p_new is not None and abs(p_new) < 0.05
    if not fe_disabled:
        with _disabled_after(m, log):
            m.enable()
            _zero_gain_pos(m)  # last command zero gain: FE cannot cause a jump
            m.set_zero(confirm=True, in_motor_mode=True)
            time.sleep(0.2)
            log["pos_after_fe_enabled"] = p_new = _zero_gain_pos(m)
        log["fe_works_enabled"] = p_new is not None and abs(p_new) < 0.05
        if not log["fe_works_enabled"]:
            raise RuntimeError(f"FE changed nothing: before {p_old}, after {p_new}")
    log["reset_node"] = _reset_node(m, controller)
    time.sleep(0.5)
    m.prepare()
    log["pos_after_reset"] = p_reset = _zero_gain_pos(m)
    m.disable()
    if p_reset is not None and abs(p_reset - p_old) < 0.2:
        log["zero_survives_reset"] = False
        log["restore"] = "not needed: the reset brought the old zero back"
        return
    if p_reset is None or abs(p_reset - p_new) > 0.2:
        raise RuntimeError(f"zero after reset is neither old nor new: {p_reset} (old {p_old}, new {p_new})")
    log["zero_survives_reset"] = True
    log["samples"] = samples = []
    m.prepare()
    with _disabled_after(m, log):
        m.enable()
        here = _current_state(m).pos
        if abs(here) > limits.p_max - 0.5:
            raise Refused(f"position {here:.2f} rad at the range edge; zero stays changed, restore by hand")
        _ramp(m, samples, "to_old_zero", here, -p_old, 2.0, MED_KP, MED_KD)  # old zero is at -p_old now
        log["at_old_zero"] = m.state.pos
        log["restore_error_rad"] = round(log["at_old_zero"] + p_old, 5)  # tracking error at the old zero
        _zero_gain_pos(m)  # replace the kp 100 command: neither FE nor a later FC can cause a jump
        if not fe_disabled:
            m.set_zero(confirm=True, in_motor_mode=True)
            time.sleep(0.2)
    if fe_disabled:
        m.set_zero(confirm=True)  # disabled, at the old zero
        time.sleep(0.2)
    log["pos_after_restore"] = p_back = _zero_gain_pos(m)
    m.disable()
    if p_back is None or abs(p_back) > 0.05:
        raise RuntimeError(f"zero not restored: reads {p_back} rad at the old zero")


def _md_free_until_stopped(m, md, log, idle=(4, 6)):
    """FREE (then SVOFF) up to 3 times until Data01 reads an idle status and 0 rpm. Never masks the step's
    error; warns."""
    stops = log["stops"] = []
    for attempt in range(3):
        try:
            md.free()
            time.sleep(1.0)  # FREE coasts from 60 r/min
            mon = _monitor(m)
        except Exception as exc:
            stops.append([attempt, f"{type(exc).__name__}: {exc}"])
            continue
        stops.append([attempt, mon])
        if mon["status"] in idle and mon["speed_rpm"] == 0:
            return True
        try:
            md.svoff()
        except Exception as exc:
            stops.append([attempt, f"svoff {type(exc).__name__}: {exc}"])
    print(f"WARNING: drive not stopped after FREE/SVOFF: {stops[-1]}. Cut power if it still turns.")
    return False


def _md_servo_on(m, md, log, controller):
    controller.nmt_start(m.node, confirm=True)
    md.free()
    time.sleep(0.3)
    log["before_svon"] = mon = _monitor(m)
    if mon["alarm"] != 0 or mon["status"] != 4:
        raise Refused(f"FREE did not read 4 (Freeing), no SVON sent: {mon}")
    md.svon(confirm=True)
    time.sleep(0.3)
    log["after_svon"] = mon = _monitor(m)
    if mon["alarm"] != 0 or mon["status"] != 7:
        raise Refused(f"SVON did not take effect (Data01 4 -> 7), no jog sent: {mon}")


@step(
    "md-fd-stop",
    "D2 (needs RAM 01-11 = 2; motor turns): SVON, JG +60 r/min, then MIT FD only; record whether the speed "
    "drops within 1 s; FREE afterwards in every case.",
)
def s_md_fd_stop(m, log, args):
    _require_mode(m, log, (2,), "Multi-Drive JG on an encoder motor needs 2")
    md = m.multidrive()
    md.set_speed_limit(JOG_RPM)
    md.prepare()
    stopped = False
    try:
        _md_servo_on(m, md, log, args.controller)
        md.jog(JOG_RPM, confirm=True)
        time.sleep(0.8)
        log["while_jog"] = _monitor(m)
        m.disable()  # MIT Exit Motor Mode: does it stop Multi-Drive motion? (UNKNOWN)
        log["after_fd"] = after = []
        for _ in range(4):
            time.sleep(0.25)
            after.append(_monitor(m))
        log["fd_stops_jog"] = after[-1]["speed_rpm"] == 0
    finally:
        stopped = _md_free_until_stopped(m, md, log)
    if not stopped:
        raise RuntimeError(f"drive not stopped: {log['stops']}")


@step(
    "md-preop-rpdo",
    "D3 (needs RAM 01-11 = 2; motor may turn): FREE, NMT pre-operational, SVON by RPDO; if Data01 reads 7 the "
    "RPDO was processed, then JG +60 r/min 0.5 s. NMT start and FREE afterwards in every case.",
)
def s_md_preop_rpdo(m, log, args):
    controller = args.controller
    _require_mode(m, log, (2,), "Multi-Drive JG on an encoder motor needs 2")
    md = m.multidrive()
    md.set_speed_limit(JOG_RPM)
    md.prepare()
    stopped = False
    try:
        controller.nmt_start(m.node, confirm=True)
        md.free()
        time.sleep(0.3)
        log["before"] = mon = _monitor(m)
        if mon["alarm"] != 0 or mon["status"] != 4:
            raise Refused(f"FREE did not read 4 (Freeing): {mon}")
        controller.nmt_pre_operational(m.node, confirm=True)  # motion_sent is False: nmt() sends no FREE
        time.sleep(0.2)
        md.svon(confirm=True)
        time.sleep(0.3)
        log["after_svon_in_preop"] = mon = _monitor(m)
        log["rpdo_processed_in_preop"] = mon["status"] == 7
        if mon["status"] == 7:
            md.jog(JOG_RPM, confirm=True)
            time.sleep(0.5)
            log["jog_in_preop"] = _monitor(m)
    finally:
        try:
            controller.nmt_start(m.node, confirm=True)
        except Exception as exc:
            log["nmt_start_error"] = f"{type(exc).__name__}: {exc}"
        stopped = _md_free_until_stopped(m, md, log)
    if not stopped:
        raise RuntimeError(f"drive not stopped: {log['stops']}")


@step(
    "nmt-stopped",
    "B16b (MIT mode): NMT stop, then zero-gain MIT while disabled, FC, zero-gain MIT, FD and one SDO read; "
    "record which get answered. NMT start afterwards; FD again.",
)
def s_nmt_stopped(m, log, args):
    controller = args.controller
    limits = m.prepare()
    log["frames"] = frames = {}
    try:
        controller.nmt_stop(m.node, confirm=True)  # the SDK forgets the MIT ranges on any NMT command
        time.sleep(0.2)
        try:
            m.prepare()  # SDO reads: whether the drive answers SDO in Stopped is part of the question
            log["prepare_in_stopped"] = "ok"
        except Exception as exc:
            log["prepare_in_stopped"] = f"{type(exc).__name__}: {exc}"
            with (
                m._cond
            ):  # bench probe only: 07-23..25 are fixed on this firmware, reuse the ranges just read
                m._limits = limits
        for label, action in (
            ("mit_disabled", lambda: m.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)),
            ("fc", m.enable),
            ("mit_enabled", lambda: m.send_mit(m.state.pos if m.state else 0.0, 0.0, 0.0, 0.0, 0.0)),
            ("fd", m.disable),
        ):
            seq = m.state.seq if m.state else 0
            action()
            frames[label] = _feedback(m, seq, 0.3)
    finally:
        m.disable()
        controller.nmt_start(m.node, confirm=True)
        time.sleep(0.2)
        m.disable()
        _verify_stopped(m, log)


@step(
    "timeout-disabled",
    "B7d: RAM 05-23 = --timeout-ms + Configure, MIT disabled, total CAN silence for 3x the timeout; does the "
    "timeout alarm fire while disabled? Restore 05-23 + Configure; NMT reset node if left in alarm.",
)
def s_timeout_disabled(m, log, args):
    if not 1 <= args.timeout_ms <= 10000:
        raise Refused("--timeout-ms must be 1..10000")
    _require_ram_equals_eep(m, log, allowed=())
    log["baseline"] = _health(m)
    if not _clean(log["baseline"]):
        raise Refused(f"drive reports an error before anything is written: {log['baseline']}")
    original = log["original_ram"] = m.read_raw("05-23", "ram")
    configured = False
    try:
        log["written"] = m.write_raw("05-23", args.timeout_ms, "ram")
        m.configure(confirm=True)
        configured = True
        m.disable()
        emcy_seq = m.last_emcy.seq if m.last_emcy else 0
        t0 = time.monotonic()
        time.sleep(3 * args.timeout_ms / 1000)  # nothing sent: the drive is disabled the whole time
        log["emcy"] = [
            [round(e.received_at - t0, 3), f"{e.error_code:04X}h", e.m1_alarm, e.raw]
            for e in m.emcy_events
            if e.seq > emcy_seq
        ]
        log["after_silence"] = mon = _monitor(m)
        log["triggered_while_disabled"] = bool(log["emcy"] or mon["alarm"])
    finally:
        _restore_timeout(m, log, original, configured, args.controller)
    _check_restored(log, original)


@step(
    "resetcomm-mode",
    "C2: RAM 01-11 = 0 without Configure, NMT reset communication, read Data01 (0: applied, 6: not); then NMT "
    "reset node to reload MIT from EEP.",
)
def s_resetcomm_mode(m, log, args):
    controller = args.controller
    _require_ram_equals_eep(m, log, allowed=())
    log["monitor_before"] = mon = _monitor(m)
    if mon["alarm"] != 0 or mon["status"] != SERVO_OFF:
        raise Refused(f"drive must be servo-off without alarm: {mon}")
    try:
        m.disable()
        log["written"] = m.write_raw("01-11", 0, "ram")
        hb = m.heartbeat
        controller.nmt_reset_communication(m.node, confirm=True)
        try:
            log["boot_up"] = m.wait_heartbeat(3.0, after_seq=hb.seq if hb else 0).state
        except Exception as exc:
            log["boot_up"] = f"{type(exc).__name__}: {exc}"
        time.sleep(0.5)
        log["ram_after"] = m.read_raw("01-11", "ram")
        log["monitor_after"] = mon = _monitor(m)
        log["reset_comm_applies_01_11"] = mon["status"] == 0
    finally:
        log["reset_node"] = _reset_node(m, controller)
        time.sleep(0.5)
        log["restored"] = {t: m.read_raw("01-11", t) for t in ("ram", "eep")}
    if log["restored"] != {"ram": 6, "eep": 6}:
        raise RuntimeError(f"01-11 not back to 6 after reset node: {log['restored']}")


MD_MOVE = 20000  # Multi-Drive position counts; 20000 per motor turn if they match 6064h (bench 2026-10-05), ~1/9 output turn
MD_MAX_RPM = 430  # motor side, = 5 rad/s on the output shaft at ratio ~9 (medium, operator 2026-10-06)


def _md_pos(m, md):
    """Position from the echo of a NULL (3046h:16h high word, 17h low word)."""
    tp = m.tpdo(md.rpdo)
    md.null()
    echo = md.wait_echo(0.5, after_seq=tp.seq if tp else 0)
    raw = ((echo.values[(0x3046, 0x16)] & 0xFFFF) << 16) | (echo.values[(0x3046, 0x17)] & 0xFFFF)
    return raw - (1 << 32) if raw & 0x80000000 else raw


def _md_watch(m, md, out, seconds):
    """Poll Data01/Data05 every 0.1 s until the motor has stopped (3 polls at 0 rpm) or `seconds` pass.
    Above MD_MAX_RPM: ISTOP, FREE and raise."""
    still, t0 = 0, time.monotonic()
    while time.monotonic() - t0 < seconds:
        mon = _monitor(m)
        out.append([round(time.monotonic() - t0, 2), mon["status"], mon["speed_rpm"]])
        if abs(mon["speed_rpm"]) > MD_MAX_RPM:
            md.istop()
            md.free()
            raise RuntimeError(f"speed {mon['speed_rpm']} r/min above {MD_MAX_RPM}: ISTOP and FREE sent")
        still = still + 1 if mon["speed_rpm"] == 0 else 0
        if still >= 3 and time.monotonic() - t0 > 0.5:
            return
        time.sleep(0.1)


@step(
    "md-position",
    "D4 (needs RAM 01-11 = 2; motor turns): SVON, CS 0, CMR +20000, CMA 0, JG +60 then IMR +20000, with a "
    "430 r/min speed guard; then SVOFF, SVON, BRAKE, ALM-RST (no alarm); FREE at the end.",
)
def s_md_position(m, log, args):
    _require_mode(m, log, (2,), "Multi-Drive position commands need 2")
    md = m.multidrive()
    md.set_speed_limit(JOG_RPM)
    md.prepare()
    log["moves"] = moves = {}
    stopped = False
    try:
        _md_servo_on(m, md, log, args.controller)
        log["pos_start"] = _md_pos(m, md)
        md.set_position(0, confirm=True)  # CS
        time.sleep(0.2)
        log["pos_after_cs"] = _md_pos(m, md)
        for label, action in (
            ("cmr", lambda: md.move_relative(MD_MOVE, confirm=True)),
            ("cma", lambda: md.move_absolute(0, confirm=True)),
        ):
            action()
            moves[label] = {"trace": []}
            _md_watch(m, md, moves[label]["trace"], 5.0)
            moves[label]["pos"] = _md_pos(m, md)
        md.jog(JOG_RPM, confirm=True)
        time.sleep(0.6)
        md.interrupt_move(MD_MOVE, confirm=True)  # IMR: stop after this distance from here
        moves["imr"] = {"trace": []}
        _md_watch(m, md, moves["imr"]["trace"], 5.0)
        moves["imr"]["pos"] = _md_pos(m, md)
        md.svoff()
        time.sleep(0.3)
        log["after_svoff"] = _monitor(m)
        md.svon(confirm=True)
        time.sleep(0.3)
        log["after_svon_again"] = _monitor(m)
        md.brake()
        time.sleep(0.3)
        log["after_brake"] = _monitor(m)
        md.alarm_reset(confirm=True)
        time.sleep(0.3)
        log["after_alm_rst"] = _monitor(m)
    finally:
        stopped = _md_free_until_stopped(m, md, log)
    if not stopped:
        raise RuntimeError(f"drive not stopped: {log['stops']}")


NET_IO_FREE_BIT = 1 << 2  # X2; 09-03 = 5 (FREE) on the bench drive. X0/X1 (FWD/REV) are never set.


@step(
    "md-netio",
    "D5 (needs RAM 01-11 = 2): SVON, Net IO X2 (FREE, 09-03 = 5) by SDO write_net_io, SVON, X2 again by the "
    "Multi-Drive NET-IO command; each must read Data01 4. X0/X1 (FWD/REV) are never set.",
)
def s_md_netio(m, log, args):
    _require_mode(m, log, (2,), "Multi-Drive needs 2")
    log["x_functions"] = functions = {f"09-{i:02d}": m.read_raw(f"09-{i:02d}", "ram") for i in range(1, 17)}
    if functions["09-03"] != 5 or functions["09-16"] != 0:
        raise Refused(f"X2 is not FREE with active-high logic: {functions}")
    md = m.multidrive()
    md.set_speed_limit(JOG_RPM)
    md.prepare()
    stopped = False
    try:
        _md_servo_on(m, md, log, args.controller)
        m.write_net_io(NET_IO_FREE_BIT, confirm=True)
        time.sleep(0.3)
        log["after_sdo_net_io"] = _monitor(m)
        m.write_net_io(0, confirm=True)
        md.svon(confirm=True)
        time.sleep(0.3)
        log["after_svon_again"] = _monitor(m)
        md.net_io(NET_IO_FREE_BIT, confirm=True)
        time.sleep(0.3)
        log["after_md_net_io"] = _monitor(m)
        md.net_io(0, confirm=True)
    finally:
        try:
            m.write_net_io(0, confirm=True)
        except Exception as exc:
            log["net_io_clear_error"] = f"{type(exc).__name__}: {exc}"
        stopped = _md_free_until_stopped(m, md, log)
    if not stopped:
        raise RuntimeError(f"drive not stopped: {log['stops']}")


LITE_DUTY = 50  # 5.0 % PWM duty (Lite JG in Duty mode, 0.1 % units)


@step(
    "md-lite-duty",
    "D6 (needs RAM 01-11 = 1; motor turns): Multi-Drive Lite on RPDO4: SVON, JG duty 5 % then -5 % for 1 s "
    "each with speed readings (430 r/min guard), JG 0, FREE.",
)
def s_md_lite_duty(m, log, args):
    _require_mode(m, log, (1,), "Lite duty JG needs 1 (Duty mode)")
    log["01-12_before"] = original_12 = m.read_raw("01-12", "ram")
    stopped = False
    try:
        if original_12 != 4:  # §15.2: Lite needs position control or 01-12 = 4 (Multi-Drive Lite)
            m.write_raw("01-12", 4, "ram")
            m.configure(confirm=True)
            time.sleep(0.5)
        lite = m.multidrive_lite()
        lite.set_speed_limit(LITE_DUTY)
        log["rpdo"] = lite.prepare()
        log["speeds"] = speeds = []
        args.controller.nmt_start(m.node, confirm=True)
        lite.svon(confirm=True)
        time.sleep(0.3)
        log["after_svon"] = mon = _monitor(m)
        if mon["alarm"]:
            raise Refused(f"alarm after SVON: {mon}")
        for duty in (LITE_DUTY, -LITE_DUTY):
            lite.jog(duty, confirm=True)
            _md_watch_for(m, lite, speeds, duty, 1.0)
        lite.jog(0, confirm=True)
        time.sleep(0.5)
        log["after_jog_0"] = _monitor(m)
    finally:
        if "rpdo" in log:
            stopped = _md_free_until_stopped(m, lite, log, idle=(0, 4, 6))
        else:
            stopped = True  # nothing was sent over RPDO
        if original_12 != 4:
            try:
                m.write_raw("01-12", original_12, "ram")
                m.configure(confirm=True)
                log["01-12_restored"] = {t: m.read_raw("01-12", t) for t in ("ram", "eep")}
            except Exception as exc:
                log["01-12_restore_error"] = f"{type(exc).__name__}: {exc}"
                print(f"WARNING: RAM 01-12 not restored ({exc}); run reset-node.")
    if not stopped:
        raise RuntimeError(f"drive not stopped: {log['stops']}")


def _md_watch_for(m, md, out, label, seconds):
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        mon = _monitor(m)
        out.append([label, round(time.monotonic() - t0, 2), mon["status"], mon["speed_rpm"]])
        if abs(mon["speed_rpm"]) > MD_MAX_RPM:
            md.istop()
            md.free()
            raise RuntimeError(f"speed {mon['speed_rpm']} r/min above {MD_MAX_RPM}: ISTOP and FREE sent")
        time.sleep(0.1)


CIA_TURN = 180000  # inc: one output turn at 20000 inc per motor turn and ratio ~9
CIA_VEL = 60000  # inc/s: 3 motor turns/s, ~2.1 rad/s on the output shaft (within medium)
CIA_TORQUE = 100  # per mille: 1.5 A at the 15 A base, ~3.5 Nm at 2.36 Nm/A (medium 5 Nm): 0.75 A at the 15 A base, 0.26 A at 5.2 A
CIA_MAX_RPM = 430  # motor side guard: 5 rad/s on the output shaft at ratio ~9


def _cia_guard(m, c, out, seconds, until=None):
    """Poll state, 6064h, 606Ch and Data05 every 0.1 s for `seconds` (or until `until()` is true);
    above CIA_MAX_RPM: quick stop and raise."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        mon = _monitor(m)
        row = [round(time.monotonic() - t0, 2), c.state(), c.position(), c.velocity(), mon["speed_rpm"]]
        out.append(row)
        if abs(mon["speed_rpm"]) > CIA_MAX_RPM:
            c.quick_stop()
            raise RuntimeError(f"speed {mon['speed_rpm']} r/min above {CIA_MAX_RPM}: quick stop sent")
        if until is not None and until():
            return
        time.sleep(min(0.1, max(0.0, seconds - (time.monotonic() - t0))))


@contextmanager
def _cia_disabled_after(c, log):
    try:
        yield
    except Exception as exc:
        log["step_error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        c.disable_voltage()
        time.sleep(0.2)
        log["state_after"] = state = c.state()
        if state != "switch_on_disabled":
            print(f"WARNING: CiA 402 state {state} after disable voltage. Cut power if the motor holds.")
            raise RuntimeError(f"not switch_on_disabled after disable voltage: {state}")


def _cia_prepare(m, log):
    _require_mode(m, log, (5,), "CiA 402 needs 5")
    c = m.cia402()
    c.prepare()
    c.set_velocity_limit(CIA_VEL)
    return c


@step(
    "cia402-pp",
    "E2 (needs RAM 01-11 = 5; motor turns one output turn and back): PP move_to +180000 inc at 60000 inc/s, "
    "back; a second move halted after 0.3 s, then quick stop (605Ah = 2), fault reset; disable voltage.",
)
def s_cia402_pp(m, log, args):
    c = _cia_prepare(m, log)
    log["trace"] = trace = {}
    with _cia_disabled_after(c, log):
        c.set_mode(cia402.PROFILE_POSITION, confirm=True)
        c.enable_operation(confirm=True)
        c.set_profile(velocity=CIA_VEL, acceleration=200000, deceleration=200000, confirm=True)
        log["pos_start"] = p0 = c.position()
        for label, target in (("out", p0 + CIA_TURN), ("back", p0)):
            c.move_to(target, confirm=True)
            trace[label] = []
            _cia_guard(m, c, trace[label], 8.0, until=c.target_reached)
            log[f"pos_{label}"] = c.position()
        c.move_to(p0 + CIA_TURN, confirm=True)
        time.sleep(0.3)
        c.halt()
        trace["halt"] = []
        _cia_guard(m, c, trace["halt"], 1.0)
        c.quick_stop()
        trace["quick_stop"] = []
        _cia_guard(m, c, trace["quick_stop"], 1.0)
        log["state_after_quick_stop"] = c.state()
        c.fault_reset()  # no fault: records that it is harmless
        log["state_after_fault_reset"] = c.state()


HOMING_METHODS = (37, 33, 34)  # 37: no motion; 33/34: Z pulse only (§17.6.5.8), no switch wiring needed
HOMING_SPEED = 10000  # inc/s for 33/34: 0.5 motor rev/s at 20000 inc/rev
HOMING_TIMEOUT = 5.0  # s: not attained by then -> quick stop
HOMING_TRAVEL = (
    30000  # inc: 1.5 motor revs; a Z pulse comes once per rev, so more travel means something is wrong
)


@step(
    "cia402-homing",
    "E3 (needs RAM 01-11 = 5): homing --method 37 (default; current position becomes home, no motion), or 33/34 "
    "(Z pulse only, negative/positive, §17.6.5.8; the motor turns up to about one motor rev at 10000 inc/s, "
    "quick stop after 5 s or 30000 inc of travel). Records 60E3h, 60FDh, 6099h, 6064h; disable voltage.",
)
def s_cia402_homing(m, log, args):
    method = args.method
    if method not in HOMING_METHODS:
        raise SystemExit(f"--method must be one of {HOMING_METHODS} (others need limit or home switches)")
    log["method"] = method
    c = _cia_prepare(m, log)
    n = c.read_object(0x60E3, 0)
    log["supported_60E3h"] = [c.read_object(0x60E3, i) for i in range(1, n + 1)]
    if method not in log["supported_60E3h"]:
        raise SystemExit(f"method {method} is not in 60E3h {log['supported_60E3h']}")
    log["digital_inputs_60FDh"] = c.read_object(0x60FD)
    log["homing_speeds_before"] = [c.read_object(0x6099, 1), c.read_object(0x6099, 2)]
    log["home_offset_607Ch"] = c.read_object(0x607C)
    if method == 37:
        if max(log["homing_speeds_before"]) > CIA_VEL:
            c.set_velocity_limit(max(log["homing_speeds_before"]))  # method 37 does not move
            log["note"] = "6099h above 60000 inc/s; cap raised for method 37 only (no motion)"
    else:
        c.set_velocity_limit(HOMING_SPEED)
        c.set_homing_speeds(HOMING_SPEED, HOMING_SPEED, confirm=True)
        log["homing_speeds"] = [c.read_object(0x6099, 1), c.read_object(0x6099, 2)]
    timeout = 2.0 if method == 37 else HOMING_TIMEOUT
    with _cia_disabled_after(c, log):
        c.set_mode(cia402.HOMING, confirm=True)
        c.enable_operation(confirm=True)
        log["pos_before"] = p0 = c.position()
        c.start_homing(method, confirm=True)
        trace = log["trace"] = []

        def done():
            # Position first, status second: the drive sets "attained" when it sees the Z pulse and counts from
            # the home a moment later (bench 2026-11-16), so a position in the new count always comes with
            # that bit. Comparing such a position with p0 sent a quick stop after a good method 33 run that
            # started at 179964.
            pos = c.position()
            status = c.homing_status()
            if status in ("attained", "attained_target_not_reached"):
                return status == "attained"
            if abs(pos - p0) > HOMING_TRAVEL:
                c.quick_stop()
                raise RuntimeError(f"travel above {HOMING_TRAVEL} inc without a home: quick stop sent")
            return status in ("error_moving", "error_stopped")

        _cia_guard(m, c, trace, timeout, until=done)
        log["homing_status"] = status = c.homing_status()
        log["pos_after"] = c.position()
        if status != "attained":
            c.quick_stop()
            log["note"] = f"not attained within {timeout} s ({status}): quick stop sent"


@step(
    "cia402-pt",
    "E4 (needs RAM 01-11 = 5; motor turns): PT torque +100 then -100 per mille for 0.6 s each, 0 between, "
    "with speed readings (430 r/min guard); disable voltage.",
)
def s_cia402_pt(m, log, args):
    c = _cia_prepare(m, log)
    log["trace"] = trace = {}
    try:
        log["max_motor_speed_6080h"] = m._sdo.read_u32(0x6080, 0)
    except Exception as exc:
        log["max_motor_speed_6080h"] = f"{type(exc).__name__}: {exc}"
    with _cia_disabled_after(c, log):
        c.set_mode(cia402.PROFILE_TORQUE, confirm=True)
        c.enable_operation(confirm=True)
        for label, torque in (("plus", CIA_TORQUE), ("zero1", 0), ("minus", -CIA_TORQUE), ("zero2", 0)):
            c.set_torque(torque, confirm=True)
            trace[label] = []
            _cia_guard(
                m, c, trace[label], 0.6
            )  # 6087h torque slope 1000 per mille/s: 100 is reached at 0.1 s


@step(
    "cia402-cyclic",
    "E5 (needs RAM 01-11 = 5; motor turns slowly): CSV 60FFh = 20000 inc/s for 1 s without SYNC, then with "
    "SYNC every 10 ms; CSP 607Ah = 6064h + 20000 with SYNC; CST 6071h = 30 per mille 0.3 s; disable voltage "
    "after each.",
)
def s_cia402_cyclic(m, log, args):
    c = _cia_prepare(m, log)
    controller = args.controller
    log["trace"] = trace = {}

    def run_sync(label, seconds):
        trace[label] = []
        t0 = time.monotonic()
        while time.monotonic() - t0 < seconds:
            controller.send_sync(confirm=True)
            time.sleep(0.01)
            if len(trace[label]) < (time.monotonic() - t0) / 0.2:
                _cia_guard(m, c, trace[label], 0.0)  # no-op guard for 0 s keeps the shape; record below
                mon = _monitor(m)
                trace[label].append(
                    [round(time.monotonic() - t0, 2), c.state(), c.position(), mon["speed_rpm"]]
                )
                if abs(mon["speed_rpm"]) > CIA_MAX_RPM:
                    c.quick_stop()
                    raise RuntimeError(f"speed {mon['speed_rpm']} above {CIA_MAX_RPM}: quick stop sent")

    for mode, label in ((cia402.CSV, "csv"), (cia402.CSP, "csp"), (cia402.CST, "cst")):
        sub = log[label] = {}
        with _cia_disabled_after(c, sub):
            c.set_mode(mode, confirm=True)
            c.enable_operation(confirm=True)  # zeroes 60FFh/6071h, sets 607Ah = 6064h
            if mode == cia402.CSV:
                c._check_velocity(20000)
                c._write(0x60FF, 0, 20000, "CSV target velocity 20000", motion=True)
                trace["csv_no_sync"] = []
                _cia_guard(m, c, trace["csv_no_sync"], 1.0)
                run_sync("csv_sync", 1.0)
                c._write(0x60FF, 0, 0, "CSV target velocity 0", motion=True)
            elif mode == cia402.CSP:  # no trajectory in the drive (§17.4.7): ramp 600 inc per 10 ms SYNC
                target = c.position()
                trace["csp_ramp"] = ramp = []
                for _ in range(34):
                    target += 600  # CIA_VEL x 10 ms
                    c._write(0x607A, 0, target, "CSP target ramp", motion=True)
                    controller.send_sync(confirm=True)
                    sw = c.statusword()
                    ramp.append([target, sw])
                    if sw & (1 << 13):
                        raise RuntimeError(f"CSP following error (statusword {sw:#06x})")
                    time.sleep(0.01)
                run_sync("csp_sync", 0.5)
            else:
                c._write(0x6071, 0, 30, "CST target torque 30", motion=True)
                run_sync("cst_sync", 0.3)
                c._write(0x6071, 0, 0, "CST target torque 0", motion=True)


PROBE_OBJECTS = (0x6072, 0x6073, 0x6075, 0x6076, 0x6080, 0x6087, 0x60C8, 0x60C9, 0x60CA, 0x60E0, 0x60E1)
PROBE_SAMPLE = (
    0x6041,
    0x6064,
    0x606C,
    0x6071,
    0x6074,
    0x6077,
    0x6078,
    0x60CC,
)  # one row per pass, in this order
PROBE_MAX_VEL = (
    100000  # inc/s on 606Ch: 5 motor turns/s, about 33 r/min on the output shaft; above it the hold ends
)
PROBE_VLIMIT = 60000  # inc/s written to 60C9h (and its negative to 60C8h) in the velocity-limit variants
BASIC_JOINT = (
    -1
)  # 6060h of v8 §17.12 Basic Joint Control: torque = 6071h + 60B2h + Kp x position error + Ks x
# velocity error, then the Digital Duty limit (RAM 03-05). The probe needs Kp = Ks = 0 (RAM 07-21/22): torque only.
PROBE_VARIANTS = (  # (label, mode, SYNC every pass, velocity limits written first)
    ("bjc", BASIC_JOINT, False, False),
    ("bjc_sync", BASIC_JOINT, True, False),
    ("cst", cia402.CST, False, False),
    ("cst_sync", cia402.CST, True, False),
    ("pt", cia402.PROFILE_TORQUE, False, False),
    ("pt_sync", cia402.PROFILE_TORQUE, True, False),
    ("cst_vlimit", cia402.CST, False, True),
    ("pt_vlimit", cia402.PROFILE_TORQUE, False, True),
    ("cst_vlimit_sync", cia402.CST, True, True),
)


def _probe_hold(c, controller, rows, seconds, sync) -> bool:
    """Sample PROBE_SAMPLE for `seconds`; True as soon as |606Ch| is above PROBE_MAX_VEL."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        if sync:
            controller.send_sync(confirm=True)
        row = [round(time.monotonic() - t0, 3), *(c.read_object(index) for index in PROBE_SAMPLE)]
        rows.append(row)
        if abs(row[3]) > PROBE_MAX_VEL:
            return True
    return False


def _probe_variant(m, c, controller, sub, mode, torque, sync, vlimit) -> bool:
    """One attempt: (velocity limits,) mode, enable, torque for 1.5 s, zero, disable voltage. True when the
    drive produced torque: the current followed the target or the shaft moved."""

    def send(value):  # set_torque() knows PT and CST only; the cap was checked by the step
        if mode == BASIC_JOINT:
            c._write(0x6071, 0, value, f"target torque {value}", motion=True)
        else:
            c.set_torque(value, confirm=True)

    with _cia_disabled_after(c, sub):
        if vlimit:
            c._write(0x60C9, 0, PROBE_VLIMIT, f"high velocity limit {PROBE_VLIMIT}")
            c._write(0x60C8, 0, -PROBE_VLIMIT, f"low velocity limit {-PROBE_VLIMIT}")
        if mode == BASIC_JOINT:
            sub["kp_ks_duty"] = gains = [m.read_raw(pid, "ram") for pid in ("07-21", "07-22", "03-05")]
            if gains[0] or gains[1]:
                raise RuntimeError(
                    f"RAM 07-21/07-22 = {gains[:2]}: the probe sends torque only, both must be 0"
                )
            c._write(0x6060, 0, BASIC_JOINT, "modes of operation = -1")
            sub["mode_display"] = shown = c.mode_display()
            if shown != BASIC_JOINT:
                raise RuntimeError(f"6061h = {shown} after 6060h = -1: the drive did not take the mode")
            for index, value in ((0x6071, 0), (0x60B2, 0), (0x60FF, 0), (0x607A, c.position())):
                c._write(index, 0, value, f"{index:04X}h = {value} before enable operation")
        else:
            c.set_mode(mode, confirm=True)
        c.enable_operation(confirm=True)
        sub["idle"] = []
        _probe_hold(c, controller, sub["idle"], 0.3, sync)
        start = c.position()
        send(torque)
        sub["hold"] = rows = []
        sub["above_speed_guard"] = fast = _probe_hold(c, controller, rows, 1.5, sync)
        send(0)
        if fast:
            c.quick_stop()
        sub["after"] = []
        _probe_hold(c, controller, sub["after"], 0.5, False)
        sub["summary"] = summary = {
            "statusword": sorted({f"{r[1]:04X}h" for r in rows}),
            "target_readback_6071h": sorted({r[4] for r in rows}),
            "demand_6074h": [min(r[5] for r in rows), max(r[5] for r in rows)],
            "torque_6077h": [min(r[6] for r in rows), max(r[6] for r in rows)],
            "current_6078h": [min(r[7] for r in rows), max(r[7] for r in rows)],
            "limit_status_60CCh": sorted({f"{r[8]:04X}h" for r in rows}),
            "moved_inc": sub["after"][-1][2] - start,
            "max_velocity_606Ch": max(abs(r[3]) for r in rows),
        }
        worked = (
            fast or abs(summary["moved_inc"]) > 2000 or max(map(abs, summary["current_6078h"])) >= torque // 2
        )
        summary["torque_produced"] = worked
        return worked


@step(
    "cia402-torque-probe",
    "E6 (needs RAM 01-11 = 5; the motor MAY SPIN UP, unloaded shaft only): finds what makes PT/CST produce "
    "torque. Up to 9 attempts of 1.5 s each with --torque per mille (default 300): Basic Joint Control (6060h "
    "= -1, v8 17.12, Kp = Ks = 0) without and with SYNC, CST, CST with SYNC, PT, PT with SYNC, then CST/PT "
    "with 60C9h/60C8h = +/-60000 inc/s. Each samples 6041h 6064h 606Ch 6071h 6074h "
    "6077h 6078h 60CCh, zeroes the torque, disables voltage. Stops at the first attempt that produces torque "
    "(or above 100000 inc/s: quick stop). 60C8h/60C9h are written back at the end.",
)
def s_cia402_torque_probe(m, log, args):
    c = _cia_prepare(m, log)
    torque = args.torque
    limit = c.torque_limit()
    if limit is None or not 0 < torque <= limit:
        raise RuntimeError(f"--torque {torque} must be 1..{limit} per mille (the model's peak current cap)")
    log["torque_per_mille"] = torque
    log["objects_before"] = before = {f"{index:04X}h": c.read_object(index) for index in PROBE_OBJECTS}
    print("before:", before)
    log["variants"] = variants = {}
    try:
        for label, mode, sync, vlimit in PROBE_VARIANTS:
            sub = variants[label] = {}
            try:
                worked = _probe_variant(m, c, args.controller, sub, mode, torque, sync, vlimit)
            except Exception as exc:  # an abort on 60C9h, a refused mode: record it, try the next variant
                sub["error"] = f"{type(exc).__name__}: {exc}"
                worked = False
            print(f"{label}: {sub.get('summary') or sub.get('error')}")
            if sub.get("state_after") != "switch_on_disabled":
                raise RuntimeError(f"{label}: not switch_on_disabled afterwards; stopping the probe")
            if worked:
                log["found"] = label
                break
        else:
            log["found"] = None
    finally:
        log["restore"] = restore = {}
        for index in (0x60C8, 0x60C9):
            try:
                c._write(index, 0, before[f"{index:04X}h"], f"restore {index:04X}h")
                restore[f"{index:04X}h"] = c.read_object(index)
            except Exception as exc:
                restore[f"{index:04X}h"] = f"{type(exc).__name__}: {exc}"
    print("found:", log["found"], "| restored:", restore)


# RAM 07-22 values tried in this order, weakest first. Bench 2026-11-12 (PJI106): 1000 and 300 made the
# velocity loop oscillate at +/-600 per mille of current as soon as operation was enabled, target torque 0.
BJC_KS = (3, 10, 30, 100)
BJC_DUTY = 50  # RAM 03-05 (0.1 %) for the duty-limit attempt: 5 %
# per mille on 6078h: --torque 100 needs about 30; more means the gain drives the current (oscillation). The
# 2026-11-12 oscillation stayed near 600, under the old guard of 1500, and ran until Ctrl-C.
BJC_MAX_CURRENT = 300


def _bjc_hold(c, rows, seconds) -> str | None:
    """Sample 6064h, 6077h, 6078h for `seconds`; "speed" when the speed worked out from 6064h is above
    PROBE_MAX_VEL (606Ch lags by about 0.1 s on the PJI106: bench 2026-11-12), "current" when 6078h is above
    BJC_MAX_CURRENT, None when the time ran out."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        row = [round(time.monotonic() - t0, 3), c.position(), c.read_object(0x6077), c.read_object(0x6078)]
        if rows and row[0] > rows[-1][0]:
            row.append(round((row[1] - rows[-1][1]) / (row[0] - rows[-1][0])))
        else:
            row.append(0)
        rows.append(row)
        if abs(row[3]) > BJC_MAX_CURRENT:
            return "current"
        if abs(row[4]) > PROBE_MAX_VEL:
            return "speed"
    return None


def _bjc_run(m, c, sub, torque, ks, duty) -> str | None:
    """Basic Joint Control with Kp = 0: set Ks (and the duty limit), enable, 0.5 s with no torque, torque for
    1.5 s, zero for 0.7 s, disable voltage. Returns what ended it early: "current" (the gain oscillates; this
    ends the idle time too, before any torque) or "speed"."""
    with _cia_disabled_after(c, sub):
        m.write_raw("07-21", 0, "ram")
        sub["ks_07_22"] = m.write_raw("07-22", ks, "ram")
        if duty is not None:
            sub["duty_03_05"] = m.write_raw("03-05", duty, "ram")
        c._write(0x6060, 0, BASIC_JOINT, "modes of operation = -1")
        if c.mode_display() != BASIC_JOINT:
            raise RuntimeError("6061h is not -1 after 6060h = -1")
        for index, value in ((0x6071, 0), (0x60B2, 0), (0x60FF, 0), (0x607A, c.position())):
            c._write(index, 0, value, f"{index:04X}h = {value} before enable operation")
        c.enable_operation(confirm=True, allow_gains=True)
        sub["idle"] = []
        sub["ended_by"] = ended = _bjc_hold(c, sub["idle"], 0.5)
        if ended:  # oscillating with no torque asked: disable voltage now (the context manager)
            return ended
        c._write(0x6071, 0, torque, f"target torque {torque}", motion=True)
        sub["hold"] = rows = []
        sub["ended_by"] = ended = _bjc_hold(c, rows, 1.5)
        c._write(0x6071, 0, 0, "target torque 0", motion=True)
        if ended:
            c.quick_stop()
        sub["after"] = []
        _bjc_hold(c, sub["after"], 0.7)
        tail = [r for r in rows if r[0] >= rows[-1][0] - 0.3]
        sub["summary"] = {
            "idle_drift_inc": sub["idle"][-1][1] - sub["idle"][0][1],
            "moved_inc": rows[-1][1] - rows[0][1],
            "speed_last_0p3s": round((tail[-1][1] - tail[0][1]) / max(tail[-1][0] - tail[0][0], 1e-3)),
            "max_speed": max(abs(r[4]) for r in rows),
            "current_mean_6078h": round(sum(r[3] for r in rows) / len(rows), 1),
            "torque_mean_6077h": round(sum(r[2] for r in rows) / len(rows), 1),
            "speed_0p5s_after_zero": sub["after"][-1][4],
        }
        return ended


@step(
    "cia402-bjc-damping",
    "E7 (needs RAM 01-11 = 5; the motor TURNS, unloaded shaft only): how fast Basic Joint Control (6060h = "
    "-1) turns the free motor with --torque (default 300, use 100) and a velocity gain. RAM 07-22 (Ks) = "
    "3, 10, 30, 100 in that order (weakest first) with 60FFh = 0, 1.5 s each; then Ks = 0 with RAM 03-05 (duty "
    "limit) = 50. A hold ends above 100000 inc/s or 300 per mille of current; a current trip means the gain "
    "oscillates, and the stronger gains are then skipped. Writes 07-21, 07-22 and 03-05 back.",
)
def s_cia402_bjc_damping(m, log, args):
    c = _cia_prepare(m, log)
    torque = args.torque
    limit = c.torque_limit(cia402.BASIC_JOINT)
    if limit is None or not 0 < torque <= limit:
        raise RuntimeError(
            f"--torque {torque} must be 1..{limit} (0.1 % of rated torque, the peak torque cap)"
        )
    log["torque_per_mille"] = torque
    log["ram_before"] = before = {pid: m.read_raw(pid, "ram") for pid in ("07-21", "07-22", "03-05")}
    print("before:", before)
    log["runs"] = runs = {}
    try:
        for label, ks, duty in [(f"ks{k}", k, None) for k in BJC_KS] + [(f"duty{BJC_DUTY}", 0, BJC_DUTY)]:
            if duty is None and "stopped_at" in log:  # a stronger gain would only oscillate harder
                runs[label] = {"skipped": f"after {log['stopped_at']}"}
                continue
            sub = runs[label] = {}
            try:
                ended = _bjc_run(m, c, sub, torque, ks, duty)
            except Exception as exc:
                sub["error"] = f"{type(exc).__name__}: {exc}"
                ended = "current"  # unknown outcome: do not go on to a stronger gain
            print(f"{label}: {sub.get('summary') or sub.get('error') or sub.get('ended_by')}")
            if sub.get("state_after") != "switch_on_disabled":
                raise RuntimeError(f"{label}: not switch_on_disabled afterwards; stopping")
            if duty is None and ended == "current":
                log["stopped_at"] = label  # the remaining gains are skipped; the duty attempt still runs
            if duty is not None:  # the duty limit goes back before anything else runs
                m.write_raw("03-05", before["03-05"], "ram")
    finally:
        log["restore"] = restore = {}
        for pid, value in before.items():
            try:
                restore[pid] = m.write_raw(pid, value, "ram")
            except Exception as exc:
                restore[pid] = f"{type(exc).__name__}: {exc}"
    print("restored:", restore)


@step(
    "pdo-write",
    "C3: NMT pre-op, map TPDO2 = 3046h:05h (speed) with transmission type 1 (every SYNC), NMT start, 5 SYNC, "
    "count TPDO2; Configure and read the mapping again; NMT reset node and read it again; restore if kept.",
)
def s_pdo_write(m, log, args):
    from dexmart import pdo

    controller = args.controller
    log["original"] = original = m.read_pdo("tpdo", 2)
    try:
        controller.nmt_pre_operational(m.node, confirm=True)
        time.sleep(0.2)
        m.set_pdo_mapping("tpdo", 2, [pdo.MapEntry(0x3046, 5, 16)], confirm=True)
        m.set_tpdo_timing(2, 1, confirm=True)
        log["written"] = m.read_pdo("tpdo", 2)
        controller.nmt_start(m.node, confirm=True)
        time.sleep(0.2)
        first = m.tpdo(2)
        for _ in range(5):
            controller.send_sync(confirm=True)
            time.sleep(0.05)
        last = m.tpdo(2)
        log["tpdo2_after_5_sync"] = (last.seq - (first.seq if first else 0)) if last else 0
        log["tpdo2_last"] = last
        m.configure(confirm=True)
        time.sleep(0.3)
        log["after_configure"] = m.read_pdo("tpdo", 2)
        log["reset_node"] = _reset_node(m, controller)
        time.sleep(0.5)
        log["after_reset"] = after = m.read_pdo("tpdo", 2)
        log["kept_after_reset"] = after.mapping == log["written"].mapping
    finally:
        current = m.read_pdo("tpdo", 2)
        if current.mapping != original.mapping or current.transmission_type != original.transmission_type:
            controller.nmt_pre_operational(m.node, confirm=True)
            time.sleep(0.2)
            m.set_pdo_mapping("tpdo", 2, list(original.mapping.entries), confirm=True)
            m.set_tpdo_timing(2, original.transmission_type, confirm=True)
            controller.nmt_start(m.node, confirm=True)
            m.configure(confirm=True)
            time.sleep(0.3)
            _reset_node(m, controller)
            time.sleep(0.5)
            log["restored"] = restored = m.read_pdo("tpdo", 2)
            if (
                restored.mapping != original.mapping
                or restored.transmission_type != original.transmission_type
            ):
                raise RuntimeError(f"TPDO2 not restored after reset: {restored} (original {original})")


@step(
    "maintenance",
    "B18: read and clear the alarm, com-error and 1003h histories (copies kept in this log); write_many of "
    "RAM parameters with their current values (snapshot restore path); MIT temperature bytes vs monitor.",
)
def s_maintenance(m, log, args):
    m.prepare()
    log["before"] = {
        "alarm_history": m.read_alarm_history(),
        "com_error_history": m.read_com_error_history(),
        "error_history": m.read_error_history(),
    }
    m.clear_alarm_history(confirm=True)
    m.clear_com_error_history(confirm=True)
    m.clear_error_history(confirm=True)
    time.sleep(0.3)
    log["after"] = {
        "alarm_history": m.read_alarm_history(),
        "com_error_history": m.read_com_error_history(),
        "error_history": m.read_error_history(),
    }
    snapshot = m.read_all("ram").values
    wanted = ("03-01", "03-02", "03-03", "03-04", "03-05", "05-01", "05-02", "05-03", "06-27", "09-25")
    same = {pid: snapshot[pid] for pid in wanted if pid in snapshot}
    log["write_many"] = same
    m.write_many(same, "ram")
    after = m.read_all("ram").values
    log["write_many_unchanged"] = all(after[pid] == value for pid, value in same.items())
    m.prepare()
    seq = m.state.seq if m.state else 0
    m.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)  # disabled, zero gain: the reply carries the temperature bytes
    log["mit_temps"] = _feedback(m, seq, 0.3)
    m.disable()
    log["monitor"] = {k: v.value for k, v in m.read_monitor().items()}


@step("comm-timeout", "B7 (retired): refuses; use timeout-chain or timeout-poll.")
def s_comm_timeout(m, log, args):
    # Its SDO polls reset the 05-23 timer, so it could never trip (timeout-poll, bench 2026-10-05).
    raise Refused(
        "comm-timeout is retired: SDO polling resets the CAN timeout; run timeout-chain or timeout-poll"
    )


def _health(m):
    """Zero-gain MIT frame while disabled (the drive answers it, bench 2026-10-05) for the feedback error code,
    then FD, then the monitor's motor status and alarm word. Data02 has no comm-timeout code; only 0xD names it."""
    m.prepare()
    seq = m.state.seq if m.state else 0
    m.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)  # kp = kd = tau = 0: no torque whatever the position
    fb = _feedback(m, seq, 0.3)
    m.disable()
    mon = m.read_monitor()
    return {"error_code": fb.get("error_code"), "status": mon["Data01"].value, "alarm": mon["Data02"].value}


def _clean(health):
    return health["error_code"] == 0 and health["alarm"] == 0


def _timeout_probe(m, out, silence, poll_sdo):
    """Fill `out` as it goes, so a failure keeps what was measured. Enable, one zero-gain MIT frame, then
    `silence` seconds without MIT (SDO monitor polls only if poll_sdo), read the monitor, one more zero-gain
    frame, disable, health check."""
    out["silence_s"] = silence
    watchdog = m.watchdog
    m.set_watchdog(None)  # this probe stops sending MIT on purpose; the drive's own timeout is under test
    try:
        _timeout_probe_body(m, out, silence, poll_sdo)
    finally:
        m.set_watchdog(watchdog)


def _timeout_probe_body(m, out, silence, poll_sdo):
    out["before"] = _health(m)
    if not _clean(out["before"]):
        raise Refused(f"drive reports an error before the probe: {out['before']}")
    emcy_seq = m.last_emcy.seq if m.last_emcy else 0
    last_mit = None
    seq0 = m.state.seq if m.state else 0  # _health left its own replies in m.state
    m.enable()
    try:
        out["after_enable"] = _feedback(m, seq0, 0.3)
        pos = out["after_enable"].get("pos", 0.0)  # kp = 0: the position never produces torque
        seq = m.state.seq if m.state else 0
        m.send_mit(pos, 0.0, 0.0, 0.0, 0.0)
        last_mit = time.monotonic()
        out["first_mit"] = _feedback(m, seq, 0.3)
        out["enabled_status"] = m.read_monitor()["Data01"].value  # SDO read, inside the silence window
        out["enabled_status_t"] = round(time.monotonic() - last_mit, 3)
        out["polls"] = polls = []
        while time.monotonic() - last_mit < silence:
            if poll_sdo:
                polls.append([round(time.monotonic() - last_mit, 3), m.read_monitor()["Data02"].value])
            time.sleep(0.05)
        mon = m.read_monitor()
        last = m.state
        out["end_of_silence"] = {
            "t": round(time.monotonic() - last_mit, 3),
            "status": mon["Data01"].value,
            "alarm": mon["Data02"].value,
            "last_feedback_t": round(last.received_at - last_mit, 3) if last else None,
            "last_feedback": asdict(last) if last else None,
        }
        seq = last.seq if last else 0
        m.send_mit(pos, 0.0, 0.0, 0.0, 0.0)
        out["feedback_after"] = fb = _feedback(m, seq, 0.3)
        if "received_at" in fb:
            fb["t"] = round(fb["received_at"] - last_mit, 3)
    finally:
        m.disable()
        out["emcy"] = [
            [
                round(e.received_at - last_mit, 3) if last_mit else None,
                f"{e.error_code:04X}h",
                e.m1_alarm,
                e.raw,
            ]
            for e in m.emcy_events
            if e.seq > emcy_seq
        ]
    out["after"] = _health(m)
    end = out["end_of_silence"]
    out["triggered"] = bool(
        out["emcy"]
        or end["alarm"]
        # Fault / Servo Off (ddi2 Data01) after an enabled status: left motor mode, maybe without an alarm.
        # Data01 while enabled in MIT mode is UNKNOWN, so a drive that reports 6 even then is not counted.
        or (end["status"] in (5, 6) and out["enabled_status"] not in (5, 6))
        or fb.get("error_code")
        or "no_feedback" in fb
        or not _clean(out["after"])
    )


def _reset_if_triggered(m, probe):
    if probe.get("triggered"):
        m.alarm_reset(confirm=True)
        time.sleep(0.2)
        probe["after_alarm_reset"] = _health(m)


@step(
    "timeout-chain",
    "B7b: RAM 05-23 (CAN timeout) = --timeout-ms; silence test without and with Configure, SDO-poll test, "
    "Alarm Reset after each trigger; restore RAM 05-23 (and Configure again if used), NMT reset node if the "
    "drive is left in alarm. EEP is not written.",
)
def s_timeout_chain(m, log, args):
    if not 1 <= args.timeout_ms <= 10000:
        raise Refused("--timeout-ms must be 1..10000 (05-23 unit ms; 0 turns the timeout off)")
    _require_ram_equals_eep(m, log, allowed=())
    silence = 3 * args.timeout_ms / 1000
    log["baseline"] = _health(m)
    if not _clean(log["baseline"]):
        raise Refused(f"drive reports an error before anything is written: {log['baseline']}")
    original = m.read_raw("05-23", "ram")
    log["original_ram"] = original
    configured = False
    try:
        log["written"] = m.write_raw("05-23", args.timeout_ms, "ram")
        log["ram_only"] = probe = {}
        _timeout_probe(m, probe, silence, poll_sdo=False)
        _reset_if_triggered(m, probe)
        if not probe["triggered"]:
            m.configure(confirm=True)
            configured = True
            time.sleep(min(0.5, args.timeout_ms / 2000))  # settle, but stay inside the new timeout
            log["after_configure_05_23"] = {t: m.read_raw("05-23", t) for t in ("ram", "eep")}
            log["after_configure"] = probe = {}
            _timeout_probe(m, probe, silence, poll_sdo=False)
            _reset_if_triggered(m, probe)
        if not probe["triggered"]:
            log["sdo_polling"] = "skipped: the timeout never fired"
        elif not _clean(probe["after_alarm_reset"]):
            log["sdo_polling"] = (
                "skipped: Alarm Reset did not clear the error, so the poll test would be confounded"
            )
        else:  # does SDO traffic alone keep the CAN timeout from firing?
            log["sdo_polling"] = probe = {}
            _timeout_probe(m, probe, silence, poll_sdo=True)
            _reset_if_triggered(m, probe)
    finally:
        _restore_timeout(m, log, original, configured, args.controller)
    _check_restored(log, original)


def _restore_timeout(m, log, original, configured, controller):
    """Restore RAM 05-23 (Configure again if it was used). Alarm Reset does not clear the timeout alarm
    (bench 2026-10-05), so reset the node if the drive is not clean afterwards. Never raises: it runs in a
    finally; the caller runs _check_restored after it."""
    restore = log["restore"] = {}
    for what, action in (
        ("disable", m.disable),
        ("ram", lambda: m.write_raw("05-23", original, "ram")),
        ("configure", lambda: (m.configure(confirm=True), "ok")[1] if configured else "not needed"),
        ("readback", lambda: {t: m.read_raw("05-23", t) for t in ("ram", "eep")}),
        ("health", lambda: _health(m)),
    ):
        try:
            restore[what] = action()
        except Exception as exc:  # recorded, never masks the step's own error
            restore[what] = f"{type(exc).__name__}: {exc}"
    health = restore["health"]
    if controller is not None and isinstance(health, dict) and not _clean(health):
        try:
            restore["reset_node_boot_up"] = _reset_node(m, controller)
            time.sleep(0.5)
            restore["health_after_reset"] = health = _health(m)
            restore["readback"] = {t: m.read_raw("05-23", t) for t in ("ram", "eep")}  # RAM reloaded from EEP
        except Exception as exc:
            restore["reset_node"] = f"{type(exc).__name__}: {exc}"
    if not isinstance(health, dict) or not _clean(health):
        print(f"WARNING: drive not clean after the step: {health}. Check the alarm before going on.")
    if restore["readback"] != {"ram": original, "eep": original}:
        print(
            f"WARNING: 05-23 not restored to {original}: {restore['readback']}. Fix it before anything else."
        )


def _check_restored(log, original):
    restore = log["restore"]
    if restore["readback"] != {"ram": original, "eep": original}:
        raise RuntimeError(f"05-23 not restored: {restore['readback']}")
    health = restore.get("health_after_reset", restore["health"])
    if not isinstance(health, dict) or not _clean(health) or health["status"] != SERVO_OFF:
        raise RuntimeError(f"drive left in alarm or not servo-off after the step: {health}")


@step(
    "timeout-poll",
    "B7c: RAM 05-23 = --timeout-ms + Configure; enable, one zero-gain MIT, SDO monitor polls only for 3x timeout. "
    "If that does not trip, a passive silence as positive control. Restore 05-23 + Configure; NMT reset node "
    "if the drive is left in alarm. EEP is not written.",
)
def s_timeout_poll(m, log, args):
    if not 1 <= args.timeout_ms <= 10000:
        raise Refused("--timeout-ms must be 1..10000 (05-23 unit ms; 0 turns the timeout off)")
    _require_ram_equals_eep(m, log, allowed=())
    silence = 3 * args.timeout_ms / 1000
    log["baseline"] = _health(m)
    if not _clean(log["baseline"]):
        raise Refused(f"drive reports an error before anything is written: {log['baseline']}")
    original = m.read_raw("05-23", "ram")
    log["original_ram"] = original
    configured = False
    try:
        log["written"] = m.write_raw("05-23", args.timeout_ms, "ram")
        m.configure(confirm=True)  # Apply C: RAM alone does not take effect (bench 2026-10-05)
        configured = True
        time.sleep(min(0.5, args.timeout_ms / 2000))  # settle, but stay inside the new timeout
        log["after_configure_05_23"] = {t: m.read_raw("05-23", t) for t in ("ram", "eep")}
        log["sdo_polling"] = probe = {}
        _timeout_probe(m, probe, silence, poll_sdo=True)
        if not probe["triggered"]:  # SDO kept it alive, or the timeout is not active: tell them apart
            log["passive_control"] = probe = {}
            _timeout_probe(m, probe, silence, poll_sdo=False)
    finally:
        _restore_timeout(m, log, original, configured, args.controller)
    _check_restored(log, original)


@step(
    "ram-write",
    "B8: write RAM 09-17 (dynamic page select) to another value, read back, then restore the original. "
    "07-23 is fixed 0..0 on OMS2 V0100 (bench 2026-10-05).",
)
def s_ram_write(m, log, args):
    original = m.read_raw("09-17", "ram")
    log["original"] = original
    log["written"] = m.write_raw("09-17", 1 if original != 1 else 0, "ram")
    log["readback"] = m.read_raw("09-17", "ram")
    log["eep_unchanged"] = m.read_raw("09-17", "eep")
    log["restored"] = m.write_raw("09-17", original, "ram")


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
    m.alarm_reset(confirm=True)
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
    "preop-mit",
    "B16b: 1017h = 100 ms; NMT pre-op (refused unless the heartbeat shows 7F); zero-gain MIT while disabled, "
    "enable, zero-gain MIT at the current position, disable; Data01 after each; return to the starting NMT "
    "state; restore 1017h.",
)
def s_preop_mit(m, log, args):
    controller = args.controller
    original_hb = m.read_heartbeat_time()
    log["heartbeat_time_before"] = original_hb
    m.set_heartbeat_time(100, confirm=True)  # 1017h is 0 on the bench drive: heartbeats show the NMT state
    start_state = None
    try:
        first = m.wait_heartbeat(1.0)
        start_state = first.state
        log["state_start"] = first.name
        seq_hb = first.seq
        controller.nmt_pre_operational(m.node, confirm=True)
        time.sleep(0.25)  # let a heartbeat sent before the command go by
        hb = m.wait_heartbeat(1.0, after_seq=seq_hb)
        hb = m.wait_heartbeat(1.0, after_seq=hb.seq)
        log["state_after_pre_op"] = hb.name
        if hb.state != 0x7F:
            raise Refused(f"drive reports {hb.name} after NMT pre-operational; the test would mean nothing")
        log["limits"] = m.prepare()  # the NMT command cleared them; SDO works in pre-operational
        pos = 0.0
        for name, action, status in (
            ("disabled_mit", lambda: m.send_mit(pos, 0.0, 0.0, 0.0, 0.0), False),  # kp = kd = tau = 0
            ("enable", m.enable, True),
            ("enabled_mit", lambda: m.send_mit(pos, 0.0, 0.0, 0.0, 0.0), True),
            ("disable", m.disable, True),
        ):
            seq = m.state.seq if m.state else 0
            action()
            log[name] = fb = _feedback(m, seq, 0.3)
            if "pos" in fb and name in ("disabled_mit", "enable") and pos == 0.0:
                pos = fb["pos"]  # later frames at the current position, as in enable-zero
            if status:  # Data01: 7 enabled, 6 disabled (timeout-poll, bench 2026-10-05)
                log[name + "_status"] = m.read_monitor()["Data01"].value
        log["alarm"] = m.read_monitor()["Data02"].value
        _verify_stopped(m, log)
    finally:
        restore = log["restore"] = {}
        start_command = {
            0x05: controller.nmt_start,
            0x7F: controller.nmt_pre_operational,
            0x04: controller.nmt_stop,
        }.get(start_state)  # None: no heartbeat seen, so no NMT command was sent either
        for what, action in (
            ("disable", m.disable),
            ("nmt_back_to_start", lambda: start_command and start_command(m.node, confirm=True)),
            ("heartbeat_time", lambda: m.set_heartbeat_time(original_hb, confirm=True)),
        ):
            try:
                action()
                restore[what] = "ok"
            except Exception as exc:  # recorded, never masks the step's own error
                restore[what] = f"{type(exc).__name__}: {exc}"
        if any(v != "ok" for v in restore.values()):
            print(f"WARNING: restore incomplete: {restore}")


@step(
    "reset-node", "B17: NMT reset node (drive restarts, torque released), wait for the boot-up message (00h)."
)
def s_reset_node(m, log, args):
    seen = _reset_node(m, args.controller)
    log["heartbeats_after_reset"] = seen
    log["boot_up_seen"] = any(state == 0x00 for state, _ in seen)
    if not log["boot_up_seen"]:
        raise RuntimeError("no boot-up message (00h) within 5 s after NMT reset node")


def _reset_node(m, controller):
    """NMT reset node, then collect heartbeats for up to 5 s or until the boot-up message (00h)."""
    before = m.heartbeat
    seq = before.seq if before else 0
    controller.nmt_reset_node(m.node, confirm=True)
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
    return seen


@step(
    "mode-set",
    "C/D/E prep: FD, RAM 01-11 = --mode (0 Speed, 1 Duty, 2 Position, 5 CiA402, 6 MIT) and Configure; EEP is not "
    "written. NMT reset node (step reset-node) reloads the EEP mode.",
)
def s_mode_set(m, log, args):
    if args.mode not in (0, 1, 2, 5, 6):
        raise Refused("--mode must be 0, 1, 2, 5 or 6")
    _require_ram_equals_eep(m, log, allowed=("01-11",))  # 01-11 may already differ from an earlier mode-set
    log["before"] = before = {t: m.read_raw("01-11", t) for t in ("ram", "eep")}
    if before["eep"] != 6:
        raise Refused(f"EEP 01-11 = {before['eep']}, not 6: reset-node would not bring MIT back")
    log["monitor_before"] = mon = _monitor(m)
    if mon["alarm"] != 0 or mon["status"] not in (4, 6):  # 4 Freeing, 6 Servo Off
        raise Refused(f"drive must be servo-off without alarm before a mode change: {mon}")
    m.disable()
    log["written"] = m.write_raw("01-11", args.mode, "ram")
    m.configure(confirm=True)  # Apply C: RAM alone does not take effect (05-23, bench 2026-10-05)
    time.sleep(0.5)
    log["after"] = after = {t: m.read_raw("01-11", t) for t in ("ram", "eep")}
    log["monitor_after"] = mon = _monitor(m)
    if after["eep"] != before["eep"]:
        print(
            f"WARNING: EEP 01-11 changed to {after['eep']}. reset-node will NOT restore MIT; write EEP 01-11 = 6."
        )
        raise RuntimeError(f"EEP 01-11 changed: {after}")
    if after["ram"] != args.mode or mon["alarm"] != 0:
        print(f"WARNING: 01-11 {after}, monitor {mon}. Run reset-node to reload MIT from EEP.")
        raise RuntimeError(f"mode-set did not end clean: 01-11 {after}, monitor {mon}")
    expected = EFFECTIVE_STATUS.get(args.mode, (4, SERVO_OFF))  # bench: 0 -> 0, 1 -> 0, 2 -> 7, 5 -> 6
    if mon["status"] not in expected:
        print(f"WARNING: Data01 = {mon['status']} after Configure, expected {expected}. Run reset-node.")
        raise RuntimeError(f"mode {args.mode} not shown in effect: monitor {mon}")
    if mon["status"] not in (4, SERVO_OFF):
        print(
            f"NOTE: Data01 = {mon['status']} (bench value for mode {args.mode}); whether it holds torque is UNKNOWN. "
            "Send Multi-Drive FREE (multidrive-jog ends with it) or run reset-node before leaving the bench."
        )


def _monitor(m):
    """Data01 status, Data02 alarm, Data04 target and Data05 current speed (RPM, signed) from the OMS2 ddi2."""
    mon = m.read_monitor()  # read_items already applies the ddi2 Signed type
    return {
        "status": mon["Data01"].value,
        "alarm": mon["Data02"].value,
        "target_rpm": mon["Data04"].value,
        "speed_rpm": mon["Data05"].value,
    }


# Data01 once RAM 01-11 had taken effect through Configure (bench 2026-10-05, rounds 2-3): mode 0 reads 0,
# mode 2 reads 7 (4 after FREE). MIT and CiA 402 at rest read 6, so a RAM value that never took effect is
# refused. Mode 1 was not observed: refused. Not covered: RAM 2 without Configure while MIT is enabled (7).
EFFECTIVE_STATUS = {0: (0,), 1: (0,), 2: (4, 7), 5: (6,)}  # bench 2026-10-05/06; mode 1 read 0 on 2026-10-06


def _require_mode(m, log, modes, why):
    """RAM 01-11 must be one of `modes` and Data01 must show that it is in effect."""
    mode = log["control_mode"] = m.read_raw("01-11", "ram")
    if mode not in modes:
        raise Refused(f"01-11 = {mode}: {why}")
    log["monitor_before"] = mon = _monitor(m)
    if mon["alarm"] != 0 or mon["status"] not in EFFECTIVE_STATUS.get(mode, ()):
        raise Refused(
            f"Data01 = {mon['status']}, alarm {mon['alarm']}: 01-11 = {mode} not shown in effect "
            "(RAM 01-11 needs Configure: run mode-set)"
        )


def _tpdo_count(m, number, seconds):
    """TPDO frames that arrive in `seconds` without sending anything (mode 0 may run TPDO1 on its event timer)."""
    first = m.tpdo(number)
    seq0 = first.seq if first else 0
    time.sleep(seconds)
    last = m.tpdo(number)
    return (last.seq - seq0) if last else 0


@step(
    "pdo-echo",
    "C (needs RAM 01-11 = 0/1/2): read RPDO1/TPDO1, NMT start, count TPDO1 for 0.3 s with nothing sent, "
    "Multi-Drive NULL, record TPDO1. The drive stays operational (it boots operational).",
)
def s_pdo_echo(m, log, args):
    from dexmart.multidrive import MULTI_DRIVE_MAPPING

    controller = args.controller
    _require_mode(m, log, (0, 1, 2), "the MultiCMD PDO mapping applies to modes 0/1/2 only (§16)")
    log["rpdo1"] = m.read_pdo("rpdo", 1)
    log["tpdo1"] = m.read_pdo("tpdo", 1)
    if log["rpdo1"].mapping != MULTI_DRIVE_MAPPING:
        raise Refused("RPDO1 is not the §16.1 Multi-Drive mapping; value 99 could land in another object")
    controller.nmt_start(m.node, confirm=True)
    log["tpdo1_frames_in_0_3s_idle"] = idle = _tpdo_count(m, 1, 0.3)
    before = m.tpdo(1)
    m.send_rpdo(1, [99, 0, 0], confirm=True)  # NULL: no action, asks for the echo (§15.1)
    log["echo"] = m.wait_tpdo(1, 1.0, after_seq=before.seq if before else 0)
    if idle:
        log["note"] = "TPDO1 runs periodically: this frame cannot be told apart from an echo"


JOG_RPM = 60


@step(
    "multidrive-jog",
    "D (needs RAM 01-11 = 2; motor turns): NMT start, NULL, FREE (needs Data01 4), SVON (needs Data01 7), "
    "JG +60 then -60 r/min 1 s each with speed readings, ISTOP, FREE until servo-off. The drive stays "
    "operational.",
)
def s_multidrive_jog(m, log, args):
    controller = args.controller
    # §15.1 conditions say position mode; mode 0 echoed JG but did not turn (bench 2026-10-05)
    _require_mode(m, log, (2,), "Multi-Drive JG on an encoder motor needs 2 (§10.3, §15.1)")
    md = m.multidrive()
    md.set_speed_limit(JOG_RPM)  # the step's own fixed speed
    log["rpdo"] = md.prepare()
    log["echoes"] = echoes = []
    log["speeds"] = speeds = []
    controller.nmt_start(m.node, confirm=True)
    log["tpdo_frames_in_0_3s_idle"] = _tpdo_count(m, md.rpdo, 0.3)

    def run(label, action):
        tp = m.tpdo(md.rpdo)
        action()
        try:
            echoes.append([label, _plain(md.wait_echo(0.5, after_seq=tp.seq if tp else 0))])
        except Exception as exc:
            echoes.append([label, f"{type(exc).__name__}: {exc}"])
            raise

    try:
        run("null", lambda: md.null())
        # Mode 2 already reads 7 after Configure, so free first (bench: Data01 4) to see SVON change it to 7.
        run("free_before_svon", lambda: md.free())
        time.sleep(0.3)
        log["before_svon"] = mon = _monitor(m)
        if mon["alarm"] != 0 or mon["status"] != 4:
            raise Refused(f"FREE did not read 4 (Freeing), no SVON sent: {mon}")
        run("svon", lambda: md.svon(confirm=True))
        time.sleep(0.3)
        log["after_svon"] = mon = _monitor(m)
        if mon["alarm"] != 0 or mon["status"] != 7:  # servo on in mode 2 reads 7 (bench 2026-10-05)
            raise Refused(f"SVON did not take effect (Data01 4 -> 7), no jog sent: {mon}")
        for rpm in (JOG_RPM, -JOG_RPM):
            run(f"jog{rpm:+d}", lambda rpm=rpm: md.jog(rpm, confirm=True))
            for _ in range(2):
                time.sleep(0.5)
                speeds.append([rpm, _monitor(m)])
        run("istop", lambda: md.istop())
    finally:
        stops = log["stops"] = []
        for attempt in range(3):
            try:
                md.free()
                time.sleep(0.3)
                mon = _monitor(m)
            except Exception as exc:  # recorded, never masks the step's own error
                stops.append([attempt, f"{type(exc).__name__}: {exc}"])
                continue
            stops.append([attempt, mon])
            if mon["status"] in (4, 6):
                break
            try:
                md.svoff()
            except Exception as exc:
                stops.append([attempt, f"svoff {type(exc).__name__}: {exc}"])
        else:
            try:
                stops.append(["final", _monitor(m)])  # the last SVOFF is checked too
            except Exception as exc:
                stops.append(["final", f"{type(exc).__name__}: {exc}"])
            last = stops[-1][1]
            if not (isinstance(last, dict) and last["status"] in (4, 6)):
                print(
                    f"WARNING: drive not servo-off after FREE/SVOFF: {stops}. Cut power if the motor holds."
                )
                log["not_servo_off"] = True
    if log.get("not_servo_off"):
        raise RuntimeError("drive not servo-off after FREE/SVOFF")


@step(
    "cia402-velocity",
    "E (needs RAM 01-11 = 5; motor turns): PV mode, refuse unless 6061h = 3 and 60FFh = 0, enable, +v then -v "
    "for 1 s each (--velocity, capped by --max-velocity, drive units) with 6064h and RPM readings, 0, disable "
    "voltage.",
)
def s_cia402_velocity(m, log, args):
    if args.velocity is None or args.max_velocity is None:
        raise Refused(
            "pass --velocity and --max-velocity explicitly: drive units (inc/s on the bench PJI106, ~333 per rpm)"
        )
    if abs(args.velocity) > args.max_velocity:
        raise Refused(f"|--velocity| {abs(args.velocity)} exceeds --max-velocity {args.max_velocity}")
    c = m.cia402()
    c.set_velocity_limit(args.max_velocity)
    log["state_before"] = c.prepare()
    log["factors"] = c.read_factors()
    c.set_mode(3, confirm=True)
    log["mode_display"] = c.read_object(0x6061)
    log["target_velocity_before"] = c.read_object(0x60FF)
    log["accel_decel"] = [c.read_object(0x6083), c.read_object(0x6084)]
    if log["mode_display"] != 3 or log["target_velocity_before"] != 0:
        raise Refused(f"6061h = {log['mode_display']}, 60FFh = {log['target_velocity_before']}; need 3 and 0")
    log["samples"] = samples = []
    stop_error = None
    try:
        c.enable_operation(confirm=True)
        for v in (args.velocity, -args.velocity, 0):
            t0, p0 = time.monotonic(), c.position()
            c.set_velocity(v, confirm=True)
            time.sleep(1.0 if v else 0.3)
            p1, t1 = c.position(), time.monotonic()
            samples.append(
                {
                    "v": v,
                    "pos_before": p0,
                    "pos_after": p1,
                    "dt_s": round(t1 - t0, 3),
                    "606Ch": c.velocity(),
                    "monitor": _monitor(m),
                    "state": c.state(),
                }
            )
    finally:
        try:
            c.disable_voltage()
        except Exception as exc:  # recorded, never masks the step's own error
            stop_error = exc
            log["disable_voltage"] = f"{type(exc).__name__}: {exc}"
            print(f"WARNING: disable voltage failed: {exc}. Cut power if the motor holds.")
        try:
            log["state_after"] = c.state()
        except Exception as exc:  # recorded, never masks the step's own error
            log["state_after"] = f"{type(exc).__name__}: {exc}"
    if stop_error is not None:  # the steps passed but the drive may still be energized
        raise RuntimeError("disable voltage failed after the velocity steps") from stop_error
    if log["state_after"] != "switch_on_disabled" or c.enabled:  # bench: switch_on_disabled both times
        print(f"WARNING: {log['state_after']} after disable voltage. Cut power if the motor holds.")
        raise RuntimeError(f"drive not switch_on_disabled after disable voltage: {log['state_after']}")


def _cia_health(m, c):
    """6041h state and the monitor's status and alarm word (SDO only: MIT frames need 01-11 = 0)."""
    mon = _monitor(m)
    return {
        "state": c.state(),
        "status": mon["status"],
        "alarm": mon["alarm"],
    }


def _cia_turning(c, seconds=0.1):
    """inc moved over `seconds`, from two 6064h reads."""
    start = c.position()
    time.sleep(seconds)
    return c.position() - start


@step(
    "cia402-comm-timeout",
    "E7 (needs RAM 01-11 = 5; motor turns slowly, no load): does the drive's CAN timeout (05-23) act in CiA 402? "
    "RAM 05-23 = --timeout-ms + Configure, PV at --velocity (capped by --max-velocity, inc/s) with SDO polls "
    "for 2x timeout, then 3x timeout with no frame sent at all. Records EMCY, 6041h, the alarm and "
    "whether the motor still turns. Disable voltage, restore 05-23 + Configure; NMT reset node if the drive is "
    "left in alarm. EEP is not written.",
)
def s_cia402_comm_timeout(m, log, args):
    if not 1 <= args.timeout_ms <= 10000:
        raise Refused("--timeout-ms must be 1..10000 (05-23 unit ms; 0 turns the timeout off)")
    if args.velocity is None or args.max_velocity is None:
        raise Refused(
            "pass --velocity and --max-velocity explicitly (inc/s; 2000 turned a PJI106 on the bench)"
        )
    if not 0 < abs(args.velocity) <= args.max_velocity:
        raise Refused(f"|--velocity| {abs(args.velocity)} must be 1..--max-velocity {args.max_velocity}")
    _require_mode(m, log, (5,), "CiA 402 needs 5")
    # RAM 01-11 = 5 over another EEP mode is the usual bench state: _require_mode saw it in effect, and
    # Configure copies neither way (bench 2026-10-05: RAM 500 / EEP 0 stayed after Configure)
    _require_ram_equals_eep(m, log, allowed=("01-11",))
    timeout = args.timeout_ms / 1000
    c = m.cia402()
    c.set_velocity_limit(args.max_velocity)
    original = log["original_ram"] = m.read_raw("05-23", "ram")
    configured = False
    try:
        log["written"] = m.write_raw("05-23", args.timeout_ms, "ram")
        m.configure(confirm=True)  # Apply C: RAM alone does not take effect (bench 2026-10-05)
        configured = True
        time.sleep(min(0.5, timeout / 2))  # settle, but stay inside the new timeout
        log["after_configure_05_23"] = {t: m.read_raw("05-23", t) for t in ("ram", "eep")}
        log["state_before"] = c.prepare()
        c.set_mode(3, confirm=True)
        log["baseline"] = _cia_health(m, c)
        emcy_seq = m.last_emcy.seq if m.last_emcy else 0
        c.enable_operation(confirm=True)
        c.set_velocity(args.velocity, confirm=True)
        log["polled"] = polled = []  # SDO traffic only: does it keep the timeout from firing?
        t0 = time.monotonic()
        while time.monotonic() - t0 < max(0.5, 2 * timeout):
            polled.append([round(time.monotonic() - t0, 3), c.position(), c.statusword()])
            time.sleep(0.05)
        log["after_polling"] = _cia_health(m, c)
        log["turning_after_polling"] = _cia_turning(c)
        log["silence_s"] = 3 * timeout
        time.sleep(3 * timeout)  # nothing is sent: the SDK has no background frame in CiA 402
        log["turning_after_silence"] = _cia_turning(c)
        log["after_silence"] = _cia_health(m, c)
        log["emcy"] = [[f"{e.error_code:04X}h", e.m1_alarm, e.raw] for e in m.emcy_events if e.seq > emcy_seq]
        stopped = abs(log["turning_after_silence"]) < abs(log["turning_after_polling"]) / 4
        log["triggered"] = bool(
            log["emcy"]
            or log["after_silence"]["alarm"]
            or log["after_silence"]["state"] in ("fault", "fault_reaction_active")
            or (log["turning_after_polling"] and stopped)
        )
    finally:
        _restore_cia_timeout(m, c, log, original, configured, args.controller)
    restore = log["restore"]
    if restore["readback"] != {"ram": original, "eep": original}:
        raise RuntimeError(f"05-23 not restored: {restore['readback']}")
    health = restore.get("health_after_reset", restore["health"])
    restore["mode_after"] = mode = m.read_raw("01-11", "ram")  # a reset node reloads the EEP mode
    if not _cia_clean(health, mode):
        raise RuntimeError(f"drive left in alarm or not switch_on_disabled after the step: {health}")
    print(
        f"05-23 in CiA 402: {'TRIPPED' if log['triggered'] else 'did not trip'} "
        f"(turning {log['turning_after_polling']} -> {log['turning_after_silence']} inc per 0.1 s)"
    )


def _cia_clean(health, mode) -> bool:
    """No alarm, and switch_on_disabled while RAM 01-11 is still 5. After a reset node on a drive whose EEP mode
    is not 5, 6041h reads 0000h (bench 2026-11-16, EEP 01-11 = 1): only the alarm word counts then."""
    return (
        isinstance(health, dict)
        and not health["alarm"]
        and (mode != 5 or health["state"] == "switch_on_disabled")
    )


def _restore_cia_timeout(m, c, log, original, configured, controller):
    """Disable voltage, restore RAM 05-23 (Configure again if it was used), then reset the node if an alarm
    stays (Alarm Reset does not clear the timeout alarm, bench 2026-10-05). Never raises: it runs in a finally."""
    restore = log["restore"] = {}
    for what, action in (
        ("disable_voltage", lambda: (c.disable_voltage(), "ok")[1]),
        ("ram", lambda: m.write_raw("05-23", original, "ram")),
        ("configure", lambda: (m.configure(confirm=True), "ok")[1] if configured else "not needed"),
        ("readback", lambda: {t: m.read_raw("05-23", t) for t in ("ram", "eep")}),
        ("health", lambda: _cia_health(m, c)),
    ):
        try:
            restore[what] = action()
        except Exception as exc:  # recorded, never masks the step's own error
            restore[what] = f"{type(exc).__name__}: {exc}"
    health = restore["health"]
    if restore["disable_voltage"] != "ok":
        print(f"WARNING: disable voltage failed: {restore['disable_voltage']}. Cut power if the motor holds.")
    if controller is not None and (not isinstance(health, dict) or health["alarm"]):
        try:
            restore["reset_node_boot_up"] = _reset_node(m, controller)
            time.sleep(0.5)
            restore["health_after_reset"] = health = _cia_health(m, c)
            restore["readback"] = {t: m.read_raw("05-23", t) for t in ("ram", "eep")}  # RAM reloaded from EEP
        except Exception as exc:
            restore["reset_node"] = f"{type(exc).__name__}: {exc}"
    if not isinstance(health, dict) or health["alarm"]:
        print(f"WARNING: drive not clean after the step: {health}. Check the alarm before going on.")
    if restore["readback"] != {"ram": original, "eep": original}:
        print(
            f"WARNING: 05-23 not restored to {original}: {restore['readback']}. Fix it before anything else."
        )


MULTI_STEP = "multi-mit-move"


def _parse_nodes(text: str) -> list[int]:
    """'5,6' -> [5, 6]: two or more distinct node ids in 1..127, in the order given."""
    nodes = []
    for part in text.split(","):
        node = int(part.strip())  # ValueError on text
        if not 1 <= node <= 127 or node in nodes:
            raise ValueError(f"node ids must be distinct and in 1..127: {part.strip()!r}")
        nodes.append(node)
    if len(nodes) < 2:
        raise ValueError("give two or more node ids, e.g. 5,6")
    return nodes


def _disable_all(motors, log) -> bool:
    """Disable every motor, even after an earlier failure; one that raises does not stop the others. Then each
    must read Servo Off (as _verify_stopped does for one motor). Returns True when anything failed."""
    log["disable_errors"], log["verify_errors"], log["status_after_disable"] = {}, {}, {}
    for node, mo in motors.items():
        try:
            mo.disable()
        except Exception as exc:
            log["disable_errors"][node] = f"{type(exc).__name__}: {exc}"
            print(f"WARNING: node {node} disable failed: {exc}. Cut power if the motor holds.")
    for node, mo in motors.items():
        check = {}
        try:
            _verify_stopped(mo, check)
        except Exception as exc:
            log["verify_errors"][node] = f"{type(exc).__name__}: {exc}"
        if "status_after_disable" in check:
            log["status_after_disable"][node] = check["status_after_disable"]
    return bool(log["disable_errors"] or log["verify_errors"])


def _multi_track(controller, motors, samples, missed, label, seconds, rate, targets):
    """mit-move's _track for several motors: one send_mit_many and one wait_states per cycle. A node without
    feedback in time is counted in `missed` and ends the step with RuntimeError (the caller disables every motor)."""
    period = 1.0 / rate
    seq = {node: mo.state.seq if mo.state else 0 for node, mo in motors.items()}
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        controller.send_mit_many({n: (targets[n], 0.0, MOVE_KP, MOVE_KD, 0.0) for n in motors})
        if controller.last_mit_errors:  # a motor that did not get its command must not move unnoticed
            raise RuntimeError(f"MIT command not sent during {label}: {controller.last_mit_errors}")
        states = controller.wait_states(max(0.2, period * 2), after=seq)
        for node, state in states.items():
            if state is None:
                missed[node] += 1
                raise RuntimeError(f"node {node}: no MIT feedback during {label}")
            seq[node] = state.seq
            samples[node].append(
                [
                    label,
                    round(time.monotonic() - t0, 4),
                    round(state.pos, 5),
                    round(state.vel, 4),
                    round(state.tau, 4),
                    state.error_code,
                ]
            )
            if state.error_code:
                raise RuntimeError(
                    f"node {node}: MIT feedback error {state.error_code:#x} ({state.error_name}) during {label}"
                )
        time.sleep(max(0.0, period - 0.001))


@step(
    MULTI_STEP,
    "(motors turn) enable every node in --nodes, then the mit-move steps (+0.5 rad, back, -0.5 rad, back; "
    "kp 20, kd 1, 1.5 s each, 200 Hz) on all of them at once, then disable all.",
)
def s_multi_mit_move(m, log, args):
    motors = {args.node: m}
    for node in args.nodes_list[1:]:
        motors[node] = args.controller.add_motor(node, args.motor_model, watchdog=args.watchdog)
    samples = {node: [] for node in motors}
    missed = {node: 0 for node in motors}
    log["samples"], log["missed_feedback"], log["summary"] = samples, missed, {n: {} for n in motors}
    log["mit_errors"] = {}
    try:
        limits = {node: mo.prepare() for node, mo in motors.items()}
        for mo in motors.values():
            mo.enable()
        starts = log["start_pos"] = {node: _current_state(mo).pos for node, mo in motors.items()}
        for node, p0 in starts.items():
            if abs(p0) + MOVE_RAD > limits[node].p_max - 0.5:
                raise Refused(
                    f"node {node}: position {p0:.3f} rad too close to the MIT range +/-{limits[node].p_max}"
                )
        for label, delta in (("plus", MOVE_RAD), ("back1", 0.0), ("minus", -MOVE_RAD), ("back2", 0.0)):
            targets = {node: p0 + delta for node, p0 in starts.items()}
            _multi_track(args.controller, motors, samples, missed, label, 1.5, 200, targets)
            for node in motors:
                summary = log["summary"][node]
                summary[label] = _summary(samples[node], label, targets[node])
    except Exception as exc:
        log["step_error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        failed = _disable_all(motors, log)
        log["mit_errors"] = {str(n): str(e) for n, e in args.controller.last_mit_errors.items()}
        if failed and "step_error" not in log:  # the steps passed but a motor may still be energized
            raise RuntimeError(
                f"disable failed for {sorted(motors)}: {log['disable_errors']} {log['verify_errors']}"
            )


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
    ap.add_argument(
        "--channel",
        default="can0",
        help="SocketCAN interface (default can0)",
    )
    ap.add_argument("--node", type=int, default=6)
    ap.add_argument("--model", default="PJI106")
    ap.add_argument("--kp", type=float, default=5.0)
    ap.add_argument("--kd", type=float, default=0.5)
    ap.add_argument("--rate", type=float, default=100.0)
    ap.add_argument("--seconds", type=float, default=2.0)
    ap.add_argument(
        "--watchdog",
        type=float,
        default=1.0,
        help="s without MIT before the SDK sends FD (steps pace slowly)",
    )
    ap.add_argument("--mode", type=int, default=None, help="mode-set only: RAM 01-11 value")
    ap.add_argument("--method", type=int, default=37, help="cia402-homing only: 37, 33 or 34")
    ap.add_argument("--timeout-ms", type=int, default=500, help="timeout-chain only: RAM 05-23 value (ms)")
    ap.add_argument(
        "--trip-watchdog",
        type=float,
        default=0.1,
        help="watchdog-trip only: watchdog under test (the SDK default); the mock rehearsal uses 0.5",
    )
    ap.add_argument(
        "--velocity", type=int, default=None, help="cia402-velocity only: PV target in drive units"
    )
    ap.add_argument(
        "--max-velocity",
        type=int,
        default=None,
        help="cia402-velocity only, required: cap for |--velocity| in drive units (no default)",
    )
    ap.add_argument(
        "--torque", type=int, default=300, help="cia402-torque-probe only: target torque in per mille"
    )
    ap.add_argument(
        "--nodes",
        default=None,
        help="multi-mit-move only, required: comma list of 2 or more node ids, e.g. 5,6 (the first id is the "
        "main motor of the other steps)",
    )
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "bench_evidence")
    ap.add_argument("--mock", action="store_true", help="rehearse against the in-process mock drive")
    ap.add_argument("--yes", action="store_true", help="skip the YES prompt; only with --mock")
    args = ap.parse_args(argv)
    if args.yes and not args.mock:
        ap.error("--yes is accepted only with --mock: on hardware every step asks for YES")
    fn, summary = STEPS[args.step]
    args.nodes_list = [args.node]
    if args.step == MULTI_STEP:
        if not args.nodes:
            ap.error(f"{MULTI_STEP} needs --nodes, e.g. --nodes 5,6")
        try:
            args.nodes_list = _parse_nodes(args.nodes)
        except ValueError as exc:
            ap.error(f"--nodes: {exc}")
        args.node = args.nodes_list[0]

    print(f"step {args.step}: {summary}")
    print(f"target: {'mock' if args.mock else args.channel} node {args.node} model {args.model}")
    if args.step == MULTI_STEP:
        print(
            f"nodes: {', '.join(map(str, args.nodes_list))}; node {args.node} is the main motor of this run "
            "(the first id of --nodes), the step adds the others with the same model and watchdog"
        )
        question = f'motors {args.nodes_list} unloaded and clear? type "YES" to send: '
    else:
        question = 'motor unloaded and clear? type "YES" to send: '
    if not args.yes and input(question).strip() != "YES":
        print("cancelled; nothing sent")
        return 2

    log: dict = {
        "step": args.step,
        "node": args.node,
        "nodes": args.nodes_list,
        "channel": "mock" if args.mock else args.channel,
        "started": datetime.now().isoformat(timespec="seconds"),
    }
    if args.step == MULTI_STEP:
        log["main_motor_note"] = f"node {args.node} = first id of --nodes; the others are added by the step"
    try:  # evidence is written also for Ctrl-C and failures before the step (connect, identity)
        if args.mock:
            from dexmart import MockDrive, ModelSpec

            drives = [MockDrive(n) for n in args.nodes_list]
            controller = Controller.mock(*drives)
            model = ModelSpec(
                name="MOCK",
                peak_torque_nm=10.0,
                rated_torque_nm=2.0,
                rated_current_a=5.2,
                peak_current_a=45.0,
                verified_firmware=(drives[0].strings[0x100A],),
            )
        else:
            controller = Controller.socketcan(args.channel)
            model = args.model
        with controller:  # close() sends FD before the error is recorded
            controller.access_level = ENGINEER_LEVEL
            m = controller.add_motor(args.node, model, watchdog=args.watchdog)
            args.controller = controller
            args.motor_model = model
            log["identity"] = asdict(m.identity)
            fn(m, log, args)
            log["result"] = "completed"
    except (Exception, KeyboardInterrupt) as exc:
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
