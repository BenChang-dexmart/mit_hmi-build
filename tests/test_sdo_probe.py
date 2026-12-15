"""Offline channel inventory and counterexamples to automatic recovery."""

import importlib.util
import json
from pathlib import Path

import pytest

from dexmart import sdo
from dexmart.frame import Frame
from dexmart.transport.mock import MockDrive, MockTransport

spec = importlib.util.spec_from_file_location(
    "probe", Path(__file__).resolve().parents[1] / "scripts/bench_sdo_channels.py"
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def test_mock_by_default_and_exclusive_output(tmp_path):
    path = tmp_path / "report.json"
    args = ["--out", str(path)]
    assert probe.main(args) == 0
    report = json.loads(path.read_text())
    assert report["complete"] and report["channel"] == "mock"
    assert sum(row.get("abort") == "06020000" for row in report["trace"]) == 128
    with pytest.raises(FileExistsError):
        probe.main(args)
    with pytest.raises(SystemExit):
        probe.main(args + ["--live"])


def test_only_default_channel_uploads():
    drive = MockDrive(6)
    for sub, value in enumerate((3, 0x620, 0x5A0, 12)):
        drive.od[0x1201, sub] = value
        drive.od_size[0x1201, sub] = 1 if sub in (0, 3) else 4
    bus = MockTransport([drive])
    assert probe.scan(bus, 6, [])["1201"]["status"] == "candidate_only"
    keys = [(0x1001, 0)] + [(i, 0) for i in range(0x1200, 0x1280)] + [(0x1001, 0)]
    keys[3:3] = [(0x1201, s) for s in range(1, 4)]
    assert bus.sent == [Frame(0x606, sdo.upload_request(*key)) for key in keys]


def test_reject_conflicting_and_unsupported_channels():
    pairs = [
        (0x606, 0x586),
        (0x606, 0x511),
        (0x622, 0x522),
        (0x622, 0x523),
        (0x80000621, 0x521),
        (0x20000624, 0x524),
        (0x8621, 0x521),
        (0x530, 0x530),
    ]
    result = probe.classify(dict(enumerate(pairs, 0x1200)), 6)
    assert [r["status"] for r in result.values()] == [
        "primary",
        "collision",
        "collision",
        "collision",
        "disabled",
        "dynamic_or_extended",
        "invalid_or_reserved",
        "collision",
    ]


@pytest.mark.parametrize(
    "reply",
    [
        None,
        Frame(0x587, bytes(8)),
        Frame(0x586, b""),
        Frame(0x586, bytes.fromhex("4f02100000000000")),
        Frame(0x586, bytes.fromhex("4b01100000000000")),
        Frame(0x586, bytes.fromhex("8001100000000008")),
        Frame(0x586, bytes.fromhex("4f01100001000000")),
    ],
)
def test_stop_on_first_fault(reply, monkeypatch):
    bus = MockTransport([MockDrive(6)])
    monkeypatch.setattr(bus, "recv", lambda timeout: reply if bus.sent else None)
    with pytest.raises(ValueError):
        probe.scan(bus, 6, [])
    assert len(bus.sent) == 1


def test_preexisting_traffic_blocks_scan():
    bus = MockTransport([MockDrive(6)])
    bus.inject_rx(Frame(0x706, b"\x05"))
    with pytest.raises(ValueError):
        probe.scan(bus, 6, [])
    assert not bus.sent


# Pure in-memory drive model. No bus or physical transport in these scenarios.
OLD = Frame(0x606, sdo.download_u16_request(0x3014, 0, 1))
STOP = Frame(0x606, sdo.download_u16_request(0x3014, 0, 0))
READ = Frame(0x606, sdo.upload_request(0x3014, 0))
ABORT = Frame(0x606, sdo.abort_request(0x3014, 0, 0x05040000))


def test_abort_and_reads_cannot_distinguish_delayed_ack():
    def history(drop_stop):
        drive = MockDrive(6)
        held = drive.handle(OLD)
        observed = drive.handle(ABORT)
        for _ in range(3):
            observed.extend(drive.handle(READ))
        observed.extend(held if drop_stop else drive.handle(STOP))
        return observed, drive.od[0x3014, 0]

    success, zero = history(False)
    failure, one = history(True)
    assert success == failure and (zero, one) == (0, 1)
    assert success[-1].data.hex() == "6014300000000000"


def test_fresh_zero_does_not_exclude_a_queued_write():
    def history(delayed):
        drive = MockDrive(6)
        # First request either lost or held before delivery. Both time out.
        observed = drive.handle(ABORT) + drive.handle(STOP) + drive.handle(READ)
        if delayed:
            drive.handle(OLD)
        return observed, drive.od[0x3014, 0]

    success, zero = history(False)
    failure, one = history(True)
    assert success == failure and (zero, one) == (0, 1)
    assert success[-1].data.hex() == "4b14300000000000"
