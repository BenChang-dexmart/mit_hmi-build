"""SOULDE USB2CAN serial transport: codec vectors from the bench, the deframer rules, and the real termios path
through a pty whose master side plays the adapter in front of a MockDrive (offline; not the real adapter)."""

import logging
import os
import select
import sys
import threading
import time

import pytest

from dexmart import Controller, mit
from dexmart import controller as controller_mod
from dexmart.errors import SafetyError
from dexmart.frame import Frame
from dexmart.transport import soulde_serial
from dexmart.transport.mock import MockDrive
from dexmart.transport.soulde_serial import (
    BOTH,
    TX_LEN,
    Deframer,
    SouldeSerialTransport,
    crc8,
    encode,
    route_channels,
)

FW = "OMS2MD1V100b 2026070210T11"  # conftest.FW


def rx17(channel: int, can_id: int, data: bytes, dlc: int | None = None, ftype: int = 0) -> bytes:
    """Adapter -> host frame, 17 bytes with the CRC at [16]."""
    body = (
        bytes([0xA9, channel])
        + can_id.to_bytes(4, "little")
        + bytes([ftype, len(data) if dlc is None else dlc])
    )
    body += data.ljust(8, b"\0")
    return body + bytes([crc8(body)])


def rx_short(channel: int, can_id: int, data: bytes) -> bytes:
    """Adapter -> host frame with dlc < 8: 9 + dlc bytes, the CRC right after the data."""
    body = bytes([0xA9, channel]) + can_id.to_bytes(4, "little") + bytes([0, len(data)]) + data
    return body + bytes([crc8(body)])


def frames(stream: bytes, channel: int = 2) -> list[Frame]:
    d = Deframer(channel)
    d.feed(stream)
    out = []
    while (f := d.take()) is not None:
        out.append(f)
    return out


def test_crc8_matches_the_vendor_manual_example():
    assert crc8(bytes.fromhex("A8 01 FF 07 00 00 00 04 FF FF 00 82")) == 0xE1


def test_encode_matches_the_bench_capture():
    out = encode(Frame(0x606, bytes.fromhex("40 00 10 00 00 00 00 00")), 2)
    assert len(out) == TX_LEN == 17
    assert out.hex(" ") == "a8 02 06 06 00 00 00 08 40 00 10 00 00 00 00 00 e0"


def test_encode_zero_pads_a_short_frame_to_17_bytes():
    out = encode(Frame(0x16, b"\x01\x02"), 1)
    assert out.hex(" ") == "a8 01 16 00 00 00 00 02 01 02 00 00 00 00 00 00 " + f"{crc8(out[:16]):02x}"


def test_adapter_reply_decodes_to_the_bench_frame():
    reply = bytes.fromhex("a9 02 86 05 00 00 00 08 43 00 10 00 92 01 02 00 5a")
    assert frames(reply) == [Frame(0x586, bytes.fromhex("43 00 10 00 92 01 02 00"))]


def test_channel_must_be_1_or_2_and_is_checked_before_the_port_opens():
    for bad in (3, "1", True, None):
        with pytest.raises(ValueError):
            encode(Frame(0x1, b""), bad)
        with pytest.raises(ValueError):
            SouldeSerialTransport("/nonexistent/ttyACM0", bad)  # raises before any open()
    with pytest.raises(ValueError):
        encode(Frame(0x1, b""), 0)  # BOTH is a transport mode, never a TX channel
    with pytest.raises(ValueError):
        SouldeSerialTransport("/nonexistent/ttyACM0", 3)
    with pytest.raises(TypeError):
        Controller.soulde_serial("/nonexistent/ttyACM0")  # channel has no default


def test_other_channel_extended_long_and_bad_crc_frames_are_dropped_then_resync():
    good = rx17(2, 0x586, bytes.fromhex("4B 0A 10 00 06 00 00 00"))
    bad_crc = bytearray(rx17(2, 0x587, b"\x01\x02"))
    bad_crc[16] ^= 0xFF
    other_channel = rx17(1, 0x588, b"\x03")
    extended = rx17(2, 0x10, b"\x04", ftype=1)  # type 1: extended, CRC valid
    too_long = rx17(2, 0x11, b"\x05", dlc=9)  # dlc 9 with a valid 17-byte CRC: consumed, not a frame
    got = frames(
        b"\x01\x02" + bytes(bad_crc) + other_channel + extended + too_long + good + rx17(2, 0x16, b"\x06")
    )
    assert got == [Frame(0x586, bytes.fromhex("4B 0A 10 00 06 00 00 00")), Frame(0x16, b"\x06")]


