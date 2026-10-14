"""SOULDE USB2CAN rate check: can the adapter carry one command frame per motor per control cycle?

Measures frame loss and round-trip latency of the SOULDE adapter under a quadruped-like load (12 motors,
one frame each per cycle). READ-ONLY on the bus: the only payloads this script sends are SDO upload requests
for the mandatory CiA 301 objects in READ_OBJECTS (1000h:00, 1001h:00, 1018h:00, 1018h:01), to 0x600 + node
or 0x600 + absent. Every send goes through send_read(); nothing else in this file calls transport.send.

Each request is told apart by its object (index and sub are echoed in upload and abort replies), so a
reply is matched to its request by object, not by arrival order.

Phases: 0 preconditions (probe each object on the live node), 1 request/reply latency, 2 load (one live
node per cycle, the other frames to an absent node), for each rate.

Run only with the drive disabled and not controlled by another master: any SDO traffic resets the drive's
own CAN timeout (05-23). With 12 frames per cycle only one frame per cycle (the live one) is observed; the
other frames are not checked at all.

    env -u PYTHONPATH .venv/bin/python scripts/soulde_rate_check.py --selftest
    env -u PYTHONPATH .venv/bin/python scripts/soulde_rate_check.py --channel /dev/ttyACM0@1 --node 6 --out ev.json

--channel opens a serial port. Run it on the bench only as the operator; --selftest never opens a port.
"""

import argparse
import json
import math
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dexmart.frame import Frame  # noqa: E402
from dexmart.transport import soulde_serial as soulde  # noqa: E402

# The only objects this script ever requests: (index, sub), read by SDO upload.
READ_OBJECTS = ((0x1000, 0x00), (0x1001, 0x00), (0x1018, 0x00), (0x1018, 0x01))
# Value part the bench drive returned for 1000h:00 (0x00020192, little-endian bytes 92 01 02 00). Used by the
# selftest fake only; the real reply is the full frame 43 00 10 00 92 01 02 00.
REPLY_VALUE = bytes.fromhex("92010200")
REPLY_TIMEOUT = 0.05
PRECHECK_TIMEOUT = 0.2
DRAIN_SECONDS = 0.3
MAX_CONSECUTIVE_SEND_ERRORS = 10
MIN_GAP_RANGE = (0.0001, 0.01)
OBJECT_LIST = ", ".join(f"{i:04X}h:{s:02X}h" for i, s in READ_OBJECTS)
NOTES = [
    f"payload is SDO upload of READ_OBJECTS only: {OBJECT_LIST}",
    "RX load is one reply per cycle, not one feedback frame per motor",
    "frames to the absent node are not observed at all: nothing in this file checks their delivery",
    "only one frame per cycle is observed: with lost == 0 over n sampled frames the loss rate is bounded at roughly 3/n (95 %)",
    "latency is measured from before the send call, so it includes the pacing wait of that frame (up to _MIN_GAP)",
    "load latency also carries up to about one _MIN_GAP of stamp delay (RX is not read while a send paces); "
    "do not subtract phase 1 latency from load latency",
    "a load reply is matched by object: replies later than len(usable_tags) cycles match a newer request. A row "
    "with superseded_pending > 0 or unmatched_replies > 0 has unreliable lost, latency and per-position numbers",
]


class PreconditionError(Exception):
    """A device check failed; no load is sent."""

    def __init__(self, message: str, probes: list | None = None):
        super().__init__(message)
        self.probes = probes


def sdo_upload_payload(index: int, sub: int) -> bytes:
    """SDO initiate upload request, expedited: 40 | index lo | index hi | sub | 00 00 00 00."""
    return bytes([0x40, index & 0xFF, index >> 8, sub, 0, 0, 0, 0])


def send_read(transport, node: int, tag: int) -> None:
    """The only send in this file. `tag` indexes READ_OBJECTS; the payload is built from that entry only."""
    if not 0 <= tag < len(READ_OBJECTS):
        raise ValueError(f"tag {tag} is not an index into READ_OBJECTS")
    index, sub = READ_OBJECTS[tag]
    transport.send(Frame(0x600 + node, sdo_upload_payload(index, sub)))


def reply_object(frame: Frame) -> tuple[int, int] | None:
    """(index, sub) echoed in an upload or abort reply, or None when the frame is too short."""
    d = frame.data
    if len(d) < 4:
        return None
    return d[1] | (d[2] << 8), d[3]


