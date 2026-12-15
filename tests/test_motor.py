import math
import re
import threading
import time
from dataclasses import replace
from importlib.resources import files

import pytest

from dexmart import mit
from dexmart.driverlist import scan_files
from dexmart.errors import (
    ConfigError,
    MotorFaultError,
    ReadbackMismatchError,
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SdoTimeoutError,
    StaleStateError,
)
from dexmart.frame import Frame
from dexmart.motor import Motor
from dexmart.params import RAM_BASE, load_params
from dexmart.session import SECONDS_A_TRANSFER_WAITS_FOR_STOPS


def test_identity(bench):
    motor, *_ = bench
    ident = motor.identity
    assert (ident.device_name, ident.hardware_version) == ("01-OMS2C-N015RE", "02")
    assert ident.firmware_version.startswith("OMS2MD1V100b")


def test_invalid_node_id(bench):
    _, _, _, session = bench
    for node in (0x00, 0x80, True):
        with pytest.raises(ConfigError, match="CANopen range"):
            Motor(session, node, load_params())
    for node in (0x10, 0x20, 0x70):  # valid CANopen nodes, not MIT ids: SDO only
        assert not Motor(session, node, load_params()).mit_capable


def test_a_published_driver_file_with_its_ddi2_gives_control(bench):
    _, drive, _, session = bench
    motor = Motor(session, 6, load_params())
    assert motor.control_allowed
    assert motor.write_raw("01-04", 4000, "ram") == 4000 and drive.ram[(1, 4)] == 4000
    motor.prepare()
    motor.write_net_io(0, confirm=True)


def test_the_device_name_does_not_gate_control(bench):
    _, drive, _, session = bench
    drive.strings[0x1008] = "test"
    motor = Motor(session, 6, load_params())
    assert motor.driver.has_ddi2 and motor.control_allowed
    motor.prepare()  # MIT; Multi-Drive and CiA 402 share _require_control but need another 01-11
    motor.write_net_io(0, confirm=True)


def test_a_drive_without_a_ddi2_is_refused(bench, tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist

    _, drive, _, session = bench
    del drive.strings[0x1008]  # read as UNKNOWN: the same as an unlisted name
    bundled = files("dexmart").joinpath("data", "driverlist", "OMS2MD1_V0100_Note_CH.mdi2")
    (tmp_path / "OMS2MD1_V0100.mdi2").write_text(bundled.read_text(encoding="utf-8-sig"), encoding="utf-8")
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", tmp_path)
    motor = Motor(session, 6, load_params())
    assert motor.identity.device_name == "UNKNOWN" and not motor.control_allowed
    for call in (motor.prepare, lambda: motor.multidrive().prepare(), lambda: motor.cia402().prepare()):
        with pytest.raises(SafetyError, match="ddi2"):
            call()
    with pytest.raises(SafetyError, match="ddi2"):
        motor.write_net_io(0, confirm=True)
    assert drive.od[(0x3014, 0)] == 0


def _edited_external_file(tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist

    src = files("dexmart").joinpath("data", "driverlist")
    for suffix in ("mdi2", "ddi2"):
        text = src.joinpath(f"OMS2MD1_V0100_Note_CH.{suffix}").read_text(encoding="utf-8-sig")
        if suffix == "mdi2":
            text = text.replace("M1: 馬達極數", "M1: 馬達極數 (edited)", 1)
        (tmp_path / f"OMS2MD1_V0100.{suffix}").write_text(text, encoding="utf-8")
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", tmp_path)


def test_an_unpublished_external_file_with_ddi2_never_gives_control(bench, tmp_path, monkeypatch):
    _, drive, _, session = bench
    _edited_external_file(tmp_path, monkeypatch)
    motor = Motor(session, 6, load_params())
    assert motor.driver.origin == "external" and motor.driver.has_ddi2 and not motor.driver.published
    assert not motor.control_allowed
    for call in (motor.prepare, lambda: motor.multidrive().prepare(), lambda: motor.cia402().prepare()):
        with pytest.raises(SafetyError, match="not a published"):
            call()
    with pytest.raises((SafetyError, ConfigError), match="not a published"):
        motor.write_net_io(0, confirm=True)
    assert drive.mit_frames == [] and drive.od[(0x3014, 0)] == 0


def test_an_unpublished_file_does_not_unlock_fixed_writes(bench, tmp_path, monkeypatch):
    _, drive, _, session = bench
    _edited_external_file(tmp_path, monkeypatch)
    motor = Motor(session, 6, load_params())
    before = dict(drive.od)
    for call in (
        lambda: motor.reset_parameters(confirm=True),
        lambda: motor.clear_alarm_history(confirm=True),
    ):
        with pytest.raises(ConfigError, match="not a published"):
            call()
    assert drive.od == before
    motor.write_access_level(0)  # telling the drive a level is not a parameter write
    motor.access_level = 3
    motor.clear_alarm_history(confirm=True)


@pytest.mark.parametrize("path", ["write_net_io", "rpdo"])
def test_net_io_with_an_unpublished_file_is_refused_at_every_access_level(bench, tmp_path, monkeypatch, path):
    from dexmart import pdo

    _, drive, _, session = bench
    _edited_external_file(tmp_path, monkeypatch)
    motor = Motor(session, 6, load_params())
    motor.access_level = 3  # the RPDO mapping is a write too
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x3014, 0, 16)], confirm=True)
    send = {
        "write_net_io": lambda x: motor.write_net_io(x, confirm=True),
        "rpdo": lambda x: motor.send_rpdo(2, iter([x]), confirm=True),  # a one-shot iterable is gated too
    }[path]
    for level in (0, 3):
        motor.access_level = level
        with pytest.raises((SafetyError, ConfigError), match="not a published"):
            send(1)
    assert drive.od[(0x3014, 0)] == 0


def test_multidrive_net_io_0_under_inverted_09_16_is_refused(bench):
    _, drive, _, session = bench
    motor = Motor(session, 6, load_params())
    drive.ram[(1, 11)] = 0
    md = motor.multidrive()
    md.prepare()
    drive.ram[(9, 16)] = 1  # inverted logic: X = 0 would switch every input on
    sent = len(drive.rpdo_log)
    with pytest.raises(SafetyError, match="09-16"):
        md.net_io(0, confirm=True)
    assert drive.rpdo_log[sent:] == []


def test_an_unpublished_external_file_needs_access_level_3_for_every_write(bench, tmp_path, monkeypatch):
    _, drive, _, session = bench
    _edited_external_file(tmp_path, monkeypatch)
    motor = Motor(session, 6, load_params())
    before = drive.ram[(1, 4)]
    with pytest.raises(SafetyError, match="not a published"):
        motor.write_raw("01-04", 4000, "ram")
    with pytest.raises(ConfigError, match="not a published"):
        motor.write_many({"01-04": 4000}, "ram")
    assert drive.ram[(1, 4)] == before
    motor.access_level = 3
    assert motor.write_raw("01-04", 4000, "ram") == 4000