def test_short_dlc_replies_are_decoded_in_both_lengths():
    stream = rx_short(2, 0x586, b"\x60\x01") + rx17(2, 0x596, b"\x09\x0a")
    assert frames(stream) == [Frame(0x586, b"\x60\x01"), Frame(0x596, b"\x09\x0a")]


def test_a_single_short_reply_is_not_held_back():
    d = Deframer(2)
    d.feed(rx_short(2, 0x586, b"\x60"))  # 10 bytes, nothing after it
    assert d.take() == Frame(0x586, b"\x60")


def test_frame_split_across_reads_is_assembled():
    stream = rx17(2, 0x586, bytes.fromhex("4B 0A 10 00 06 00 00 00"))
    d = Deframer(2)
    got = []
    for i in range(len(stream)):
        d.feed(stream[i : i + 1])
        while (f := d.take()) is not None:
            got.append(f)
    assert got == [Frame(0x586, bytes.fromhex("4B 0A 10 00 06 00 00 00"))]


class FakeAdapter:
    """Master side of a pty: decodes 17-byte TX frames, hands them to the drive, writes the replies back."""

    def __init__(self, drive: MockDrive, channel: int = 2):
        self.drive = drive
        self.channel = channel
        self.master, slave = os.openpty()
        self.path = os.ttyname(slave)
        os.close(slave)  # the transport opens it by path, like /dev/ttyACM0
        self.raw: list[bytes] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        buf = bytearray()
        while not self.stop.is_set():
            if not select.select([self.master], [], [], 0.02)[0]:
                continue
            try:
                buf += os.read(self.master, 4096)
            except OSError:  # EIO while no slave is open: wait instead of spinning on the GIL
                self.stop.wait(0.01)
                continue
            while len(buf) >= TX_LEN:
                raw, buf[:] = bytes(buf[:TX_LEN]), buf[TX_LEN:]
                self.raw.append(raw)
                assert raw[0] == 0xA8
                frame = Frame(int.from_bytes(raw[2:6], "little"), raw[8 : 8 + raw[7]])
                for reply in self.drive.handle(frame):
                    os.write(self.master, rx17(self.channel, reply.can_id, reply.data))

    def unplug(self):
        self.stop.set()
        self.thread.join(1)
        os.close(self.master)


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_one_write_per_frame_of_17_bytes_with_zero_padding(monkeypatch):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    transport = SouldeSerialTransport(adapter.path, 1)
    writes = []
    real_write = os.write

    def spy(fd, data):
        if fd == transport._fd:  # only the transport's writes; the fake adapter writes to the master
            writes.append(bytes(data))
        return real_write(fd, data)

    monkeypatch.setattr(soulde_serial.os, "write", spy)
    try:
        frame = Frame(0x16, b"\x01\x02")  # dlc 2: zero padded to 17 bytes
        transport.send(frame)
        assert writes == [encode(frame, 1)] and len(writes[0]) == 17
        for _ in range(50):
            if adapter.raw:
                break
            adapter.stop.wait(0.02)
        assert adapter.raw[0] == encode(frame, 1)
    finally:
        transport.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_short_write_raises_and_is_not_retried(monkeypatch):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    transport = SouldeSerialTransport(adapter.path, 2)
    calls = []
    real_write = os.write

    def short(fd, data):
        if fd == transport._fd:
            calls.append(bytes(data))
            return len(data) - 1  # the adapter took 16 of 17 bytes
        return real_write(fd, data)

    monkeypatch.setattr(soulde_serial.os, "write", short)
    try:
        with pytest.raises(OSError, match="short write"):
            transport.send(Frame(0x606, b"\x40"))
        assert len(calls) == 1  # the result is unknown: no second write
    finally:
        transport.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_nothing_written_is_tried_again_as_a_whole_frame(monkeypatch):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    transport = SouldeSerialTransport(adapter.path, 2)
    calls = []
    real_write = os.write

    def busy_once(fd, data):
        if fd == transport._fd:
            calls.append(bytes(data))
            if len(calls) == 1:
                raise BlockingIOError()  # nothing written
            return len(data)
        return real_write(fd, data)

    monkeypatch.setattr(soulde_serial.os, "write", busy_once)
    try:
        frame = Frame(0x606, b"\x40")
        transport.send(frame)
        assert calls == [encode(frame, 2), encode(frame, 2)]
    finally:
        transport.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_two_sends_start_at_least_min_gap_apart(monkeypatch):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    transport = SouldeSerialTransport(adapter.path, 2)
    monkeypatch.setattr(soulde_serial, "_MIN_GAP", 0.05)  # long enough to measure, short enough for CI
    starts = []
    real_write = os.write

    def spy(fd, data):
        if fd == transport._fd:
            starts.append(time.monotonic())
        return real_write(fd, data)

    monkeypatch.setattr(soulde_serial.os, "write", spy)
    try:
        transport.send(Frame(0x16, b"\x01\x02"))  # not an SDO request: the mock drive ignores it
        transport.send(Frame(0x16, b"\x03\x04"))
        assert len(starts) == 2 and starts[1] - starts[0] >= 0.045
    finally:
        transport.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_controller_over_pty_reads_identity_on_channel_2(verified_model):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW), channel=2)
    controller = Controller.soulde_serial(adapter.path, 2, sdo_timeout=2.0)  # slack for a loaded CI
    try:
        motor = controller.add_motor(6, verified_model)
        assert motor.identity.firmware_version == FW
    finally:
        controller.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="termios")
