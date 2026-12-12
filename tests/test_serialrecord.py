import random
import struct

import pytest

from dexmart import modbus
from dexmart.serialrecord import RtuSplitter, SerialRecord

T0 = 1765360215.0


def rtu(body: bytes) -> bytes:
    return body + struct.pack("<H", modbus.crc16(body))


READ_5 = modbus.read_request(0x11, 0x8000, 5)
REPLY_5 = rtu(bytes([0x11, 3, 10]) + bytes(range(10)))
WRITE = modbus.write_request(0xFF, 0x0912, 6)
EXCEPTION = rtu(bytes([0x11, 0x83, 2]))
MULTI_DRIVE = rtu(modbus.multidrive_body([(1, 6, 0, 0), (2, 10, 300, 0)]))
EVERY_SHAPE = {
    "read coils request": rtu(bytes([1, 1, 0, 0, 0, 9])),
    "read coils reply": rtu(bytes([1, 1, 2, 0xFF, 0x01])),
    "read discrete inputs reply": rtu(bytes([1, 2, 1, 0x05])),
    "read holding registers request": READ_5,
    "read holding registers reply": REPLY_5,
    "one-register reply, shorter than a request": rtu(bytes([0x11, 3, 2, 0x12, 0x34])),
    "largest read reply": rtu(bytes([1, 3, 250]) + bytes(250)),
    "read input registers request": rtu(bytes([1, 4, 0x10, 0, 0, 2])),
    "write coil": rtu(bytes([1, 5, 0, 3, 0xFF, 0])),
    "write register": WRITE,
    "write coils request": rtu(bytes([1, 15, 0, 0, 0, 10, 2, 0xFF, 0x03])),
    "write registers request": rtu(bytes([1, 16, 0x09, 0x12, 0, 2, 4, 0, 1, 0, 2])),
    "write registers reply": rtu(bytes([1, 16, 0x09, 0x12, 0, 2])),
    "exception": EXCEPTION,
    "Multi-Drive broadcast": MULTI_DRIVE,
    "Multi-Drive Lite broadcast": rtu(modbus.multidrive_body([(3, 1, 500, 0)], lite=True)),
}


def framed(data: bytes, t: float = T0) -> SerialRecord:
    return SerialRecord(t, True, data)


def unframed(data: bytes, t: float = T0) -> SerialRecord:
    return SerialRecord(t, False, data)


def test_a_request_and_its_reply_in_one_read_are_two_frames():
    splitter = RtuSplitter()
    assert splitter.feed(READ_5 + REPLY_5, T0) == [framed(READ_5), framed(REPLY_5)]
    assert splitter.flush() == []


@pytest.mark.parametrize("frame", EVERY_SHAPE.values(), ids=EVERY_SHAPE.keys())
def test_every_frame_shape_it_knows_is_one_frame_however_the_reads_cut_it(frame):
    assert RtuSplitter().feed(frame, T0) == [framed(frame)]
    for cut in range(1, len(frame)):
        splitter = RtuSplitter()
        assert splitter.feed(frame[:cut], T0) == []
        assert splitter.feed(frame[cut:], T0 + 0.016) == [framed(frame)], cut


def test_a_frame_carries_the_time_its_first_byte_was_read():
    splitter = RtuSplitter()
    assert splitter.feed(READ_5 + REPLY_5[:4], T0) == [framed(READ_5)]
    assert splitter.feed(REPLY_5[4:9], T0 + 0.016) == []
    assert splitter.feed(REPLY_5[9:] + WRITE, T0 + 0.032) == [framed(REPLY_5), framed(WRITE, T0 + 0.032)]


def test_a_noise_byte_before_a_frame_is_recorded_and_the_frame_is_still_found():
    assert RtuSplitter().feed(b"\x00" + READ_5 + WRITE, T0) == [
        unframed(b"\x00"),
        framed(READ_5),
        framed(WRITE),
    ]


def test_bytes_that_look_like_the_start_of_a_long_reply_wait_for_it_and_are_recorded_when_it_never_comes():
    splitter = RtuSplitter()
    looks_like_a_245_byte_reply = bytes([0x01, 0x03, 0xF0])
    assert splitter.feed(looks_like_a_245_byte_reply + WRITE, T0) == []
    assert splitter.flush() == [unframed(looks_like_a_245_byte_reply), framed(WRITE)]
    assert splitter.flush() == []


def test_the_wait_ends_by_itself_once_the_bytes_that_could_have_completed_it_are_there():
    splitter = RtuSplitter()
    stream = bytes([0x01, 0x03, 0xF0]) + (WRITE + READ_5) * 16
    records = splitter.feed(stream, T0)
    assert records[0] == unframed(bytes([0x01, 0x03, 0xF0]))
    assert records[1:] == [framed(WRITE), framed(READ_5)] * 16


def test_a_frame_with_a_wrong_check_is_recorded_as_bytes():
    damaged = READ_5[:-1] + bytes([READ_5[-1] ^ 0x01])
    splitter = RtuSplitter()
    assert splitter.feed(damaged, T0) == [] and splitter.flush() == [unframed(damaged)]


