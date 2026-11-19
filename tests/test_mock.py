import pytest

from dexmart import mit
from dexmart.errors import SdoAbortError
from dexmart.frame import Frame
from dexmart.sdo import SdoClient
from dexmart.transport.mock import MockDrive, MockTransport


def client(drive):
    def exchange(node, request):
        (reply,) = drive.handle(Frame(0x600 + node, request))
        return reply.data

    return SdoClient(exchange, drive.node)


def test_mock_identity_matches_real_capture_strings():
    c = client(MockDrive(6))
    assert c.read_string(0x1008, 0) == "01-OMS2C-N015RE"
    assert c.read_string(0x1009, 0) == "02"
    assert c.read_string(0x100A, 0) == "OMS2MD1V100b 2026070210T11"


def test_mock_ram_and_eep_are_separate_and_power_cycle_restores_ram():
    drive = MockDrive(6)
    c = client(drive)
    assert c.read_u16(0x303D, 11) == 6  # RAM 01-11 MIT mode
    assert c.read_u16(0x3009, 19) == 6  # EEP 09-19 node id
    c.write_u16(0x3041, 23, 500)  # RAM 05-23
    assert (c.read_u16(0x3041, 23), c.read_u16(0x3005, 23)) == (500, 0)
    drive.power_cycle()
    assert c.read_u16(0x3041, 23) == 0


def test_mock_unknown_object_aborts():
    reply = MockDrive(6).handle(Frame(0x606, bytes.fromhex("40 0A 30 00 00 00 00 00")))[0]
    assert reply.can_id == 0x586 and reply.data[0] == 0x80
    assert reply.data[4:] == (0x06020000).to_bytes(4, "little")


def test_mock_injections_fire_once():
    drive = MockDrive(6)
    request = Frame(0x606, bytes.fromhex("40 43 30 17 00 00 00 00"))
    drive.inject = "sdo_timeout"
    assert drive.handle(request) == []
    assert drive.handle(request)[0].data[0] == 0x4B
    drive.inject = "readback_mismatch"
    drive.handle(Frame(0x606, bytes.fromhex("2B 43 30 17 21 00 00 00")))
    assert drive.ram[(7, 23)] == 0


def test_mock_mit_enable_command_feedback():
    drive = MockDrive(6)
    (reply,) = drive.handle(Frame(6, mit.ENTER_MOTOR_MODE))
    assert drive.enabled and reply.can_id == 0x16
    (reply,) = drive.handle(Frame(6, mit.encode_command(1.0, 0.5, 10, 1, 2.0, mit.MitLimits())))
    fb = mit.decode_feedback(reply.data, mit.MitLimits())
    assert abs(fb.pos - 1.0) < 0.001 and abs(fb.tau - 2.0) < 0.02
    drive.handle(Frame(6, mit.EXIT_MOTOR_MODE))
    assert not drive.enabled


def test_mock_ignores_other_nodes():
    assert MockDrive(6).handle(Frame(7, mit.ENTER_MOTOR_MODE)) == []


def test_transport_routes_replies_and_records_frames():
    t = MockTransport([MockDrive(6), MockDrive(7)])
    t.send(Frame(0x607, bytes.fromhex("40 09 30 13 00 00 00 00")))
    assert t.recv(0.1).data[4] == 7
    assert t.recv(0.01) is None
    assert len(t.sent) == 1


def test_mock_limits_dynamic_monitor_and_net_io():
    drive = MockDrive(6)
    c = client(drive)
    assert c.read_u16(0x301B, 23) == 0  # max 07-23: fixed on OMS2MD1V100b (bench 2026-10-05)
    assert c.read_u16(0x3025, 23) == 0  # min 07-23
    with pytest.raises(SdoAbortError, match="06090030"):
        c.write_u16(0x3043, 23, 1)  # the drive checks its own Max/Min
    assert c.read_u16(0x300B, 11) == 6  # default 01-11 (300Bh = group 01) = EEP default
    drive.dynamic_pages[2] = list(range(100, 132))
    drive.ram[(9, 17)] = 2
    assert c.read_u16(0x3000, 3) == 102
    drive.od[(0x3046, 5)] = 0xFFF6
    assert c.read_u16(0x3046, 5) == 0xFFF6
    drive.od[(0x301E, 0)] = 5
    assert c.read_u16(0x301E, 0) == 5
    c.write_u16(0x3014, 0, 3)
    assert drive.od[(0x3014, 0)] == 3


def test_mock_read_only_objects_abort_writes():
    drive = MockDrive(6)
    for index, sub in ((0x301B, 23), (0x3046, 1), (0x301E, 0)):
        (reply,) = drive.handle(Frame(0x606, bytes([0x2B, index & 0xFF, index >> 8, sub, 1, 0, 0, 0])))
        assert reply.data[0] == 0x80 and reply.data[4:] == (0x06010002).to_bytes(4, "little")


def test_mock_maintenance_commands():
    drive = MockDrive(6)
    c = client(drive)
    drive.error_code = 0xA
    drive.od[(0x3033, 1)] = 4
    drive.od[(0x3048, 1)] = 0x85
    for code in (0x0000, 0x0022, 0x0026, 0x0027):
        c.write_u16(0x300A, 0, code)
    assert drive.maintenance == [0x0000, 0x0022, 0x0026, 0x0027]
    assert (drive.error_code, drive.od[(0x3033, 1)], drive.od[(0x3048, 1)]) == (0, 0, 0)


