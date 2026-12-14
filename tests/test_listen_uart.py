import os
import sys
import time
from types import SimpleNamespace

import pytest

from dexmart import modbus
from dexmart.serialrecord import SerialRecord
from dexmart.transport import listen_mock, listen_uart

READ = modbus.read_request(0x11, 0x8000, 5)
WRITE = modbus.write_request(0xFF, 0x0912, 6)
T0 = 1765360215.0


@pytest.fixture
def clock(monkeypatch):
    now = [T0]
    monkeypatch.setattr(listen_uart, "time", SimpleNamespace(time=lambda: now[0]))
    return now


@pytest.fixture
def line(monkeypatch):
    line = listen_mock.MockLine()
    monkeypatch.setattr(listen_mock, "LINE", line)
    return line


def _fake_pyserial(monkeypatch, open_error: Exception | None = None) -> list:
    events = []

    class Serial:
        def __init__(self, port=None, **settings):
            events.append(("Serial", port, settings))

        def __setattr__(self, name, value):
            events.append((name, value))
            object.__setattr__(self, name, value)

        def open(self):
            events.append(("open", self.port, self.dtr, self.rts))
            if open_error is not None:
                raise open_error

        def write(self, data):
            events.append(("write", bytes(data)))

        def close(self):
            events.append(("close",))

    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=Serial))
    return events


def test_dtr_and_rts_are_off_before_the_port_opens_and_no_flow_control_can_move_the_line(monkeypatch):
    events = _fake_pyserial(monkeypatch)
    source = listen_uart.open_listener("/dev/ttyUSB7", 57600, (8, "E", 1))
    made, *steps = events
    assert made[:2] == ("Serial", None), "a port name given to Serial() opens it with DTR and RTS on"
    settings = made[2]
    assert (settings["baudrate"], settings["bytesize"], settings["parity"], settings["stopbits"]) == (
        57600,
        8,
        "E",
        1,
    )
    assert (settings["xonxoff"], settings["rtscts"], settings["dsrdtr"]) == (False, False, False)
    assert steps[-1] == ("open", "/dev/ttyUSB7", False, False)
    assert set(steps[:-1]) == {("dtr", False), ("rts", False), ("port", "/dev/ttyUSB7")}
    assert source.bitrate == 57600 and "DTR and RTS off" in source.listen_only_proof
    source.close()
    assert events[-1] == ("close",) and not [event for event in events if event[0] == "write"]


def test_a_port_that_does_not_open_is_an_error_that_names_it(monkeypatch):
    _fake_pyserial(monkeypatch, open_error=PermissionError(13, "Permission denied"))
    with pytest.raises(OSError, match="cannot open serial port /dev/ttyUSB7: .*Permission denied"):
        listen_uart.open_listener("/dev/ttyUSB7", 115200)
    _fake_pyserial(monkeypatch, open_error=ValueError("Not a valid baudrate: 1"))
    with pytest.raises(OSError, match="cannot open serial port COM3: Not a valid baudrate"):
        listen_uart.open_listener("COM3", 1)
    monkeypatch.setitem(sys.modules, "serial", None)
    with pytest.raises(OSError, match="pyserial is not installed"):
        listen_uart.open_listener("COM3", 115200)


def _read(source, count: int, silence: float = 1.0) -> list:
    """A read gives what the port has at that moment, which can be one byte of a burst."""
    records, give_up = [], time.monotonic() + 5
    while len(records) < count:
        assert time.monotonic() < give_up, records
        records += source.read(silence)
    return records


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="needs a pseudo-terminal")
def test_real_pyserial_on_a_pseudo_terminal_hears_the_line_and_puts_nothing_on_it(clock):
    pytest.importorskip("serial")
    ours, theirs = os.openpty()
    try:
        source = listen_uart.open_listener(os.ttyname(theirs), 115200)
        try:
            os.write(ours, READ + WRITE[:3])
            assert _read(source, 1) == [SerialRecord(T0, True, READ)]
            clock[0] = T0 + 0.02
            os.write(ours, WRITE[3:] + b"\x00")
            assert _read(source, 1) == [SerialRecord(T0, True, WRITE)]
            assert _read(source, 1, silence=0.05) == [SerialRecord(T0 + 0.02, False, b"\x00")]
            assert source.read(0.05) == [] and source.held() == []
        finally:
            source.close()
        os.set_blocking(ours, False)
        with pytest.raises(BlockingIOError):
            os.read(ours, 1)
    finally:
        os.close(ours)
        os.close(theirs)


