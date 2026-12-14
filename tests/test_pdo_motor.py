import pytest

from dexmart import cia402, pdo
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


def test_pack_checks_signedness_when_known():
    m = pdo.PdoMapping((pdo.MapEntry(0x3051, 1, 8), pdo.MapEntry(0x3051, 2, 16)))
    assert m.pack([99, -1]) == bytes([99, 0xFF, 0xFF])  # signedness UNKNOWN: either range
    assert m.pack([99, 0xFFFF]) == bytes([99, 0xFF, 0xFF])
    with pytest.raises(ConfigError, match="outside -32768..32767"):
        m.pack([99, 0xFFFF], signed={(0x3051, 1), (0x3051, 2)})
    with pytest.raises(ConfigError, match="outside 0..255"):
        m.pack([-1, 0], signed=set())


def test_set_mapping_failure_says_the_pdo_is_disabled(rig):
    from dexmart.errors import SdoAbortError

    controller, motor, drive = rig
    real = motor._download
    calls = []

    def download(index, sub, value, what, size=2):
        calls.append(sub)
        if len(calls) == 2:  # the first entry, after count = 0
            raise SdoAbortError(6, index, sub, 0x06040041, "cannot be mapped")
        real(index, sub, value, what, size=size)

    motor._download = download
    with pytest.raises(SdoAbortError) as info:
        motor.set_pdo_mapping("tpdo", 2, [pdo.MapEntry(0x3046, 1, 16)], confirm=True)
    assert any("disabled until set again" in note for note in info.value.__notes__)


def test_read_pdo_failure_drops_the_cached_mapping(rig):
    controller, motor, drive = rig
    motor.read_pdo("rpdo", 1)
    assert ("rpdo", 1) in motor._pdo_maps
    state = drive.nmt_state
    # stopped: no SDO reply, so every attempt of the first read times out (upload retries)
    drive.nmt_state = 0x04
    with pytest.raises(Exception):
        motor.read_pdo("rpdo", 1)
    drive.nmt_state = state
    assert ("rpdo", 1) not in motor._pdo_maps
    with pytest.raises(SafetyError, match="mapping unknown"):
        motor.send_rpdo(1, [99, 0, 0], confirm=True)


def test_non_default_cob_id_mapping_is_not_used(rig):
    controller, motor, drive = rig
    drive.od[(0x1400, 1)] = 0x306  # RPDO1 moved off 206h
    config = motor.read_pdo("rpdo", 1)
    assert config.cob_id == 0x306 and config.mapping is not None
    with pytest.raises(SafetyError, match="mapping unknown"):
        motor.send_rpdo(1, [99, 0, 0], confirm=True)


def test_configure_drops_cached_pdo_mappings(rig):
    controller, motor, drive = rig
    motor.read_pdo("rpdo", 1)
    motor.configure(confirm=True)  # whether Configure rebuilds the mappings is UNKNOWN
    with pytest.raises(SafetyError, match="mapping unknown"):
        motor.send_rpdo(1, [99, 0, 0], confirm=True)


def test_tpdo_decodes_signed_cia402_objects(rig):
    controller, motor, drive = rig
    motor.set_pdo_mapping("tpdo", 2, [pdo.MapEntry(0x6064, 0, 32)], confirm=True)
    controller.transport.inject_rx(Frame(0x286, bytes.fromhex("ff ff ff ff")))
    assert motor.wait_tpdo(2, 1.0).values[(0x6064, 0)] == -1


def test_rpdo_with_cia402_commands_needs_cia402_prepare(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    entries = [pdo.MapEntry(0x6040, 0, 16), pdo.MapEntry(0x60FF, 0, 32)]
    motor.set_pdo_mapping("rpdo", 2, entries, confirm=True)
    with pytest.raises(SafetyError, match="cia402"):
        motor.send_rpdo(2, [0x0F, 100], confirm=True)
    motor.cia402().prepare()
    motor.send_rpdo(2, [0x0F, 100], confirm=True)
    controller.close()
    assert drive.controlwords[-1] == 0  # close() sent disable voltage


def test_rpdo_with_cia402_commands_refused_after_a_stop(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x6040, 0, 16)], confirm=True)
    cia = motor.cia402()
    cia.prepare()
    cia.quick_stop()
    with pytest.raises(SafetyError, match="after a stop"):
        motor.send_rpdo(2, [0x0F], confirm=True)  # 0x0F would re-enable from quick stop (transition 16)


