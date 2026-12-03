"""UART (Modbus RTU) link: codec, and the SDK over ModbusSerialTransport + MockSerialPort."""

import pytest

from dexmart import Controller, MockDrive, modbus
from dexmart.errors import SafetyError, SdoAbortError, SdoTimeoutError, TransportError
from dexmart.frame import Frame
from dexmart.transport import mock
from dexmart.transport.mock import MockSerialPort


def test_crc_matches_a_hmi_frames():
    assert modbus.read_request(0x11, 0x8000, 5).hex(" ") == "11 03 80 00 00 05 ae 99"
    assert modbus.write_request(0x11, 0x0A27, 1).hex(" ") == "11 06 0a 27 00 01 f9 49"


def test_parse_reply_checks_everything():
    request = modbus.read_request(1, 0x0100, 2)
    body = bytes([1, 3, 4, 0, 7, 0x12, 0x34])
    good = body + modbus.crc16(body).to_bytes(2, "little")
    assert modbus.parse_reply(request, good) == [7, 0x1234]
    with pytest.raises(modbus.ModbusFrameError, match="CRC"):
        modbus.parse_reply(request, good[:-1] + b"\0")
    other = bytes([2]) + body[1:]
    with pytest.raises(modbus.ModbusFrameError, match="another request"):
        modbus.parse_reply(request, other + modbus.crc16(other).to_bytes(2, "little"))
    exc = bytes([1, 0x83, 2])
    with pytest.raises(modbus.ModbusError, match="illegal data address"):
        modbus.parse_reply(request, exc + modbus.crc16(exc).to_bytes(2, "little"))
    write = modbus.write_request(1, 0x0105, 9)
    assert modbus.parse_reply(write, write) == []
    with pytest.raises(modbus.ModbusFrameError, match="echo"):
        modbus.parse_reply(write, modbus.write_request(1, 0x0105, 8))


def test_register_map():
    assert modbus.register_of(0x3001, 11) == 0x010A  # 01-11
    assert modbus.register_of(0x303D, 1) == 0x3D00  # RAM 01-01
    assert modbus.register_of(0x3014, 0) == 0x1400
    assert modbus.register_of(0x3064, 0x7B) == 0x647B
    assert modbus.register_of(0x300A, 0) is None  # a command, not a register
    assert modbus.register_of(0x1001, 0) is None
    assert modbus.register_of(0x6040, 0) is None
    assert modbus.command_register(0x27) == 0x0A27


def _uart(drive=None, **port):
    drive = drive or MockDrive(6)
    serial = MockSerialPort(drive, **port)
    controller = Controller.uart("mock", serial_port=serial, sdo_timeout=0.5)
    node = controller.transport.read_node()
    return controller, controller.add_motor(node, "PJI106", watchdog=None), drive, serial


def test_parameters_monitor_and_commands_over_uart():
    controller, motor, drive, serial = _uart()
    with controller:
        assert not controller.can_frames
        assert motor.node == 6
        ident = motor.identity
        assert ident.device_name == "01-OMS2C-N015RE"
        assert ident.firmware_version == drive.strings[0x100A]
        assert motor.driver is not None  # DRIVERLIST matched from the firmware string
        before = len(serial.requests)
        motor.read_all("eep")
        assert len(serial.requests) - before <= 9 * 2  # one block per group (32 registers), not 288 reads
        motor.write_raw("05-23", 7, "ram")
        assert drive.ram[(5, 23)] == 7
        assert motor.read_raw("05-23", "ram") == 7  # the write dropped the kept block
        motor.configure(confirm=True)
        assert drive.maintenance[-1] == 0x27
        assert serial.requests[-1] == modbus.write_request(255, 0x0A27, 1)
        motor.write_access_level(3)
        assert drive.access_level == 3
        motor.read_monitor()


def test_hw_info_reads_a_hmi_region_81h_over_uart():
    controller, motor, drive, serial = _uart()
    drive.hw_pages[0] = list(range(32))
    with controller:
        info = motor.read_hw_info()
    assert next(r for r in info.readings if r.key == "HW03").raw == 2
    # A_HMI tmHMIProcess.cpp: region COM_HW_INFO_INDEX (81h), 32 registers at COM 86
    assert modbus.read_request(255, 0x8100, 32) in serial.requests