def test_permission_denied_names_the_fix(monkeypatch):
    def deny(*args):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(soulde_serial.os, "open", deny)
    with pytest.raises(PermissionError, match="udev rule.*dialout"):
        soulde_serial._open_tty("/dev/ttyACM9", 115200)


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_port_has_one_owner_and_is_free_again_after_close():
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    first = SouldeSerialTransport(adapter.path, 1)
    try:
        with pytest.raises(OSError, match="in use"):
            SouldeSerialTransport(
                adapter.path, 2
            )  # the second channel of the same adapter needs its own owner
    finally:
        first.close()
    SouldeSerialTransport(adapter.path, 2).close()
    adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_pacing_is_measured_from_the_attempt_that_went_out(monkeypatch):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    transport = SouldeSerialTransport(adapter.path, 2)
    times = []
    real_write = os.write

    def busy_then_ok(fd, data):
        if fd == transport._fd:
            times.append(time.monotonic())
            if len(times) == 1:
                time.sleep(0.02)  # the retry comes later
                raise BlockingIOError()
            return len(data)
        return real_write(fd, data)

    monkeypatch.setattr(soulde_serial.os, "write", busy_then_ok)
    try:
        transport.send(Frame(0x606, b"\x40"))
        assert len(times) == 2
        assert transport._last_start >= times[1] - 0.001  # stamped for the successful attempt, not the first
        assert transport._last_start >= times[0] + 0.02
    finally:
        transport.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_close_sends_the_disable_before_the_port_leaves(verified_model):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW), channel=1)
    controller = Controller.soulde_serial(adapter.path, 1, sdo_timeout=2.0)  # slack for a loaded CI
    try:
        motor = controller.add_motor(6, verified_model)
        motor.prepare()
        motor.enable()
    finally:
        controller.close()
    for _ in range(100):  # the adapter thread may not have read the FD yet (a pty does not drain)
        if adapter.drive.mit_frames and adapter.drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE:
            break
        adapter.stop.wait(0.02)
    adapter.unplug()
    assert adapter.drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE  # FD written before the port closed


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_raw_bytes_pass_unchanged_hang_up_raises_and_close_is_safe_twice():
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW), channel=2)
    transport = SouldeSerialTransport(adapter.path, 2)
    try:
        # the frame bytes include LF CR XON XOFF ^C ^Z DEL: the port must be in raw mode
        frame = Frame(0x606, b"\x0a\x0d\x11\x13\x03\x1a\x7f\xff")
        transport.send(frame)
        for _ in range(50):
            if adapter.raw:
                break
            adapter.stop.wait(0.02)
        assert adapter.raw[0] == encode(frame, 2)
        assert transport.recv(2.0) is not None  # the mock answers (SDO abort)
        adapter.unplug()
        with pytest.raises(OSError):
            transport.recv(0.5)  # adapter gone: OSError, not None
    finally:
        transport.close()
        transport.close()  # idempotent
    with pytest.raises(OSError, match="closed"):
        transport.send(Frame(0x606, b"\x40"))


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_a_regular_file_is_not_a_serial_port(tmp_path):
    path = tmp_path / "ttyACM0"
    path.write_bytes(b"")
    with pytest.raises(OSError):
        SouldeSerialTransport(str(path), 1)


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_close_waits_a_bounded_time_for_queued_bytes(monkeypatch):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    transport = SouldeSerialTransport(adapter.path, 1)
    monkeypatch.setattr(soulde_serial, "_DRAIN_TIMEOUT", 0.2)
    monkeypatch.setattr(SouldeSerialTransport, "_out_waiting", lambda self: 1)  # the adapter never drains
    started = time.monotonic()
    transport.close()  # must return: bounded drain
    elapsed = time.monotonic() - started
    assert 0.15 <= elapsed < 1.5
    adapter.unplug()