def test_unreadable_cob_id_does_not_cache_the_mapping(rig):
    controller, motor, drive = rig
    motor.driver
    drive.inject = "sdo_abort"  # the first SDO of read_pdo is the COB-ID (1400h:01h)
    cfg = motor.read_pdo("rpdo", 1)
    assert cfg.cob_id is None and cfg.mapping is not None
    with pytest.raises(SafetyError, match="mapping unknown"):
        motor.send_rpdo(1, [99, 0, 0], confirm=True)


def test_stop_landing_during_a_cia402_rpdo_is_resent(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x6040, 0, 16)], confirm=True)
    controller.nmt_start(6, confirm=True)
    cia = motor.cia402()
    cia.prepare()
    real = motor._register_stop

    def register(action):  # after send_rpdo's stop check, before its send: another thread's quick stop
        cia.quick_stop()
        real(action)

    motor._register_stop = register
    with pytest.raises(SafetyError, match="stop"):
        motor.send_rpdo(2, [0x0F], confirm=True)
    assert not drive.rpdo_log
    motor._register_stop = real
    assert controller.transport.sent[-1].data[:5] == bytes([0x2B, 0x40, 0x60, 0x00, 0x02])  # quick stop again


def test_halt_racing_an_rpdo_is_not_resent_as_0x10f_from_a_lower_state(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x6040, 0, 16)], confirm=True)
    controller.nmt_start(6, confirm=True)
    cia = motor.cia402()
    cia.prepare()
    cia.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    cia.enable_operation(confirm=True)
    drive.on_rpdo = lambda n, values: drive._cia402_write(0x6040, values[(0x6040, 0)])  # mock: apply it
    real = motor._register_stop

    def register(action):  # another thread's halt lands after the check; the RPDO then switches off (0x07)
        cia.halt()
        real(action)

    motor._register_stop = register
    with pytest.raises(SafetyError, match="stop"):
        motor.send_rpdo(2, [0x07], confirm=True)
    assert not drive.rpdo_log
    motor._register_stop = real
    assert cia.state() != "operation_enabled"  # resent as quick stop, not 0x10F (transition 4)
    assert drive.controlwords[-1] == cia402.QUICK_STOP


def test_disable_operation_racing_an_rpdo_is_resent_without_trusting_a_stale_state(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x6040, 0, 16)], confirm=True)
    controller.nmt_start(6, confirm=True)
    cia = motor.cia402()
    cia.prepare()
    cia.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    cia.enable_operation(confirm=True)
    drive.on_rpdo = lambda n, values: drive._cia402_write(0x6040, values[(0x6040, 0)])  # mock: apply it
    real = motor._register_stop

    def register(action):  # another thread's 0x07 lands first; the RPDO 0x0F then re-enables (transition 4)
        cia.disable_operation()
        cia.state = lambda: "switched_on"  # 6041h has not caught up with the RPDO yet
        real(action)

    motor._register_stop = register
    with pytest.raises(SafetyError, match="stop"):
        motor.send_rpdo(2, [0x0F], confirm=True)
    assert not drive.rpdo_log
    motor._register_stop = real
    del cia.state
    assert drive.controlwords[-1] == cia402.QUICK_STOP
    assert cia.state() != "operation_enabled"


def test_rpdo_after_stop_and_enable_sends_no_extra_stop(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x6040, 0, 16)], confirm=True)
    controller.nmt_start(6, confirm=True)
    cia = motor.cia402()
    cia.prepare()
    cia.quick_stop()
    cia.enable_operation(confirm=True)
    before = len(controller.transport.sent)
    motor.send_rpdo(2, [0x0F], confirm=True)
    assert [f.can_id for f in controller.transport.sent[before:]] == [0x306]  # the RPDO only


def test_send_rpdo_with_expect_mapping_still_refuses_multidrive_commands(rig):
    """expect_mapping is a public kwarg: it must not bypass the Multi-Drive gate (review 2026-10-07)."""
    from dexmart.errors import SafetyError
    from dexmart.multidrive import MULTI_DRIVE_MAPPING

    controller, motor, drive = rig
    motor.read_pdo("rpdo", 1)
    with pytest.raises(TypeError):  # the mapping check is private to the Multi-Drive object now
        motor.send_rpdo(1, [10, 0, 3000], confirm=True, expect_mapping=MULTI_DRIVE_MAPPING)
    with pytest.raises(SafetyError, match="Multi-Drive"):
        motor._send_rpdo(
            1,
            [10, 0, 3000],
            confirm=True,
            signed=None,
            expect_mapping=MULTI_DRIVE_MAPPING,
            epoch=motor.stop_count,
        )
    assert not motor.enable_attempted and drive.od.get((0x3051, 3), 0) == 0