def test_mock_pdo_defaults_and_mapping_rules():
    drive = MockDrive(6)
    c = client(drive)
    assert c.read_u32(0x1800, 1) == 0x186 and c.read_u8(0x1800, 2) == 0xFE
    assert c.read_u8(0x1A00, 0) == 5 and c.read_u32(0x1A00, 3) == 0x30460510
    assert c.read_u8(0x1600, 0) == 3 and c.read_u32(0x1600, 1) == 0x30510108
    reply = drive.handle(Frame(0x606, bytes.fromhex("23 00 1A 01 10 01 46 30")))[0]
    assert reply.data[0] == 0x80  # entry write while count != 0
    c.write_u8(0x1A00, 0, 0)
    c.write_u32(0x1A00, 1, 0x30460110)
    c.write_u8(0x1A00, 0, 1)
    assert c.read_u32(0x1A00, 1) == 0x30460110


def test_mock_rpdo_echoes_tpdo_only_when_operational():
    drive = MockDrive(6)
    drive.od[(0x3046, 1)] = 2
    rpdo1 = Frame(0x206, bytes([99, 0, 0, 0, 0]))
    assert drive.handle(rpdo1) == []  # pre-operational: PDO not processed (§7.1)
    drive.handle(Frame(0x000, bytes([0x01, 6])))
    (tpdo,) = drive.handle(rpdo1)
    assert tpdo.can_id == 0x186 and tpdo.data[0] == 2 and len(tpdo.data) == 8
    assert drive.rpdo_log == [(1, {(0x3051, 1): 99, (0x3051, 2): 0, (0x3051, 3): 0})]


def test_mock_sync_sends_synchronous_tpdos():
    drive = MockDrive(6)
    c = client(drive)
    c.write_u8(0x1802, 2, 1)  # TPDO3 cyclic every SYNC
    drive.handle(Frame(0x000, bytes([0x01, 6])))
    frames = drive.handle(Frame(0x080, b""))
    assert [f.can_id for f in frames] == [0x386]


def test_mock_data01_follows_01_11_applied_by_configure():
    drive = MockDrive(6)
    c = client(drive)
    assert c.read_u16(0x3046, 1) == 6  # MIT mode at power-on: Servo Off
    c.write_u16(0x303D, 11, 0)  # RAM 01-11 = 0: Apply C, no effect yet
    assert c.read_u16(0x3046, 1) == 6
    c.write_u16(0x300A, 0, 0x0027)  # Configure (bench round 2: 6 -> 0)
    assert drive.mode == 0 and c.read_u16(0x3046, 1) == 0
    c.write_u16(0x303D, 11, 2)
    c.write_u16(0x300A, 0, 0x0027)  # bench round 3: 7
    assert c.read_u16(0x3046, 1) == 7
    drive.handle(Frame(0x000, bytes([0x81, 6])))  # reset node reloads EEP 01-11 = 6
    assert drive.mode == 6 and c.read_u16(0x3046, 1) == 6


def test_mock_multidrive_echo_carries_the_state_before_the_command():
    drive = MockDrive(6)
    drive.handle(Frame(0x000, bytes([0x01, 6])))
    (echo,) = drive.handle(Frame(0x206, bytes([10, 0, 0, 60, 0])))  # JG +60 (bench: 206#0A00003C00)
    assert echo.data[2:4] == b"\x00\x00" and drive.od[(0x3046, 5)] == 60
    (echo,) = drive.handle(Frame(0x206, bytes([0, 0, 0, 0, 0])))  # ISTOP echoes the jog speed
    assert echo.data[2:4] == b"\x3c\x00"  # Data05 (3046h:05h), bytes 2-3 of TPDO1


def test_mock_can_timeout_needs_configure_trips_and_only_reset_node_clears():
    drive = MockDrive(6)
    c = client(drive)
    drive.handle(Frame(6, mit.ENTER_MOTOR_MODE))  # the bench trips were all while enabled
    c.write_u16(0x3041, 23, 500)  # RAM 05-23 = 500 ms, Apply C
    t0 = drive._last_frame
    assert drive.tick(t0 + 1.0) == []  # not applied without Configure (bench timeout-chain)
    c.write_u16(0x300A, 0, 0x0027)
    t0 = drive._last_frame
    drive.handle(Frame(0x606, bytes.fromhex("40 46 30 01 00 00 00 00")), now=t0 + 0.4)  # SDO resets the timer
    assert drive.tick(t0 + 0.8) == []
    (emcy,) = drive.tick(t0 + 0.91)
    assert emcy.can_id == 0x86 and emcy.data == bytes.fromhex("0081100000001500")  # bench capture
    assert drive.tick(t0 + 2.0) == []  # latched: one EMCY
    assert (drive.od[(0x3046, 1)], drive.od[(0x3046, 2)]) == (5, 21)
    (fb,) = drive.handle(Frame(6, mit.EXIT_MOTOR_MODE), now=t0 + 2.0)
    assert fb.data[0] == 0xD6  # MIT error 0xD in the high nibble (bench: 06 -> D6)
    c.write_u16(0x300A, 0, 0x0000)  # Alarm Reset does not clear it
    assert drive.error_code == 0xD and drive.od[(0x3046, 2)] == 21
    drive.handle(Frame(0x000, bytes([0x81, 6])))
    assert (drive.error_code, drive.od[(0x3046, 2)], drive.timed_out) == (0, 0, False)


def test_a_mock_drive_set_to_another_bitrate_does_not_answer():
    from dexmart import Controller, MockDrive
    from dexmart.transport.mock import MockTransport

    def answers(bus_rate):
        controller = Controller(
            MockTransport([MockDrive(6, bitrate=500_000)], bitrate=bus_rate), sdo_timeout=0.1
        )
        with controller:
            return controller.probe_node(6)

    assert answers(500_000) and not answers(1_000_000)
    assert answers(None)  # a bus with no rate set reaches every drive