UPLOAD_1000H = bytes.fromhex("40 00 10 00 00 00 00 00")


def test_route_nmt_and_sync_go_to_both_channels():
    assert route_channels(Frame(0x000, b"\x01\x05"), {}, set()) == [1, 2]
    assert route_channels(Frame(0x080, b""), {6: 1}, {5}) == [1, 2]


def test_route_a_known_node_goes_to_its_channel_only():
    route = {6: 1, 5: 2}
    assert route_channels(Frame(0x606, UPLOAD_1000H), route, set()) == [1]  # SDO
    assert route_channels(Frame(0x205, b"\x00"), route, set()) == [2]  # RPDO of node 5
    assert route_channels(Frame(5, b"\x00" * 8), route, set()) == [2]  # MIT command id = node


def test_route_read_of_an_unknown_node_goes_to_both_and_other_frames_are_refused():
    assert route_channels(Frame(0x607, UPLOAD_1000H), {}, set()) == [1, 2]  # upload request
    assert route_channels(Frame(0x607, b"\x80" + bytes(7)), {}, set()) == [1, 2]  # client abort
    for frame in (
        Frame(0x607, b"\x2f" + bytes(7)),  # SDO download of an unknown node
        Frame(0x607, b"\x40\x00"),  # a read must be 8 bytes
        Frame(7, b"\x00" * 8),  # MIT command to an unknown node
        Frame(7, mit.ENTER_MOTOR_MODE),  # enter motor mode to an unknown node
        Frame(7, mit.SET_ZERO),  # set zero to an unknown node
        Frame(0x600, bytes(8)),  # node 0
    ):
        with pytest.raises(OSError):
            route_channels(frame, {}, set())


def test_route_fd_is_always_allowed_and_goes_to_both_when_unknown_or_in_conflict():
    fd = Frame(6, mit.EXIT_MOTOR_MODE)
    assert route_channels(fd, {}, set()) == [1, 2]
    assert route_channels(fd, {6: 1}, set()) == [1]
    assert route_channels(fd, {6: 1}, {6}) == [1, 2]


def test_route_refuses_a_conflicting_node_except_fd():
    with pytest.raises(OSError, match="both CAN channels"):
        route_channels(Frame(0x606, UPLOAD_1000H), {6: 1}, {6})
    with pytest.raises(OSError, match="both CAN channels"):
        route_channels(Frame(6, b"\x00" * 8), {6: 1}, {6})


class TwoBusAdapter:
    """Master side of a pty in BOTH mode: each TX frame is handed to the MockDrive on its channel, and the replies
    go back on that channel. Records every TX as (channel, frame) and can inject frames on a channel."""

    def __init__(self, drives: dict[int, MockDrive]):
        self.drives = drives
        self.master, slave = os.openpty()
        self.path = os.ttyname(slave)
        os.close(slave)
        self.sent: list[tuple[int, Frame]] = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        buf = bytearray()
        while not self.stop.is_set():
            if not select.select([self.master], [], [], 0.02)[0]:
                continue
            try:
                buf += os.read(self.master, 4096)
            except OSError:
                self.stop.wait(0.01)
                continue
            while len(buf) >= TX_LEN:
                raw, buf[:] = bytes(buf[:TX_LEN]), buf[TX_LEN:]
                channel = raw[1]
                frame = Frame(int.from_bytes(raw[2:6], "little"), raw[8 : 8 + raw[7]])
                self.sent.append((channel, frame))
                drive = self.drives.get(channel)
                for reply in drive.handle(frame) if drive else []:
                    os.write(self.master, rx17(channel, reply.can_id, reply.data))

    def inject(self, channel: int, can_id: int, data: bytes):
        os.write(self.master, rx17(channel, can_id, data))

    def unplug(self):
        self.stop.set()
        self.thread.join(1)
        os.close(self.master)