def wait_reply(transport, node: int, tag: int, timeout: float):
    """(frame, arrival perf_counter, stale) for the reply from `node` to READ_OBJECTS[tag], or (None, None, stale).
    `stale` counts other frames from node that arrived meanwhile and were ignored."""
    want = READ_OBJECTS[tag]
    deadline = time.perf_counter() + timeout
    stale = 0
    while True:
        left = deadline - time.perf_counter()
        if left <= 0:
            return None, None, stale
        frame = transport.recv(left)
        if frame is None or frame.can_id != 0x580 + node:
            continue
        if reply_object(frame) == want:
            return frame, time.perf_counter(), stale
        stale += 1


def drain_stale(transport) -> int:
    """Read until 0.05 s of silence. Returns the number of frames dropped."""
    drained = 0
    for _ in range(1000):  # bounded: constant RX noise must not hang the run
        if transport.recv(0.05) is None:
            break
        drained += 1
    return drained


def check_preconditions(transport, node: int, absent: int) -> dict:
    drain_stale(transport)
    probes = []
    usable = []
    for tag, (index, sub) in enumerate(READ_OBJECTS):
        send_read(transport, node, tag)
        reply, _, _ = wait_reply(transport, node, tag, PRECHECK_TIMEOUT)
        probes.append(
            {"object": f"{index:04X}h:{sub:02X}h", "reply_hex": reply.data.hex() if reply else None}
        )
        if reply is not None:
            usable.append(tag)
    if len(usable) < 2:
        raise PreconditionError(
            f"node {node} answered {len(usable)} of {len(READ_OBJECTS)} objects (need 2): check the bus and the node id",
            probes,
        )
    for _ in range(3):
        send_read(transport, absent, 0)
        reply, _, _ = wait_reply(transport, absent, 0, PRECHECK_TIMEOUT)
        if reply is not None:
            raise PreconditionError(f"node {absent} answered ({reply.data.hex()}): pick another --absent")
    return {"probes": probes, "usable_tags": usable, "absent_requests": 3, "absent_replies": 0}


def latency_stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0, "min": None, "p50": None, "p95": None, "p99": None, "max": None}
    s = sorted(values)

    def at(p: float) -> float:  # nearest rank
        return round(s[max(0, math.ceil(p / 100 * len(s)) - 1)], 3)

    return {
        "n": len(s),
        "min": round(s[0], 3),
        "p50": at(50),
        "p95": at(95),
        "p99": at(99),
        "max": round(s[-1], 3),
    }


def measure_latency(transport, node: int, count: int, usable: list[int]) -> dict:
    values = []
    lost = send_errors = drained_after_timeout = stale_replies = 0
    for i in range(count):
        tag = usable[i % len(usable)]
        t0 = time.perf_counter()
        try:
            send_read(transport, node, tag)
        except OSError:
            send_errors += 1
            lost += 1
            continue
        reply, t1, stale = wait_reply(transport, node, tag, REPLY_TIMEOUT)
        stale_replies += stale
        if reply is None:
            lost += 1
            # a late reply must not be matched to the next request
            drained_after_timeout += drain_stale(transport)
        else:
            values.append((t1 - t0) * 1000)
    return {
        "count": count,
        "lost": lost,
        "send_errors": send_errors,
        "drained_after_timeout": drained_after_timeout,
        "stale_replies": stale_replies,
        "ms": latency_stats(values),
    }


