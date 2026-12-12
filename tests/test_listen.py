import errno
import os
import threading
import time
from collections import namedtuple
from types import SimpleNamespace

import pytest

from dexmart import listen, modbus
from dexmart.busrecord import EFF_FLAG, ERR_FLAG, RTR_FLAG, BusRecord
from dexmart.listen import Capture, Ended, ListenRefused, ListenSpec, Refusal, ended_by
from dexmart.transport import listen_mock, listen_uart

KINDS = [
    (0x186, bytes.fromhex("0102030405060708")),
    (EFF_FLAG | 0x18FF50E5, b"\x11"),
    (RTR_FLAG | 0x606, b""),
    (ERR_FLAG | 0x040, bytes(8)),
]


@pytest.fixture
def bus(monkeypatch):
    bus = listen_mock.MockBus()
    monkeypatch.setattr(listen_mock, "BUS", bus)
    return bus


def _capture(tmp_path, backend="mock") -> Capture:
    return Capture(ListenSpec(backend, "can0", 1_000_000), tmp_path / "captures")


def _wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < end, "condition not met"
        time.sleep(0.005)


def _files(tmp_path):
    return (
        sorted(p.name for p in (tmp_path / "captures").glob("*")) if (tmp_path / "captures").exists() else []
    )


def _listen_threads():
    return [t for t in threading.enumerate() if t.name == "dexmart-listen"]


def _same_second(monkeypatch, stamp="20261210-143015"):
    clock = SimpleNamespace(monotonic=time.monotonic, strftime=lambda _format: stamp)
    monkeypatch.setattr(listen, "time", clock)


def test_every_frame_goes_to_the_file_in_order_and_the_screen_gets_the_last_2000(bus, tmp_path):
    expected = []
    for n in range(3000):
        raw_id, data = KINDS[n % len(KINDS)]
        bus.inject(raw_id, data, t=1765360215.0 + n / 1000)
        expected.append(BusRecord.from_wire(raw_id, len(data), data, 1765360215.0 + n / 1000))
    capture = _capture(tmp_path)
    capture.open()
    try:
        _wait(lambda: capture.total == 3000)
        drained = capture.drain()
        assert list(drained.records) == expected[1000:] and drained.skipped == 1000
        assert (drained.total, drained.ended, drained.failure) == (3000, False, None)
        bus.inject(0x701, b"\x05", t=1765360300.0)
        _wait(lambda: capture.total == 3001)
        again = capture.drain()
        assert [r.can_id for r in again.records] == [0x701] and again.skipped == 0
    finally:
        assert capture.close()
    lines = capture.file.read_text(encoding="ascii").splitlines()
    assert lines[:3000] == [r.log_line("can0") for r in expected]
    assert lines[3000] == "(1765360300.000000) can0 701#05" and len(lines) == 3001
    assert capture.size == capture.file.stat().st_size
    ended = capture.drain()
    assert ended.ended and ended_by(ended.failure) is Ended.CLOSED and not _listen_threads()
    assert (capture.bitrate, capture.lost) == (1_000_000, 0)
    assert _files(tmp_path) == [capture.file.name]


def test_close_is_safe_twice_from_two_threads_and_before_open(bus, tmp_path):
    capture = _capture(tmp_path)
    capture.open()
    results = []
    closers = [threading.Thread(target=lambda: results.append(capture.close())) for _ in range(2)]
    for closer in closers:
        closer.start()
    for closer in closers:
        closer.join(5)
    assert results == [True, True] and capture.close()
    assert (bus.opened, bus.closed) == (1, 1)

    never_opened = _capture(tmp_path)
    assert never_opened.close() and never_opened.drain().ended
    with pytest.raises(ListenRefused) as refused:
        never_opened.open()
    assert refused.value.reason is Refusal.CLOSED and bus.opened == 1
    assert never_opened.file is None and _files(tmp_path) == [capture.file.name]


def test_each_backend_opens_its_own_listener_and_nothing_else(monkeypatch):
    from dexmart.transport import listen_gsusb, listen_socketcan

    opened = []
    monkeypatch.setattr(listen_gsusb, "open_listener", lambda *a: opened.append(("gs_usb", *a)))
    monkeypatch.setattr(listen_socketcan, "open_listener", lambda *a: opened.append(("socketcan", *a)))
    monkeypatch.setattr(listen_uart, "open_listener", lambda *a: opened.append(("uart", *a)))
    listen._open_source(ListenSpec("gs_usb", "1", 500_000))
    listen._open_source(ListenSpec("socketcan", "can1", 250_000))
    listen._open_source(ListenSpec("uart", "COM3", 57_600, (8, "E", 1)))
    listen._open_source(ListenSpec("uart", "/dev/ttyUSB0", 115_200))
    assert opened == [
        ("gs_usb", 1, 500_000),
        ("socketcan", "can1", 250_000),
        ("uart", "COM3", 57_600, (8, "E", 1)),
        ("uart", "/dev/ttyUSB0", 115_200, (8, "N", 1)),
    ]
    for spec in (ListenSpec("gs_usb", "can0", 500_000), ListenSpec("gs_usb", "", 500_000)):
        with pytest.raises(ListenRefused) as refused:
            listen._open_source(spec)
        assert refused.value.reason is Refusal.NO_ADAPTER
    assert len(opened) == 4