def test_hw_info_reads_the_watch_page_from_the_drive_after_the_rows():
    controller, motor, drive, serial = _uart()
    drive.hw_pages[0] = list(range(32))
    with controller:
        motor.read_hw_info()
    page_reads = [r for r in serial.requests if r[1] == modbus.READ and r[2] == 0x45]
    assert len(page_reads) == 2  # a kept block of the first read must not answer the check after the rows


def test_hw_info_over_uart_drops_a_page_that_changed_during_the_read():
    from dexmart.errors import PageChangedError

    controller, motor, drive, _ = _uart()
    drive.hw_pages[0] = list(range(32))
    drive.hw_pages[2] = list(range(32))
    read = motor._sdo.read_u16

    def read_and_switch(index, sub):
        value = read(index, sub)
        if index == 0x3081:
            drive.ram[(9, 17)] = 2  # another master selects page 2 right after a row was read
        return value

    motor._sdo.read_u16 = read_and_switch
    with controller:
        with pytest.raises(PageChangedError, match="page changed from 0 to 2"):
            motor.read_hw_info()


def test_strings_of_com_83():
    controller, motor, drive, _ = _uart(com=83)
    with controller:
        assert motor.identity.device_name == "01-OMS2C-N015RE"
        assert motor.identity.firmware_version == drive.strings[0x100A]


def test_refused_value_is_an_abort_and_writes_go_on():
    controller, motor, drive, _ = _uart()
    with controller:
        drive.max[(5, 23)] = 10
        with pytest.raises(SdoAbortError):
            motor.write_raw("05-23", 11, "ram")
        motor.write_raw("05-23", 10, "ram")
        assert drive.ram[(5, 23)] == 10


def test_echo_is_refused():
    serial = MockSerialPort(None, echo=True)
    controller = Controller.uart("mock", serial_port=serial, sdo_timeout=0.5)
    with controller, pytest.raises(OSError, match="echo"):
        controller.transport.read_node()


def test_wrong_slave_is_silent():
    serial = MockSerialPort(MockDrive(6), slave=17)
    controller = Controller.uart("mock", slave=255, serial_port=serial, sdo_timeout=0.2)
    controller.transport._timeout = 0.05
    with controller:
        with pytest.raises(OSError, match="no answer"):
            controller.transport.read_node()
        with pytest.raises(OSError, match="no answer"):  # not the transport's private exception
            controller.transport.send_raw(modbus.encode(modbus.multidrive_body([(6, 5, 0, 0)])))
        assert not controller.probe_node(6)
        motor = controller.add_motor(6, "PJI106", watchdog=None)
        with pytest.raises(SdoTimeoutError):
            motor.read_raw("01-11", "eep")


def test_can_frames_are_refused_but_fd_is_dropped():
    controller, *_ = _uart()
    with controller:
        assert controller.probe_node(6)
        controller.session.send_best_effort(Frame(6, b"\xff" * 7 + b"\xfd"))  # FD: nothing to stop here
        with pytest.raises(TransportError, match="no CAN frame"):
            controller.session.send(Frame(6, b"\xff" * 7 + b"\xfc"))  # FC
        with pytest.raises(TransportError, match="no CAN frame"):
            controller.nmt_reset_node(6, confirm=True)


def test_ascii_frames_match_a_hmi():
    body = modbus.read_request(0x11, 0x8000, 5)[:-2]
    assert modbus.ascii_frame(body) == b":11038000000567\r\n"
    assert modbus.ascii_body(b":11038000000567\r\n") == body
    with pytest.raises(modbus.ModbusFrameError, match="LRC"):
        modbus.ascii_body(b":11038000000568\r\n")


def test_ascii_link():
    drive = MockDrive(6)
    for com in (86, 83):
        serial = MockSerialPort(drive, ascii=True, com=com)
        controller = Controller.uart("mock", protocol="ascii", serial_port=serial, sdo_timeout=0.5)
        with controller:
            motor = controller.add_motor(controller.transport.read_node(), "PJI106", watchdog=None)
            assert motor.identity.device_name == "01-OMS2C-N015RE"
            assert motor.identity.firmware_version == drive.strings[0x100A]
            motor.write_raw("05-23", 9, "ram")
            assert drive.ram[(5, 23)] == 9 and motor.read_raw("05-23", "ram") == 9
            assert all(r.startswith(b":") and r.endswith(b"\r\n") for r in serial.requests)