def run_load(
    transport, node: int, absent: int, frames: int, rate: float, seconds: float, usable: list[int]
) -> dict:
    """Cycle c starts at start + c / rate (absolute schedule); slots whose start has passed are skipped (no
    catch-up). Cycle c sends `frames` frames back to back: position k = c % frames goes to node with tag
    usable[c % len(usable)]; the other positions go to absent with tag 0. Positions count cycles sent, not slots.
    pending[tag] holds the one live request per tag awaiting its reply; a new request with the same tag replaces
    it (counted in superseded_pending). A late reply to the replaced request is then matched to the new one, so
    replies later than len(usable) cycles cannot be told apart: such a row is not reliable."""
    period = 1.0 / rate
    gap_wait = soulde._MIN_GAP / 2  # RX is read between frames, so a reply is stamped when it arrives
    drain_stale(transport)
    start = time.perf_counter()
    end = start + seconds
    pending: dict[int, tuple[float, int]] = {}  # tag -> (t_send, position)
    lats: list[float] = []
    bursts: list[float] = []
    replies = unmatched = superseded = 0
    replies_pos = [0] * frames
    sends_pos = [0] * frames
    cycles = frames_sent = send_errors = overruns = skipped = consecutive = 0
    stopped_early = False

    def take(frame, now: float) -> None:
        nonlocal replies, unmatched
        if frame is None or frame.can_id != 0x580 + node:
            return
        obj = reply_object(frame)
        tag = next((i for i, o in enumerate(READ_OBJECTS) if o == obj), None)
        entry = pending.pop(tag, None) if tag is not None else None
        if entry is None:
            unmatched += 1
            return
        t_send, k = entry
        replies += 1
        replies_pos[k] += 1
        lats.append((now - t_send) * 1000)

    slot = 0
    while True:
        slot_start = start + slot * period
        if slot_start >= end:
            break
        while True:  # wait for the slot start, reading replies meanwhile
            now = time.perf_counter()
            if now >= slot_start:
                break
            take(transport.recv(slot_start - now), time.perf_counter())
        cycles += 1
        c = cycles - 1
        live_pos = c % frames
        live_tag = usable[c % len(usable)]
        sends_pos[live_pos] += 1
        burst_start = time.perf_counter()
        for k in range(frames):
            take(transport.recv(gap_wait), time.perf_counter())
            if k == live_pos:
                target, tag = node, live_tag
            else:
                target, tag = absent, 0
            t_send = time.perf_counter()
            try:
                send_read(transport, target, tag)
            except OSError:
                send_errors += 1
                consecutive += 1
                if consecutive >= MAX_CONSECUTIVE_SEND_ERRORS:
                    stopped_early = True
                    break
                continue
            consecutive = 0
            frames_sent += 1
            if k == live_pos:
                superseded += live_tag in pending
                pending[live_tag] = (t_send, k)
        burst_end = time.perf_counter()
        bursts.append((burst_end - burst_start) * 1000)
        if burst_end > slot_start + period:
            overruns += 1
        if stopped_early:
            break
        nxt = max(slot + 1, math.ceil((burst_end - start) / period))  # no catch-up bursts
        skipped += nxt - slot - 1
        slot = nxt
    loop_elapsed = time.perf_counter() - start

    drain_end = time.perf_counter() + DRAIN_SECONDS
    while True:
        left = drain_end - time.perf_counter()
        if left <= 0:
            break
        take(transport.recv(left), time.perf_counter())

    lost = cycles - replies
    return {
        "rate_hz": rate,
        "seconds": seconds,
        "cycles_sent": cycles,
        "frames_sent": frames_sent,
        "send_errors": send_errors,
        "stopped_early": stopped_early,
        "replies": replies,
        "lost": lost,
        "loss_pct": round(100 * lost / cycles, 3) if cycles else None,
        "loss_upper_95_pct": round(100 * 3 / cycles, 3) if lost == 0 and cycles else None,
        "replies_per_position": replies_pos,
        "sends_per_position": sends_pos,
        "lost_per_position": [s - r for s, r in zip(sends_pos, replies_pos, strict=True)],
        "latency_ms": latency_stats(lats),
        "burst_ms": latency_stats(bursts),
        "overruns": overruns,
        "slots_skipped": skipped,
        "achieved_cycle_hz": round(cycles / loop_elapsed, 3) if loop_elapsed > 0 else None,
        "unmatched_replies": unmatched,
        "superseded_pending": superseded,
    }


def print_latency(lat: dict) -> None:
    m = lat["ms"]
    print(
        f"latency  n={lat['count']} lost={lat['lost']} send_errors={lat['send_errors']} "
        f"drained_after_timeout={lat['drained_after_timeout']} stale_replies={lat['stale_replies']} "
        f"ms min/p50/p95/p99/max = {m['min']}/{m['p50']}/{m['p95']}/{m['p99']}/{m['max']}"
    )


