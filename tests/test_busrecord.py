import pytest

from dexmart.busrecord import (
    EFF_FLAG,
    ERR_FLAG,
    RTR_FLAG,
    BusRecord,
    FrameKind,
    error_text,
    rx_overflow,
)

# The lines of .audit/minimaster-listener/format-check.log, which can-utils log2asc parsed as data, extended
# data, remote and ErrorFrame.
CANDUMP = [
    ((0x123, 4, bytes.fromhex("DEADBEEF"), 1765360215.123456), "(1765360215.123456) can0 123#DEADBEEF"),
    (
        (EFF_FLAG | 0x18FF50E5, 8, bytes.fromhex("0102030405060708"), 1765360215.123999),
        "(1765360215.123999) can0 18FF50E5#0102030405060708",
    ),
    ((EFF_FLAG | 0x123, 1, b"\x11", 1765360215.12405), "(1765360215.124050) can0 00000123#11"),
    ((RTR_FLAG | 0x123, 0, b"", 1765360215.1241), "(1765360215.124100) can0 123#R"),
    (
        (EFF_FLAG | RTR_FLAG | 0x12345678, 8, bytes(8), 1765360215.1242),
        "(1765360215.124200) can0 12345678#R8",
    ),
    (
        (ERR_FLAG | 0x004, 8, bytes.fromhex("0001000000000000"), 1765360215.13),
        "(1765360215.130000) can0 20000004#0001000000000000",
    ),
    ((ERR_FLAG | 0x040, 8, bytes(8), 1765360215.131), "(1765360215.131000) can0 20000040#0000000000000000"),
]


@pytest.mark.parametrize(("wire", "line"), CANDUMP)
def test_log_line_is_the_candump_line_for_every_kind_of_frame(wire, line):
    assert BusRecord.from_wire(*wire).log_line("can0") == line


def test_from_wire_keeps_what_the_adapter_delivered():
    data = BusRecord.from_wire(0x7FF, 2, b"\x01\x02\x00\x00\x00\x00\x00\x00", 1.0)
    assert (data.kind, data.can_id, data.extended, data.dlc, data.data) == (
        FrameKind.DATA,
        0x7FF,
        False,
        2,
        b"\x01\x02",
    )
    extended = BusRecord.from_wire(EFF_FLAG | 0x7FF, 0, bytes(8), 1.0)
    assert extended.extended and extended.can_id == 0x7FF and extended.data == b""
    remote = BusRecord.from_wire(RTR_FLAG | 0x606, 8, b"\xaa" * 8, 1.0)
    assert (remote.kind, remote.dlc, remote.data) == (FrameKind.REMOTE, 8, b"")
    error = BusRecord.from_wire(ERR_FLAG | EFF_FLAG | RTR_FLAG | 0x040, 8, bytes(8), 1.0)
    assert (error.kind, error.can_id, error.extended) == (FrameKind.ERROR, 0x040, False)


def test_a_dlc_above_eight_keeps_eight_bytes():
    record = BusRecord.from_wire(0x123, 15, bytes(range(8)), 1.0)
    assert record.dlc == 15 and record.data == bytes(range(8))
    assert record.log_line("can0").endswith("123#0001020304050607")
    assert BusRecord.from_wire(RTR_FLAG | 0x123, 15, b"", 1.0).log_line("can0").endswith("123#R8")


def test_lost_frames_are_an_error_frame_in_the_file():
    lost = rx_overflow(2.5)
    assert lost.lost and lost.log_line("can1") == "(2.500000) can1 20000004#0001000000000000"
    assert not BusRecord.from_wire(ERR_FLAG | 0x040, 8, bytes(8), 1.0).lost
    assert not BusRecord.from_wire(0x004, 8, b"\x00\x01" + bytes(6), 1.0).lost


@pytest.mark.parametrize(
    ("raw_id", "data", "text"),
    [
        (0x040, bytes(8), "bus-off"),
        (0x004, bytes.fromhex("0001000000000000"), "rx-overflow"),
        (0x004, bytes.fromhex("0030000000000000"), "rx-passive tx-passive"),
        (0x020, bytes(8), "no-ack"),
        (0x088, bytes.fromhex("0000040000000000"), "stuff-error bus-error"),
        (0x008, bytes(8), "protocol"),
        (0x004, bytes(8), "controller"),
        (0x204, bytes.fromhex("0004000000008000"), "rx-warning tec=128 rec=0"),
        (0x100, bytes(8), "restarted"),
        (0x000, bytes(8), "error"),
    ],
)
def test_error_text_names_the_error_classes(raw_id, data, text):
    assert error_text(BusRecord.from_wire(ERR_FLAG | raw_id, 8, data, 1.0)) == text