def test_multidrive_broadcast_and_dtr():
    controller, _motor, _drive, serial = _uart()
    with controller:
        body = modbus.multidrive_body([(6, 5, 0, 0), (7, 10, 0, -100)])
        assert body.hex(" ") == "00 65 02 06 05 00 00 00 00 07 0a 00 00 ff 9c"
        assert modbus.parse_multidrive(body) == (False, [(6, 5, 0, 0), (7, 10, 0, 0xFF9C)])
        controller.transport.send_raw(modbus.encode(body), listen=0.01)
        assert serial.broadcasts == [body]
        controller.transport.pulse_dtr()
        assert serial.dtr_pulses == 1
    with pytest.raises(ValueError):
        modbus.multidrive_body([])


def test_control_over_can_frames_is_refused_in_prepare():
    controller, motor, *_ = _uart()
    with controller:
        for prepare in (motor.prepare, motor.cia402().prepare, motor.multidrive().prepare):
            with pytest.raises(SafetyError, match="CAN link"):
                prepare()


def test_an_empty_driver_field_does_not_take_the_firmware_string():
    """COM 83/84: 16 driver + 28 firmware characters in one block, cut before the padding is removed."""
    drive = MockDrive(6)
    drive.strings[0x1008] = ""
    for ascii_link in (False, True):
        serial = MockSerialPort(drive, com=83, ascii=ascii_link)
        protocol = "ascii" if ascii_link else "rtu"
        with Controller.uart("mock", protocol=protocol, serial_port=serial, sdo_timeout=0.5) as controller:
            assert controller.transport._strings() == ("", drive.strings[0x100A])


def test_bytes_that_never_end_a_frame_do_not_hold_the_line():
    """Review 2026-11-13: the deadline was checked only when read() came back empty."""
    import time

    class Noise:
        def reset_input_buffer(self):
            pass

        def write(self, data):
            pass

        def read(self, count):
            time.sleep(0.001)
            return b"\x00"

        def close(self):
            pass

    for protocol in ("ascii", "rtu"):
        controller = Controller.uart("mock", protocol=protocol, serial_port=Noise(), sdo_timeout=0.2)
        controller.transport._timeout = 0.05
        start = time.monotonic()
        with controller, pytest.raises(OSError):
            controller.transport.read_node()
        assert time.monotonic() - start < 1.0


def test_a_late_reply_is_not_taken_for_the_next_answer():
    """Bench 2026-11-16: a reply that comes after its request timed out passed for the next FC3 of the same
    length (17 of 50). After a request with no whole answer the transport waits for a quiet line first."""
    from dexmart.transport.modbus_serial import ModbusSerialTransport, _NoAnswer

    port = MockSerialPort(MockDrive(node=6), slave=255)
    t = ModbusSerialTransport(serial_port=port, slave=255, timeout=0.05)
    right = t._read(0x0100, 5)
    port.reply_delay, port.late, port.late_by = 0.01, 1, 0.06  # 8000h's reply comes 10 ms after the timeout
    with pytest.raises(_NoAnswer):
        t._exchange(modbus.read_request(255, 0x8000, 5)[:-2])
    assert t._read(0x0100, 5) == right  # without the drain: 8000h's values (8000h's reply arrives first)
    assert t._read(0x8000, 5)[0] == 86  # the link keeps working


def test_a_reply_to_a_request_whose_write_timed_out_is_not_taken_for_the_next_answer():
    from dexmart.transport.modbus_serial import ModbusSerialTransport

    class StallsOnce(MockSerialPort):
        stall = False

        def write(self, data):
            sent = super().write(data)
            if self.stall:
                self.stall = False
                raise TimeoutError("Write timeout")
            return sent

    port = StallsOnce(MockDrive(node=6), slave=255)
    t = ModbusSerialTransport(serial_port=port, slave=255, timeout=0.2)
    right = t._read(0x0100, 5)
    port.stall, port.late, port.late_by = True, 1, 0.02
    with pytest.raises(OSError, match="Write timeout"):
        t._exchange(modbus.read_request(255, 0x8000, 5)[:-2])
    port.reply_delay = 0.04
    assert t._read(0x0100, 5) == right


def test_the_session_port_is_opened_with_a_write_timeout(monkeypatch):
    import sys
    from types import SimpleNamespace

    from dexmart.transport.modbus_serial import WRITE_TIMEOUT_S, ModbusSerialTransport

    opened = {}

    def fake_serial(name, baudrate, **kw):
        opened.update(kw, name=name)
        return ScriptedPort({})

    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=fake_serial))
    ModbusSerialTransport("fake-port")
    assert opened["name"] == "fake-port" and WRITE_TIMEOUT_S <= opened["write_timeout"] < 2 * WRITE_TIMEOUT_S