def test_a_file_that_becomes_unpublished_on_reload_clears_prepare(bench, tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist

    _, drive, _, session = bench
    src = files("dexmart").joinpath("data", "driverlist")
    for suffix in ("mdi2", "ddi2"):
        text = src.joinpath(f"OMS2MD1_V0100_Note_CH.{suffix}").read_text(encoding="utf-8-sig")
        (tmp_path / f"OMS2MD1_V0100.{suffix}").write_text(text, encoding="utf-8")
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", tmp_path)
    motor = Motor(session, 6, load_params())
    assert motor.driver.published and motor.control_allowed
    motor.prepare()
    _edited_external_file(tmp_path, monkeypatch)
    motor.reload_driver_texts()
    assert not motor.driver.published
    with pytest.raises(SafetyError, match="prepare"):
        motor.enable()
    assert drive.mit_frames == []


def _published_external_pair(tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist

    src = files("dexmart").joinpath("data", "driverlist")
    for suffix in ("mdi2", "ddi2"):
        text = src.joinpath(f"OMS2MD1_V0100_Note_CH.{suffix}").read_text(encoding="utf-8-sig")
        (tmp_path / f"OMS2MD1_V0100.{suffix}").write_text(text, encoding="utf-8")
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", tmp_path)


@pytest.mark.parametrize("edit", ["unpublish", "remove ddi2"])
def test_a_reload_that_loses_control_clears_every_prepare(bench, tmp_path, monkeypatch, edit):
    _, drive, _, session = bench
    _published_external_pair(tmp_path, monkeypatch)
    motor = Motor(session, 6, load_params())
    motor.prepare()
    cia402, multidrive = motor.cia402(), motor.multidrive()
    drive.ram[(1, 11)] = 0
    multidrive.prepare()
    drive.ram[(1, 11)] = 5  # CIA402_CAN
    cia402.prepare()
    assert multidrive.prepared and cia402.prepared
    if edit == "unpublish":
        _edited_external_file(tmp_path, monkeypatch)
    else:
        (tmp_path / "OMS2MD1_V0100.ddi2").unlink()
    motor.reload_driver_texts()
    assert not motor.control_allowed
    assert not cia402.prepared and not multidrive.prepared
    with pytest.raises(SafetyError, match="prepare"):
        motor.enable()
    assert drive.mit_frames == []


@pytest.mark.parametrize("action", ["enable", "svon", "switch_on", "rpdo"])
def test_motion_checks_the_file_again_when_it_is_sent(bench, tmp_path, monkeypatch, action):
    from dexmart import pdo

    _, drive, _, session = bench
    _published_external_pair(tmp_path, monkeypatch)
    motor = Motor(session, 6, load_params())
    if action == "enable":
        motor.prepare()
        send = motor.enable
    elif action == "svon":
        drive.ram[(1, 11)] = 0
        obj = motor.multidrive()
        obj.prepare()
        send = lambda: obj.svon(confirm=True)  # noqa: E731
    elif action == "switch_on":
        drive.ram[(1, 11)] = 5
        obj = motor.cia402()
        obj.prepare()
        send = lambda: obj.switch_on(confirm=True)  # noqa: E731
    else:
        drive.ram[(1, 11)] = 5
        entries = [pdo.MapEntry(0x6040, 0, 16), pdo.MapEntry(0x60FF, 0, 32)]
        motor.set_pdo_mapping("rpdo", 2, entries, confirm=True)
        motor.cia402().prepare()
        send = lambda: motor.send_rpdo(2, [0x0F, 100], confirm=True)  # noqa: E731
    _edited_external_file(tmp_path, monkeypatch)
    motor._match_driver()  # a file installed without clearing prepare (the lazy first match)
    motor.access_level = 3  # past the write gate: only the control gate is left to refuse
    controlwords = list(drive.controlwords)
    with pytest.raises(SafetyError, match="not a published"):
        send()
    assert drive.mit_frames == [] and drive.controlwords == controlwords


@pytest.mark.parametrize("mode", ["multidrive", "cia402"])
def test_a_file_reload_right_after_the_control_gate_fails_prepare(bench, mode):
    _, drive, _, session = bench
    motor = Motor(session, 6, load_params())
    drive.ram[(1, 11)] = 0 if mode == "multidrive" else 5
    obj = motor.multidrive() if mode == "multidrive" else motor.cia402()
    gate = motor._require_control

    def gate_then_reload():
        out = gate()
        motor._invalidate_modes()  # what reload_driver_texts does when the file loses control
        return out

    motor._require_control = gate_then_reload
    with pytest.raises(SafetyError, match="call it again"):
        obj.prepare()
    assert not obj.prepared


def test_write_param_is_refused_when_the_file_changes_after_the_value_was_converted(bench):
    _, drive, _, session = bench
    motor = Motor(session, 6, load_params())
    before = drive.ram[(1, 4)]
    param_info = motor.param_info

    def convert_then_reload(pid):
        entry = param_info(pid)
        motor.reload_driver_texts()
        return entry

    motor.param_info = convert_then_reload
    with pytest.raises(SafetyError, match="driver file changed"):
        motor.write_param("01-04", 4000, "ram")
    assert drive.ram[(1, 4)] == before


def test_a_dynamic_page_is_not_selected_when_the_file_changes_after_the_page_check(bench):
    _, drive, _, session = bench
    motor = Motor(session, 6, load_params())
    page = next(p for p in sorted(motor.driver.dynamic) if p != drive.ram[(9, 17)])
    read_raw = motor.read_raw

    def reload_then_read(pid, target):
        motor.reload_driver_texts()  # a new DriverFile object, between the page check and the write
        return read_raw(pid, target)

    motor.read_raw = reload_then_read
    with pytest.raises(SafetyError, match="driver file changed"):
        motor.read_dynamic(page)
    assert drive.ram[(9, 17)] != page


def test_an_unpublished_file_selects_a_dynamic_page_only_at_access_level_3(bench, tmp_path, monkeypatch):
    _, drive, _, session = bench
    _edited_external_file(tmp_path, monkeypatch)
    motor = Motor(session, 6, load_params())
    page = next(p for p in sorted(motor.driver.dynamic) if p != drive.ram[(9, 17)])
    with pytest.raises(SafetyError, match="not a published"):
        motor.read_dynamic(page)
    assert drive.ram[(9, 17)] != page
    motor.access_level = 3
    motor.read_dynamic(page)
    assert drive.ram[(9, 17)] == page


def test_unknown_firmware_without_file_refuses_every_write(bench):
    _, _, _, session = bench
    from dexmart.transport.mock import MockDrive

    drive = MockDrive(7, firmware_version="ZZZ9MD1V999")
    session.transport.drives[7] = drive
    motor = Motor(session, 7, load_params())
    assert motor.driver is None and motor.read_raw("01-04", "ram") == drive.ram[(1, 4)]
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.write_net_io(0, confirm=True)
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.configure(confirm=True)
    assert drive.maintenance == [] and drive.od[(0x3014, 0)] == 0


def test_identity_partial_failure_keeps_firmware(bench):
    _, drive, _, session = bench
    del drive.strings[0x1008]  # the mock answers SDO abort 06020000 for a missing string object
    motor = Motor(session, 6, load_params())
    ident = motor.identity
    assert ident.device_name == "UNKNOWN" and ident.firmware_version.startswith("OMS2MD1V100b")
    assert list(motor.identity_errors) == ["1008h"] and motor.driver is not None
    assert motor.write_raw("01-04", 4000, "ram") == 4000


def test_identity_timeout_still_raises(bench):
    _, drive, transport, session = bench
    del transport.drives[6]
    motor = Motor(session, 6, load_params())
    with pytest.raises(SdoTimeoutError):
        motor.identity
    transport.drives[6] = drive  # a timeout is not cached: the next access reads again
    assert motor.identity.firmware_version.startswith("OMS2MD1V100b")


def test_duplicate_external_file_gives_no_driver_and_a_reason(bench, tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist

    _, _, _, session = bench
    bundled = files("dexmart").joinpath("data", "driverlist", "OMS2MD1_V0100_Note_CH.mdi2")
    for name in ("a.mdi2", "b.mdi2"):
        (tmp_path / name).write_text(bundled.read_text(encoding="utf-8-sig"), encoding="utf-8")
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", tmp_path)
    motor = Motor(session, 6, load_params())
    assert motor.driver is None and "duplicate" in motor.driver_error
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.write_raw("01-04", 4000, "ram")


def test_mdi2_only_driver_refuses_monitor(bench, tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist

    _, drive, _, session = bench
    bundled = files("dexmart").joinpath("data", "driverlist", "OMS2MD1_V0100_Note_CH.mdi2")
    (tmp_path / "OMS2MD1_V0100.mdi2").write_text(bundled.read_text(encoding="utf-8-sig"), encoding="utf-8")
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", tmp_path)  # scan_files reads it at call time
    motor = Motor(session, 6, load_params())
    assert motor.driver.has_ddi2 is False
    for read in (motor.read_monitor, motor.read_diagnosis, lambda: motor.read_dynamic(0)):
        with pytest.raises(ConfigError, match="ddi2"):
            read()
    assert motor.read_param("01-04", "ram") == drive.ram[(1, 4)]
    with pytest.raises(SafetyError, match="ddi2"):
        motor.prepare()  # no .ddi2: parameters only


def test_read_param_and_raw(bench):
    motor, drive, *_ = bench
    drive.ram[(7, 25)] = 50
    assert motor.read_param("07-25", "ram") == pytest.approx(5.0)
    assert motor.read_param("01-11", "ram") == 6
    assert motor.read_raw("02-01", "ram") == 0
    assert motor.read_param("02-01", "ram") == 0  # every DRIVERLIST row is readable by id
    assert motor.param_info("01-04").name == "M1: 無載全轉速"


def test_write_ram_then_eep(bench):
    motor, drive, *_ = bench
    drive.max.update(dict.fromkeys(((7, 23), (7, 24), (7, 25)), 0xFFFF))  # firmware with writable MIT ranges
    assert motor.write_param("07-23", 3.3, "ram") == 33
    assert (drive.ram[(7, 23)], drive.eep[(7, 23)]) == (33, 0)
    with pytest.raises(SafetyError, match="confirm"):
        motor.write_param("07-23", 3.3, "eep")
    motor.write_param("07-23", 3.3, "eep", confirm=True)
    assert drive.eep[(7, 23)] == 33


@pytest.mark.parametrize(
    "pid, value, target, error, match",
    [
        ("09-19", 33, "ram", ConfigError, "outside 0..32"),
        ("03-05", 100.1, "ram", ConfigError, "outside 0..1000"),
        ("07-23", 3.33, "ram", ConfigError, "multiple"),
        ("07-23", math.nan, "ram", ConfigError, "finite"),
        ("01-11", 3, "ram", ConfigError, "not in"),
        ("10-01", 1, "ram", ConfigError, "no CAN mapping"),
        ("07-23", 3.3, "eep", SafetyError, "confirm"),
        ("07-23", 3.3, "max", SafetyError, "confirm"),
        ("07-23", 3.3, "flash", ConfigError, "writes go to"),
    ],
)
def test_write_rejections_send_nothing(bench, pid, value, target, error, match):
    motor, drive, transport, _ = bench
    with pytest.raises(error, match=match):
        motor.write_param(pid, value, target)
    assert not [f for f in transport.sent if f.data[:1] == b"\x2b"]  # no SDO download was sent
    assert drive.ram[(7, 23)] == 0


def test_reserved_bits_are_protected(bench):
    motor, drive, *_ = bench
    drive.ram[(5, 30)] = 0b101  # bit2 reserved but set on the drive
    with pytest.raises(SafetyError, match="only bits"):
        motor.write_param("05-30", 0, "ram")
    motor.write_param("05-30", 0b100, "ram")
    assert drive.ram[(5, 30)] == 0b100


def test_readback_mismatch(bench):
    motor, drive, *_ = bench
    drive.max.update(dict.fromkeys(((7, 23), (7, 24), (7, 25)), 0xFFFF))  # firmware with writable MIT ranges
    motor.identity  # cache identity first so the injection hits the write
    drive.inject = "readback_mismatch"
    with pytest.raises(ReadbackMismatchError):
        motor.write_param("07-23", 3.3, "ram")


def test_write_timeout_blocks_further_writes(bench):
    motor, drive, *_ = bench
    motor.identity
    drive.inject = "sdo_timeout"  # 05-23 has a file range: the first SDO is the download itself
    with pytest.raises(SdoTimeoutError, match="result unknown"):
        motor.write_param("05-23", 500, "ram")
    with pytest.raises(SafetyError, match="result unknown"):
        motor.write_param("09-17", 1, "ram")
    assert motor.read_param("05-23", "ram") == 0  # reads still allowed; the mock dropped the write


def test_prepare_reads_mode_and_ranges(bench):
    motor, drive, *_ = bench
    drive.ram[(7, 23)] = 33
    limits = motor.prepare()
    assert (limits.p_max, limits.v_max, limits.t_max) == (3.3, 65.0, 18.0)
    drive.ram[(1, 11)] = 2
    with pytest.raises(SafetyError, match="01-11"):
        motor.prepare()


def test_control_requires_prepare_and_write_resets_it(bench):
    motor, drive, *_ = bench
    drive.max.update(dict.fromkeys(((7, 23), (7, 24), (7, 25)), 0xFFFF))  # firmware with writable MIT ranges
    for call in (motor.enable, lambda: motor.send_mit(0, 0, 0, 0, 0), lambda: motor.set_zero(confirm=True)):
        with pytest.raises(SafetyError, match="prepare"):
            call()
    motor.prepare()
    motor.write_param("07-25", 5.0, "ram")
    with pytest.raises(SafetyError, match="prepare"):
        motor.send_mit(0, 0, 0, 0, 0)


def test_an_om11_drive_with_its_published_driver_file_controls_without_a_motor_model(bench):
    from dexmart.transport.mock import MockDrive

    _, _, _, session = bench
    drive = MockDrive(7, device_name="01-OM11C-N010RE", firmware_version="OM11MD1V102b 2026092110")
    session.transport.drives[7] = drive
    motor = Motor(session, 7, load_params())
    assert motor.driver.has_ddi2 and motor.driver.published and motor.control_allowed
    drive.ram[(7, 25)] = 50  # MIT_TMax 5.0 Nm
    assert motor.prepare().t_max == 5.0
    motor.enable()
    motor.send_mit(0, 0, 0, 0, 5.0)
    sent = list(drive.mit_frames)
    with pytest.raises(ConfigError, match="tau"):
        motor.send_mit(0, 0, 0, 0, 5.01)
    assert drive.mit_frames == sent
    motor.disable()


def test_tau_limits_send_nothing(bench):
    motor, drive, *_ = bench
    drive.ram[(7, 25)] = 100  # MIT_TMax 10.0 Nm
    motor.prepare()
    with pytest.raises(ConfigError, match="tau"):
        motor.send_mit(0, 0, 0, 0, 10.5)
    with pytest.raises(ConfigError, match="tau"):
        motor.send_mit(0, 0, 0, 0, -10.5)
    for bad in (math.nan, math.inf):
        with pytest.raises(ConfigError, match="tau"):
            motor.send_mit(0, 0, 0, 0, bad)
    with pytest.raises(ConfigError, match="pos"):
        motor.send_mit(13.0, 0, 0, 0, 0)
    assert drive.mit_frames == []
    assert not motor.enable_attempted


def test_enable_mit_feedback(bench):
    motor, drive, *_ = bench
    motor.prepare()
    motor.enable()
    assert drive.enabled and motor.enable_attempted
    seq = motor.wait_state(1.0).seq
    motor.send_mit(pos=1.0, vel=0.0, kp=20.0, kd=1.0, tau=0.5)
    state = motor.wait_state(1.0, after_seq=seq)
    assert abs(state.pos - 1.0) <= 25 / 65535 * 2
    assert abs(state.tau - 0.5) <= 36 / 4095 * 2
    assert state.age < 1.0
    assert motor.fresh_state(1.0) is state
    motor.disable()
    assert not drive.enabled


def test_set_zero_needs_confirm(bench):
    motor, drive, *_ = bench
    motor.prepare()
    with pytest.raises(SafetyError, match="confirm"):
        motor.set_zero()
    motor.set_zero(confirm=True)
    assert drive.mit_frames[-1] == mit.SET_ZERO


def test_set_zero_is_refused_in_motor_mode_unless_asked_for(bench):
    motor, drive, *_ = bench
    motor.set_watchdog(5.0)
    motor.prepare()
    motor.enable()
    with pytest.raises(SafetyError, match="motor mode"):
        motor.set_zero(confirm=True)
    assert mit.SET_ZERO not in drive.mit_frames
    motor.set_zero(confirm=True, in_motor_mode=True)
    assert drive.mit_frames[-1] == mit.SET_ZERO
    motor.disable()
    motor.set_zero(confirm=True)
    assert drive.mit_frames[-1] == mit.SET_ZERO


def test_fault_and_stale(bench):
    motor, drive, *_ = bench
    motor.prepare()
    drive.error_code = 0xA
    motor.send_mit(0, 0, 0, 0, 0)
    motor.wait_state(1.0)
    with pytest.raises(MotorFaultError, match="overcurrent"):
        motor.fresh_state(1.0)
    time.sleep(0.06)
    with pytest.raises(StaleStateError):
        motor.fresh_state(0.05)


def test_wait_state_timeout(bench):
    motor, drive, *_ = bench
    motor.set_watchdog(None)  # its FD at 0.1 s would draw a feedback frame
    motor.prepare()
    drive.inject = "no_feedback"
    motor.send_mit(0, 0, 0, 0, 0)
    with pytest.raises(StaleStateError):
        motor.wait_state(0.1)


def test_feedback_ignored_before_prepare_and_after_write(bench):
    motor, drive, transport, _ = bench
    drive.max.update(dict.fromkeys(((7, 23), (7, 24), (7, 25)), 0xFFFF))  # firmware with writable MIT ranges
    frame = Frame(0x16, mit.encode_feedback(6, 0, 1.0, 0, 0, 30, 31, mit.MitLimits()))
    transport.inject_rx(frame)
    motor.read_raw("01-11", "ram")  # its reply comes through the RX thread after the injected frame
    assert motor.state is None
    motor.prepare()
    transport.inject_rx(frame)  # positive control: after prepare() the same frame is decoded
    decoded = motor.wait_state(1.0)
    assert decoded.pos == pytest.approx(1.0, abs=0.001)
    motor.write_param("07-23", 3.3, "ram")  # ranges changed; decoding must stop until prepare()
    transport.inject_rx(frame)
    motor.read_raw("01-11", "ram")  # RX thread has handled the frame by now
    assert motor.state.seq == decoded.seq  # the new frame was not decoded


def test_disable_works_after_rx_failure(bench):
    motor, drive, transport, session = bench
    transport.rx_broken = True
    deadline = time.monotonic() + 1
    while session.failure is None and time.monotonic() < deadline:
        time.sleep(0.005)
    motor.disable()
    assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE


def test_send_mit_refuses_frames_that_look_like_commands(bench):
    _, drive, _, session = bench
    motor = Motor(session, 6, load_params())
    motor.prepare()
    for tau in (17.995, 17.98, 17.99):  # encode to FF×7 FE / FC / FD with default ranges
        with pytest.raises(SafetyError, match="command"):
            motor.send_mit(12.5, 65.0, 500.0, 5.0, tau)
    assert drive.mit_frames == []


def test_write_protocol_error_blocks_further_writes(bench, monkeypatch):
    motor, drive, *_ = bench
    drive.max.update(dict.fromkeys(((7, 23), (7, 24), (7, 25)), 0xFFFF))  # firmware with writable MIT ranges

    def broken(index, sub, value, **kwargs):
        raise SdoProtocolError("late reply")

    monkeypatch.setattr(motor._sdo_gated, "write_u16", broken)
    with pytest.raises(SdoProtocolError):
        motor.write_param("07-23", 3.3, "ram")
    with pytest.raises(SafetyError, match="result unknown"):
        motor.write_param("07-24", 1.0, "ram")


def test_write_abort_does_not_block(bench):
    motor, drive, *_ = bench
    motor.identity
    drive.inject = "sdo_abort"  # 05-23 has a file range: the first SDO is the download itself
    with pytest.raises(SdoAbortError):
        motor.write_param("05-23", 500, "ram")
    assert motor.write_param("05-23", 500, "ram") == 500


def test_prepare_cannot_interleave_with_write(bench, monkeypatch):
    motor, drive, *_ = bench
    drive.max.update(dict.fromkeys(((7, 23), (7, 24), (7, 25)), 0xFFFF))  # firmware with writable MIT ranges
    motor.prepare()
    original = motor._sdo_gated.write_u16
    racer = threading.Thread(target=motor.prepare)

    def slow_write(index, sub, value, **kwargs):
        racer.start()  # a concurrent prepare() must wait for this write to finish
        time.sleep(0.1)
        original(index, sub, value, **kwargs)

    monkeypatch.setattr(motor._sdo_gated, "write_u16", slow_write)
    motor.write_param("07-25", 5.0, "ram")
    racer.join(2.0)
    assert motor.limits is not None and motor.limits.t_max == 5.0


def test_reserved_row_takes_the_drive_range(bench):
    motor, drive, transport, _ = bench
    pid = next(p for p, e in motor.catalog.items() if e.check_drive_range and not e.unnamed)
    key = tuple(int(x) for x in pid.split("-"))
    drive.max[key] = 0
    with pytest.raises(ConfigError, match="drive's own range"):
        motor.write_raw(pid, 1, "ram")
    assert motor.write_raw(pid, 0, "ram") == 0


def test_any_file_parameter_is_writable_within_range(bench):
    motor, drive, *_ = bench
    assert motor.write_raw("01-04", 4000, "ram") == 4000
    assert drive.ram[(1, 4)] == 4000


def test_firmware_without_driver_file_is_raw_only(bench):
    _, _, _, session = bench
    from dexmart.transport.mock import MockDrive

    other = MockDrive(7, firmware_version="OMS2MD1V0200b")
    session.transport.drives[7] = other
    motor = Motor(session, 7, load_params())
    assert motor.driver is None and motor.catalog is None
    assert motor.read_raw("07-23", "ram") == 0
    with pytest.raises(SafetyError, match="ddi2"):
        motor.prepare()
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.read_param("07-23", "ram")
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.write_param("07-23", 3.3, "ram")


def _exits(drive):
    return sum(1 for f in drive.mit_frames if f == mit.EXIT_MOTOR_MODE)


def test_watchdog_sends_fd_when_mit_stops(bench):
    motor, drive, *_ = bench
    assert motor.watchdog == 0.1  # on by default
    motor.prepare()
    motor.enable()
    stops = motor.stop_count
    time.sleep(0.3)
    assert not drive.enabled and _exits(drive) == 1 and motor.watchdog_tripped
    assert motor.stop_count != stops
    with pytest.raises(SafetyError, match="watchdog"):
        motor.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)
    motor.enable()  # re-arms and clears the trip
    assert drive.enabled and not motor.watchdog_tripped
    motor.disable()


def test_mit_on_from_fc_until_an_fd(bench):
    motor, drive, *_ = bench
    motor.prepare()
    assert not motor.mit_on
    motor.enable()
    assert motor.mit_on
    time.sleep(0.3)
    assert motor.watchdog_tripped and not motor.mit_on
    motor.enable()
    motor.disable()
    assert not motor.mit_on


def test_mit_on_stays_while_the_watchdog_fd_cannot_go_out(bench):
    """Codex 5bee864 (failed-stop d): no FD went out, so motor mode may still be on."""
    motor, drive, transport, _ = bench
    motor.set_watchdog(0.1)
    motor.prepare()
    motor.enable()
    transport.fail_send = True
    try:
        time.sleep(0.4)
        assert motor.watchdog_tripped and motor.mit_on
    finally:
        transport.fail_send = False
    time.sleep(0.4)
    assert not motor.mit_on and drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE


def test_watchdog_fed_by_send_mit_and_disarmed_by_disable(bench):
    motor, drive, *_ = bench
    motor.set_watchdog(0.3)  # wide margin against a loaded CI machine
    motor.prepare()
    motor.enable()
    end = time.monotonic() + 0.7
    while time.monotonic() < end:
        motor.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)
        time.sleep(0.02)
    assert drive.enabled and _exits(drive) == 0
    motor.disable()
    time.sleep(0.45)
    assert _exits(drive) == 1 and not motor.watchdog_tripped  # only the explicit disable


def test_watchdog_off_and_validation(bench):
    motor, drive, *_ = bench
    motor.set_watchdog(None)
    motor.prepare()
    motor.enable()
    time.sleep(0.25)
    assert drive.enabled and _exits(drive) == 0
    for bad in (0, -1, 11, True, "1"):
        with pytest.raises(ConfigError, match="watchdog"):
            motor.set_watchdog(bad)
    motor.disable()


def test_watchdog_retries_a_failed_fd_until_it_goes_out(bench):
    from dexmart.errors import TransportError

    motor, drive, transport, session = bench
    motor.prepare()
    motor.enable()
    real, failures = session.send_best_effort, []

    def flaky(frame):
        if frame.data == mit.EXIT_MOTOR_MODE and len(failures) < 2:
            failures.append(1)
            raise TransportError("ENOBUFS")
        real(frame)

    session.send_best_effort = flaky
    time.sleep(0.4)
    assert len(failures) == 2 and _exits(drive) == 1 and not drive.enabled


def test_failed_disable_leaves_the_watchdog_armed(bench):
    from dexmart.errors import TransportError

    motor, drive, transport, session = bench
    motor.prepare()
    motor.enable()
    real, failures = session.send_best_effort, []

    def flaky(frame):
        if frame.data == mit.EXIT_MOTOR_MODE and not failures:
            failures.append(1)
            raise TransportError("ENOBUFS")
        real(frame)

    session.send_best_effort = flaky
    with pytest.raises(TransportError):
        motor.disable()
    time.sleep(0.3)  # the watchdog still fires and sends the FD that disable() could not
    assert failures and _exits(drive) == 1 and not drive.enabled and motor.watchdog_tripped


def test_enable_during_watchdog_retry_gets_no_stray_fd(bench):
    from dexmart.errors import TransportError

    motor, drive, transport, session = bench
    motor.prepare()
    motor.enable()
    real = session.send_best_effort

    def down(frame):
        if frame.data == mit.EXIT_MOTOR_MODE:
            raise TransportError("ENOBUFS")
        real(frame)

    session.send_best_effort = down
    time.sleep(0.3)
    assert motor.watchdog_tripped
    motor.set_watchdog(2.0)
    motor.enable()
    session.send_best_effort = real
    time.sleep(0.3)  # the retry loop wakes, sees enable() took over and sends nothing
    assert drive.enabled


def test_disable_does_not_disarm_a_later_enable(bench):
    motor, drive, transport, session = bench
    motor.prepare()
    real = session.send_best_effort

    def enable_after_fd(frame):
        real(frame)
        if frame.data == mit.EXIT_MOTOR_MODE:
            session.send_best_effort = real
            motor.enable()  # another thread's enable() lands between disable()'s FD and its disarm

    session.send_best_effort = enable_after_fd
    motor.disable()
    time.sleep(0.3)
    assert motor.watchdog_tripped and not drive.enabled  # the watchdog still guards that enable()


def test_disable_clears_the_trip_and_set_watchdog_rearms(bench):
    motor, drive, *_ = bench
    motor.prepare()
    motor.enable()
    time.sleep(0.25)
    assert motor.watchdog_tripped
    motor.disable()
    motor.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)  # zero-gain while disabled is allowed again
    motor.disable()
    motor.set_watchdog(2.0)  # longer window first: a slow machine must not trip between the two calls
    motor.enable()
    time.sleep(0.25)
    assert drive.enabled and not motor.watchdog_tripped
    motor.disable()


def test_add_motor_passes_the_watchdog(rig):
    controller, motor, drive = rig
    assert motor.watchdog == 0.1
    other = controller.add_motor(7, watchdog=None)
    assert other.watchdog is None


def test_disable_between_arm_and_fc_cancels_the_enable(bench):
    motor, drive, *_ = bench
    motor.prepare()
    real = motor._arm_watchdog

    def arm_then_disable(**kw):
        previous = real(**kw)
        if kw.get("enabling"):
            motor.disable()  # another thread's disable() lands after the arm, before the FC
        return previous

    motor._arm_watchdog = arm_then_disable
    with pytest.raises(SafetyError, match="stop"):
        motor.enable()
    assert drive.mit_frames == [mit.EXIT_MOTOR_MODE]
    assert not drive.enabled and not motor.mit_on


def test_mode_write_needs_configure_before_prepare(bench):
    motor, drive, *_ = bench
    motor.write_raw("01-11", 6, "ram")
    with pytest.raises(SafetyError, match="not applied"):
        motor.prepare()
    motor.configure(confirm=True)
    assert motor.prepare() is not None


def test_eep_mode_write_needs_configure_or_boot_up_before_prepare(bench):
    # bench 2026-11-19: after an EEP write of 01-11 the drive read RAM 01-11 = 6 at once and still ran its
    # power-on mode, so Enter Motor Mode got no answer until a power cycle
    motor, drive, *_ = bench
    drive.eep[(1, 11)] = 5
    drive.power_cycle()
    motor.write_raw("01-11", 6, "eep", confirm=True)
    assert motor.read_raw("01-11", "ram") == 6 and drive.mode == 5
    with pytest.raises(SafetyError, match="01-11 was written but not applied"):
        motor.prepare()
    motor.configure(confirm=True)
    assert motor.prepare() is not None and drive.mode == 6


def test_eep_mode_write_is_applied_by_a_boot_up(bench):
    motor, drive, transport, _session = bench
    motor.write_raw("01-11", 6, "eep", confirm=True)
    with pytest.raises(SafetyError, match="not applied"):
        motor.prepare()
    drive.power_cycle()
    transport.inject_rx(Frame(0x706, b"\x00"))
    motor.read_raw("01-11", "ram")  # its reply comes through the RX thread after the boot-up frame
    assert motor.prepare() is not None


def test_mode_write_reaching_prepare_midway_is_refused(bench):
    import threading

    motor, drive, *_ = bench
    drive.ram[(1, 11)] = drive.eep[(1, 11)] = 5
    cia = motor.cia402()
    real_pending, result = motor._set_mode_pending, {}

    def pending():  # a cia402 prepare() completes between the 01-11 invalidation and the pending flag
        if not result:
            t = threading.Thread(target=lambda: result.setdefault("r", _try(cia.prepare)))
            t.start()
            t.join()
        real_pending()

    motor._set_mode_pending = pending
    motor.write_raw("01-11", 5, "ram")
    assert not cia.prepared and motor._mode_pending


def _try(fn):
    try:
        return fn()
    except Exception as exc:
        return exc


def test_reset_communication_keeps_a_pending_mode_write(rig):
    controller, motor, drive = rig
    motor.write_raw("01-11", 6, "ram")
    seq = motor._hb_seq
    controller.nmt_reset_communication(6, confirm=True)
    motor.wait_heartbeat(1.0, after_seq=seq)  # boot-up after reset communication
    with pytest.raises(SafetyError, match="not applied"):
        motor.prepare()
    seq = motor._hb_seq
    controller.nmt_reset_node(6, confirm=True)
    motor.wait_heartbeat(1.0, after_seq=seq)
    assert motor.prepare() is not None


def test_configure_clears_prepared_before_the_download(bench):
    motor, drive, *_ = bench
    md = motor.multidrive()
    md.prepared = True
    owned = []

    class Probe:  # records whether _invalidate_modes holds _cond while it clears prepared
        def __setattr__(self, name, value):
            owned.append(motor._cond._is_owned())

    motor._cia402 = Probe()
    seen = []
    real = motor._download

    def download(*args, **kwargs):
        seen.append(md.prepared)
        return real(*args, **kwargs)

    motor._download = download
    motor.configure(confirm=True)
    assert seen == [False] and owned == [True]


def test_failed_mit_send_does_not_feed_the_watchdog(bench):
    from dexmart.errors import TransportError

    motor, drive, transport, _ = bench
    motor.set_watchdog(2.0)
    motor.prepare()
    motor.enable()
    deadline = motor._wd_deadline
    time.sleep(0.01)
    transport.fail_send = True
    with pytest.raises(TransportError):
        motor.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)
    transport.fail_send = False
    assert motor._wd_deadline == deadline
    motor.disable()