def test_a_refused_open_leaves_no_file_and_no_thread(bus, tmp_path):
    bus.offers_listen_only = False
    capture = _capture(tmp_path)
    with pytest.raises(ListenRefused) as refused:
        capture.open()
    assert refused.value.reason is Refusal.NO_LISTEN_ONLY
    assert _files(tmp_path) == [] and capture.drain().ended and not _listen_threads()
    assert (bus.opened, bus.closed) == (0, 0) and capture.close()


def test_a_link_type_that_cannot_listen_is_refused(bus, tmp_path):
    capture = _capture(tmp_path, backend="bluetooth")
    with pytest.raises(ListenRefused) as refused:
        capture.open()
    assert refused.value.reason is Refusal.BACKEND and _files(tmp_path) == []


def test_a_capture_names_no_file_until_it_has_created_its_own(bus, tmp_path, monkeypatch):
    _same_second(monkeypatch)
    older = tmp_path / "captures" / "listen-20261210-143015-can0.log"
    older.parent.mkdir(parents=True)
    older.write_text("older\n", encoding="ascii")
    seen = []
    open_source = listen._open_source

    def spy(spec):
        seen.append((capture.file, _files(tmp_path)))
        return open_source(spec)

    monkeypatch.setattr(listen, "_open_source", spy)
    capture = _capture(tmp_path)
    assert capture.file is None
    bus.inject(0x186, b"\x01")
    capture.open()
    _wait(lambda: capture.total == 1)
    capture.close()
    assert seen == [(None, ["listen-20261210-143015-can0-2.log", older.name])]
    assert capture.file == older.with_name("listen-20261210-143015-can0-2.log")
    assert older.read_text(encoding="ascii") == "older\n"

    third = _capture(tmp_path)
    third.open()
    third.close()
    assert third.file == older.with_name("listen-20261210-143015-can0-3.log")
    assert capture.file.read_text(encoding="ascii").endswith("186#01\n")


def test_too_little_disk_space_refuses_before_the_adapter_is_opened(bus, tmp_path, monkeypatch):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(listen.shutil, "disk_usage", lambda _p: usage(10**9, 10**9, listen.MIN_FREE - 1))
    capture = _capture(tmp_path)
    with pytest.raises(ListenRefused) as refused:
        capture.open()
    assert refused.value.reason is Refusal.DISK and bus.opened == 0 and _files(tmp_path) == []


def test_an_unplugged_adapter_ends_the_capture_and_keeps_what_was_recorded(bus, tmp_path):
    capture = _capture(tmp_path)
    capture.open()
    for n in range(3):
        bus.inject(0x186, bytes([n]))
    _wait(lambda: capture.total == 3)
    bus.unplug()
    _wait(lambda: capture.drain().ended)
    assert isinstance(capture.failure, OSError) and (bus.opened, bus.closed) == (1, 1)
    assert len(capture.file.read_text(encoding="ascii").splitlines()) == 3
    assert ended_by(capture.failure) is Ended.READ_ERROR and _files(tmp_path) == [capture.file.name]
    assert capture.close() and not _listen_threads()


def test_a_file_that_cannot_be_written_ends_the_capture_and_releases_the_adapter(bus, tmp_path, monkeypatch):
    class FullDisk:
        def __init__(self, file):
            self._file = file

        def write(self, text):
            raise OSError(errno.ENOSPC, "No space left on device")

        def __getattr__(self, name):
            return getattr(self._file, name)

    def open_on_a_full_disk(path, mode="r", **kwargs):
        file = open(path, mode, **kwargs)  # noqa: SIM115  (the capture closes it)
        return FullDisk(file) if str(path).endswith(".log") else file

    monkeypatch.setattr(listen, "open", open_on_a_full_disk, raising=False)
    capture = _capture(tmp_path)
    capture.open()
    bus.inject(0x186, b"\x01")
    _wait(lambda: capture.drain().ended)
    assert isinstance(capture.failure, OSError) and capture.failure.errno == errno.ENOSPC
    assert ended_by(capture.failure) is Ended.WRITE_ERROR
    assert (bus.opened, bus.closed) == (1, 1) and capture.drain().records == ()