@pytest.mark.parametrize(
    "stranger",
    [
        rtu(bytes([0x11, 0x2B, 0x0E, 0x01, 0x00])),
        rtu(bytes([0x11, 0xAB, 0x02])),
        rtu(bytes([0x00, 0x65, 9]) + bytes(54)),
        rtu(bytes([0x01, 0x03, 252]) + bytes(252)),
        b":1103800000056C\r\n",
    ],
    ids=["function 2Bh", "exception to 2Bh", "9 Multi-Drive rows", "257 bytes", "Modbus ASCII"],
)
def test_a_frame_of_a_shape_it_does_not_know_is_recorded_as_bytes(stranger):
    splitter = RtuSplitter()
    records = splitter.feed(stranger, T0) + splitter.flush()
    assert all(not record.framed for record in records)
    assert b"".join(record.data for record in records) == stranger


def test_bytes_that_form_no_frame_are_one_line_per_read_and_at_most_256_bytes_a_line():
    splitter = RtuSplitter()
    assert splitter.feed(b"\xaa\xbb", T0) == [] and splitter.feed(b"\xcc", T0 + 0.016) == []
    assert splitter.flush() == [unframed(b"\xaa\xbb"), unframed(b"\xcc", T0 + 0.016)]
    noise = bytes([0xAA]) * 600
    assert splitter.feed(noise, T0 + 1) + splitter.flush() == [
        unframed(noise[:256], T0 + 1),
        unframed(noise[:256], T0 + 1),
        unframed(noise[:88], T0 + 1),
    ]


def test_bytes_that_form_no_frame_are_given_out_when_the_next_read_comes_not_only_at_the_end():
    splitter = RtuSplitter()
    reply_of_a_shape_it_does_not_know = bytes([0x00, 0x65]) + bytes(range(0x20, 0x32))
    assert splitter.feed(reply_of_a_shape_it_does_not_know, T0) == []
    assert splitter.feed(READ_5, T0 + 0.016) == [
        unframed(reply_of_a_shape_it_does_not_know),
        framed(READ_5, T0 + 0.016),
    ]
    assert splitter.feed(b"\xaa" * 10, T0 + 1) == []
    assert splitter.feed(b"\xbb" * 10, T0 + 2) == [unframed(b"\xaa" * 10, T0 + 1)]
    assert splitter.flush() == [unframed(b"\xbb" * 10, T0 + 2)]


def test_every_byte_comes_out_once_and_in_order_whatever_the_line_carried():
    rng = random.Random(20261211)
    frames = list(EVERY_SHAPE.values())
    sent, pieces = [], []
    for _ in range(400):
        sent.append(rng.choice(frames))
        pieces.append(sent[-1])
        if rng.random() < 0.3:
            pieces.append(rng.randbytes(rng.randint(1, 12)))
    stream = b"".join(pieces)
    splitter, records, at = RtuSplitter(), [], 0
    while at < len(stream):
        size = rng.randint(1, 64)
        records += splitter.feed(stream[at : at + size], T0 + at)
        at += size
    records += splitter.flush()
    assert b"".join(record.data for record in records) == stream
    assert [record.t for record in records] == sorted(record.t for record in records)
    assert [record.data for record in records if record.framed] == sent


def test_clean_traffic_is_split_into_exactly_its_frames_whatever_the_reads_cut():
    rng = random.Random(7)
    sent = [rng.choice(list(EVERY_SHAPE.values())) for _ in range(500)]
    stream = b"".join(sent)
    splitter, records, at = RtuSplitter(), [], 0
    while at < len(stream):
        size = rng.randint(1, 40)
        records += splitter.feed(stream[at : at + size], T0)
        at += size
    records += splitter.flush()
    assert [record.data for record in records] == sent and all(record.framed for record in records)


def test_the_log_line_has_the_time_the_port_the_kind_and_the_bytes():
    assert framed(READ_5, 1765360215.123456).log_line("/dev/ttyUSB0") == (
        "(1765360215.123456) /dev/ttyUSB0 RTU 11 03 80 00 00 05 " + READ_5[-2:].hex(" ").upper()
    )
    assert unframed(b"\x00\xff", 1765360215.5).log_line("COM3") == "(1765360215.500000) COM3 RAW 00 FF"
    assert not framed(READ_5).lost


def test_a_reply_whose_first_eight_bytes_pass_as_a_request_check_is_one_reply_frame():
    reply = bytes.fromhex("01 03 06 12 34 56 73 B9 00 00 00")
    assert modbus.crc16(reply[:6]) == int.from_bytes(reply[6:8], "little"), (
        "the trap: 8 bytes with a right CRC"
    )
    assert RtuSplitter().feed(reply, T0) == [framed(reply)]
    request = modbus.read_request(1, 0, 3)
    assert RtuSplitter().feed(request, T0) == [framed(request)]


def test_a_reply_that_starts_with_a_valid_request_with_quantity_one_is_one_reply_frame():
    body = bytes.fromhex("01 03 06 12 00 01 24 87 00")
    reply = body + modbus.crc16(body).to_bytes(2, "little")
    assert modbus.crc16(reply[:6]) == int.from_bytes(reply[6:8], "little")
    assert RtuSplitter().feed(reply, T0) == [framed(reply)]


def test_a_port_name_outside_ascii_still_gives_a_line():
    assert "/dev/\\u99ac\\u9054 RAW 01" in unframed(b"\x01").log_line("/dev/馬達")