def wait_sent(adapter, count: int, timeout: float = 2.0) -> None:
    """The adapter thread reads the pty asynchronously: wait until it has seen `count` TX frames."""
    deadline = time.monotonic() + timeout
    while len(adapter.sent) < count and time.monotonic() < deadline:
        time.sleep(0.01)


def recv_until(transport, can_id: int, timeout: float = 2.0) -> Frame:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        frame = transport.recv(0.2)
        if frame is not None and frame.can_id == can_id:
            return frame
    raise AssertionError(f"no frame {can_id:#x} within {timeout}s")


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_both_mode_one_controller_identifies_both_nodes_and_routes_by_channel(verified_model):
    adapter = TwoBusAdapter({1: MockDrive(6, firmware_version=FW), 2: MockDrive(5, firmware_version=FW)})
    controller = Controller(SouldeSerialTransport(adapter.path, BOTH), sdo_timeout=2.0)
    try:
        assert (
            controller.add_motor(6, verified_model).identity.firmware_version == FW
        )  # discovered on channel 1
        assert (
            controller.add_motor(5, verified_model).identity.firmware_version == FW
        )  # discovered on channel 2
        assert controller._session.transport.route == {6: 1, 5: 2}
        assert controller._session.transport.conflicts == set()
    finally:
        controller.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_both_mode_delivers_both_channels_and_sends_later_frames_on_the_known_channel():
    adapter = TwoBusAdapter({1: MockDrive(6, firmware_version=FW), 2: MockDrive(5, firmware_version=FW)})
    transport = SouldeSerialTransport(adapter.path, BOTH)
    try:
        transport.send(Frame(0x606, UPLOAD_1000H))  # unknown node: the read goes to both channels
        transport.send(Frame(0x605, UPLOAD_1000H))
        recv_until(transport, 0x586)  # node 6 answered (the mock aborts 1000h) on channel 1
        recv_until(transport, 0x585)  # node 5 answered on channel 2
        assert transport.route == {6: 1, 5: 2}
        mark = len(adapter.sent)
        transport.send(Frame(0x606, UPLOAD_1000H))
        transport.send(Frame(0x605, UPLOAD_1000H))
        wait_sent(adapter, mark + 2)
        later = adapter.sent[mark:]
        assert [(ch, f.can_id) for ch, f in later] == [(1, 0x606), (2, 0x605)]  # one channel each
        transport.send(Frame(0x000, b"\x01\x00"))  # NMT start all: both channels
        wait_sent(adapter, mark + 4)
        assert [ch for ch, f in adapter.sent[mark + 2 :] if f.can_id == 0x000] == [1, 2]
        with pytest.raises(OSError, match="no SDO reply"):
            transport.send(Frame(0x607, b"\x2f" + bytes(7)))  # unknown node 7, a write: nothing sent
        time.sleep(0.1)  # a refused frame must not show up later either
        assert len(adapter.sent) == mark + 4
    finally:
        transport.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_both_mode_second_reply_on_the_other_channel_marks_a_conflict():
    adapter = TwoBusAdapter({1: MockDrive(6, firmware_version=FW)})
    transport = SouldeSerialTransport(adapter.path, BOTH)
    try:
        transport.send(Frame(0x606, UPLOAD_1000H))  # unknown node: the upload goes out on both channels
        recv_until(transport, 0x586)
        wait_sent(adapter, 2)  # the adapter thread must have read both uploads before `mark` counts below
        assert transport.route == {6: 1}
        adapter.inject(2, 0x586, bytes.fromhex("43 00 10 00 92 01 02 00"))  # node 6 also answers on channel 2
        frame = transport.recv(1.0)
        assert frame == Frame(0x586, bytes.fromhex("43 00 10 00 92 01 02 00"))  # delivered, not dropped
        assert transport.conflicts == {6}
        with pytest.raises(OSError, match="both CAN channels"):
            transport.send(Frame(0x606, UPLOAD_1000H))
        mark = len(adapter.sent)
        transport.send(Frame(6, mit.EXIT_MOTOR_MODE))  # a disable is never blocked: both channels
        wait_sent(adapter, mark + 2)
        assert sorted(ch for ch, f in adapter.sent[mark:] if f.can_id == 6) == [1, 2]
    finally:
        transport.close()
        adapter.unplug()


