"""Inventory SDO server records on an isolated idle bench. Mock unless --live."""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic_ns

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dexmart.frame import Frame
from dexmart.sdo import upload_request
from dexmart.transport.mock import MockDrive, MockTransport


def classify(records, node):
    primary = (0x600 + node, 0x580 + node)
    counts = Counter(primary)
    for index, record in records.items():
        if index != 0x1200:
            counts.update(v & 0x7FF for v in record[:2] if v < 0x800)
    result = {}
    for index, record in records.items():
        pair = record[:2]
        if any(v & 0x80000000 for v in pair):
            status = "disabled"
        elif any(v & 0x60000000 for v in pair):
            status = "dynamic_or_extended"
        elif any(not 0 < v < 0x780 for v in pair):
            status = "invalid_or_reserved"
        elif index == 0x1200:
            status = "primary" if pair == primary else "unexpected_primary"
        elif any(counts[v] > 1 for v in pair):
            status = "collision"
        elif len(record) == 3 and not 1 <= record[2] <= 127:
            status = "unknown_client"
        else:
            status = "candidate_only"
        result[f"{index:04X}"] = dict(values=record, status=status)
    return result


def scan(bus, node, trace, gap=0):
    if not 1 <= node <= 127:
        raise ValueError("invalid node")

    def quiet(seconds):
        extra = bus.recv(seconds)
        if extra is not None:
            trace.append(dict(unexpected_id=extra.can_id, rx=extra.data.hex()))
            raise ValueError("unexpected bus traffic")

    def read(index, sub, width):
        quiet(gap)
        tx = upload_request(index, sub)
        row = dict(tx_id=0x600 + node, tx=tx.hex())
        trace.append(row)
        start = monotonic_ns()
        bus.send(Frame(0x600 + node, tx))
        reply = bus.recv(0.5)
        row["elapsed_us"] = (monotonic_ns() - start) // 1000
        if reply is None:
            raise ValueError("no reply")
        data = reply.data
        row.update(rx_id=reply.can_id, rx=data.hex())
        if reply.can_id != 0x580 + node or len(data) != 8 or data[1:4] != tx[1:4]:
            raise ValueError("unexpected response")
        if data[0] == 0x80:
            code = int.from_bytes(data[4:], "little")
            row["abort"] = f"{code:08X}"
            if code == 0x06020000 and index >= 0x1200 and sub == 0:
                return None
            raise ValueError(f"abort {code:08X}")
        if data[0] != {1: 0x4F, 4: 0x43}[width]:
            raise ValueError("unexpected command or width")
        return int.from_bytes(data[4 : 4 + width], "little")

    if gap:
        quiet(2)
    if read(0x1001, 0, 1):
        raise ValueError("initial error register nonzero")
    records = {}
    for index in range(0x1200, 0x1280):
        count = read(index, 0, 1)
        if count is None:
            continue
        if count != 2 and not (index > 0x1200 and count == 3):
            raise ValueError("unexpected largest subindex")
        records[index] = tuple(read(index, sub, 1 if sub == 3 else 4) for sub in range(1, count + 1))
    if read(0x1001, 0, 1):
        raise ValueError("final error register nonzero")
    quiet(gap)
    return classify(records, node)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="isolated can0 only")
    parser.add_argument("--node", type=int, choices=range(1, 128), metavar="1..127")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.live and args.node is None:
        parser.error("--live requires --node")
    node = args.node or 6
    report = dict(
        start=datetime.now(timezone.utc).isoformat(),
        channel="can0" if args.live else "mock",
        node=node,
        complete=False,
        trace=[],
    )
    with args.out.open("x", encoding="utf-8") as stream:
        try:
            if args.live:
                from dexmart.transport.socketcan import SocketCanTransport

                bus = SocketCanTransport("can0")
            else:
                bus = MockTransport([MockDrive(node)])
            try:
                report["records"] = scan(bus, node, report["trace"], 0.05 if args.live else 0)
            finally:
                bus.close()
            report["complete"] = True
        except (OSError, ValueError) as exc:
            report["error"] = str(exc)
            print(exc, file=sys.stderr)
        finally:
            json.dump(report, stream, indent=2)
    return int(not report["complete"])


if __name__ == "__main__":
    sys.exit(main())