def test_enable_between_trip_and_first_fd_gets_no_fd(bench, monkeypatch):
    import dexmart.motor as motor_module

    motor, drive, *_ = bench
    motor.prepare()

    class Log:
        def warning(self, msg, *args):
            if "watchdog sends" in msg:  # the watchdog tripped and is about to send FD
                motor.set_watchdog(None)
                motor.enable()

        def __getattr__(self, name):
            return lambda *a, **k: None

    monkeypatch.setattr(motor_module, "log", Log())
    motor.enable()
    time.sleep(0.3)
    assert drive.enabled and _exits(drive) == 0


def test_malformed_mit_feedback_is_counted_and_warned_once(bench, caplog):
    motor, drive, transport, _ = bench
    motor.prepare()
    for _ in range(3):
        transport.inject_rx(Frame(mit.feedback_id(6), bytes(3)))
    transport.inject_rx(drive.heartbeat_frame())
    motor.wait_heartbeat(1.0)
    assert motor.malformed_frames == 3
    assert sum("malformed" in r.getMessage() for r in caplog.records) == 1


def test_frames_during_construction_are_safe(bench):
    _, _, _, session = bench

    class Eager:  # delivers a boot-up as soon as the heartbeat handler is subscribed
        def __getattr__(self, name):
            return getattr(session, name)

        def subscribe(self, can_id, handler):
            session.subscribe(can_id, handler)
            if can_id == 0x707:
                handler(Frame(can_id, b"\x00"))

    Motor(Eager(), 7, load_params())


