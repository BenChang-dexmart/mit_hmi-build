import pytest

from dexmart import pdo
from dexmart.errors import ConfigError, SafetyError, StaleStateError
from dexmart.frame import Frame


def test_read_pdo_defaults(rig):
    controller, motor, drive = rig
    cfg = motor.read_pdo("tpdo", 1)
    assert (cfg.cob_id, cfg.valid, cfg.transmission_type) == (0x186, True, 0xFE)
    assert [e.to_u32() for e in cfg.mapping.entries][2] == 0x30460510
    assert len(motor.read_all_pdo()) == 8


def test_set_mapping_and_timing(rig):
    controller, motor, drive = rig
    entries = [pdo.MapEntry(0x3046, 1, 8), pdo.MapEntry(0x3046, 5, 16)]
    with pytest.raises(SafetyError, match="confirm"):
        motor.set_pdo_mapping("tpdo", 2, entries)
    motor.set_pdo_mapping("tpdo", 2, entries, confirm=True)
    assert drive.od[(0x1A01, 0)] == 2 and drive.od[(0x1A01, 2)] == 0x30460510
    motor.set_tpdo_timing(2, 0xFF, event_time=20, confirm=True)
    assert (drive.od[(0x1801, 2)], drive.od[(0x1801, 5)]) == (0xFF, 20)
    with pytest.raises(ConfigError):
        motor.set_tpdo_timing(2, 0xFC, confirm=True)  # RTR types are not supported (§5.1)


def test_rpdo_tpdo_roundtrip_with_signed_speed(rig):
    controller, motor, drive = rig
    drive.od[(0x3046, 1)] = 2
    drive.od[(0x3046, 5)] = 0xFFF6
    motor.read_pdo("rpdo", 1)
    motor.read_pdo("tpdo", 1)
    controller.nmt_start(6, confirm=True)
    motor.send_rpdo(1, [99, 0, 0], confirm=True)  # Multi-Drive NULL
    sample = motor.wait_tpdo(1, 1.0)
    assert sample.values[(0x3046, 1)] == 2 and sample.values[(0x3046, 5)] == -10
    assert motor.enable_attempted


def test_rpdo_guards(rig):
    controller, motor, drive = rig
    with pytest.raises(SafetyError, match="mapping"):
        motor.send_rpdo(1, [99, 0, 0], confirm=True)
    motor.read_pdo("rpdo", 1)
    with pytest.raises(SafetyError, match="confirm"):
        motor.send_rpdo(1, [99, 0, 0])
    with pytest.raises(ConfigError):
        motor.send_rpdo(1, [300, 0, 0], confirm=True)
    assert drive.rpdo_log == []


def test_rpdo_ignored_in_pre_operational(rig):
    controller, motor, drive = rig
    motor.read_pdo("rpdo", 1)
    motor.read_pdo("tpdo", 1)
    motor.send_rpdo(1, [99, 0, 0], confirm=True)
    with pytest.raises(StaleStateError):
        motor.wait_tpdo(1, 0.2)


def test_tpdo_without_known_mapping_keeps_raw(rig):
    controller, motor, drive = rig
    controller.transport.inject_rx(Frame(0x186, bytes(8)))
    sample = motor.wait_tpdo(1, 1.0)
    assert sample.values is None and sample.raw == "00 " * 7 + "00"


def test_failed_mapping_change_forgets_mapping(rig):
    controller, motor, drive = rig
    motor.read_pdo("tpdo", 2)
    drive.inject = "sdo_timeout"
    with pytest.raises(Exception):
        motor.set_pdo_mapping("tpdo", 2, [pdo.MapEntry(0x3046, 1, 8)], confirm=True)
    controller.transport.inject_rx(Frame(0x286, b"\x01"))
    assert motor.wait_tpdo(2, 1.0).values is None


def test_sync(rig):
    controller, motor, drive = rig
    motor.read_pdo("tpdo", 3)
    motor.set_tpdo_timing(3, 1, confirm=True)
    controller.nmt_start(6, confirm=True)
    with pytest.raises(SafetyError, match="confirm"):
        controller.send_sync()
    controller.send_sync(confirm=True)
    assert motor.wait_tpdo(3, 1.0).number == 3


def test_reset_forgets_pdo_mappings(rig):
    controller, motor, drive = rig
    motor.read_pdo("rpdo", 1)
    controller.nmt_reset_node(6, confirm=True)  # the drive rebuilds its mappings at power-on (§16)
    with pytest.raises(SafetyError, match="mapping"):
        motor.send_rpdo(1, [99, 0, 0], confirm=True)


def test_tpdo_length_mismatch_keeps_raw(rig):
    controller, motor, drive = rig
    motor.read_pdo("tpdo", 1)  # 8-byte mapping
    controller.transport.inject_rx(Frame(0x186, bytes(3)))
    sample = motor.wait_tpdo(1, 1.0)
    assert sample.values is None and "length" in sample.note


def test_reset_during_read_pdo_does_not_resurrect_old_mapping(rig, monkeypatch):
    controller, motor, drive = rig
    original = motor._sdo.read_u32
    fired = []

    def read_u32_with_reboot(index, sub):
        if index == 0x1600 and not fired:
            fired.append(True)
            motor._forget_drive_state(reset=True)  # e.g. a boot-up heartbeat arrives mid-read
        return original(index, sub)

    monkeypatch.setattr(motor._sdo, "read_u32", read_u32_with_reboot)
    motor.read_pdo("rpdo", 1)
    with pytest.raises(SafetyError, match="mapping"):
        motor.send_rpdo(1, [99, 0, 0], confirm=True)