def print_load(rows: list[dict]) -> None:
    print(
        f"{'rate Hz':>8} {'cycles':>7} {'frames':>7} {'replies':>8} {'lost':>6} {'loss%':>7} "
        f"{'lat p50':>8} {'p95':>7} {'p99':>7} {'max':>7} {'burst p50':>9} {'max':>7} "
        f"{'overrun':>7} {'skip':>6} {'achv Hz':>8} {'serr':>5} {'unmatch':>7} {'supers':>6}"
    )
    for r in rows:
        lm, bm = r["latency_ms"], r["burst_ms"]
        print(
            f"{r['rate_hz']:>8g} {r['cycles_sent']:>7} {r['frames_sent']:>7} {r['replies']:>8} {r['lost']:>6} "
            f"{str(r['loss_pct']):>7} {str(lm['p50']):>8} {str(lm['p95']):>7} {str(lm['p99']):>7} "
            f"{str(lm['max']):>7} {str(bm['p50']):>9} {str(bm['max']):>7} {r['overruns']:>7} "
            f"{r['slots_skipped']:>6} {str(r['achieved_cycle_hz']):>8} {r['send_errors']:>5} "
            f"{r['unmatched_replies']:>7} {r['superseded_pending']:>6}"
        )
        print(f"         replies per position {r['replies_per_position']}")
        print(f"         sends per position   {r['sends_per_position']}")
        print(f"         lost per position    {r['lost_per_position']}")


def parse_channel(text: str) -> tuple[str, int]:
    port, sep, ch = text.rpartition("@")
    if not sep or not port or ch not in ("1", "2"):
        raise ValueError(f"--channel must look like /dev/ttyACM0@1 or @2, not {text!r}")
    return port, int(ch)


class FakeSouldeTransport:
    """In-process stand-in for the adapter. Each send sleeps `gap` (write pacing). A request to the live node is
    answered after reply_delay, echoing index and sub; the absent node is never answered.
    drop_positions: a live request whose burst position (sends since total_sends was reset, mod cycle_frames)
    is listed gets no reply. slow_at = n (1-based live request) is answered after slow_delay instead.
    stale_at = n: that live request also gets an immediate reply that echoes another object."""

    def __init__(self, node: int, reply_delay: float, gap: float, cycle_frames: int = 12):
        self.node = node
        self.reply_delay = reply_delay
        self.gap = gap
        self.cycle_frames = cycle_frames
        self.drop_positions: set[int] = set()
        self.slow_at = 0
        self.slow_delay = 0.0
        self.stale_at = 0
        self.live_seen = 0
        self.total_sends = 0
        self.sent: list[Frame] = []
        self._due: list[tuple[float, Frame]] = []

    def send(self, frame: Frame) -> None:
        self.sent.append(frame)
        time.sleep(self.gap)
        self.total_sends += 1
        if frame.can_id != 0x600 + self.node:
            return
        self.live_seen += 1
        if (self.total_sends - 1) % self.cycle_frames in self.drop_positions:
            return
        if self.live_seen == self.stale_at:
            other = next(
                sdo_upload_payload(i, s) for i, s in READ_OBJECTS if sdo_upload_payload(i, s) != frame.data
            )
            self._due.append(
                (time.perf_counter(), Frame(0x580 + self.node, bytes([0x43]) + other[1:4] + REPLY_VALUE))
            )
        delay = self.slow_delay if self.live_seen == self.slow_at else self.reply_delay
        reply = Frame(0x580 + self.node, bytes([0x43]) + bytes(frame.data[1:4]) + REPLY_VALUE)
        self._due.append((time.perf_counter() + delay, reply))

    def recv(self, timeout: float):
        deadline = time.perf_counter() + timeout
        while True:
            now = time.perf_counter()
            ready = [item for item in self._due if item[0] <= now]
            if ready:
                item = min(ready, key=lambda it: it[0])
                self._due.remove(item)
                return item[1]
            if now >= deadline:
                return None
            wake = min([deadline] + [t for t, _ in self._due])
            time.sleep(max(0.0, wake - now))

    def close(self) -> None:
        pass


def check_sent(sent: list[Frame], node: int, absent: int) -> None:
    allowed = {sdo_upload_payload(i, s) for i, s in READ_OBJECTS}
    for f in sent:
        assert bytes(f.data) in allowed, f
        assert f.data[0] == 0x40 and bytes(f.data[4:]) == bytes(4), f
        assert f.can_id in (0x600 + node, 0x600 + absent), f