def _gated_calls():
    from dexmart import pdo

    return [
        lambda m: m.write_raw("09-17", 1, "ram"),
        lambda m: m.write_many({"09-17": 1}, "ram"),
        lambda m: m.configure(confirm=True),
        lambda m: m.alarm_reset(confirm=True),
        lambda m: m.clear_alarm_history(confirm=True),
        lambda m: m.clear_com_error_history(confirm=True),
        lambda m: m.write_net_io(1, confirm=True),
        lambda m: m.clear_error_history(confirm=True),
        lambda m: m.set_heartbeat_time(100, confirm=True),
        lambda m: m.set_pdo_mapping("tpdo", 2, [pdo.MapEntry(0x3046, 1, 8)], confirm=True),
        lambda m: m.set_tpdo_timing(2, 0xFF, confirm=True),
        lambda m: m.send_rpdo(1, [99, 0, 0], confirm=True),
    ]


@pytest.mark.parametrize("call", _gated_calls())
def test_firmware_without_a_file_refuses_every_gated_call(bench, call):
    _, drive, transport, session = bench
    drive.strings[0x100A] = "ZZZ9MD1V999"  # no file: with a file these SDO writes pass (2026-10-16)
    motor = Motor(session, 6, load_params())
    motor.read_pdo("rpdo", 1)  # so send_rpdo reaches its gate
    n = len(transport.sent)
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        call(motor)
    assert [f for f in transport.sent[n:] if f.can_id == 0x606 and f.data[0] >> 5 == 1] == []  # no download
    assert [f for f in transport.sent[n:] if f.can_id == 0x206] == []


def test_page_select_write_waits_for_read_dynamic(bench, monkeypatch):
    import dexmart.motor as motor_module

    motor, drive, *_ = bench
    pages = sorted(motor.driver.dynamic)
    started, release = threading.Event(), threading.Event()
    real = motor_module._monitor.read_items

    def slow(sdo, items):
        started.set()
        release.wait(2.0)
        return real(sdo, items)

    monkeypatch.setattr(motor_module._monitor, "read_items", slow)
    reader = threading.Thread(target=motor.read_dynamic, args=(pages[1],))
    reader.start()
    assert started.wait(2.0)
    writer = threading.Thread(target=motor.write_raw, args=("09-17", pages[0], "ram"))
    writer.start()
    writer.join(0.2)
    assert writer.is_alive()  # the page select waits until the page has been read
    release.set()
    reader.join(2.0)
    writer.join(2.0)
    assert drive.ram[(9, 17)] == pages[0]


def test_boot_up_before_reset_communication_returns_keeps_the_pending_write(rig):
    controller, motor, drive = rig
    motor.write_raw("01-11", 6, "ram")
    real = controller.transport.send

    def send(frame):
        real(frame)
        if frame.can_id == 0:
            time.sleep(0.05)  # the RX thread handles the boot-up before nmt() continues

    controller.transport.send = send
    seq = motor._hb_seq
    controller.nmt_reset_communication(6, confirm=True)
    motor.wait_heartbeat(1.0, after_seq=seq)
    with pytest.raises(SafetyError, match="not applied"):
        motor.prepare()


def test_watchdog_turned_on_after_enable_arms_it(bench):
    motor, drive, *_ = bench
    motor.set_watchdog(None)  # manual stepping (ACCEPTANCE), then the loop turns it on
    motor.prepare()
    motor.enable()
    motor.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)
    motor.set_watchdog(0.1)
    time.sleep(0.4)
    assert not drive.enabled and _exits(drive) == 1 and motor.watchdog_tripped


def test_watchdog_turned_on_after_disable_stays_off(bench):
    motor, drive, *_ = bench
    motor.set_watchdog(None)
    motor.prepare()
    motor.enable()
    motor.disable()
    motor.set_watchdog(0.1)
    time.sleep(0.25)
    assert _exits(drive) == 1 and not motor.watchdog_tripped  # only the explicit disable


def test_aborted_ram_mode_write_does_not_block_prepare(bench):
    motor, drive, *_ = bench
    motor.prepare()
    drive.max[(1, 11)] = 3  # the mock aborts writes above its Max
    with pytest.raises(SdoAbortError):
        motor.write_raw("01-11", 4, "ram")
    assert drive.ram[(1, 11)] == 6
    motor.prepare()  # nothing was written: no configure() needed


@pytest.mark.parametrize("target", [6, 0])  # this node, or broadcast
def test_reset_communication_from_another_master_keeps_the_pending_write(rig, target):
    """A_HMI or a ROS driver on the same bus sends the reset communication: the boot-up that follows must
    not count as 'RAM reloaded' any more than after the SDK's own nmt_reset_communication()."""
    controller, motor, drive = rig
    motor.write_raw("01-11", 6, "ram")
    seq = motor._hb_seq
    nmt = Frame(0, bytes([0x82, target]))
    controller.transport.inject_rx(nmt)  # seen on the bus, not sent by this Controller
    for reply in drive.handle(nmt):
        controller.transport.inject_rx(reply)
    motor.wait_heartbeat(1.0, after_seq=seq)
    with pytest.raises(SafetyError, match="not applied"):
        motor.prepare()


def test_write_many_stop_leaves_the_remaining_rows_not_run(bench):
    motor, drive, *_ = bench
    assert drive.ram[(1, 4)] != 4000
    results = motor.write_many({"01-04": 4000, "01-05": 1}, "ram", stop=lambda: drive.ram[(1, 4)] == 4000)
    assert [r.status for r in results] == ["written", "not_run"] and drive.ram[(1, 4)] == 4000


def test_a_driver_file_chosen_by_hand_gives_its_parameters_and_refuses_control(bench):
    motor, *_ = bench
    assert motor.driver.fw == "MD1" and not motor.driver_mismatch
    motor.prepare()
    motor.use_driver_file(("OMS2", "MD1", 100))  # the file of this firmware: nothing is refused
    assert not motor.driver_mismatch
    motor.prepare()
    other = next(k for k in sorted(scan_files().files) if k != ("OMS2", "MD1", 100))
    motor.use_driver_file(other)
    assert (motor.driver.model, motor.driver.fw, motor.driver.version) == other
    assert motor.driver_mismatch and motor.control_allowed  # as A_HMI: the chosen file is the drive's file
    assert motor.catalog is not motor.firmware_catalog and motor.firmware_catalog["01-11"].name
    motor.reload_driver_texts()  # a language change keeps the chosen file
    assert (motor.driver.model, motor.driver.fw, motor.driver.version) == other
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.use_driver_file(("NONE", "X", 1))
    assert motor.driver_mismatch  # a refused choice changes nothing
    motor.use_driver_file(None)
    assert motor.driver.fw == "MD1" and not motor.driver_mismatch
    motor.prepare()


def test_a_write_for_a_driver_file_no_longer_in_use_is_refused(bench):
    motor, drive, *_ = bench
    shown = motor.driver
    motor.reload_driver_texts()  # a language change loads the file again: another object
    before = drive.ram[(3, 3)]
    with pytest.raises(SafetyError, match="driver file"):
        motor.write_raw("03-03", 1234, "ram", driver=shown)
    assert drive.ram[(3, 3)] == before
    motor.write_raw("03-03", 1234, "ram", driver=motor.driver)
    assert drive.ram[(3, 3)] == 1234


def test_a_language_reload_waits_for_a_write_in_progress(bench):
    import threading

    motor, *_ = bench
    shown = motor.driver
    with motor._op_lock:  # a write between its driver check and its SDO download
        reload = threading.Thread(target=motor.reload_driver_texts)
        reload.start()
        reload.join(0.3)
        assert motor.driver is shown
    reload.join(5)
    assert motor.driver is not shown


def test_a_write_is_checked_against_the_file_in_use_when_it_takes_the_lock(bench):
    motor, drive, *_ = bench
    motor.use_driver_file(("OMS2", "MD1", 101))  # 02-14 is 0..3 here, 0..1 in V0100
    before = drive.ram[(2, 14)]
    errors = []

    def write():
        try:
            motor.write_raw("02-14", 3, "ram")
        except ConfigError as exc:
            errors.append(exc)

    with motor._op_lock:  # the write waits here; the narrower file lands meanwhile
        writer = threading.Thread(target=write)
        writer.start()
        writer.join(0.3)
        motor.use_driver_file(("OMS2", "MD1", 100))
    writer.join(5)
    assert drive.ram[(2, 14)] == before and motor.catalog["02-14"].raw_max == 1
    assert errors and "outside 0..1" in str(errors[0])


def test_a_write_for_a_changed_file_says_the_file_changed(bench):
    from dexmart.transport.mock import MockDrive

    motor, _, transport, session = bench
    motor.use_driver_file(("OMS2", "MD1", 101))
    shown = motor.driver
    motor.use_driver_file(("OMS2", "MD1", 100))  # 3 is outside this file's 02-14 range
    with pytest.raises(SafetyError, match="driver file changed"):
        motor.write_raw("02-14", 3, "ram", driver=shown)
    transport.drives[7] = MockDrive(7, firmware_version="ZZZ9MD1V100a 2026010100T00")
    other = Motor(session, 7, load_params())
    other.use_driver_file(("OMS2", "MD1", 101))
    shown, before = other.driver, transport.drives[7].ram[(2, 14)]
    other.use_driver_file(None)
    with pytest.raises(SafetyError, match="driver file changed"):
        other.write_raw("02-14", 1, "ram", driver=shown)
    assert transport.drives[7].ram[(2, 14)] == before


def _change_file_while_reload_loads(motor, monkeypatch, key):
    """Run use_driver_file(key) on another thread once reload_driver_texts() has started loading a file."""
    import dexmart.motor as motor_mod

    real = motor_mod.load_driver_file
    changer = threading.Thread(target=motor.use_driver_file, args=(key,))

    def load(*args):
        result = real(*args)
        if changer.ident is None:  # the reload's own load, not the changer's
            changer.start()
            changer.join(0.5)  # lands now unless the reload holds the lock that use_driver_file() takes
        return result

    monkeypatch.setattr(motor_mod, "load_driver_file", load)
    motor.reload_driver_texts()
    changer.join(5)
    assert not changer.is_alive()


def test_a_language_reload_never_undoes_a_driver_file_change(bench, monkeypatch):
    motor, *_ = bench
    motor.use_driver_file(("OMS2", "MD1", 101))
    _change_file_while_reload_loads(motor, monkeypatch, ("OMS2", "MD1", 100))
    assert motor.forced_file == ("OMS2", "MD1", 100)
    assert motor.driver.version == 100, f"driver is V{motor.driver.version} while forced_file says V0100"


def test_a_language_reload_never_brings_back_a_file_auto_left(bench, monkeypatch):
    from dexmart.transport.mock import MockDrive

    _, _, transport, session = bench
    transport.drives[7] = MockDrive(7, firmware_version="ZZZ9MD1V100a 2026010100T00")
    motor = Motor(session, 7, load_params())
    motor.use_driver_file(("OMS2", "MD1", 101))
    _change_file_while_reload_loads(motor, monkeypatch, None)
    assert motor.forced_file is None
    assert motor.driver is None and not motor.control_allowed


def test_reset_commands_need_confirm_and_send_the_a_hmi_codes(bench):
    motor, drive, *_ = bench
    motor.prepare()
    for call in (motor.reset_parameters, motor.reset_io_functions, motor.clear_warning_history):
        with pytest.raises(SafetyError, match="confirm=True"):
            call()
    assert drive.maintenance == []
    motor.reset_parameters(confirm=True)
    with pytest.raises(SafetyError):  # parameters may have changed: prepare() again
        motor.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)
    with pytest.raises(SafetyError, match="01-11"):  # the mode may have changed: Configure or a reset first
        motor.prepare()
    motor.reset_io_functions(confirm=True)
    motor.clear_warning_history(confirm=True)
    motor.configure(confirm=True)
    motor.prepare()
    assert drive.maintenance == [0x0020, 0x0021, 0x0025, 0x0027]
    drive.inject = "sdo_abort"
    with pytest.raises(SdoAbortError):
        motor.reset_parameters(confirm=True)
    motor.prepare()  # the drive refused the command: nothing is pending


