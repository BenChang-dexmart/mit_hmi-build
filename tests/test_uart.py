"""UART (Modbus RTU) link: codec, and the SDK over ModbusSerialTransport + MockSerialPort."""

import pytest

from dexmart import Controller, MockDrive, modbus
from dexmart.errors import SafetyError, SdoAbortError, SdoTimeoutError, TransportError
from dexmart.frame import Frame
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