def run_selftest() -> None:
    node, absent, frames = 6, 127, 12
    gap = 0.0003  # the fake sleeps this per send, like the real pacing (the transport's _MIN_GAP is 1 ms now)

    def session(fake):
        pre = check_preconditions(fake, node, absent)
        assert pre["usable_tags"] == [0, 1, 2, 3], pre
        return pre["usable_tags"]

    # 1. 200 Hz, no drops, two reply delays: nothing lost, nothing unmatched, latency is the fake delay
    for delay in (0.001, 0.0017):
        fake = FakeSouldeTransport(node, delay, gap, frames)
        try:
            usable = session(fake)
            fake.total_sends = 0
            ld = run_load(fake, node, absent, frames, 200.0, 0.5, usable)
            check_sent(fake.sent, node, absent)
        finally:
            fake.close()
        assert ld["cycles_sent"] >= frames, ld
        assert ld["lost"] == 0 and ld["unmatched_replies"] == 0, ld
        assert ld["lost_per_position"] == [0] * frames, ld
        # A reply is stamped at the next recv call, and recv runs only between frames (the send itself sleeps the
        # gap), so latency can exceed the fake delay by up to about one frame interval; it is never below it.
        p50 = ld["latency_ms"]["p50"]
        # Loose upper bound (sleep jitter on a busy machine); matching errors are caught by cases 4 to 6.
        assert delay * 1000 <= p50 <= delay * 1000 + 3.0, (delay, ld["latency_ms"])
        assert ld["loss_upper_95_pct"] == round(300 / ld["cycles_sent"], 3), ld

    # 2. drop only the live request at burst position 5 (100 Hz): only that position loses frames
    fake = FakeSouldeTransport(node, 0.001, gap, frames)
    try:
        usable = session(fake)
        fake.total_sends = 0
        fake.drop_positions = {5}
        ld = run_load(fake, node, absent, frames, 100.0, 0.5, usable)
        check_sent(fake.sent, node, absent)
    finally:
        fake.close()
    assert ld["cycles_sent"] >= frames and ld["send_errors"] == 0, ld
    assert ld["sends_per_position"][5] > 0, ld
    assert ld["lost_per_position"][5] == ld["sends_per_position"][5], ld
    for k in range(frames):
        if k != 5:
            assert ld["lost_per_position"][k] == 0, (k, ld)
    assert ld["lost"] == ld["sends_per_position"][5] and ld["unmatched_replies"] == 0, ld
    assert ld["loss_upper_95_pct"] is None, ld

    # 3. phase 1: one reply later than REPLY_TIMEOUT: lost once, drained, the next latencies are not near zero
    fake = FakeSouldeTransport(node, 0.001, gap, frames)
    try:
        usable = session(fake)
        fake.live_seen = 0
        fake.slow_at = 3
        fake.slow_delay = 0.08
        lat = measure_latency(fake, node, 10, usable)
        check_sent(fake.sent, node, absent)
    finally:
        fake.close()
    assert lat["count"] == 10 and lat["lost"] == 1, lat
    assert lat["drained_after_timeout"] == 1, lat
    assert lat["ms"]["min"] > 0.5, lat  # fake reply delay is 1 ms

    # 4. load: every reply 15 ms late at 100 Hz, no drops: nothing lost, latency about 15 ms
    fake = FakeSouldeTransport(node, 0.015, gap, frames)
    try:
        usable = session(fake)
        fake.total_sends = 0
        ld = run_load(fake, node, absent, frames, 100.0, 0.5, usable)
        check_sent(fake.sent, node, absent)
    finally:
        fake.close()
    assert ld["lost"] == 0 and ld["unmatched_replies"] == 0 and ld["superseded_pending"] == 0, ld
    assert abs(ld["latency_ms"]["p50"] - 15.0) <= 1.5, ld["latency_ms"]

    # 5. phase 1: a reply for another object arrives first: ignored as stale, the request still gets its own reply
    fake = FakeSouldeTransport(node, 0.001, gap, frames)
    try:
        usable = session(fake)
        fake.live_seen = 0
        fake.stale_at = 3
        lat = measure_latency(fake, node, 10, usable)
        check_sent(fake.sent, node, absent)
    finally:
        fake.close()
    assert lat["stale_replies"] == 1 and lat["lost"] == 0, lat
    assert lat["ms"]["n"] == 10 and lat["ms"]["min"] > 0.5, lat

    # 6. load: replies later than len(usable) cycles (4 tags, 200 ms; the fake's bursts can stretch a cycle to 25 ms): the row flags itself
    fake = FakeSouldeTransport(node, 0.2, gap, frames)
    try:
        usable = session(fake)
        fake.total_sends = 0
        ld = run_load(fake, node, absent, frames, 100.0, 0.5, usable)
    finally:
        fake.close()
    assert ld["superseded_pending"] > 0, ld


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--channel", help="<port>@<1|2>, e.g. /dev/ttyACM0@1 (required unless --selftest)")
    ap.add_argument("--node", type=int, default=6, help="live drive node id (default 6)")
    ap.add_argument("--absent", type=int, default=127, help="node id nobody uses (default 127)")
    ap.add_argument("--frames", type=int, default=12, help="frames per cycle (default 12)")
    ap.add_argument("--rates", default="50,100,200,250", help="cycle rates in Hz, comma list")
    ap.add_argument("--seconds", type=float, default=10.0, help="seconds per rate (default 10)")
    ap.add_argument("--latency-n", type=int, default=2000, dest="latency_n")
    ap.add_argument(
        "--min-gap",
        type=_min_gap,
        default=None,
        dest="min_gap",
        help="set soulde_serial._MIN_GAP in seconds, 0.0001..0.01 (default: the transport's value)",
    )
    ap.add_argument("--out", help="JSON evidence path (written also on failure, with an error field)")
    ap.add_argument("--selftest", action="store_true", help="run against an in-process fake, no hardware")
    return ap