def record_write_starts(monkeypatch, transport) -> list[float]:
    """monotonic() time of every os.write call on the transport's fd: the write start that _pace measures from."""
    starts = []
    real_write = os.write

    def spy(fd, data):
        if fd == transport._fd:
            starts.append(time.monotonic())
        return real_write(fd, data)

    monkeypatch.setattr(soulde_serial.os, "write", spy)
    return starts


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_both_mode_writes_to_the_other_channel_wait_the_cross_gap(monkeypatch):
    adapter = TwoBusAdapter({1: MockDrive(6, firmware_version=FW), 2: MockDrive(5, firmware_version=FW)})
    transport = SouldeSerialTransport(adapter.path, BOTH)
    monkeypatch.setattr(soulde_serial, "_MIN_GAP", 0.01)
    monkeypatch.setattr(soulde_serial, "_CROSS_GAP", 0.05)  # long enough to measure, short enough for CI
    transport.route.update({6: 1, 5: 2})
    starts = record_write_starts(monkeypatch, transport)
    try:
        transport.send(Frame(0x606, UPLOAD_1000H))  # channel 1
        transport.send(Frame(0x605, UPLOAD_1000H))  # channel 2
        wait_sent(adapter, 2)
        assert [ch for ch, _ in adapter.sent] == [1, 2]
        assert len(starts) == 2 and starts[1] - starts[0] >= 0.045
    finally:
        transport.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_both_mode_writes_to_the_same_channel_wait_only_the_min_gap(monkeypatch):
    adapter = TwoBusAdapter({1: MockDrive(6, firmware_version=FW)})
    transport = SouldeSerialTransport(adapter.path, BOTH)
    monkeypatch.setattr(soulde_serial, "_MIN_GAP", 0.01)
    monkeypatch.setattr(soulde_serial, "_CROSS_GAP", 0.05)
    transport.route.update({6: 1})
    starts = record_write_starts(monkeypatch, transport)
    try:
        transport.send(Frame(0x606, UPLOAD_1000H))
        transport.send(Frame(0x606, UPLOAD_1000H))
        assert len(starts) == 2 and 0.009 <= starts[1] - starts[0] < 0.03
    finally:
        transport.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_both_mode_broadcast_writes_wait_the_cross_gap_between_channels(monkeypatch):
    adapter = TwoBusAdapter({1: MockDrive(6, firmware_version=FW), 2: MockDrive(5, firmware_version=FW)})
    transport = SouldeSerialTransport(adapter.path, BOTH)
    monkeypatch.setattr(soulde_serial, "_MIN_GAP", 0.01)
    monkeypatch.setattr(soulde_serial, "_CROSS_GAP", 0.05)
    starts = record_write_starts(monkeypatch, transport)
    try:
        transport.send(Frame(7, mit.EXIT_MOTOR_MODE))  # FD to an unknown node: both channels
        wait_sent(adapter, 2)
        assert [ch for ch, _ in adapter.sent] == [1, 2]
        assert len(starts) == 2 and starts[1] - starts[0] >= 0.045
    finally:
        transport.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_single_channel_spacing_is_the_min_gap_only(monkeypatch):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    transport = SouldeSerialTransport(adapter.path, 2)
    monkeypatch.setattr(soulde_serial, "_MIN_GAP", 0.01)
    monkeypatch.setattr(soulde_serial, "_CROSS_GAP", 0.05)
    starts = record_write_starts(monkeypatch, transport)
    try:
        transport.send(Frame(0x16, b"\x01\x02"))
        transport.send(Frame(0x16, b"\x03\x04"))
        assert len(starts) == 2 and 0.009 <= starts[1] - starts[0] < 0.03
    finally:
        transport.close()
        adapter.unplug()


# SOULDE auto Pre-operational (Controller.soulde_serial, auto_preop): nothing is sent at open. NMT Enter
# Pre-operational to node 0 goes out on the channel of a TPDO, at most once a second per channel (controller.py).
PREOP = Frame(0x000, b"\x80\x00")
START = Frame(0x000, b"\x01\x06")


def two_drive_adapter() -> TwoBusAdapter:
    return TwoBusAdapter({1: MockDrive(6, firmware_version=FW), 2: MockDrive(5, firmware_version=FW)})


def settle(seconds: float = 0.15) -> None:
    """The adapter threads read the pty asynchronously: a frame that must not appear would show up in this time."""
    time.sleep(seconds)