def test_a_driver_file_chosen_by_hand_opens_control_for_a_firmware_without_a_file(bench):
    from dexmart.transport.mock import MockDrive

    _, _, transport, session = bench
    transport.drives[7] = MockDrive(7, firmware_version="ZZZ9MD1V100a 2026010100T00")
    motor = Motor(session, 7, load_params())
    assert motor.driver is None and not motor.control_allowed
    motor.use_driver_file(("OMS2", "MD1", 100))
    assert motor.driver_mismatch and motor.control_allowed and motor.firmware_catalog is None
    motor.use_driver_file(None)
    assert motor.driver is None and not motor.control_allowed


def test_access_level_goes_to_the_write_only_object_of_a_hmi(bench):
    motor, drive, *_ = bench
    assert drive.access_level is None
    motor.write_access_level(3)
    assert drive.access_level == 3
    motor.write_access_level(0)
    assert drive.access_level == 0
    for bad in (4, -1, True, "3"):
        with pytest.raises(ConfigError):
            motor.write_access_level(bad)
    with pytest.raises(SdoAbortError) as info:  # bench 2026-11-12: sub 7Bh is write only
        motor._sdo.read_u16(0x3064, 0x7B)
    assert info.value.code == 0x06010001
    with pytest.raises(SdoAbortError):
        motor._sdo.read_u16(0x3064, 0x7C)


def test_access_level_checks_the_stop_after_waiting_for_the_motor(bench):
    """An emergency stop while the write waited for another operation on this motor sends nothing."""
    motor, drive, *_ = bench
    stopped, errors = [], []

    def writer():
        try:
            motor.write_access_level(3, stop=lambda: bool(stopped))
        except SafetyError as exc:
            errors.append(exc)

    with motor._op_lock:
        thread = threading.Thread(target=writer)
        thread.start()
        time.sleep(0.2)  # the writer now waits for the lock
        stopped.append(True)
    thread.join(5)
    assert errors and drive.access_level is None


def test_stops_clear_the_net_io_inputs_this_session_switched_on(rig):
    # bench 2026-11-16 (PJI106): FD did not stop a run that Net IO FWD started; X = 0 did
    controller, motor, drive = rig
    motor.prepare()
    drive.od[(0x3014, 0)] = 0b100  # set by someone else: a session that never wrote X leaves it alone
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0b100
    motor.write_net_io(0b1, confirm=True)
    assert drive.od[(0x3014, 0)] == 1
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0
    motor.write_net_io(0b1, confirm=True)
    drive.ram[(9, 16)] = 1  # inverted logic: 0 would switch X0 on, so the stop leaves X alone and says so
    errors = controller.run_stops([motor])
    assert "09-16" in errors[6][0] and drive.od[(0x3014, 0)] == 1
    drive.ram[(9, 16)] = 0
    controller.close()  # close() runs the stops too, after the gate has shut
    assert drive.od[(0x3014, 0)] == 0


def test_net_io_writer_is_the_last_x_writer_and_any_stop_clears_it(rig):
    controller, motor, drive = rig
    motor.prepare()
    token = object()
    motor.write_net_io(1, confirm=True, writer=token)
    assert motor.net_io_writer is token
    with pytest.raises(SafetyError):
        motor.write_net_io(2, confirm=True, stop=lambda: True)
    assert motor.net_io_writer is token
    motor.write_net_io(0, confirm=True)
    assert motor.net_io_writer is None
    motor.write_net_io(1, confirm=True, writer=token)
    motor.write_net_io(1, confirm=True)
    assert motor.net_io_writer is None
    motor.write_net_io(1, confirm=True, writer=token)
    drive.ram[(9, 16)] = 1
    assert "09-16" in controller.run_stops([motor])[6][0]
    assert motor.net_io_on and motor.net_io_writer is None
    drive.ram[(9, 16)] = 0


@pytest.mark.parametrize("inverted", [False, True])
@pytest.mark.parametrize("stop", ["stop_net_io", "run_stops", "clear_net_io"])
def test_every_net_io_stop_clears_the_writer(rig, stop, inverted):
    controller, motor, drive = rig
    motor.prepare()
    token = object()
    motor.write_net_io(1, confirm=True, writer=token)
    assert motor.net_io_on and motor.net_io_writer is token
    if inverted:
        drive.ram[(9, 16)] = 1
    try:
        {
            "stop_net_io": lambda: motor.stop_net_io(confirm=True),
            "run_stops": lambda: controller.run_stops([motor]),
            "clear_net_io": lambda: motor.clear_net_io(confirm=True),
        }[stop]()
    except SafetyError:
        assert inverted
    if inverted and stop == "clear_net_io":
        assert motor.net_io_on and motor.net_io_writer is token
    elif inverted:
        assert motor.net_io_on and motor.net_io_writer is None
    else:
        assert drive.od[(0x3014, 0)] == 0 and not motor.net_io_on and motor.net_io_writer is None
    drive.ram[(9, 16)] = 0


def _09_16_not_net_io(motor, monkeypatch):
    row = motor.driver.params["09-16"]
    monkeypatch.setitem(motor.driver.params, "09-16", replace(row, category="Common"))


@pytest.mark.parametrize("case", ["0x0020", "0x8000", "not NET-IO", "no file"])
def test_net_io_x_is_refused_where_the_stop_could_not_clear_it(rig, monkeypatch, case):
    controller, motor, drive = rig
    motor.prepare()
    if case == "not NET-IO":
        _09_16_not_net_io(motor, monkeypatch)
    elif case == "no file":
        monkeypatch.setattr(motor, "_driver", None)
    else:
        drive.ram[(9, 16)] = int(case, 16)
    sent = len(controller.transport.sent)
    with pytest.raises((SafetyError, ConfigError), match="DRIVERLIST file" if case == "no file" else "09-16"):
        motor.write_net_io(1, confirm=True)
    assert _net_io_x_writes(controller, sent) == [] and controller.run_stops([motor]) == {}


def test_net_io_x_0_where_09_16_is_another_parameter_leaves_the_stops_quiet(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    _09_16_not_net_io(motor, monkeypatch)
    drive.ram[(9, 16)] = 5
    motor.write_net_io(0, confirm=True)
    assert controller.run_stops([motor]) == {}


def test_x_0_under_inverted_09_16_keeps_the_stop_reporting_x_not_cleared(rig):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)
    drive.ram[(9, 16)] = 1
    with pytest.raises(SafetyError, match="09-16"):
        motor.write_net_io(0, confirm=True)
    assert drive.od[(0x3014, 0)] == 1 and "09-16" in controller.run_stops([motor])[6][0]
    drive.ram[(9, 16)] = 0


def test_the_stop_clears_x_written_before_the_driver_file_changed(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)
    _09_16_not_net_io(motor, monkeypatch)
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0


INVERTED_LOGIC = 1


def _net_io_x_writes(controller, since=0) -> list[int]:
    return [
        int.from_bytes(f.data[4:6], "little")
        for f in _downloads(controller.transport, since)
        if f.data[1:3] == (0x3014).to_bytes(2, "little")
    ]


def test_after_a_stop_during_a_net_io_download_the_last_x_written_is_0(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    gated, stops = motor._sdo_gated.write_u16, []

    def racing(index, sub, value, **kwargs):
        if index == 0x3014 and value:
            stopper = threading.Thread(target=lambda: stops.append(controller.run_stops([motor])))
            stopper.start()
            time.sleep(0.2)
            racing.stopper = stopper
        gated(index, sub, value, **kwargs)

    monkeypatch.setattr(motor._sdo_gated, "write_u16", racing)
    sent = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="stop"):
        motor.write_net_io(1, confirm=True)
    racing.stopper.join(5)
    assert stops == [{}]
    assert _net_io_x_writes(controller, sent) == [] and drive.od[(0x3014, 0)] == 0


def test_a_stop_before_the_first_net_io_download_refuses_it(rig):
    controller, motor, drive = rig
    motor.prepare()
    stopped, errors = [], []
    sent = len(controller.transport.sent)

    def writer():
        try:
            motor.write_net_io(1, confirm=True, stop=lambda: bool(stopped))
        except SafetyError as exc:
            errors.append(exc)

    with motor._op_lock:
        thread = threading.Thread(target=writer)
        thread.start()
        time.sleep(0.2)
        stopped.append(True)
        assert controller.run_stops([motor]) == {}
    thread.join(5)
    assert errors and _net_io_x_writes(controller, sent) == [] and drive.od[(0x3014, 0)] == 0
    drive.ram[(9, 16)] = INVERTED_LOGIC
    assert controller.run_stops([motor]) == {}


def test_a_net_io_stop_whose_x_0_got_no_reply_blocks_writes_and_the_next_stop_retries(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)
    ungated = motor._sdo.write_u16

    def lost(index, sub, value, **kwargs):
        raise SdoTimeoutError("no reply")

    monkeypatch.setattr(motor._sdo, "write_u16", lost)
    assert "SdoTimeoutError" in controller.run_stops([motor])[6][0]
    with pytest.raises(SafetyError, match="result unknown"):
        motor.write_net_io(0, confirm=True)
    monkeypatch.setattr(motor._sdo, "write_u16", ungated)
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0


def test_a_first_net_io_x_0_without_a_reply_leaves_the_stop_clearing_x(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    drive.od[(0x3014, 0)] = 1

    def lost(index, sub, value, **kwargs):
        raise SdoTimeoutError("no reply")

    monkeypatch.setattr(motor._sdo_gated, "write_u16", lost)
    with pytest.raises(SdoTimeoutError):
        motor.write_net_io(0, confirm=True)
    monkeypatch.undo()
    with pytest.raises(SafetyError, match="result unknown"):
        motor.write_net_io(0, confirm=True)
    sent = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {} and _net_io_x_writes(controller, sent) == [0]
    assert drive.od[(0x3014, 0)] == 0


def test_a_first_net_io_x_0_the_closing_gate_refused_leaves_close_quiet(rig, monkeypatch):
    from dexmart.errors import ClosedBeforeSendError

    controller, motor, drive = rig
    motor.prepare()
    gated = motor._sdo_gated.write_u16

    def gate_shut_first(index, sub, value, **kwargs):
        motor._session.stop_control()
        gated(index, sub, value, **kwargs)

    monkeypatch.setattr(motor._sdo_gated, "write_u16", gate_shut_first)
    sent = len(controller.transport.sent)
    with pytest.raises(ClosedBeforeSendError):
        motor.write_net_io(0, confirm=True)
    controller.close()
    assert _net_io_x_writes(controller, sent) == []


def test_a_stop_during_the_09_16_read_after_a_net_io_x_0_does_not_wait_for_it(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)
    read, reading, release = motor._net_io_logic, threading.Event(), threading.Event()
    writer = threading.Thread(target=lambda: motor.write_net_io(0, confirm=True))

    def stalled():
        if threading.current_thread() is writer:
            reading.set()
            release.wait(5)
        return read()

    monkeypatch.setattr(motor, "_net_io_logic", stalled)
    sent = len(controller.transport.sent)
    writer.start()
    assert reading.wait(5)
    stops: list = []
    stopper = threading.Thread(target=lambda: stops.append(controller.run_stops([motor])))
    stopper.start()
    stopper.join(1)
    finished_while_reading = not stopper.is_alive()
    release.set()
    writer.join(5)
    stopper.join(5)
    assert finished_while_reading and stops == [{}]
    assert _net_io_x_writes(controller, sent) == [0, 0] and drive.od[(0x3014, 0)] == 0


def test_a_stop_x_0_without_a_reply_during_the_09_16_read_after_a_net_io_x_0_is_sent_again(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)
    read, write = motor._net_io_logic, motor._sdo.write_u16
    refused: list = []

    def write_0():
        try:
            motor.write_net_io(0, confirm=True)
        except SafetyError as exc:
            refused.append(str(exc))

    writer = threading.Thread(target=write_0)

    def lost(index, sub, value, **kwargs):
        raise SdoTimeoutError("no reply")

    def stop_while_reading():
        if threading.current_thread() is writer:
            monkeypatch.setattr(motor._sdo, "write_u16", lost)
            stopper = threading.Thread(target=lambda: controller.run_stops([motor]))
            stopper.start()
            stopper.join(5)
            monkeypatch.setattr(motor._sdo, "write_u16", write)
        return read()

    monkeypatch.setattr(motor, "_net_io_logic", stop_while_reading)
    writer.start()
    writer.join(5)
    monkeypatch.setattr(motor, "_net_io_logic", read)
    sent = len(controller.transport.sent)
    controller.run_stops([motor])
    assert _net_io_x_writes(controller, sent) == [0] and "result unknown" in refused[0]


@pytest.mark.parametrize("stopper", ["run_stops", "close"])
def test_a_stop_during_a_first_net_io_x_0_that_gets_no_reply_resends_x_0(rig, monkeypatch, stopper):
    controller, motor, drive = rig
    motor.prepare()
    drive.od[(0x3014, 0)] = 1
    stop = controller.close if stopper == "close" else lambda: controller.run_stops([motor])

    def lost(index, sub, value, **kwargs):
        lost.thread = threading.Thread(target=stop)
        lost.thread.start()
        time.sleep(0.2)
        raise SdoTimeoutError("no reply")

    monkeypatch.setattr(motor._sdo_gated, "write_u16", lost)
    sent = len(controller.transport.sent)
    with pytest.raises(SdoTimeoutError):
        motor.write_net_io(0, confirm=True)
    lost.thread.join(5)
    assert _net_io_x_writes(controller, sent) == [0] and drive.od[(0x3014, 0)] == 0


def test_a_stop_after_an_unanswered_x_0_where_09_16_is_another_parameter_says_so(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    _09_16_not_net_io(motor, monkeypatch)
    drive.ram[(9, 16)] = 1
    gated = motor._sdo_gated.write_u16

    def lost(index, sub, value, **kwargs):
        raise SdoTimeoutError("no reply")

    monkeypatch.setattr(motor._sdo_gated, "write_u16", lost)
    with pytest.raises(SdoTimeoutError):
        motor.write_net_io(0, confirm=True)
    monkeypatch.setattr(motor._sdo_gated, "write_u16", gated)
    sent = len(controller.transport.sent)
    error = controller.run_stops([motor])[6][0]
    assert "does not name 09-16" in error and "inverts" not in error
    assert _net_io_x_writes(controller, sent) == []
    drive.ram[(9, 16)] = 0


def test_a_net_io_stop_check_that_raises_leaves_the_stops_quiet(rig):
    controller, motor, drive = rig
    motor.prepare()

    def broken():
        raise RuntimeError("stop check failed")

    with pytest.raises(RuntimeError):
        motor.write_net_io(1, confirm=True, stop=broken)
    sent = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {} and _net_io_x_writes(controller, sent) == []


def test_a_net_io_stop_predicate_that_runs_the_stops_fails_instead_of_hanging(rig):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)
    errors: list = []

    def writer():
        try:
            motor.write_net_io(2, confirm=True, stop=lambda: bool(controller.run_stops([motor])))
        except SafetyError as exc:
            errors.append(exc)

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive() and errors and drive.od[(0x3014, 0)] == 1


def test_a_net_io_write_waiting_for_a_stop_whose_x_0_got_no_reply_is_refused(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)
    in_stop = threading.Event()

    def lost(index, sub, value, **kwargs):
        in_stop.set()
        time.sleep(0.3)
        raise SdoTimeoutError("no reply")

    monkeypatch.setattr(motor._sdo, "write_u16", lost)
    stopper = threading.Thread(target=lambda: controller.run_stops([motor]))
    stopper.start()
    in_stop.wait(2.0)
    errors: list = []

    def writer():
        try:
            motor.write_net_io(0, confirm=True)
        except SafetyError as exc:
            errors.append(exc)

    sent = len(controller.transport.sent)
    thread = threading.Thread(target=writer)
    thread.start()
    stopper.join(5)
    thread.join(5)
    assert errors and "result unknown" in str(errors[0]) and _net_io_x_writes(controller, sent) == []


def _rpdo2_carries_net_io_x(controller, motor):
    from dexmart import pdo

    controller.nmt_pre_operational(6, confirm=True)
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x3014, 0, 16)], confirm=True)
    controller.nmt_start(6, confirm=True)