def test_the_session_port_write_timeout_covers_an_eight_drive_free_at_1200_baud_ascii_8e2(monkeypatch):
    import sys
    from types import SimpleNamespace

    from dexmart.transport.modbus_serial import WRITE_TIMEOUT_S, ModbusSerialTransport

    opened = {}

    def fake_serial(name, baudrate, **kw):
        opened.update(kw)
        return ScriptedPort({})

    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=fake_serial))
    ModbusSerialTransport("fake-port", 1200, protocol="ascii", parity="E", stopbits=2)
    free = modbus.UART_MULTI_DRIVE["FREE"]
    frame = modbus.encode(modbus.multidrive_body([(i, free, 0, 0) for i in range(1, 9)]), True)
    assert opened["write_timeout"] >= len(frame) * 12 / 1200 + WRITE_TIMEOUT_S


def line_probe(serial, baud=115200, line=(8, "N", 1)):
    from dexmart.transport.modbus_serial import LineProbe

    probe = LineProbe("mock", serial)
    probe.set_line(baud, *line)
    return probe


@pytest.fixture
def quick_probe(monkeypatch):
    monkeypatch.setattr("dexmart.transport.modbus_serial.probe_seconds", lambda baud, ascii: 0.01)


def test_line_probe_names_the_slave_that_answers_and_its_node(quick_probe):
    serial = MockSerialPort(MockDrive(6), slave=23)
    assert line_probe(serial).ask([255, 17, 1]) is None
    assert line_probe(serial).ask(range(20, 30)) == (23, 6)
    assert len(serial.requests) == 3 + 4  # one request per slave id, none after the answer


def test_line_probe_asks_at_the_baud_protocol_and_framing_it_was_set_to(quick_probe):
    serial = MockSerialPort(MockDrive(6), slave=6, also=(255,), baud=19200, ascii=True, line=(7, "E", 1))
    probe = line_probe(serial)
    assert probe.ask([255], ascii=True) is None  # 115200 8N1
    probe.set_line(19200, 7, "E", 1)
    assert probe.ask([255]) is None  # RTU
    assert probe.ask([255], ascii=True) == (255, 6)
    probe.set_line(19200, 8, "E", 1)
    assert probe.ask([255], ascii=True) is None


def test_line_probe_skips_an_adapters_echo_of_the_request(quick_probe):
    assert line_probe(MockSerialPort(MockDrive(6), slave=9, echo=True)).ask([8, 9]) == (9, 6)
    assert line_probe(MockSerialPort(None, echo=True)).ask([8, 9]) is None


def test_line_probe_takes_a_late_reply_for_the_slave_that_sent_it(quick_probe):
    serial = MockSerialPort(MockDrive(6), slave=9)
    serial.late, serial.late_by = 1, 0.015  # after the wait for slave 9 has ended
    assert line_probe(serial).ask([9, 10, 11]) == (9, 6)


def test_line_probe_counts_a_modbus_exception_as_an_answer(quick_probe):
    serial = MockSerialPort(MockDrive(6), slave=9)
    serial._get = lambda address: (_ for _ in ()).throw(mock._Refused(2))
    assert line_probe(serial).ask([9]) == (9, None)


def test_line_probe_closes_its_port():
    serial = MockSerialPort(MockDrive(6))
    probe = line_probe(serial)
    probe.close()
    assert serial.closed


def test_mock_serial_port_answers_only_at_the_drives_baud_and_protocol():
    def node_at(baud, ascii_protocol):
        serial = MockSerialPort(MockDrive(6), baud=115200, port_baud=baud, ascii=False)
        protocol = "ascii" if ascii_protocol else "rtu"
        controller = Controller.uart("mock", baud, protocol=protocol, serial_port=serial, sdo_timeout=0.2)
        controller.transport._timeout = 0.02
        with controller:
            try:
                return controller.transport.read_node()
            except OSError:
                return None

    assert node_at(115200, False) == 6
    assert node_at(57600, False) is None
    assert node_at(115200, True) is None


