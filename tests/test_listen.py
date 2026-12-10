import errno
import json
import os
import threading
import time
from collections import namedtuple

import pytest

from dexmart import listen
from dexmart.busrecord import EFF_FLAG, ERR_FLAG, RTR_FLAG, BusRecord
from dexmart.listen import Capture, ListenRefused, ListenSpec, Refusal
from dexmart.transport import listen_mock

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


def _sidecar(capture):
    return capture.file.with_suffix(".meta.json")


def _meta(capture):
    return json.loads(_sidecar(capture).read_text(encoding="utf-8"))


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
    meta = json.loads(capture.file.with_suffix(".meta.json").read_text(encoding="utf-8"))
    assert (meta["backend"], meta["channel"], meta["bitrate"]) == ("mock", "can0", 1_000_000)
    assert (meta["frames"], meta["lost"], meta["stop_reason"]) == (3001, 0, "closed")
    assert meta["listen_only_proof"] and meta["started"] <= meta["stopped"]
    assert capture.drain().ended and not _listen_threads()


def test_a_recording_has_no_sidecar_until_it_has_stopped(bus, tmp_path):
    capture = _capture(tmp_path)
    capture.open()
    try:
        bus.inject(0x186, b"\x01")
        _wait(lambda: capture.total == 1)
        assert _files(tmp_path) == [capture.file.name]
    finally:
        capture.close()
    assert _files(tmp_path) == [capture.file.name, _sidecar(capture).name]
    assert _meta(capture)["file"] == capture.file.name


def test_a_sidecar_an_older_recording_left_is_not_taken_for_the_new_one(bus, tmp_path):
    capture = _capture(tmp_path)
    older = _sidecar(capture)
    older.parent.mkdir(parents=True)
    older.write_text('{"stop_reason": "closed"}\n', encoding="utf-8")
    capture.open()
    try:
        assert _sidecar(capture) != older and not _sidecar(capture).exists()
    finally:
        capture.close()
    assert older.read_text(encoding="utf-8") == '{"stop_reason": "closed"}\n'
    assert _meta(capture)["file"] == capture.file.name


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
    assert _files(tmp_path) == [capture.file.name, capture.file.with_suffix(".meta.json").name]


def test_each_backend_opens_its_own_listener_and_nothing_else(monkeypatch):
    from dexmart.transport import listen_gsusb, listen_socketcan

    opened = []
    monkeypatch.setattr(listen_gsusb, "open_listener", lambda *a: opened.append(("gs_usb", *a)))
    monkeypatch.setattr(listen_socketcan, "open_listener", lambda *a: opened.append(("socketcan", *a)))
    listen._open_source(ListenSpec("gs_usb", "1", 500_000))
    listen._open_source(ListenSpec("socketcan", "can1", 250_000))
    assert opened == [("gs_usb", 1, 500_000), ("socketcan", "can1", 250_000)]
    for spec in (ListenSpec("gs_usb", "can0", 500_000), ListenSpec("gs_usb", "", 500_000)):
        with pytest.raises(ListenRefused) as refused:
            listen._open_source(spec)
        assert refused.value.reason is Refusal.NO_ADAPTER
    assert len(opened) == 2


def test_a_refused_open_leaves_no_file_and_no_thread(bus, tmp_path):
    bus.offers_listen_only = False
    capture = _capture(tmp_path)
    with pytest.raises(ListenRefused) as refused:
        capture.open()
    assert refused.value.reason is Refusal.NO_LISTEN_ONLY
    assert _files(tmp_path) == [] and capture.drain().ended and not _listen_threads()
    assert (bus.opened, bus.closed) == (0, 0) and capture.close()


def test_a_link_type_that_cannot_listen_is_refused(bus, tmp_path):
    capture = _capture(tmp_path, backend="uart")
    with pytest.raises(ListenRefused) as refused:
        capture.open()
    assert refused.value.reason is Refusal.BACKEND and _files(tmp_path) == []


def test_the_file_exists_before_the_adapter_is_opened_and_an_older_file_is_never_overwritten(
    bus, tmp_path, monkeypatch
):
    capture = _capture(tmp_path)
    capture.file.parent.mkdir(parents=True)
    capture.file.write_text("older\n", encoding="ascii")
    older = capture.file
    seen = []
    open_source = listen._open_source

    def spy(spec):
        seen.append(_files(tmp_path))
        return open_source(spec)

    monkeypatch.setattr(listen, "_open_source", spy)
    bus.inject(0x186, b"\x01")
    capture.open()
    _wait(lambda: capture.total == 1)
    capture.close()
    assert capture.file != older and older.read_text(encoding="ascii") == "older\n"
    assert capture.file.name in seen[0] and capture.file.read_text(encoding="ascii").endswith("186#01\n")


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
    meta = json.loads(capture.file.with_suffix(".meta.json").read_text(encoding="utf-8"))
    assert meta["frames"] == 3 and "OSError" in meta["stop_reason"]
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


def test_the_file_is_complete_before_a_slow_adapter_close_and_the_sidecar_comes_after_it(
    bus, tmp_path, monkeypatch
):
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
        assert _files(tmp_path) == [capture.file.name]
    finally:
        release.set()
    assert capture.close() and (bus.opened, bus.closed) == (1, 1)
    meta = _meta(capture)
    assert (meta["frames"], meta["stop_reason"]) == (3, "closed") and meta["stopped"]


def test_an_error_the_adapter_gives_only_at_its_close_is_the_stop_reason(bus, tmp_path, monkeypatch):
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
    meta = _meta(capture)
    assert meta["stop_reason"] == f"OSError: {failure}" and meta["frames"] == 1


def test_a_sidecar_that_cannot_be_put_in_place_leaves_none_and_ends_the_capture_as_failed(
    bus, tmp_path, monkeypatch
):
    def fails(*_a):
        raise OSError(errno.EIO, "Input/output error")

    capture = _capture(tmp_path)
    capture.open()
    bus.inject(0x186, b"\x01")
    _wait(lambda: capture.total == 1)
    monkeypatch.setattr(listen.os, "replace", fails)
    assert capture.close() and (bus.opened, bus.closed) == (1, 1)
    failure = capture.drain().failure
    assert isinstance(failure, OSError) and failure.errno == errno.EIO
    assert _files(tmp_path) == [capture.file.name]


@pytest.mark.parametrize("step", ["flush", "fsync"])
def test_a_tail_that_did_not_reach_the_disk_is_the_stop_reason(bus, tmp_path, monkeypatch, step):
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
    meta = _meta(capture)
    assert meta["stop_reason"] == f"OSError: {failure}" and meta["frames"] == 1 and meta["stopped"]


def test_frames_lost_before_the_host_read_them_are_counted(bus, tmp_path):
    capture = _capture(tmp_path)
    capture.open()
    bus.inject(ERR_FLAG | 0x004, bytes.fromhex("0001000000000000"))
    bus.inject(0x186, b"\x01")
    _wait(lambda: capture.total == 2)
    capture.close()
    meta = json.loads(capture.file.with_suffix(".meta.json").read_text(encoding="utf-8"))
    assert (meta["frames"], meta["lost"]) == (2, 1)