def test_rpdo_refuses_drive_parameter_objects(rig):
    """The default RPDO3 maps Net IO 3014h plus RAM 03-01 (303Fh:01): an RPDO write would skip the
    parameter file's Max/Min, the drive range, the read-back and the write block."""
    controller, motor, drive = rig
    before = drive.ram[(3, 1)]
    motor.read_pdo("rpdo", 3)
    # EEP groups, maintenance, Default / Max / Min tables (the drive's own range gate), RAM groups
    for index in (0x3001, 0x3009, 0x300A, 0x300B, 0x3013, 0x3015, 0x301D, 0x301F, 0x3027, 0x303D, 0x3045):
        controller.nmt_pre_operational(6, confirm=True)  # mappings change only in pre-operational
        motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(index, 1, 16)], confirm=True)
        controller.nmt_start(6, confirm=True)
        with pytest.raises(SafetyError, match="parameter"):
            motor.send_rpdo(2, [1], confirm=True)
    with pytest.raises(SafetyError, match="parameter"):
        motor.send_rpdo(3, [0, 65535], confirm=True)
    assert drive.ram[(3, 1)] == before and drive.rpdo_log == []


def test_rpdo_treats_m2_multidrive_like_m1(rig):
    """3052h / 305Ch are the M2 Multi-Drive objects (CANopen v8 §15): only NULL passes the public path."""
    controller, motor, drive = rig
    full = [pdo.MapEntry(0x3052, 1, 8), pdo.MapEntry(0x3052, 2, 16), pdo.MapEntry(0x3052, 3, 16)]
    motor.set_pdo_mapping("rpdo", 2, full, confirm=True)
    lite = [pdo.MapEntry(0x305B, 1, 8), pdo.MapEntry(0x305B, 2, 16)]
    m2 = [pdo.MapEntry(0x305C, 1, 8), pdo.MapEntry(0x305C, 2, 16)]
    motor.set_pdo_mapping("rpdo", 4, [*lite, *m2], confirm=True)
    controller.nmt_start(6, confirm=True)
    with pytest.raises(SafetyError, match="Multi-Drive"):
        motor.send_rpdo(2, [10, 0, 3000], confirm=True)  # JG 3000
    with pytest.raises(SafetyError, match="Multi-Drive"):
        motor.send_rpdo(4, [0x63, 0, 1, 1000], confirm=True)  # M1 NULL, M2 command
    assert drive.rpdo_log == []
    motor.send_rpdo(2, [99, 0, 0], confirm=True)  # M2 NULL still asks for the echo
    assert len(drive.rpdo_log) == 1


def test_an_rpdo_x_that_failed_after_its_frame_went_out_leaves_x_for_the_stop(rig, monkeypatch):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    controller.nmt_pre_operational(6, confirm=True)
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x6040, 0, 16), pdo.MapEntry(0x3014, 0, 16)], confirm=True)
    controller.nmt_start(6, confirm=True)
    cia = motor.cia402()
    cia.prepare()

    def failed():
        raise RuntimeError("after the send")

    monkeypatch.setattr(cia, "resend_stop_after_racing_write", failed)
    with pytest.raises(RuntimeError):
        motor.send_rpdo(2, [0x0F, 1], confirm=True)
    monkeypatch.undo()
    assert drive.od[(0x3014, 0)] == 1
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0


def test_rpdo_mapping_net_io_x_twice_is_refused(rig):
    controller, motor, drive = rig
    controller.nmt_pre_operational(6, confirm=True)
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x3014, 0, 16), pdo.MapEntry(0x3014, 0, 16)], confirm=True)
    controller.nmt_start(6, confirm=True)
    with pytest.raises(SafetyError, match=r"3014h\) more than once"):
        motor.send_rpdo(2, [0, 1], confirm=True)
    assert drive.rpdo_log == [] and drive.od[(0x3014, 0)] == 0


def test_rpdo_with_net_io_x_follows_the_control_gate(rig):
    """Net IO X can start motion (FWD/REV/SERVO-ON): an RPDO carrying 3014h passes _require_control(), the
    same as write_net_io (user decision 2026-10-19)."""
    from dataclasses import replace

    controller, motor, drive = rig
    controller.nmt_pre_operational(6, confirm=True)
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x3014, 0, 16)], confirm=True)
    controller.nmt_start(6, confirm=True)
    motor._driver = replace(motor.driver, has_ddi2=False)
    with pytest.raises(SafetyError, match="ddi2"):
        motor.send_rpdo(2, [1], confirm=True)
    assert drive.rpdo_log == [] and drive.od[(0x3014, 0)] == 0
    motor._driver = replace(motor.driver, has_ddi2=True)  # bundled .ddi2
    motor.send_rpdo(2, [1], confirm=True)
    assert drive.rpdo_log