def test_an_rpdo_x_waiting_for_a_stop_whose_x_0_got_no_reply_is_refused(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    _rpdo2_carries_net_io_x(controller, motor)
    motor.write_net_io(1, confirm=True)
    in_stop = threading.Event()

    def lost(index, sub, value, **kwargs):
        in_stop.set()
        time.sleep(0.3)
        raise SdoTimeoutError("no reply")

    monkeypatch.setattr(motor._sdo, "write_u16", lost)
    stopper = threading.Thread(target=lambda: controller.run_stops([motor]))
    stopper.start()
    in_stop.wait(2.0)
    errors: list = []

    def sender():
        try:
            motor.send_rpdo(2, [1], confirm=True)
        except SafetyError as exc:
            errors.append(exc)

    thread = threading.Thread(target=sender)
    thread.start()
    stopper.join(5)
    thread.join(5)
    assert errors and "result unknown" in str(errors[0]) and drive.rpdo_log == []


def test_the_stops_clear_x_an_rpdo_switched_on(rig):
    controller, motor, drive = rig
    motor.prepare()
    _rpdo2_carries_net_io_x(controller, motor)
    motor.send_rpdo(2, [1], confirm=True)
    assert drive.od[(0x3014, 0)] == 1
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0


def test_an_rpdo_x_0_leaves_the_stop_clearing_x_by_sdo(rig):
    controller, motor, drive = rig
    motor.prepare()
    _rpdo2_carries_net_io_x(controller, motor)
    motor.write_net_io(1, confirm=True)
    motor.send_rpdo(2, [0], confirm=True)
    sent = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {} and _net_io_x_writes(controller, sent) == [0]


def test_a_net_io_x_0_whose_09_16_read_failed_leaves_the_stop_clearing_x(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)

    def lost():
        raise SdoTimeoutError("no reply")

    monkeypatch.setattr(motor, "_net_io_logic", lost)
    sent = len(controller.transport.sent)
    with pytest.raises(SdoTimeoutError):
        motor.write_net_io(0, confirm=True)
    monkeypatch.undo()
    assert _net_io_x_writes(controller, sent) == []
    sent = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {} and _net_io_x_writes(controller, sent) == [0]


def test_an_rpdo_x_0_the_transport_failed_blocks_writes_and_the_stop_clears_x(rig, monkeypatch):
    from dexmart.errors import TransportError

    controller, motor, drive = rig
    motor.prepare()
    _rpdo2_carries_net_io_x(controller, motor)
    motor.write_net_io(1, confirm=True)

    def failed(frame, **kwargs):
        raise TransportError("ENOBUFS")

    monkeypatch.setattr(motor._session, "send", failed)
    with pytest.raises(TransportError):
        motor.send_rpdo(2, [0], confirm=True)
    monkeypatch.undo()
    with pytest.raises(SafetyError, match="result unknown"):
        motor.write_net_io(1, confirm=True)
    sent = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {} and _net_io_x_writes(controller, sent) == [0]


def test_an_aborted_x_0_where_09_16_is_another_parameter_leaves_the_stops_quiet(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    _09_16_not_net_io(motor, monkeypatch)
    drive.ram[(9, 16)] = 5

    def aborted(index, sub, value, **kwargs):
        raise SdoAbortError(6, index, sub, 0x08000020, "cannot be stored")

    monkeypatch.setattr(motor._sdo_gated, "write_u16", aborted)
    with pytest.raises(SdoAbortError):
        motor.write_net_io(0, confirm=True)
    assert controller.run_stops([motor]) == {}


def test_a_net_io_stop_the_drive_aborted_does_not_block_writes(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)
    ungated = motor._sdo.write_u16

    def aborted(index, sub, value, **kwargs):
        raise SdoAbortError(6, index, sub, 0x08000020, "cannot be stored")

    monkeypatch.setattr(motor._sdo, "write_u16", aborted)
    assert "SdoAbortError" in controller.run_stops([motor])[6][0]
    monkeypatch.setattr(motor._sdo, "write_u16", ungated)
    motor.write_net_io(0, confirm=True)
    assert drive.od[(0x3014, 0)] == 0


def test_clear_net_io_writes_x_0_under_normal_logic(rig):
    controller, motor, drive = rig
    motor.write_net_io(0b1, confirm=True)
    assert motor.net_io_on
    with pytest.raises(SafetyError, match="confirm"):
        motor.clear_net_io()
    motor.clear_net_io(confirm=True)
    assert drive.od[(0x3014, 0)] == 0


def test_clear_net_io_is_refused_under_inverted_logic_and_x_is_kept(rig):
    controller, motor, drive = rig
    motor.write_net_io(0b1, confirm=True)
    drive.ram[(9, 16)] = 1
    with pytest.raises(SafetyError, match="09-16"):
        motor.clear_net_io(confirm=True)
    assert drive.od[(0x3014, 0)] == 1 and motor.net_io_on


def test_clear_net_io_checks_confirm_before_any_frame(rig):
    controller, motor, drive = rig
    sent = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="confirm"):
        motor.clear_net_io()
    assert controller.transport.sent[sent:] == []


def test_clear_net_io_sends_x_0_before_a_09_16_write_from_another_thread(rig, monkeypatch):
    controller, motor, drive = rig
    motor.access_level = 3
    real = motor._net_io_logic
    writer = []

    def raced():
        logic = real()
        if not writer:
            writer.append(threading.Thread(target=lambda: motor.write_raw("09-16", 1, "ram")))
            writer[0].start()
            writer[0].join(0.3)
        return logic

    monkeypatch.setattr(motor, "_net_io_logic", raced)
    sent = len(controller.transport.sent)
    motor.clear_net_io(confirm=True)
    writer[0].join(5.0)
    order = [int.from_bytes(f.data[1:3], "little") for f in _downloads(controller.transport, sent)]
    assert order == [0x3014, 0x303C + 9] and drive.ram[(9, 16)] == 1


def test_stop_net_io_sends_x_0_after_a_net_io_write_with_unknown_result(rig):
    controller, motor, drive = rig
    motor.write_net_io(0b1, confirm=True)
    motor._write_blocked = True
    with pytest.raises(SafetyError, match="unknown"):
        motor.clear_net_io(confirm=True)
    with pytest.raises(SafetyError, match="confirm"):
        motor.stop_net_io()
    motor.stop_net_io(confirm=True)
    assert drive.od[(0x3014, 0)] == 0 and not motor._net_io_written


def test_stop_net_io_clears_ungated_an_x_written_with_unknown_result_while_it_waited_for_the_writer(rig):
    controller, motor, drive = rig
    drive.od[(0x3014, 0)] = 1
    errors = []
    stopper = threading.Thread(target=lambda: _record(errors, lambda: motor.stop_net_io(confirm=True)))
    with motor._op_lock:
        stopper.start()
        time.sleep(0.3)
        assert stopper.is_alive()
        motor._net_io_written = True
        motor._write_blocked = True
    stopper.join(5.0)
    assert errors == [] and drive.od[(0x3014, 0)] == 0 and not motor._net_io_written


def _record(errors, fn):
    try:
        fn()
    except Exception as exc:
        errors.append(exc)


def test_stop_net_io_clears_an_x_from_before_the_connection_under_the_write_gates(rig):
    controller, motor, drive = rig
    drive.od[(0x3014, 0)] = 1
    drive.ram[(9, 16)] = 1
    with pytest.raises(SafetyError, match="09-16"):
        motor.stop_net_io(confirm=True)
    assert drive.od[(0x3014, 0)] == 1
    drive.ram[(9, 16)] = 0
    motor.stop_net_io(confirm=True)
    assert drive.od[(0x3014, 0)] == 0


def test_net_io_input_rows_are_not_written_while_x_may_be_on(rig):
    controller, motor, drive = rig
    motor.access_level = 3
    motor.write_net_io(0b10, confirm=True)
    sent = len(controller.transport.sent)
    for write in (
        lambda: motor.write_raw("09-16", 1, "ram"),
        lambda: motor.write_raw("09-16", 1, "eep", confirm=True),
        lambda: motor.write_param("09-16", 1, "ram"),
        lambda: motor.write_raw("09-05", 1, "ram"),
    ):
        with pytest.raises(SafetyError, match="Net IO X"):
            write()
    assert _downloads(controller.transport, sent) == [] and drive.ram[(9, 16)] == 0
    motor.clear_net_io(confirm=True)
    assert not motor.net_io_on
    assert motor.write_raw("09-16", 1, "ram") == 1


def test_batches_refuse_net_io_input_rows_before_the_first_frame_while_x_may_be_on(rig):
    controller, motor, drive = rig
    motor.access_level = 3
    motor.write_net_io(0b10, confirm=True)
    values = {"01-04": 3500, "09-05": 1}
    refused = motor.check_many(values, "eep")
    assert set(refused) == {"09-05"} and "Net IO X" in str(refused["09-05"])
    sent = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="Net IO X"):
        motor.write_many(values, "eep", confirm=True)
    assert _downloads(controller.transport, sent) == [] and drive.eep[(1, 4)] != 3500
    assert controller.run_stops([motor]) == {}
    assert motor.check_many(values, "eep") == {}


def _downloads(transport, since=0):
    return [f for f in transport.sent[since:] if f.can_id == 0x606 and f.data[0] >> 5 == 1]


def test_check_many_names_every_row_write_many_would_refuse_and_sends_no_write(bench):
    motor, drive, transport, _ = bench
    drive.max[(7, 24)] = 60  # reserved in the file, named by params.json: the drive's own Max/Min decide
    values = {"01-04": 4000, "02-01": 20000, "07-24": 70, "09-19": 7}
    sent = len(transport.sent)
    refused = motor.check_many(values, "eep")
    assert set(refused) == {"02-01", "07-24", "09-19"}
    assert "outside 1..10000" in str(refused["02-01"]) and "0..60" in str(refused["07-24"])
    assert isinstance(refused["09-19"], SafetyError)
    refused |= motor.check_many({"09-19": 70000}, "eep")  # outside the file's range: that check comes first
    values["09-19"] = 70000
    for pid, error in refused.items():  # write_many stops on the same row with the same error, before a frame
        with pytest.raises(type(error), match=re.escape(str(error))):
            motor.write_many({pid: values[pid]}, "eep", confirm=True)
    assert isinstance(refused["09-19"], ConfigError)
    assert _downloads(transport, sent) == []
    passing = {"01-04": 4000, "07-24": 60}
    assert motor.check_many(passing, "eep") == {}
    assert [r.status for r in motor.write_many(passing, "eep", confirm=True)] == ["written", "written"]


