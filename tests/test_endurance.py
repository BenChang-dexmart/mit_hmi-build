"""Read-only SDK and HMI endurance checks. Only in-process mock drives are constructed."""

import gc
import json
import os
import random
import threading
import time
import weakref
from collections import Counter
from pathlib import Path

import pytest
from test_hmi import _until, app  # noqa: F401

from dexmart import Controller, MockDrive
from dexmart.errors import SdoAbortError, SdoProtocolError, TransportError
from dexmart.frame import Frame

SEED = 20261213
PROFILE = os.environ.get("DEXMART_ENDURANCE", "smoke")
if PROFILE not in ("smoke", "volume", "72h"):
    raise ValueError("DEXMART_ENDURANCE must be smoke, volume or 72h")


def _report(phase, started, cpu, **counts):
    gc.collect()
    stats = {}
    try:
        for row in Path("/proc/self/status").read_text().splitlines():
            if row.startswith(("VmRSS:", "VmHWM:")):
                stats[row.split(":")[0] + "_KiB"] = int(row.split()[1])
        stats["fds"] = len(os.listdir("/proc/self/fd"))
    except OSError:
        pass  # Linux-only measurements
    stats.update(
        phase=phase,
        profile=PROFILE,
        seed=SEED,
        elapsed_s=round(time.monotonic() - started, 3),
        cpu_s=round(time.process_time() - cpu, 3),
        threads=threading.active_count(),
        **counts,
    )
    print("\nENDURANCE " + json.dumps(stats, sort_keys=True), flush=True)


def _fault(controller, client, drive, kind):
    transport = controller.transport
    if kind == "abort":
        drive.inject = "sdo_abort"
        with pytest.raises(SdoAbortError) as caught:
            client.read_u16(0x6041, 0)
        assert caught.value.code == 0x08000000 and caught.value.node == drive.node
    elif kind == "send":
        transport.fail_send = True
        try:
            with pytest.raises(TransportError, match="send"):
                client.read_u16(0x6041, 0)
        finally:
            transport.fail_send = False
    else:
        # Replace just this response. Do not put an extra reply into the next transaction.
        def malformed(frame):
            assert frame.can_id == 0x600 + drive.node and frame.data[0] == 0x40
            transport.inject_rx(Frame(0x580 + drive.node, b"\x4b\x41"))

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(transport, "send", malformed)
            with pytest.raises(SdoProtocolError, match="length"):
                client.read_u16(0x6041, 0)


def test_mock_sessions_recover_and_release_resources():
    rng = random.Random(SEED)
    cycles = 10_000 if PROFILE == "volume" else 3
    faults = Counter()
    reads = 0
    started, cpu = time.monotonic(), time.process_time()
    for cycle in range(1, cycles + 1):
        drives = [MockDrive(6), MockDrive(7)]
        with Controller.mock(*drives) as controller:
            session = controller.session
            clients = [session.client(d.node, upload_retries=0) for d in drives]
            for i in range(100):
                axis = rng.randrange(2)
                client, drive = clients[axis], drives[axis]
                if i % 10 == 0:
                    kind = rng.choice(("send", "abort", "short"))
                    _fault(controller, client, drive, kind)
                    faults[kind] += 1
                # The first read after every fault is on the same client, with no retries.
                assert client.read_u16(0x6041, 0) == drive.od[0x6041, 0]
                reads += 1
            assert not session._pending and session.failure is None
        assert controller.transport.closed and not session._thread.is_alive()
        assert all(frame.data[0] == 0x40 for frame in controller.transport.sent)
        if cycle % 500 == 0 or cycle == cycles:
            _report("sdk", started, cpu, sessions=cycle, reads=reads, faults=dict(faults))
    assert reads == 100 * cycles and sum(faults.values()) == 10 * cycles


def test_log_window_lifecycle(app, tmp_path, monkeypatch):  # noqa: F811
    from dexmart_hmi.log_window import LogWindow

    directory = tmp_path / "logs"
    directory.mkdir()
    (directory / "hmi-20261213.log").write_text("log 測試\n", encoding="utf-8")
    cycles = 10_000 if PROFILE == "volume" else 3
    started, cpu = time.monotonic(), time.process_time()
    errors = []
    monkeypatch.setattr(app, "report_callback_exception", lambda *args: errors.append(args))
    baseline = set(app.children)
    collected = weakref.WeakSet()
    for cycle in range(1, cycles + 1):
        window = LogWindow(app, directory)
        collected.add(window)
        app.update()
        assert "log 測試" in window.text.get("1.0", "end")
        window.destroy()
        del window
        app.update()
        assert not errors and set(app.children) == baseline
        if cycle % 500 == 0 or cycle == cycles:
            _report("log_window", started, cpu, windows=cycle)
            assert not collected


def test_worker_and_rx_remain_live(app, monkeypatch):  # noqa: F811
    seconds = 72 * 3600 if PROFILE == "72h" else 0.5
    started, cpu = time.monotonic(), time.process_time()
    report_at = started + 300
    errors = []
    monkeypatch.setattr(app, "report_callback_exception", lambda *args: errors.append(args))
    drive = MockDrive(6)
    reads = 0
    with Controller.mock(drive) as controller:
        client = controller.session.client(6, upload_retries=0)
        while True:
            replies = []
            app.worker.submit(lambda: client.read_u16(0x6041, 0), replies.append, errors.append)
            _until(app, lambda replies=replies: replies or errors, timeout=3)
            assert not errors and replies == [drive.od[0x6041, 0]]
            assert app.worker._thread.is_alive() and controller.session._thread.is_alive()
            controller.transport.sent.clear()  # bound the mock's diagnostic history
            reads += 1
            now = time.monotonic()
            if now >= report_at or now - started >= seconds:
                _report("continuous", started, cpu, reads=reads)
                report_at = now + 300
            if now - started >= seconds:
                break
            time.sleep(0.1)
    assert not controller.session._thread.is_alive()