def _min_gap(text: str) -> float:
    value = float(text)
    lo, hi = MIN_GAP_RANGE
    if not (math.isfinite(value) and lo <= value <= hi):
        raise argparse.ArgumentTypeError(f"must be finite and within {lo}..{hi} s, not {text}")
    return value


def run_bench(args, port: str, channel: int, rates: list[float], result: dict) -> int:
    """Runs the phases and fills `result` as it goes, so a failure still leaves what was measured."""
    try:
        transport = soulde.SouldeSerialTransport(port, channel)
    except OSError as exc:
        result["error"] = f"cannot open {port}: {exc}"
        print(result["error"], file=sys.stderr)
        return 1
    code = 0
    try:
        result["preconditions"] = check_preconditions(transport, args.node, args.absent)
        usable = result["preconditions"]["usable_tags"]
        print(f"phase 0 ok: usable objects {usable}")
        result["latency"] = measure_latency(transport, args.node, args.latency_n, usable)
        print_latency(result["latency"])
        for rate in rates:
            row = run_load(transport, args.node, args.absent, args.frames, rate, args.seconds, usable)
            result["load"].append(row)
            print_load([row])
    except PreconditionError as exc:
        if exc.probes is not None:
            result["preconditions"] = {"probes": exc.probes}
        result["error"] = f"precondition failed: {exc}"
        code = 2
    except OSError as exc:
        result["error"] = f"adapter error: {exc}"
        code = 1
    except KeyboardInterrupt:
        result["error"] = "interrupted by operator"
        code = 130
    finally:
        transport.close()
    if code == 0 and any(r["stopped_early"] for r in result["load"]):
        result["error"] = "a load phase stopped early after 10 consecutive send errors"
        code = 3
    if result["error"]:
        print(f"error: {result['error']}", file=sys.stderr)
    return code


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.selftest:
        run_selftest()
        print("selftest ok")
        return 0

    if not args.channel:
        ap.error("--channel <port>@<1|2> is required (or --selftest)")
    try:
        port, channel = parse_channel(args.channel)
    except ValueError as exc:
        ap.error(str(exc))
    if not (1 <= args.node <= 127 and 1 <= args.absent <= 127) or args.node == args.absent:
        ap.error("--node and --absent must be different node ids in 1..127")
    if args.frames < 1 or args.latency_n < 1:
        ap.error("--frames and --latency-n must be >= 1")
    if not (math.isfinite(args.seconds) and args.seconds > 0):
        ap.error("--seconds must be a finite number > 0")
    try:
        rates = [float(x) for x in args.rates.split(",")]
    except ValueError:
        ap.error(f"--rates must be a comma list of numbers, not {args.rates!r}")
    if not rates or not all(math.isfinite(r) and r > 0 for r in rates):
        ap.error("--rates must all be finite and > 0")
    if args.out and not Path(args.out).parent.is_dir():
        ap.error(f"--out directory does not exist: {Path(args.out).parent}")
    if args.min_gap is not None:
        soulde._MIN_GAP = args.min_gap  # the transport reads the module value when it paces

    result = {
        "port": port,
        "channel": channel,
        "node": args.node,
        "absent": args.absent,
        "arguments": {**vars(args), "rates": rates, "min_gap": soulde._MIN_GAP},
        "_MIN_GAP": soulde._MIN_GAP,
        "start_time": datetime.now().isoformat(timespec="seconds"),
        "notes": NOTES,
        "preconditions": None,
        "latency": None,
        "load": [],
        "error": None,
    }
    code = run_bench(args, port, channel, rates, result)
    if result["load"]:
        print("summary")
        print_load(result["load"])
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