def wait_dropped(controller, count: int, timeout: float = 2.0) -> None:
    """Until the RX thread has routed `count` frames that had no handler, so an injected frame went through the tap."""
    deadline = time.monotonic() + timeout
    while controller.session.dropped < count and time.monotonic() < deadline:
        time.sleep(0.01)
    assert controller.session.dropped >= count


class FakeClock:
    now = 100.0

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    """Moves the controller's clock (controller._monotonic) only; pacing and the polling loops keep the real one."""
    fake = FakeClock()
    monkeypatch.setattr(controller_mod, "_monotonic", lambda: fake.now)
    return fake


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
@pytest.mark.parametrize("channel", [1, 2, BOTH])
def test_open_sends_no_pre_operational_and_a_tpdo_sends_one_on_its_channel(channel):
    adapter = two_drive_adapter()
    controller = Controller.soulde_serial(adapter.path, channel, sdo_timeout=2.0)
    try:
        settle()
        assert adapter.sent == []  # nothing at open, whichever channel was selected
        tpdo_channel = 2 if channel == 2 else 1
        adapter.inject(tpdo_channel, 0x184, bytes(8))  # the first TPDO is answered at once
        wait_sent(adapter, 1)
        settle()
        assert adapter.sent == [(tpdo_channel, PREOP)]
    finally:
        controller.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_first_tpdo_after_open_is_answered_at_once_and_the_next_one_waits_a_second(clock):
    adapter = two_drive_adapter()
    controller = Controller.soulde_serial(adapter.path, BOTH, sdo_timeout=2.0)
    try:
        settle()
        assert adapter.sent == []  # no broadcast at open, so no earlier send on channel 1 to wait for
        adapter.inject(1, 0x184, bytes(8))  # TPDO1 of node 4 is answered at once
        wait_sent(adapter, 1)
        settle()
        assert adapter.sent == [(1, PREOP)]
        adapter.inject(1, 0x184, bytes(8))  # same second: nothing
        wait_dropped(controller, 2)
        settle()
        assert adapter.sent == [(1, PREOP)]
        clock.advance(1.1)
        adapter.inject(1, 0x184, bytes(8))
        wait_sent(adapter, 2)
        settle()
        assert adapter.sent[1:] == [(1, PREOP)]
    finally:
        controller.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_tpdo_re_sends_pre_operational_on_its_channel_at_most_once_a_second(clock, caplog):
    caplog.set_level(logging.WARNING, logger="dexmart.controller")
    adapter = two_drive_adapter()
    controller = Controller.soulde_serial(adapter.path, BOTH, sdo_timeout=2.0)
    try:
        adapter.inject(1, 0x184, bytes(8))
        wait_sent(adapter, 1)
        settle()
        assert adapter.sent == [(1, PREOP)]  # only on the channel the TPDO came in on
        adapter.inject(1, 0x184, bytes(8))  # same channel, same second: nothing
        wait_dropped(controller, 2)
        settle()
        assert adapter.sent == [(1, PREOP)]
        adapter.inject(2, 0x284, bytes(8))  # channel 2 has its own timer
        wait_sent(adapter, 2)
        settle()
        assert adapter.sent[1:] == [(2, PREOP)]
        clock.advance(1.1)
        adapter.inject(1, 0x184, bytes(8))  # more than a second after the first re-send
        wait_sent(adapter, 3)
        settle()
        assert adapter.sent[2:] == [(1, PREOP)]
    finally:
        controller.close()
        adapter.unplug()
    resent = [r.getMessage() for r in caplog.records if "re-sent" in r.getMessage()]
    assert len(resent) == 3 and "channel 1" in resent[0] and "0x184" in resent[0]
    assert "channel 2" in resent[1] and "0x284" in resent[1]


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_nmt_start_turns_the_re_send_off_for_this_controller(clock):
    adapter = two_drive_adapter()
    controller = Controller.soulde_serial(adapter.path, 1, sdo_timeout=2.0)
    try:
        adapter.inject(1, 0x184, bytes(8))
        wait_sent(adapter, 1)
        settle()
        assert adapter.sent == [(1, PREOP)]  # the re-send works until nmt_start
        clock.advance(1.1)
        adapter.inject(1, 0x184, bytes(8))
        wait_sent(adapter, 2)
        settle()
        assert adapter.sent[1:] == [(1, PREOP)]
        controller.nmt_start(6, confirm=True)  # the caller wants Operational (PDOs) on purpose
        mark = len(adapter.sent)
        wait_sent(adapter, mark + 1)
        clock.advance(1.1)
        adapter.inject(1, 0x184, bytes(8))
        wait_dropped(controller, 3)
        settle()
        assert adapter.sent[mark:] == [(1, START)]  # the START only; no Pre-operational after it
    finally:
        controller.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_refused_nmt_start_leaves_the_re_send_on(clock):
    adapter = two_drive_adapter()
    controller = Controller.soulde_serial(adapter.path, 1, sdo_timeout=2.0)
    try:
        settle()
        with pytest.raises(SafetyError):
            controller.nmt_start(6)  # no confirm: refused before anything is sent
        clock.advance(1.1)
        adapter.inject(1, 0x184, bytes(8))
        wait_sent(adapter, 1)
        settle()
        assert adapter.sent == [(1, PREOP)]  # the refused START sent nothing, and the re-send is still on
    finally:
        controller.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_auto_preop_false_sends_nothing_at_open_or_on_a_tpdo(clock):
    adapter = two_drive_adapter()
    controller = Controller.soulde_serial(adapter.path, BOTH, auto_preop=False, sdo_timeout=2.0)
    try:
        settle()
        assert adapter.sent == []
        clock.advance(5.0)
        adapter.inject(1, 0x184, bytes(8))
        wait_dropped(controller, 1)
        settle()
        assert adapter.sent == []
    finally:
        controller.close()
        adapter.unplug()