def test_a_frame_cut_by_two_reads_is_one_record_and_silence_gives_out_what_formed_no_frame(line, clock):
    source = listen_mock.open_line(9600)
    assert (source.bitrate, line.opened) == (9600, 1)
    line.inject(READ[:5])
    assert source.read(0.01) == []
    clock[0] = T0 + 0.016
    line.inject(READ[5:] + b"\xaa\xbb")
    assert source.read(0.01) == [SerialRecord(T0, True, READ)]
    assert source.read(0.01) == [SerialRecord(T0 + 0.016, False, b"\xaa\xbb")]
    assert source.read(0.01) == []


def test_what_it_still_holds_is_given_out_once_when_the_capture_ends(line, clock):
    source = listen_mock.open_line(115200)
    line.inject(READ + WRITE[:6])
    assert source.read(0.01) == [SerialRecord(T0, True, READ)]
    assert source.held() == [SerialRecord(T0, False, WRITE[:6])]
    assert source.held() == []


def test_a_port_that_fails_raises_and_still_gives_out_what_it_held(line, clock):
    source = listen_mock.open_line(115200)
    line.inject(WRITE[:6])
    assert source.read(0.01) == []
    line.unplug()
    with pytest.raises(OSError, match="unplugged"):
        source.read(0.01)
    assert source.held() == [SerialRecord(T0, False, WRITE[:6])]


def test_close_releases_the_port_once(line):
    source = listen_mock.open_line(115200)
    source.close()
    source.close()
    assert (line.opened, line.closed) == (1, 1)


@pytest.mark.skipif(not hasattr(os, "openpty"), reason="needs a pseudo-terminal")
def test_a_port_held_by_a_link_or_a_listener_is_refused_to_the_other():
    pytest.importorskip("serial")
    from dexmart.transport.modbus_serial import ModbusSerialTransport

    def listener(port):
        return listen_uart.open_listener(port, 115200)

    def link(port):
        return ModbusSerialTransport(port, 115200)

    for first, second in ((listener, listener), (listener, link), (link, listener), (link, link)):
        ours, theirs = os.openpty()
        try:
            port = os.ttyname(theirs)
            holder = first(port)
            try:
                with pytest.raises(OSError, match="cannot open serial port"):
                    second(port)
            finally:
                holder.close()
        finally:
            os.close(ours)
            os.close(theirs)


def test_one_port_read_loses_the_wire_gap_but_keeps_every_byte(clock):
    """FC03 has valid CRCs at 8 and 13 bytes. A host timestamp cannot choose between them."""
    request = bytes.fromhex("01 03 08 12 00 01 26 6F")
    reply = bytes.fromhex("01 03 02 D0 F1 24 00")
    burst = request + reply
    assert all(modbus.crc16(data) == 0 for data in (request, reply, burst[:13]))

    def capture(gap_chars):
        # Model bytes already queued by the time the application calls read(size).
        char_time = 11 / 9600
        arrivals = [
            (T0 + (i + (gap_chars if i >= len(request) else 0)) * char_time, byte)
            for i, byte in enumerate(burst)
        ]
        clock[0] = T0 + 0.1

        class Port:
            timeout = 0.01

            @property
            def in_waiting(self):
                return sum(t <= clock[0] for t, _ in arrivals)

            def read(self, size):
                received = bytes(byte for _, byte in arrivals[:size])
                del arrivals[:size]
                return received

        source = listen_uart.UartListener(Port(), 9600, "mock")
        records = source.read(0.01) + source.held()
        assert not arrivals
        assert b"".join(record.data for record in records) == burst
        assert {record.t for record in records} == {clock[0]}
        return records

    assert capture(0) == capture(4)