def test_check_many_raises_what_refuses_the_whole_batch(bench):
    motor, drive, _, session = bench
    with pytest.raises(ConfigError, match="'ram' or 'eep'"):
        motor.check_many({"01-04": 1}, "default")
    drive.strings[0x100A] = "ZZZ9MD1V999"
    unknown = Motor(session, 6, load_params())
    for refuses in (unknown.check_many, lambda v, t: unknown.write_many(v, t, confirm=True)):
        with pytest.raises(ConfigError, match="no DRIVERLIST file"):
            refuses({"01-04": 1}, "eep")


def test_a_row_the_parameter_file_lacks_is_refused_by_name(bench):
    motor, _, transport, _ = bench
    small = next(k for k in sorted(scan_files().files) if k[0] == "F01")  # a family with 144 rows
    motor.use_driver_file(small)
    every = (f"{g:02d}-{i:02d}" for g in range(1, 10) for i in range(1, 33))
    missing = next(pid for pid in every if pid not in motor.catalog)
    with pytest.raises(ConfigError, match="not in the parameter file"):
        motor.param_info(missing)
    assert list(motor.check_many({missing: 1}, "eep")) == [missing]
    sent = len(transport.sent)
    with pytest.raises(ConfigError, match="not in the parameter file"):
        motor.write_many({missing: 1}, "eep", confirm=True)
    assert _downloads(transport, sent) == []


def test_a_reserved_row_is_written_only_at_access_level_3(bench):
    """06-27 is reserved and unnamed in OMS2MD1 V0100 (the PJI106 holds 50, Max 99). Below level 3 every write
    path refuses it before a frame; at level 3 it is written like any row, as A_HMI writes every PA when the
    master level is not 0. 07-23..25 are reserved in the same file but carry the MIT names
    of params.json: written at every level."""
    motor, drive, transport, _ = bench
    drive.max[(6, 27)] = 99
    sent = len(transport.sent)
    for write in (
        lambda: motor.write_raw("06-27", 50, "eep", confirm=True),
        lambda: motor.write_param("06-27", 50, "ram"),
        lambda: motor.write_many({"06-27": 50}, "eep", confirm=True),
    ):
        with pytest.raises(SafetyError, match="reserved"):
            write()
    assert isinstance(motor.check_many({"06-27": 50, "01-04": 4000}, "eep")["06-27"], SafetyError)
    assert set(motor.check_many({"06-27": 50, "01-04": 4000}, "eep")) == {"06-27"}
    assert _downloads(transport, sent) == []
    drive.max[(7, 23)] = 100
    assert motor.write_raw("07-23", 33, "ram") == 33
    motor.access_level = 3
    assert motor.check_many({"06-27": 50, "01-04": 4000}, "eep") == {}
    assert motor.write_raw("06-27", 50, "ram") == 50 and drive.ram[(6, 27)] == 50
    results = motor.write_many({"06-27": 49}, "eep", confirm=True)
    assert [r.status for r in results] == ["written"] and drive.eep[(6, 27)] == 49
    with pytest.raises(ConfigError, match="own range"):
        motor.write_raw("06-27", 100, "ram")  # the drive's own Max still holds at level 3


def test_an_engineer_row_needs_access_level_3_at_the_moment_of_the_write(rig):
    """01-23 is engineer-level (Lv 1) in OMS2MD1 V0100. The level lives on the Controller and reaches every
    motor, also one added later; the SDK starts at 0."""
    controller, motor, drive = rig
    assert controller.access_level == 0 and motor.access_level == 0
    with pytest.raises(SafetyError, match="access level 3"):
        motor.write_raw("01-23", 7, "ram")
    assert "01-23" in motor.check_many({"01-23": 7}, "eep")
    with pytest.raises(SafetyError, match="access level 3"):
        motor.write_many({"01-23": 7, "01-04": 4000}, "eep", confirm=True)
    controller.access_level = 3
    assert motor.write_raw("01-23", 7, "ram") == 7
    controller.access_level = 0
    with pytest.raises(SafetyError, match="access level 3"):
        motor.write_param("01-23", 8, "ram")
    with pytest.raises(ConfigError, match="0, 1, 2 or 3"):
        controller.access_level = 4


def test_a_level_drop_during_a_batch_stops_at_the_next_engineer_row(bench):
    motor, drive, transport, _ = bench
    motor.access_level = 3

    def drop():
        motor.access_level = 0
        return False

    results = motor.write_many({"01-04": 4000, "01-23": 7}, "eep", confirm=True, stop=drop)
    assert [r.status for r in results] == ["written", "failed"] and "access level 3" in results[1].error
    assert drive.eep[(1, 23)] != 7


def test_a_stop_during_a_batch_rows_unchanged_read_sends_no_write(bench, monkeypatch):
    """Esc pressed while the drive answers the read that decides whether the row is unchanged."""
    motor, drive, transport, _ = bench
    assert drive.eep[(1, 4)] != 4000
    stopped = []
    read = motor.read_raw

    def read_then_stop(pid, target):
        value = read(pid, target)
        stopped.append(pid)
        return value

    monkeypatch.setattr(motor, "read_raw", read_then_stop)
    sent = len(transport.sent)
    results = motor.write_many({"01-04": 4000}, "eep", confirm=True, stop=lambda: bool(stopped))
    assert [r.status for r in results] == ["not_run"] and _downloads(transport, sent) == []


def test_a_stop_during_the_masked_rows_read_inside_the_write_sends_no_download(bench, monkeypatch):
    """05-30 is masked: the write reads the current word before its download, after the unchanged read."""
    motor, drive, transport, _ = bench
    drive.ram[(5, 30)] = 0b101
    phase, stopped = [], []
    read_raw, read_u16 = motor.read_raw, motor._sdo.read_u16

    def unchanged_read(pid, target):
        value = read_raw(pid, target)
        phase.append(pid)
        return value

    def word_read(index, sub):
        value = read_u16(index, sub)
        if phase:
            stopped.append((index, sub))
        return value

    monkeypatch.setattr(motor, "read_raw", unchanged_read)
    monkeypatch.setattr(motor._sdo, "read_u16", word_read)
    sent = len(transport.sent)
    results = motor.write_many({"05-30": 0b100}, "ram", stop=lambda: bool(stopped))
    assert stopped and [r.status for r in results] == ["not_run"] and _downloads(transport, sent) == []
    assert drive.ram[(5, 30)] == 0b101


def test_the_rule_reads_the_file_in_force_when_the_write_takes_the_lock(bench):
    """A file change between the caller's check and the write: 06-27 is named (Lv 0) in OMS2MD1 V0101 and
    reserved in V0100, so at level 0 it is written under V0101 only."""
    motor, drive, transport, _ = bench
    drive.max[(6, 27)] = 99
    motor.use_driver_file(("OMS2", "MD1", 101))
    assert motor.write_raw("06-27", 50, "ram") == 50
    motor.use_driver_file(("OMS2", "MD1", 100))
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="reserved"):
        motor.write_raw("06-27", 51, "ram")
    assert _downloads(transport, sent) == []


def _on_range_read(motor, monkeypatch, pid, action):
    """Run action() when the write reads the drive's own Max of pid, before its download."""
    from dexmart.params import ParamId

    at = ParamId.parse(pid).address("max")
    read_u16 = motor._sdo.read_u16

    def read(index, sub):
        if (index, sub) == at:
            action()
        return read_u16(index, sub)

    monkeypatch.setattr(motor._sdo, "read_u16", read)


def test_a_level_drop_during_a_rows_range_read_sends_no_download(bench, monkeypatch):
    """06-27 is reserved in OMS2MD1 V0100: written at level 3, refused once the level drops to 0."""
    motor, drive, transport, _ = bench
    drive.max[(6, 27)] = 99
    motor.access_level = 3
    _on_range_read(motor, monkeypatch, "06-27", lambda: setattr(motor, "access_level", 0))
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="reserved"):
        motor.write_raw("06-27", 51, "eep", confirm=True)
    assert _downloads(transport, sent) == [] and drive.eep[(6, 27)] != 51


def test_a_stop_during_a_single_rows_range_read_sends_no_download(bench, monkeypatch):
    motor, drive, transport, _ = bench
    drive.max[(6, 27)] = 99
    motor.access_level = 3
    stopped = []
    _on_range_read(motor, monkeypatch, "06-27", lambda: stopped.append(True))
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="stop"):
        motor.write_raw("06-27", 51, "eep", confirm=True, stop=lambda: bool(stopped))
    assert stopped and _downloads(transport, sent) == [] and drive.eep[(6, 27)] != 51


def test_a_limit_table_write_needs_level_3_and_confirm_and_reads_back(bench):
    """03-05 in the file: 0..1000; the mock drive's EEP, RAM and Default are 100, Max 65535, Min 0."""
    motor, drive, transport, _ = bench
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="access level 3"):
        motor.write_raw("03-05", 900, "max", confirm=True, expected=0xFFFF)
    motor.access_level = 3
    with pytest.raises(SafetyError, match="confirm"):
        motor.write_raw("03-05", 900, "max", expected=0xFFFF)
    assert _downloads(transport, sent) == [] and drive.max[(3, 5)] == 0xFFFF
    assert motor.write_raw("03-05", 900, "max", confirm=True, expected=0xFFFF) == 900
    assert motor.write_raw("03-05", 50, "min", confirm=True, expected=0) == 50
    assert motor.write_raw("03-05", 200, "default", confirm=True, expected=100) == 200
    assert (drive.max[(3, 5)], drive.min[(3, 5)], drive.default[(3, 5)]) == (900, 50, 200)
    assert drive.eep[(3, 5)] == drive.ram[(3, 5)] == 100


@pytest.mark.parametrize(
    "raw, table, match",
    [
        (1001, "max", "outside 0..1000"),  # the parameter file's range
        (99, "max", "Default 100"),  # below the drive's current Default, EEP and RAM
        (101, "min", "Default 100"),
        (1000, "default", "Max 900"),
    ],
)
def test_a_limit_table_write_keeps_the_drives_order_and_the_files_range(bench, raw, table, match):
    motor, drive, transport, _ = bench
    motor.access_level = 3
    drive.max[(3, 5)] = 900
    sent = len(transport.sent)
    with pytest.raises(ConfigError, match=match):
        motor.write_raw("03-05", raw, table, confirm=True, expected=getattr(drive, table)[(3, 5)])
    assert _downloads(transport, sent) == []


def test_a_limit_table_write_keeps_eep_and_ram_inside_the_new_range(bench):
    motor, drive, transport, _ = bench
    motor.access_level = 3
    drive.default[(3, 5)] = 200
    drive.ram[(3, 5)] = 300
    sent = len(transport.sent)
    with pytest.raises(ConfigError, match="RAM 300"):
        motor.write_raw("03-05", 250, "max", confirm=True, expected=0xFFFF)
    with pytest.raises(ConfigError, match="EEP 100"):
        motor.write_raw("03-05", 150, "min", confirm=True, expected=0)
    assert _downloads(transport, sent) == []


def test_a_limit_table_write_is_refused_while_mit_is_enabled(bench):
    motor, drive, transport, _ = bench
    motor.access_level = 3
    motor.set_watchdog(None)  # its FD would end MIT before the write
    motor.prepare()
    motor.enable()
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="MIT"):
        motor.write_raw("03-05", 900, "max", confirm=True, expected=0xFFFF)
    assert _downloads(transport, sent) == []
    motor.disable()
    assert motor.write_raw("03-05", 900, "max", confirm=True, expected=0xFFFF) == 900


def test_a_limit_table_write_is_refused_after_a_net_io_command_until_x_is_cleared(rig):
    controller, motor, drive = rig
    motor.access_level = 3
    motor.write_net_io(0x0001, confirm=True)
    with pytest.raises(SafetyError, match="Net IO"):
        motor.write_raw("03-05", 900, "max", confirm=True, expected=0xFFFF)
    assert controller.run_stops([motor]) == {}
    assert motor.write_raw("03-05", 900, "max", confirm=True, expected=0xFFFF) == 900


def test_a_limit_table_write_is_refused_on_a_row_whose_range_is_not_from_the_file(bench):
    """07-23's range comes from params.json; the drive's own Max/Min is what guards it (bench 2026-10-05)."""
    motor, drive, transport, _ = bench
    motor.access_level = 3
    assert motor.catalog["07-23"].check_drive_range
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="params.json"):
        motor.write_raw("07-23", 0, "max", confirm=True, expected=drive.max[(7, 23)])
    assert _downloads(transport, sent) == []


def test_a_level_drop_during_a_limit_table_writes_reads_sends_no_download(bench, monkeypatch):
    motor, drive, transport, _ = bench
    motor.access_level = 3
    _on_range_read(motor, monkeypatch, "03-05", lambda: setattr(motor, "access_level", 0))
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="access level 3"):
        motor.write_raw("03-05", 200, "default", confirm=True, expected=100)
    assert _downloads(transport, sent) == [] and drive.default[(3, 5)] == 100


@pytest.mark.parametrize("version", [100, 101])
def test_a_limit_table_write_keeps_an_enum_row_inside_the_files_numeric_range(bench, version):
    """OMS2 01-11: the file gives Max 5 yet the MIT enum lists 6; EEP/RAM keep taking 6 (the drive's own
    Max/Min decide there), a table is held to the file's 0..5."""
    motor, drive, transport, _ = bench
    motor.use_driver_file(("OMS2", "MD1", version))
    motor.access_level = 3
    sent = len(transport.sent)
    with pytest.raises(ConfigError, match="outside 0..5"):
        motor.write_raw("01-11", 6, "max", confirm=True, expected=drive.max[(1, 11)])
    assert _downloads(transport, sent) == [] and drive.max[(1, 11)] == 0xFFFF
    assert motor.catalog["01-11"].check_raw(6) == 6