# node-0 "TPDO", RPDO, EMCY, SDO reply and heartbeat ids: none of them may trigger a re-send
@pytest.mark.skipif(sys.platform == "win32", reason="pty")
@pytest.mark.parametrize("can_id", [0x180, 0x205, 0x085, 0x0FF, 0x586, 0x5FF, 0x706, 0x77F])
def test_frames_that_are_not_tpdos_do_not_trigger_a_re_send(clock, can_id):
    adapter = two_drive_adapter()
    controller = Controller.soulde_serial(adapter.path, 1, sdo_timeout=2.0)
    try:
        settle()
        clock.advance(1.1)
        adapter.inject(1, can_id, bytes(8))
        wait_dropped(controller, 1)
        settle()
        assert adapter.sent == []  # not a TPDO: nothing is sent at open or for this frame
        adapter.inject(1, 0x184, bytes(8))  # control: a TPDO on the same channel does trigger
        wait_sent(adapter, 1)
        settle()
        assert adapter.sent == [(1, PREOP)]
    finally:
        controller.close()
        adapter.unplug()


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_tpdo_of_an_added_motor_still_triggers_the_re_send(clock, verified_model):
    adapter = two_drive_adapter()
    controller = Controller.soulde_serial(adapter.path, 1, sdo_timeout=2.0)
    try:
        controller.add_motor(4, verified_model)  # subscribes 0x184, so that frame takes the handler branch
        settle()
        assert adapter.sent == []
        clock.advance(1.1)
        adapter.inject(1, 0x184, bytes(8))
        wait_sent(adapter, 1)
        settle()
        assert adapter.sent == [(1, PREOP)]
    finally:
        controller.close()
        adapter.unplug()


@pytest.mark.parametrize(
    "can_id, is_tpdo",
    [
        (0x180, False),
        (0x181, True),
        (0x1FF, True),
        (0x200, False),
        (0x280, False),
        (0x281, True),
        (0x2FF, True),
        (0x300, False),
        (0x380, False),
        (0x381, True),
        (0x3FF, True),
        (0x400, False),
        (0x480, False),
        (0x481, True),
        (0x4FF, True),
        (0x500, False),
    ],
)
def test_tpdo_cob_id_ranges(can_id, is_tpdo):
    assert controller_mod._is_tpdo_cob(can_id) is is_tpdo


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_open_writes_nothing_so_an_adapter_that_refuses_frames_still_opens(monkeypatch):
    adapter = two_drive_adapter()

    def refuse(self, frame, channel):
        raise OSError("adapter refused the frame")

    monkeypatch.setattr(SouldeSerialTransport, "send_on_channel", refuse)
    controller = Controller.soulde_serial(adapter.path, 1, sdo_timeout=2.0)  # no write at open, so no error
    try:
        settle()
        assert adapter.sent == []
    finally:
        monkeypatch.undo()
        controller.close()
        adapter.unplug()