def test_an_adapter_that_does_not_answer_in_time_fails_the_open_and_is_released_when_it_does(
    bus, tmp_path, monkeypatch
):
    answer = threading.Event()
    open_source = listen._open_source

    def slow(spec):
        answer.wait(5)
        return open_source(spec)

    monkeypatch.setattr(listen, "_open_source", slow)
    monkeypatch.setattr(listen, "OPEN_TIMEOUT", 0.1)
    capture = _capture(tmp_path)
    with pytest.raises(TimeoutError):
        capture.open()
    assert not capture.drain().ended and not capture.close(timeout=0.05)
    answer.set()
    _wait(lambda: capture.drain().ended)
    assert (bus.opened, bus.closed) == (1, 1) and _files(tmp_path) == [] and capture.close()
    assert capture.file is None


def test_the_file_is_complete_before_a_slow_adapter_close(bus, tmp_path, monkeypatch):
    closing, release = threading.Event(), threading.Event()
    open_source = listen._open_source

    def slow_to_close(spec):
        source = open_source(spec)
        close = source.close

        def slow_close():
            closing.set()
            release.wait(5)
            close()

        source.close = slow_close
        return source

    monkeypatch.setattr(listen, "_open_source", slow_to_close)
    monkeypatch.setattr(listen, "FLUSH_EVERY", 60.0)  # the frames are still in the file buffer at the stop
    capture = _capture(tmp_path)
    capture.open()
    try:
        for n in range(3):
            bus.inject(0x186, bytes([n]))
        _wait(lambda: capture.total == 3)
        assert not capture.close(timeout=0.05)
        _wait(closing.is_set)
        assert not capture.drain().ended and bus.closed == 0
        assert len(capture.file.read_text(encoding="ascii").splitlines()) == 3
    finally:
        release.set()
    assert capture.close() and (bus.opened, bus.closed) == (1, 1)
    assert ended_by(capture.drain().failure) is Ended.CLOSED


def test_a_link_that_went_down_is_why_the_capture_ended_even_when_only_the_close_says_so(
    bus, tmp_path, monkeypatch
):
    open_source = listen._open_source

    def link_went_down_after_the_last_read(spec):
        source = open_source(spec)
        close = source.close

        def close_and_raise():
            close()
            raise OSError(errno.ENETDOWN, "Network is down")

        source.close = close_and_raise
        return source

    monkeypatch.setattr(listen, "_open_source", link_went_down_after_the_last_read)
    capture = _capture(tmp_path)
    capture.open()
    bus.inject(0x186, b"\x01")
    _wait(lambda: capture.total == 1)
    assert capture.close() and (bus.opened, bus.closed) == (1, 1)
    failure = capture.drain().failure
    assert isinstance(failure, OSError) and failure.errno == errno.ENETDOWN
    assert ended_by(failure) is Ended.LINK_DOWN and capture.total == 1


@pytest.mark.parametrize("step", ["flush", "fsync"])
def test_a_tail_that_did_not_reach_the_disk_ends_the_capture_with_a_write_error(
    bus, tmp_path, monkeypatch, step
):
    def fails(*_a):
        raise OSError(errno.EIO, "Input/output error")

    fsync = os.fsync

    def fsync_fails_for_the_log(fd):
        if os.path.samestat(os.fstat(fd), capture.file.stat()):
            fails()
        fsync(fd)

    class NoFlush:
        def __init__(self, file):
            self._file = file

        flush = fails

        def __getattr__(self, name):
            return getattr(self._file, name)

    def open_a_file_that_cannot_flush(path, mode="r", **kwargs):
        file = open(path, mode, **kwargs)  # noqa: SIM115  (the capture closes it)
        return NoFlush(file) if str(path).endswith(".log") else file

    monkeypatch.setattr(listen, "FLUSH_EVERY", 60.0)  # only the stop flushes
    if step == "flush":
        monkeypatch.setattr(listen, "open", open_a_file_that_cannot_flush, raising=False)
    capture = _capture(tmp_path)
    capture.open()
    bus.inject(0x186, b"\x01")
    _wait(lambda: capture.total == 1)
    if step == "fsync":
        monkeypatch.setattr(listen.os, "fsync", fsync_fails_for_the_log)
    assert capture.close() and (bus.opened, bus.closed) == (1, 1)
    failure = capture.drain().failure
    assert isinstance(failure, OSError) and failure.errno == errno.EIO
    assert ended_by(failure) is Ended.WRITE_ERROR and capture.total == 1


def test_why_a_capture_ended_is_told_from_its_failure():
    assert ended_by(None) is Ended.CLOSED
    assert ended_by(OSError(errno.ENETDOWN, "Network is down")) is Ended.LINK_DOWN
    assert ended_by(OSError(errno.ENODEV, "No such device")) is Ended.READ_ERROR
    assert ended_by(listen.ListenViolation("the adapter echoed a frame it sent")) is Ended.READ_ERROR
    on_a_network_drive = listen.CaptureFileError(errno.ENETDOWN, "Network is down")
    assert ended_by(on_a_network_drive) is Ended.WRITE_ERROR