class Flood:
    """A port whose line never goes quiet: every read returns bytes, none of them a reply."""

    baudrate, bytesize, parity, stopbits = 115200, 8, "N", 1

    def __init__(self):
        self.stop = False

    def reset_input_buffer(self):
        pass

    def write(self, data):
        return len(data)

    def read(self, size=1):
        if self.stop:
            raise RuntimeError("test over")
        return b"\x55\xaa" * (size // 2)

    def close(self):
        pass


def test_line_probe_gives_up_on_a_line_that_never_goes_quiet(quick_probe):
    import threading

    port, result = Flood(), []
    probe = line_probe(port)
    thread = threading.Thread(target=lambda: result.append(probe.ask([255, 17])), daemon=True)
    thread.start()
    thread.join(5)
    port.stop = True  # lets a thread that is still looping end
    assert not thread.is_alive() and result == [None]


def _probe_inputs(slave=9, node=6, asked=9):
    request = modbus.encode(modbus.read_request(asked, 0x0912, 1)[:-2])
    body = bytes([slave, 3, 2]) + node.to_bytes(2, "big")
    return request, body + modbus.crc16(body).to_bytes(2, "little")


@pytest.mark.parametrize("lead", ["", "00", "ff", "0000", "55aa"])
@pytest.mark.parametrize("echo", [False, True])
def test_a_reply_is_found_behind_an_echo_and_line_noise(lead, echo):
    from dexmart.transport.modbus_serial import _probe_reply

    request, reply = _probe_inputs()
    data = (request if echo else b"") + bytes.fromhex(lead) + reply
    assert _probe_reply(data, request, False) == (9, 6)


def test_a_reply_with_noise_after_it_is_found():
    from dexmart.transport.modbus_serial import _probe_reply

    request, reply = _probe_inputs()
    assert _probe_reply(request + b"\x00" + reply + b"\xff\xff", request, False) == (9, 6)


def test_an_exception_reply_behind_noise_names_its_sender_and_no_node():
    from dexmart.transport.modbus_serial import _probe_reply

    request, _ = _probe_inputs()
    body = bytes([9, 0x83, 2])
    reply = body + modbus.crc16(body).to_bytes(2, "little")
    assert _probe_reply(b"\x00" + reply, request, False) == (9, None)


def _rtu(body: bytes) -> bytes:
    return body + modbus.crc16(body).to_bytes(2, "little")


def _value(slave: int, value: int) -> bytes:
    return _rtu(bytes([slave, 3, 2]) + value.to_bytes(2, "big"))


def _refusal(slave: int) -> bytes:
    return _rtu(bytes([slave, 0x83, 2]))


class ScriptedPort:
    """Answers each request from a list of byte strings kept per slave id; an empty list is silence."""

    baudrate, bytesize, parity, stopbits = 115200, 8, "N", 1

    def __init__(self, script: dict[int, list[bytes]]):
        self.script, self.asked, self._out = script, [], b""

    def reset_input_buffer(self):
        self._out = b""

    def write(self, data):
        slave = data[0]
        self.asked.append(slave)
        replies = self.script.get(slave, [])
        self._out += replies.pop(0) if replies else b""
        return len(data)

    def read(self, size=1):
        chunk, self._out = self._out[:size], self._out[size:]
        return chunk

    def close(self):
        pass


def test_a_damaged_reply_is_asked_for_once_more(quick_probe):
    damaged = bytes([9, 3, 2, 0, 6, 0, 0])
    port = ScriptedPort({9: [damaged, _value(9, 6)]})
    assert line_probe(port).ask([9, 10]) == (9, 6)
    assert port.asked == [9, 9]


def test_a_slave_is_asked_at_most_twice_in_an_attempt(quick_probe):
    port = ScriptedPort({9: [b"\x55\xaa\x55", b"\x55\xaa\x55", _value(9, 6)]})
    assert line_probe(port).ask([9, 10]) is None
    assert port.asked == [9, 9, 10]


def test_silence_and_a_bare_echo_get_no_second_request(quick_probe):
    silent = ScriptedPort({})
    assert line_probe(silent).ask([8, 9]) is None
    assert silent.asked == [8, 9]
    echo = MockSerialPort(None, echo=True)
    assert line_probe(echo).ask([8, 9]) is None
    assert len(echo.requests) == 2


def test_an_exception_reply_does_not_hide_the_drive_behind_it(quick_probe):
    port = ScriptedPort({9: [_refusal(9)], 10: [_value(10, 6)]})
    assert line_probe(port).ask([9, 10, 11]) == (10, 6)
    assert port.asked == [9, 10]  # the drive ends the batch


def test_the_first_exception_is_returned_when_no_drive_answers(quick_probe):
    port = ScriptedPort({9: [_refusal(9)], 11: [_refusal(11)]})
    assert line_probe(port).ask([9, 10, 11, 12]) == (9, None)
    assert port.asked == [9, 10, 11, 12]


@pytest.mark.parametrize("value", [0, 128, 300, 0xFFFF])
def test_a_register_value_that_is_no_node_id_is_a_candidate(quick_probe, monkeypatch, value):
    from dexmart_hmi import app, search

    attempt = search.Attempt("uart", "fake", "fake", 115200, search.RTU, slaves=(9,))
    probe = line_probe(ScriptedPort({9: [_value(9, value)]}))
    monkeypatch.setitem(app._LINE_PROBES, ("uart", "fake"), probe)
    found = app.probe_attempt(attempt, {})
    assert found.candidate and found.slave == 9 and found.ids == ()


@pytest.mark.parametrize("value", [1, 127])
def test_a_register_value_that_is_a_node_id_is_a_find(quick_probe, monkeypatch, value):
    from dexmart_hmi import app, search

    attempt = search.Attempt("uart", "fake", "fake", 115200, search.RTU, slaves=(9,))
    probe = line_probe(ScriptedPort({9: [_value(9, value)]}))
    monkeypatch.setitem(app._LINE_PROBES, ("uart", "fake"), probe)
    found = app.probe_attempt(attempt, {})
    assert not found.candidate and found.ids == (value,)


def test_a_register_value_that_is_no_node_id_does_not_hide_the_drive_behind_it(quick_probe):
    port = ScriptedPort({9: [_value(9, 0)], 10: [_value(10, 6)]})
    assert line_probe(port).ask([9, 10]) == (10, 6)


def _ascii_inputs():
    request = modbus.encode(modbus.read_request(9, 0x0912, 1)[:-2], True)
    return request, modbus.ascii_frame(bytes([9, 3, 2, 0, 6]))


@pytest.mark.parametrize(
    "lead, tail",
    [
        (b"", b":"),  # a stray colon after the reply
        (b":", b""),
        (b":12", b""),
        (b":0103\r\n", b""),  # a whole frame with a bad LRC
        (b"\xff:\x00", b":\r"),
    ],
)
@pytest.mark.parametrize("echo", [False, True])
def test_an_ascii_reply_is_found_at_any_colon(lead, tail, echo):
    from dexmart.transport.modbus_serial import _probe_reply

    request, reply = _ascii_inputs()
    assert _probe_reply((request if echo else b"") + lead + reply + tail, request, True) == (9, 6)


@pytest.mark.parametrize("noise", [b"", b":", b"\x00", b":12\r\n"])
def test_an_ascii_echo_alone_is_not_a_reply(noise):
    from dexmart.transport.modbus_serial import _probe_reply

    request, _ = _ascii_inputs()
    assert _probe_reply(request + noise, request, True) is None
    assert _probe_reply(noise + request, request, True) is None


def test_the_port_is_opened_with_a_write_timeout(monkeypatch):
    import sys
    from types import SimpleNamespace

    from dexmart.transport.modbus_serial import LineProbe

    opened = {}

    def fake_serial(name, baudrate, **kw):
        opened.update(kw, name=name)
        return ScriptedPort({})

    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=fake_serial))
    LineProbe("fake-port").set_line(9600)
    assert opened["name"] == "fake-port" and opened["write_timeout"] == 1.0


def test_a_write_that_times_out_ends_the_attempt_as_a_channel_error(quick_probe):
    from dexmart_hmi import search

    class Stuck(ScriptedPort):
        def write(self, data):
            raise TimeoutError("Write timeout")

    probe = line_probe(Stuck({}))
    attempt = search.Attempt("uart", "fake", "fake", 115200, search.RTU, slaves=(9,))
    plan = search.Plan((attempt,), ())
    out = search.run(plan, lambda a: probe.ask(a.slaves), lambda: False, id)
    assert out[0].found is None and "Write timeout" in out[0].note and not out[0].opened


@pytest.mark.parametrize("noise", [b"", b"\x00", b"\xff", b"\x55\xaa\x55"])
def test_an_echo_alone_is_not_a_reply(noise):
    from dexmart.transport.modbus_serial import _probe_reply

    request, _ = _probe_inputs()
    other, _ = _probe_inputs(asked=8)
    assert _probe_reply(request + noise, request, False) is None
    assert _probe_reply(noise + request, request, False) is None
    assert _probe_reply(other + noise, request, False) is None  # an echo of another slave id
    assert _probe_reply(noise + other, request, False) is None
