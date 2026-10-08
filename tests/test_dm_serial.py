"""DaMiao USB2CAN serial transport: codec cases, and the real termios path through a pty whose master side plays
the adapter in front of a MockDrive (offline; not the real adapter)."""

import os
import select
import sys
import threading

import pytest

from dexmart import Controller, mit
from dexmart.frame import Frame
from dexmart.transport.dm_serial import TX_LEN, Deframer, DmSerialTransport, encode
from dexmart.transport.mock import MockDrive

FW = "OMS2MD1V100b 2026070210T11"  # conftest.FW


def rx(can_id: int, data: bytes, flags_extra: int = 0, kind: int = 0x11) -> bytes:
    """One adapter -> host frame as motorbridge parses it."""
    return (
        bytes([0xAA, kind, len(data) | flags_extra])
        + can_id.to_bytes(4, "little")
        + data.ljust(8, b"\0")
        + b"\x55"
    )


def test_encode_matches_motorbridge_layout():
    out = encode(Frame(0x606, bytes.fromhex("40 0A 10 00")))
    assert len(out) == TX_LEN
    assert out.hex(" ") == (
        "55 aa 1e 03 01 00 00 00 0a 00 00 00 00 06 06 00 00 00 04 00 00 40 0a 10 00 00 00 00 00 00"
    )


def frames(stream: bytes) -> list[Frame]:
    d = Deframer()
    d.feed(stream)
    out = []
    while (f := d.take()) is not None:
        out.append(f)
    return out


def test_deframer_resyncs_and_drops_what_the_sdk_does_not_speak():
    good = rx(0x586, bytes.fromhex("4B 0A 10 00 06 00 00 00"))
    d = Deframer()
    d.feed(
        b"\x01\x02"  # leading noise
        + b"\xaa\x99"
        + b"\xaa" * 14  # false start: 0xAA with a wrong type byte
        + rx(0x10, b"\xaa\x55", flags_extra=0x40)  # extended: dropped
        + rx(0x10, b"", flags_extra=0x80)  # RTR: dropped
        + good[:7]
    )
    assert d.take() is None  # half a frame waits for the rest
    d.feed(good[7:] + rx(0x16, b"\x01\x02\x03"))
    assert d.take() == Frame(0x586, bytes.fromhex("4B 0A 10 00 06 00 00 00"))
    assert d.take() == Frame(0x16, b"\x01\x02\x03")  # dlc < 8 keeps only dlc bytes
    assert d.take() is None and d.buf == bytearray()


def test_deframer_bad_trailer_drops_one_byte_and_finds_the_next_frame():
    bad = bytearray(rx(0x586, b"\xaa" * 8))
    bad[-1] = 0x00
    assert frames(bytes(bad) + rx(0x586, b"\x60")) == [Frame(0x586, b"\x60")]


def test_deframer_out_of_sync_does_not_assemble_a_frame_across_two():
    """Opened mid-frame: the tail 'AA 11 08 16 00 00 00 55' of one frame plus the next frame's data[0] = 0x55
    looks like a frame to id 0x16. The next header must follow before a candidate is trusted."""
    first = rx(0x586, bytes.fromhex("01 AA 11 08 16 00 00 00"))
    second = rx(0x586, bytes.fromhex("55 01 02 03 04 05 06 07"))
    third = rx(0x596, b"\x09")
    got = frames(first[8:] + second + third)
    assert got == [Frame(0x586, second[7:15]), Frame(0x596, b"\x09")]


def test_deframer_single_reply_is_not_held_back():
    d = Deframer()
    d.feed(rx(0x586, b"\x60"))  # one SDO reply, nothing after it
    assert d.take() == Frame(0x586, b"\x60")


class FakeAdapter:
    """Master side of a pty: decodes 30-byte TX frames, hands them to the drive, writes the replies back."""

    def __init__(self, drive: MockDrive):
        self.drive = drive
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
                assert raw[:4] == b"\x55\xaa\x1e\x03"
                frame = Frame(int.from_bytes(raw[13:17], "little"), raw[21 : 21 + raw[18]])
                for reply in self.drive.handle(frame):
                    os.write(self.master, rx(reply.can_id, reply.data))

    def unplug(self):
        self.stop.set()
        self.thread.join(1)
        os.close(self.master)


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_controller_over_pty_reads_identity_and_close_sends_the_disable(verified_model):
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    controller = Controller.dm_serial(adapter.path, sdo_timeout=2.0)  # slack for a loaded CI
    try:
        motor = controller.add_motor(6, verified_model)
        assert motor.identity.firmware_version == FW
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
def test_binary_bytes_pass_unchanged_and_unplug_raises():
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    transport = DmSerialTransport(adapter.path)
    try:
        frame = Frame(0x606, b"\x0a\x0d\x11\x13\x03\x1a\x7f\xff")  # LF CR XON XOFF ^C ^Z DEL: raw mode
        transport.send(frame)
        for _ in range(50):
            if adapter.raw:
                break
            adapter.stop.wait(0.02)
        assert adapter.raw[0] == encode(frame)
        assert transport.recv(2.0) is not None  # the mock answers (SDO abort)
        adapter.unplug()
        with pytest.raises(OSError):
            transport.recv(0.5)
    finally:
        transport.close()
        transport.close()  # idempotent


@pytest.mark.skipif(sys.platform == "win32", reason="pty")
def test_port_has_one_owner_and_is_free_again_after_close():
    adapter = FakeAdapter(MockDrive(6, firmware_version=FW))
    first = DmSerialTransport(adapter.path)
    try:
        with pytest.raises(OSError, match="in use"):
            DmSerialTransport(adapter.path)
    finally:
        first.close()
    DmSerialTransport(adapter.path).close()
    adapter.unplug()