def test_frames_lost_before_the_host_read_them_are_counted(bus, tmp_path):
    capture = _capture(tmp_path)
    capture.open()
    bus.inject(ERR_FLAG | 0x004, bytes.fromhex("0001000000000000"))
    bus.inject(0x186, b"\x01")
    _wait(lambda: capture.total == 2)
    capture.close()
    assert (capture.total, capture.lost) == (2, 1)


@pytest.fixture
def line(monkeypatch):
    line = listen_mock.MockLine()
    monkeypatch.setattr(listen_mock, "LINE", line)
    monkeypatch.setattr(listen_uart, "time", SimpleNamespace(time=lambda: 1765360215.25))
    return line


READ = modbus.read_request(0x11, 0x8000, 5)
WRITE = modbus.write_request(0xFF, 0x0912, 6)
READ_LINE = "(1765360215.250000) /dev/ttyUSB0 RTU 11 03 80 00 00 05 " + READ[-2:].hex(" ").upper()
HALF_A_WRITE_LINE = "(1765360215.250000) /dev/ttyUSB0 RAW FF 06 09 12 00 06"


def _serial_capture(tmp_path) -> Capture:
    return Capture(ListenSpec("mock-uart", "/dev/ttyUSB0", 115_200), tmp_path / "captures")


def test_a_serial_line_is_recorded_one_line_per_frame_and_per_run_of_bytes_that_formed_none(line, tmp_path):
    capture = _serial_capture(tmp_path)
    capture.open()
    try:
        line.inject(READ + b"\x00" + WRITE)
        _wait(lambda: capture.total == 3)
        drained = capture.drain()
        assert [(r.framed, r.data) for r in drained.records] == [
            (True, READ),
            (False, b"\x00"),
            (True, WRITE),
        ]
    finally:
        assert capture.close()
    assert capture.file.read_text(encoding="ascii").splitlines() == [
        READ_LINE,
        "(1765360215.250000) /dev/ttyUSB0 RAW 00",
        "(1765360215.250000) /dev/ttyUSB0 RTU FF 06 09 12 00 06 " + WRITE[-2:].hex(" ").upper(),
    ]
    assert capture.file.name.endswith("-_dev_ttyUSB0.log") and _files(tmp_path) == [capture.file.name]
    assert (capture.bitrate, capture.lost, capture.size) == (115_200, 0, capture.file.stat().st_size)
    assert (line.opened, line.closed) == (1, 1) and ended_by(capture.drain().failure) is Ended.CLOSED


def test_bytes_of_an_unfinished_frame_are_in_the_file_when_the_capture_is_closed_on_a_busy_line(
    line, tmp_path, monkeypatch
):
    open_source = listen._open_source

    def closed_while_a_frame_is_half_read(spec):
        source = open_source(spec)
        read = source.read

        def read_then_close(timeout):
            records = read(timeout)
            capture.close(timeout=0)
            return records

        source.read = read_then_close
        return source

    monkeypatch.setattr(listen, "_open_source", closed_while_a_frame_is_half_read)
    line.inject(READ + WRITE[:6])
    capture = _serial_capture(tmp_path)
    capture.open()
    _wait(lambda: capture.drain().ended)
    assert capture.file.read_text(encoding="ascii").splitlines() == [READ_LINE, HALF_A_WRITE_LINE]
    assert (capture.total, capture.size) == (2, capture.file.stat().st_size)
    assert capture.failure is None and line.closed == 1


def test_bytes_of_an_unfinished_frame_are_in_the_file_when_the_adapter_fails(line, tmp_path, monkeypatch):
    open_source = listen._open_source

    def gone_after_the_first_read(spec):
        source = open_source(spec)
        read = source.read

        def read_once(timeout):
            if capture.total:
                raise OSError(errno.ENODEV, "No such device")
            return read(timeout)

        source.read = read_once
        return source

    monkeypatch.setattr(listen, "_open_source", gone_after_the_first_read)
    line.inject(READ + WRITE[:6])
    capture = _serial_capture(tmp_path)
    capture.open()
    _wait(lambda: capture.drain().ended)
    assert capture.file.read_text(encoding="ascii").splitlines() == [READ_LINE, HALF_A_WRITE_LINE]
    assert ended_by(capture.drain().failure) is Ended.READ_ERROR and line.closed == 1


def test_a_can_source_holds_nothing_back(bus):
    from dexmart.transport import listen_gsusb, listen_socketcan

    pytest.importorskip("gs_usb")
    assert listen_mock.open_listener(1_000_000).held() == ()
    assert listen_socketcan.SocketCanListener(None, 1_000_000, "").held() == ()
    assert listen_gsusb.GsUsbListener(None, 1_000_000, "").held() == ()