def test_a_limit_table_write_range_checks_a_masked_rows_whole_word(bench):
    """OMS2 V0101 05-30: file 0..1, params.json mask bit 0. The mock's Max table holds 65535; changing only bit 0
    (65534) stayed inside 0..1 for the writable bits, yet the table word is not. EEP/RAM keep the masked check."""
    motor, drive, transport, _ = bench
    motor.use_driver_file(("OMS2", "MD1", 101))
    motor.access_level = 3
    sent = len(transport.sent)
    with pytest.raises(ConfigError, match="outside 0..1"):
        motor.write_raw("05-30", 0xFFFE, "max", confirm=True, expected=0xFFFF)
    assert _downloads(transport, sent) == [] and drive.max[(5, 30)] == 0xFFFF
    drive.max[(5, 30)] = 1  # the file's Max
    assert motor.write_raw("05-30", 1, "max", confirm=True, expected=1) == 1  # the value it holds goes back
    assert motor.write_raw("05-30", 1, "min", confirm=True, expected=0) == 1
    assert motor.catalog["05-30"].check_raw(0xFFFE) == 0xFFFE


def test_a_limit_table_write_needs_the_value_the_caller_showed(bench):
    motor, drive, transport, _ = bench
    motor.access_level = 3
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="expected"):
        motor.write_raw("03-05", 900, "max", confirm=True)
    with pytest.raises(SafetyError, match="expected"):
        motor.write_param("03-05", 90, "max", confirm=True)
    assert _downloads(transport, sent) == [] and drive.max[(3, 5)] == 0xFFFF


def test_a_limit_table_write_is_refused_when_the_table_changed_since_it_was_shown(bench, monkeypatch):
    motor, drive, transport, _ = bench
    motor.access_level = 3
    shown = drive.max[(3, 5)]
    changes = [950]  # once: another tool writes Max while the confirm box is open
    _on_range_read(motor, monkeypatch, "03-05", lambda: changes and drive.max.update({(3, 5): changes.pop()}))
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match=f"950, not the {shown} shown"):
        motor.write_raw("03-05", 900, "max", confirm=True, expected=shown)
    assert _downloads(transport, sent) == [] and drive.max[(3, 5)] == 950
    assert motor.write_raw("03-05", 900, "max", confirm=True, expected=950) == 900


@pytest.mark.parametrize("target, expected", [("max", 0xFFFF), ("eep", None)])
def test_a_read_back_failure_after_an_acknowledged_download_says_written(
    bench, monkeypatch, target, expected
):
    """The download was acknowledged, so the value was written: no write block, as for a mismatch."""
    from dexmart.errors import ReadbackError

    motor, drive, transport, _ = bench
    motor.access_level = 3
    download, read_u16 = motor._download, motor._sdo.read_u16
    downloaded = []

    def acked(*args, **kwargs):
        download(*args, **kwargs)
        downloaded.append(True)

    def read(index, sub):
        if len(downloaded) == 1:  # the first read-back only
            downloaded.append(True)
            raise SdoTimeoutError("no reply")
        return read_u16(index, sub)

    monkeypatch.setattr(motor, "_download", acked)
    monkeypatch.setattr(motor._sdo, "read_u16", read)
    with pytest.raises(ReadbackError, match="written.*read-back"):
        motor.write_raw("03-05", 900, target, confirm=True, expected=expected)
    assert downloaded and getattr(drive, target)[(3, 5)] == 900
    # not blocked: the next write goes out and reads back
    again = None if expected is None else 900
    assert motor.write_raw("03-05", 800, target, confirm=True, expected=again) == 800


def test_batch_writes_still_refuse_the_limit_tables(bench):
    motor, *_ = bench
    motor.access_level = 3
    with pytest.raises(ConfigError, match="'ram' or 'eep'"):
        motor.write_many({"03-05": 200}, "max", confirm=True)


def test_a_stop_during_the_dynamic_pages_select_read_sends_no_page_write(bench, monkeypatch):
    """read_dynamic reads RAM 09-17 (with retries) before it writes the page: a stop in that read wins."""
    motor, drive, transport, _ = bench
    motor.use_driver_file(("K04", "MDS2", 100))
    page = sorted(motor.driver.dynamic)[-1]
    drive.max[(9, 17)] = page
    stopped = []
    read_raw = motor.read_raw

    def read(pid, target):
        if pid == "09-17":
            stopped.append(True)
        return read_raw(pid, target)

    monkeypatch.setattr(motor, "read_raw", read)
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="stop"):
        motor.read_dynamic(page, stop=lambda: bool(stopped))
    assert _downloads(transport, sent) == [] and drive.ram[(9, 17)] != page


def test_the_dynamic_page_select_is_written_where_the_file_marks_09_17_reserved(bench):
    motor, drive, *_ = bench
    motor.use_driver_file(("K04", "MDS2", 100))
    assert motor.catalog["09-17"].unnamed
    page = sorted(motor.driver.dynamic)[-1]
    drive.max[(9, 17)] = page
    motor.read_dynamic(page)
    assert drive.ram[(9, 17)] == page


@pytest.mark.parametrize("target", ["ram", "eep"])
def test_an_apply_c_write_leaves_configure_pending_until_configure(bench, target):
    motor, *_ = bench
    assert not motor.config_pending
    motor.write_raw("01-04", 4000, target, confirm=True)  # 01-04: apply C in OMS2MD1 V100b
    assert motor.config_pending
    motor.write_raw("03-05", 200, target, confirm=True)  # an A row after it does not clear it
    assert motor.config_pending
    motor.configure(confirm=True)
    assert not motor.config_pending


def test_rows_of_other_apply_methods_leave_configure_not_pending(bench):
    motor, *_ = bench
    applies = {pid: motor.param_info(pid).apply.strip() for pid in ("03-05", "01-02", "01-29")}
    assert applies == {"03-05": "A", "01-02": "D", "01-29": "-"}
    motor.write_raw("03-05", 200, "ram")
    motor.write_raw("01-02", 1, "eep", confirm=True)
    motor.write_raw("01-29", 10, "ram")
    assert not motor.config_pending


def test_the_monitor_page_select_leaves_configure_not_pending(bench):
    motor, drive, *_ = bench
    assert motor.param_info("09-17").apply.strip() == "C"
    motor.read_dynamic(2)
    assert drive.ram[(9, 17)] == 2 and not motor.config_pending


def test_batch_and_object_writes_of_a_c_row_leave_configure_pending(bench):
    from dexmart.eds import OdEntry

    motor, *_ = bench
    motor.write_many({"01-04": 4100}, "ram")
    assert motor.config_pending
    motor.configure(confirm=True)
    motor.access_level = 3
    motor.write_object(OdEntry(0x303D, 4, "RAM 01-04", 0x0006, "rw"), 4200, confirm=True)
    assert motor.config_pending


def test_a_c_write_with_an_unknown_result_leaves_configure_pending(bench, monkeypatch):
    motor, *_ = bench

    def lost(*_a):
        raise SdoTimeoutError("no answer")

    monkeypatch.setattr(motor._sdo_gated, "write_u16", lost)
    with pytest.raises(SdoTimeoutError):
        motor.write_raw("01-04", 4000, "ram")
    assert motor.config_pending


def test_a_refused_c_write_or_configure_changes_nothing(bench, monkeypatch):
    motor, *_ = bench
    real = motor._sdo_gated.write_u16

    def abort(index, sub, value, **kwargs):
        raise SdoAbortError(6, index, sub, 0x06090030, "value range exceeded")

    monkeypatch.setattr(motor._sdo_gated, "write_u16", abort)
    with pytest.raises(SdoAbortError):
        motor.write_raw("01-04", 4000, "ram")
    assert not motor.config_pending
    monkeypatch.setattr(motor._sdo_gated, "write_u16", real)
    motor.write_raw("01-04", 4000, "ram")
    monkeypatch.setattr(motor._sdo_gated, "write_u16", abort)
    with pytest.raises(SdoAbortError):
        motor.configure(confirm=True)
    assert motor.config_pending  # the drive refused Configure: the value is still not applied


def test_configure_pending_ends_at_a_boot_up_not_after_a_reset_communication(rig):
    controller, motor, _drive = rig
    motor.write_raw("01-04", 4000, "ram")
    seq = motor._hb_seq
    controller.nmt_reset_communication(6, confirm=True)
    motor.wait_heartbeat(1.0, after_seq=seq)
    assert motor.config_pending  # whether a reset communication reloads RAM: UNKNOWN
    seq = motor._hb_seq
    controller.nmt_reset_node(6, confirm=True)
    motor.wait_heartbeat(1.0, after_seq=seq)
    assert not motor.config_pending


_NET_IO_STOPS = {
    "run_stops": (True, lambda controller, motor: controller.run_stops([motor])),
    "stop_net_io": (True, lambda controller, motor: motor.stop_net_io(confirm=True)),
    "stop_net_io of an X from before the connection": (
        False,
        lambda controller, motor: motor.stop_net_io(confirm=True),
    ),
    "clear_net_io": (False, lambda controller, motor: motor.clear_net_io(confirm=True)),
    "write_net_io(0)": (True, lambda controller, motor: motor.write_net_io(0, confirm=True)),
}


@pytest.mark.parametrize("x_written_by_this_session, stop", _NET_IO_STOPS.values(), ids=_NET_IO_STOPS)
def test_net_io_x_0_goes_out_whole_right_after_the_exchange_in_flight_while_another_thread_reads_on(
    rig, press_beside, x_written_by_this_session, stop
):
    controller, motor, drive = rig
    motor.prepare()
    if x_written_by_this_session:
        motor.write_net_io(1, confirm=True)
    else:
        drive.od[(0x3014, 0)] = 1
    requests = press_beside(lambda: motor.read_object(0x6064, 0), lambda: stop(controller, motor))
    ram_09_16 = (6, "read", RAM_BASE + 9)
    assert requests[:3] == [(6, "read", 0x6064), ram_09_16, (6, "write", 0x3014)], requests[:8]
    assert drive.od[(0x3014, 0)] == 0


def test_the_net_io_stop_does_not_hold_up_the_x_write_it_waits_for(rig):
    controller, motor, drive = rig
    motor.prepare()
    motor.write_net_io(1, confirm=True)
    stopper = threading.Thread(target=motor.stop_net_io, kwargs={"confirm": True})
    goes_out_from = []

    def the_stop_starts_to_wait_for_this_write():
        stopper.start()
        time.sleep(0.05)
        goes_out_from.append(time.monotonic())
        return False

    motor.write_net_io(2, confirm=True, stop=the_stop_starts_to_wait_for_this_write)
    waited = time.monotonic() - goes_out_from[0]
    stopper.join(5)
    assert not stopper.is_alive() and drive.od[(0x3014, 0)] == 0
    assert waited < SECONDS_A_TRANSFER_WAITS_FOR_STOPS / 2, f"the X write took {waited:.2f} s"


@pytest.mark.parametrize(
    "stop",
    [
        lambda motor: motor.stop_net_io(confirm=True),
        lambda motor: motor.clear_net_io(confirm=True),
        lambda motor: motor.write_net_io(0, confirm=True),
    ],
    ids=["stop_net_io", "clear_net_io", "write_net_io(0)"],
)
def test_a_gated_net_io_stop_does_not_hold_up_the_write_it_waits_for(rig, stop):
    controller, motor, drive = rig
    motor.prepare()
    drive.od[(0x3014, 0)] = 1
    stopper = threading.Thread(target=stop, args=(motor,))
    goes_out_from = []

    def the_stop_starts_to_wait_for_this_write():
        stopper.start()
        time.sleep(0.05)
        goes_out_from.append(time.monotonic())
        return False

    motor.write_access_level(3, stop=the_stop_starts_to_wait_for_this_write)
    waited = time.monotonic() - goes_out_from[0]
    stopper.join(5)
    assert not stopper.is_alive() and drive.od[(0x3014, 0)] == 0
    assert waited < SECONDS_A_TRANSFER_WAITS_FOR_STOPS / 2, f"the write took {waited:.2f} s"


def test_disable_skips_busy_axis_wire(rig):
    controller, motor, _ = rig
    other = controller.add_motor(7)

    def disable_both():
        motor.disable()
        other.disable()

    worker = threading.Thread(target=disable_both)
    try:
        with motor._gate.wire:
            worker.start()
            worker.join(1)
            assert not worker.is_alive()
            assert controller.transport.sent[-2:] == [Frame(n, mit.EXIT_MOTOR_MODE) for n in (6, 7)]
    finally:
        worker.join(1)


def test_enable_in_flight_repeats_disable(rig, monkeypatch):
    controller, motor, drive = rig
    motor.prepare()
    motor.set_watchdog(None)
    send = controller.transport.send

    after_first = []

    def disable_before_fc(frame):
        if frame.data == mit.ENTER_MOTOR_MODE:
            motor.disable()
            after_first.append(motor.stop_count)
        return send(frame)

    monkeypatch.setattr(controller.transport, "send", disable_before_fc)
    motor.enable()
    assert motor.stop_count != after_first[0]
    assert drive.mit_frames[-3:] == [mit.EXIT_MOTOR_MODE, mit.ENTER_MOTOR_MODE, mit.EXIT_MOTOR_MODE]
    assert not drive.enabled
