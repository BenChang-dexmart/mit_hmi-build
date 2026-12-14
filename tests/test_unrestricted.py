"""Controller.unrestricted, the flag the HMI sets at access level 3 (Chaim 2026-12-10: no limits after the
password). Each test shows the refusal at level 3 without the flag (a script that only sets the level keeps
it), then the same call going out with it. The stops, confirm=True and what cannot be encoded stay. Mock only."""

import contextlib

import pytest

from dexmart import MockDrive, cia402, eds, mit, multidrive, pdo
from dexmart.controller import Controller
from dexmart.errors import ConfigError, DexmartError, SafetyError, SdoAbortError, SdoTimeoutError
from dexmart.motor import Motor
from dexmart.params import ParamId, load_params

FW = "OMS2MD1V100b 2026070210T11"
DICTIONARY = eds.dictionary_for(FW)
REFUSED = (SafetyError, ConfigError)
RAM_01_11 = ParamId.parse("01-11").address("ram")


def _entry(index: int, sub: int = 0) -> eds.OdEntry:
    return next(e for e in DICTIONARY.objects[index].entries if e.sub == sub)


def _downloads(controller, since: int = 0) -> list[tuple[int, int]]:
    return [
        (f.data[1] | f.data[2] << 8, f.data[3])
        for f in controller.transport.sent[since:]
        if f.can_id == 0x606 and f.data[0] >> 5 == 1
    ]


@pytest.fixture
def level3(rig):
    controller, motor, drive = rig
    controller.access_level = 3
    return controller, motor, drive


def _refused_then_sent(controller, call, match, drive_may_abort: bool = False):
    """The call is refused before any download at level 3, and goes out once the controller is unrestricted."""
    start = len(controller.transport.sent)
    with pytest.raises(REFUSED, match=match):
        call()
    assert _downloads(controller, start) == []
    controller.unrestricted = True
    try:
        return call()
    except SdoAbortError:
        assert drive_may_abort and _downloads(controller, start)
    return None


def test_the_flag_needs_access_level_3_and_a_lower_level_clears_it(rig):
    controller, motor, _ = rig
    assert not controller.unrestricted and not motor.unrestricted
    with pytest.raises(ConfigError, match="access level 3"):
        controller.unrestricted = True
    controller.access_level = 3
    assert not motor.unrestricted
    controller.unrestricted = True
    assert motor.unrestricted
    controller.access_level = 0
    assert not controller.unrestricted and not motor.unrestricted


def test_a_motor_added_later_takes_the_flag():
    controller = Controller.mock(MockDrive(6), MockDrive(7), sdo_timeout=0.2)
    try:
        controller.access_level = 3
        controller.unrestricted = True
        assert controller.add_motor(7).unrestricted
    finally:
        controller.close()


def test_the_control_gate_lets_an_unpublished_file_through(bench, tmp_path, monkeypatch):
    from importlib.resources import files

    import dexmart.driverlist as driverlist

    _, drive, _, session = bench
    src = files("dexmart").joinpath("data", "driverlist")
    for suffix in ("mdi2", "ddi2"):
        text = src.joinpath(f"OMS2MD1_V0100_Note_CH.{suffix}").read_text(encoding="utf-8-sig")
        (tmp_path / f"OMS2MD1_V0100.{suffix}").write_text(text.replace("M1:", "M1 :", 1), encoding="utf-8")
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", tmp_path)
    motor = Motor(session, 6, load_params())
    motor.access_level = 3
    assert not motor.driver.published and not motor.control_allowed
    with pytest.raises(SafetyError, match="not a published"):
        motor.prepare()
    motor.unrestricted = True
    assert motor.control_allowed and motor.prepare() is not None
    motor.enable()
    assert drive.mit_frames[-1] == mit.ENTER_MOTOR_MODE
    motor.disable()


def test_prepare_takes_any_control_mode(level3):
    controller, motor, drive = level3
    drive.eep[(1, 11)] = 2
    drive.power_cycle()
    drive.ram[(1, 11)] = 5
    with pytest.raises(SafetyError, match="MIT control needs"):
        motor.prepare()
    with pytest.raises(SafetyError, match="needs 0, 1 or 2"):
        motor.multidrive().prepare()
    drive.ram[(1, 11)] = 6
    with pytest.raises(SafetyError, match="needs 5"):
        motor.cia402().prepare()
    controller.unrestricted = True
    assert motor.cia402().prepare() and motor.multidrive().prepare() and motor.prepare() is not None


def test_a_mode_written_and_not_applied_no_longer_holds_prepare_back(level3):
    controller, motor, _ = level3
    motor.write_raw("01-11", 6, "ram")
    assert _refused_then_sent(controller, motor.prepare, "written but not applied") is not None


def test_objects_are_written_while_a_control_is_on(level3):
    """Chaim 2026-12-10 item 3: RAM 01-11 and other objects were refused while CiA 402 held the drive."""
    controller, motor, drive = level3
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    assert motor.cia402().enabled
    mode = _entry(*RAM_01_11)
    assert _refused_then_sent(controller, lambda: motor.write_object(mode, 2, confirm=True), "CiA 402") == 2
    assert drive.ram[(1, 11)] == 2
    assert motor.write_object(_entry(0x1017), 5, confirm=True) == 5
    assert controller.run_stops([motor]) == {} and drive.controlwords[-1] == 0x00


@pytest.mark.parametrize("index, sub", [(0x3051, 1), (0x305B, 1)])
def test_an_object_no_stop_covers_is_written(level3, index, sub):
    controller, motor, _ = level3
    call = lambda: motor.write_object(_entry(index, sub), 0, confirm=True)  # noqa: E731
    _refused_then_sent(controller, call, "no stop", drive_may_abort=True)


def test_a_pdo_cob_id_of_another_node_is_sent(level3):
    controller, motor, _ = level3
    call = lambda: motor.write_object(_entry(0x1400, 1), 0x207, confirm=True)  # noqa: E731
    _refused_then_sent(controller, call, "node 7", drive_may_abort=True)


def test_the_rpdo_that_carries_multi_drive_is_written(level3):
    controller, motor, drive = level3
    drive.eep[(1, 11)] = 2
    drive.power_cycle()
    n = motor.multidrive().prepare()
    entry = _entry(0x1400 + n - 1, 2)
    call = lambda: motor.write_object(entry, 255, confirm=True)  # noqa: E731
    _refused_then_sent(controller, call, "carries the Multi-Drive", drive_may_abort=True)


def test_net_io_x_is_written_under_inverted_logic_and_x_0_keeps_its_rule(level3):
    controller, motor, drive = level3
    drive.ram[(9, 16)] = 0x0001
    x = _entry(0x3014)
    assert _refused_then_sent(controller, lambda: motor.write_object(x, 1, confirm=True), "09-16") == 1
    motor.write_net_io(3, confirm=True)
    assert drive.od[(0x3014, 0)] == 3
    for clear in (lambda: motor.write_object(x, 0, confirm=True), lambda: motor.clear_net_io(confirm=True)):
        with pytest.raises(SafetyError, match="09-16"):
            clear()
    failed = controller.run_stops([motor])
    assert "X not cleared" in failed[6][0] and drive.od[(0x3014, 0)] == 3


def test_a_net_io_input_row_is_written_while_x_is_on(level3):
    controller, motor, drive = level3
    motor.write_net_io(1, confirm=True)
    value = drive.ram[(9, 1)]
    call = lambda: motor.write_raw("09-01", value, "ram")  # noqa: E731
    assert _refused_then_sent(controller, call, "Net IO X may be on") == value
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0


def test_a_basic_joint_gain_is_written_while_cia402_is_enabled(level3):
    controller, motor, drive = level3
    drive.ram[(1, 11)] = 5
    drive.max[(7, 21)] = 1000
    c = motor.cia402()
    c.prepare()
    c.set_mode(cia402.BASIC_JOINT, confirm=True)
    c.enable_operation(confirm=True)
    call = lambda: motor.write_raw("07-21", 30, "ram")  # noqa: E731
    assert _refused_then_sent(controller, call, "Basic Joint Control gain") == 30
    c.disable_voltage()


def test_a_write_goes_out_after_one_whose_result_is_unknown(level3):
    controller, motor, drive = level3
    motor.write_param("05-23", 400, "ram")
    drive.inject = "sdo_timeout"
    with pytest.raises(SdoTimeoutError):
        motor.write_param("05-23", 500, "ram")
    call = lambda: motor.write_param("09-17", 1, "ram")  # noqa: E731
    assert _refused_then_sent(controller, call, "result unknown") == 1


def test_an_object_is_written_to_a_drive_without_a_driverlist_file():
    controller = Controller.mock(MockDrive(6, firmware_version="NOFILE1V100a 2026010100T00"), sdo_timeout=0.2)
    try:
        motor = controller.add_motor(6)
        controller.access_level = 3
        assert motor.driver is None
        call = lambda: motor.write_object(_entry(0x1017), 100, confirm=True)  # noqa: E731
        assert _refused_then_sent(controller, call, "no DRIVERLIST file") == 100
    finally:
        controller.close()


def test_reserved_bits_and_values_outside_the_file_or_drive_range_are_sent(level3):
    controller, motor, drive = level3
    drive.ram[(5, 30)] = 0b101
    assert _refused_then_sent(controller, lambda: motor.write_param("05-30", 0, "ram"), "only bits") == 0
    controller.unrestricted = False
    with pytest.raises(ConfigError, match="outside 0..1000"):
        motor.write_raw("03-05", 1001, "ram")
    with pytest.raises(ConfigError, match="drive's own range"):
        motor.write_raw("07-23", 1, "ram")
    controller.unrestricted = True
    assert motor.write_raw("03-05", 1001, "ram") == 1001
    start = len(controller.transport.sent)
    with contextlib.suppress(DexmartError):  # the drive's own answer (OMS2 V0100 aborts it), not the SDK's
        motor.write_raw("07-23", 1, "ram")
    assert (0x3043, 23) in _downloads(controller, start)
    with pytest.raises(ConfigError, match="outside 0..65535"):
        motor.write_raw("03-05", 65536, "ram")  # 16 bits is what the register holds


def test_limit_tables_are_written_out_of_order_on_any_row_and_under_control(level3):
    controller, motor, drive = level3
    motor.write_net_io(1, confirm=True)
    call = lambda: motor.write_raw("03-05", 99, "max", confirm=True, expected=0xFFFF)  # noqa: E731
    assert drive.default[(3, 5)] == 100
    assert _refused_then_sent(controller, call, "Net IO control is in force") == 99
    assert motor.write_raw("07-23", 5, "max", confirm=True, expected=drive.max[(7, 23)]) == 5
    with pytest.raises(SafetyError, match="now holds 99"):
        motor.write_raw("03-05", 500, "max", confirm=True, expected=0xFFFF)
    with pytest.raises(SafetyError, match="confirm"):
        motor.write_raw("03-05", 500, "max", expected=99)
    controller.run_stops([motor])


def test_set_zero_goes_out_in_motor_mode(level3):
    controller, motor, drive = level3
    motor.set_watchdog(None)
    motor.prepare()
    motor.enable()
    with pytest.raises(SafetyError, match="set_zero in motor mode"):
        motor.set_zero(confirm=True)
    controller.unrestricted = True
    with pytest.raises(SafetyError, match="confirm"):
        motor.set_zero()
    motor.set_zero(confirm=True)
    assert drive.mit_frames[-1] == mit.SET_ZERO
    motor.disable()
    assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE


@pytest.fixture
def cia(level3):
    controller, motor, drive = level3
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.prepare()
    c.set_velocity_limit(1000)
    return controller, motor, drive, c


def test_the_mode_changes_while_operation_is_enabled(cia):
    """Chaim 2026-12-10 item 3: changing the control mode was refused while CiA 402 held the drive."""
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    call = lambda: c.set_mode(cia402.PROFILE_POSITION, confirm=True)  # noqa: E731
    _refused_then_sent(controller, call, "mode change")
    assert drive.od[(0x6060, 0)] == cia402.PROFILE_POSITION
    assert (
        motor.write_object(_entry(0x6060), cia402.PROFILE_VELOCITY, confirm=True) == cia402.PROFILE_VELOCITY
    )
    c.disable_voltage()


def test_an_enabling_controlword_is_written_whatever_the_targets_hold(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    motor.write_object(_entry(0x6040), 0x07, confirm=True)
    drive.od[(0x60FF, 0)] = 77
    call = lambda: motor.write_object(_entry(0x6040), 0x0F, confirm=True)  # noqa: E731
    _refused_then_sent(controller, call, "acts the moment")
    assert drive.controlwords[-1] == 0x0F
    assert controller.run_stops([motor]) == {} and drive.controlwords[-1] == 0x00


def test_basic_joint_is_enabled_with_a_gain_set(cia):
    controller, motor, drive, c = cia
    drive.ram[(7, 21)] = 30
    c.set_mode(cia402.BASIC_JOINT, confirm=True)
    _refused_then_sent(controller, lambda: c.enable_operation(confirm=True), "Kp = Ks = 0")
    assert c.state() == "operation_enabled"
    c.disable_voltage()


def test_a_set_point_goes_out_in_another_mode_and_without_a_torque_cap(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    drive.od[(0x6072, 0)] = 0
    _refused_then_sent(controller, lambda: c.set_torque(5, confirm=True), "mode display")
    assert drive.od[(0x6071, 0)] == 5
    with pytest.raises(SafetyError, match="exceeds the limit 1000"):
        c.set_velocity(1001, confirm=True)
    c.disable_voltage()


def test_a_csp_target_is_written_after_an_enable_that_set_no_start(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.CSP, confirm=True)
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    motor.write_object(_entry(0x6040), 0x07, confirm=True)
    drive.od[(0x607A, 0)] = drive.od[(0x6064, 0)]
    motor.write_object(_entry(0x6040), 0x0F, confirm=True)
    assert c.csp_target is None
    _refused_then_sent(controller, lambda: c.set_position(3, confirm=True), "no CSP target yet")
    assert drive.od[(0x607A, 0)] == 3
    c.disable_voltage()


def test_stops_confirms_and_encodings_stay_with_the_flag_on(cia):
    controller, motor, drive, c = cia
    controller.unrestricted = True
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    with pytest.raises(SafetyError, match="confirm"):
        c.enable_operation()
    with pytest.raises(SafetyError, match="confirm"):
        motor.write_object(_entry(0x1017), 5)
    with pytest.raises(SafetyError, match="confirm"):
        motor.write_raw("05-23", 500, "eep")
    c.enable_operation(confirm=True)
    with pytest.raises(SafetyError, match="exceeds the limit 1000"):
        motor.write_object(_entry(0x60FF), 1001, confirm=True)
    c.quick_stop()
    with pytest.raises(SafetyError, match="a stop was sent"):
        c.set_velocity(10, confirm=True)
    c.disable_voltage()
    drive.ram[(1, 11)] = 6
    motor.set_watchdog(None)
    limits = motor.prepare()
    motor.enable()
    with pytest.raises(ConfigError, match="outside"):
        motor.send_mit(0.0, 0.0, 0.0, 0.0, limits.t_max + 1.0)
    with pytest.raises(SafetyError, match="differs from node 6"):
        motor.write_many({"09-19": 7}, "eep", confirm=True)
    assert controller.run_stops([motor]) == {}
    controller.close()
    assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE
    with pytest.raises(DexmartError, match="closing"):
        motor.write_raw("05-23", 500, "ram")


def test_the_watchdog_still_sends_fd_and_latches_with_the_flag_on(level3):
    import time

    controller, motor, drive = level3
    controller.unrestricted = True
    motor.set_watchdog(0.05)
    motor.prepare()
    motor.enable()
    deadline = time.monotonic() + 2.0
    while not motor.watchdog_tripped and time.monotonic() < deadline:
        time.sleep(0.01)
    assert motor.watchdog_tripped and drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE
    with pytest.raises(SafetyError, match="watchdog sent Exit Motor Mode"):
        motor.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)


def test_net_io_x_0_stays_refused_on_a_drive_without_a_driverlist_file():
    """Codex d80bd09 (3): no file says how 09-16 reads, so that X = 0 went out and X was marked cleared."""
    drive = MockDrive(6, firmware_version="NOFILE1V100a 2026010100T00")
    controller = Controller.mock(drive, sdo_timeout=0.2)
    try:
        motor = controller.add_motor(6)
        controller.access_level = 3
        controller.unrestricted = True
        motor.write_net_io(1, confirm=True)
        start = len(controller.transport.sent)
        with pytest.raises(REFUSED, match="09-16"):
            motor.write_net_io(0, confirm=True)
        assert _downloads(controller, start) == [] and motor.net_io_on and drive.od[(0x3014, 0)] == 1
        assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0
    finally:
        controller.close()


def test_a_lower_level_takes_back_what_prepare_let_through(level3):
    """Codex d80bd09 (4): prepared under the flag with another 01-11, then used at level 0. RAM 01-11 = 3 is
    the mode of none of the three controls."""
    controller, motor, drive = level3
    drive.eep[(1, 11)] = 2
    drive.power_cycle()
    drive.ram[(1, 11)] = 3
    controller.unrestricted = True
    c, md = motor.cia402(), motor.multidrive()
    md.set_speed_limit(100)
    assert c.prepare() and md.prepare() and motor.prepare() is not None
    controller.access_level = 0
    start = len(controller.transport.sent)
    for call in (
        lambda: c.set_mode(cia402.PROFILE_POSITION, confirm=True),
        lambda: md.jog(10, confirm=True),
        motor.enable,
    ):
        with pytest.raises(SafetyError, match=r"prepare\(\) first"):
            call()
    assert controller.transport.sent[start:] == [] and not c.prepared and not md.prepared
    with pytest.raises(SafetyError, match="needs 5"):
        c.prepare()
    drive.ram[(1, 11)] = 5
    assert c.prepare() and c.prepared


def test_a_mit_stream_in_force_keeps_its_ranges_when_the_level_drops(level3):
    """Without its ranges the stream's next frame is refused and the watchdog sends FD: a held load drops.
    They were read under the flag, so once the stream has ended they start no new one at level 0."""
    controller, motor, drive = level3
    controller.unrestricted = True
    motor.set_watchdog(None)
    motor.prepare()
    motor.enable()
    controller.access_level = 0
    frames = len(drive.mit_frames)
    motor.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)
    assert len(drive.mit_frames) == frames + 1 and drive.mit_frames[-1] != mit.EXIT_MOTOR_MODE
    motor.disable()
    with pytest.raises(SafetyError, match=r"prepare\(\) first"):
        motor.enable()
    assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE


def test_a_downgrade_beside_add_motor_reaches_the_new_motor():
    """Codex d80bd09 (5): the flag was copied before the motor was in the controller's table, so a downgrade
    between the two missed it. The table below lowers the level at that point."""
    controller = Controller.mock(MockDrive(6), MockDrive(7), sdo_timeout=0.2)

    class DowngradeBesideTheInsert(dict):
        def __setitem__(self, node, motor):
            controller.access_level = 0
            super().__setitem__(node, motor)

    try:
        controller.access_level = 3
        controller.unrestricted = True
        controller._motors = DowngradeBesideTheInsert(controller._motors)
        assert not controller.add_motor(7).unrestricted
    finally:
        controller.close()


@pytest.mark.parametrize("pid, raw", [("03-05", 1001), ("07-23", 1)])
def test_a_write_is_refused_when_the_flag_goes_during_its_last_checks(level3, pid, raw):
    """Codex d80bd09 (6): the range was judged under the flag, the level dropped in the stop callback, and the
    value went out at level 0. 03-05 is ranged by the file, 07-23 by the drive's own Max/Min."""
    controller, motor, _ = level3
    controller.unrestricted = True

    def level_drops() -> bool:
        controller.access_level = 0
        return False

    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="access level dropped"):
        motor.write_raw(pid, raw, "ram", stop=level_drops)
    assert _downloads(controller, start) == []


def test_a_write_is_refused_when_the_flag_goes_right_after_its_range_check(level3, monkeypatch):
    """Codex 60e7cfd (6): the file range passed under the flag, the level dropped before the write read the
    flag a second time, and the value went out at level 0 with no range check behind it."""
    controller, motor, _ = level3
    controller.unrestricted = True
    after_the_range_check = motor._check_net_io_row

    def level_drops(*args):
        controller.access_level = 0
        return after_the_range_check(*args)

    monkeypatch.setattr(motor, "_check_net_io_row", level_drops)
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="access level dropped"):
        motor.write_raw("03-05", 1001, "ram")
    assert _downloads(controller, start) == []


def _jogging(level3):
    """A Multi-Drive jog in force on node 6: (the command set, its RPDO number, that RPDO's COB-ID)."""
    controller, motor, drive = level3
    drive.ram[(1, 11)] = 2
    controller.nmt_start(6, confirm=True)
    controller.unrestricted = True
    md = motor.multidrive()
    n = md.prepare()
    md.set_speed_limit(100)
    md.jog(60, confirm=True)
    return md, n, pdo.default_cob_id("rpdo", n, 6)


def _last_command(drive) -> int:
    return drive.rpdo_log[-1][1][(0x3051, 1)]


def test_a_write_to_the_rpdo_under_a_multi_drive_run_goes_out_with_no_stop_first(level3):
    """User 2026-12-11 (as A_HMI): the write is sent as asked. Fix round 2 sent FREE before it."""
    controller, motor, drive = level3
    md, n, rpdo = _jogging(level3)
    start = len(controller.transport.sent)
    motor.write_object(_entry(0x1400 + n - 1, 2), 255, confirm=True)
    sent = [f.can_id for f in controller.transport.sent[start:]]
    assert sent[0] == 0x606 and rpdo not in sent and drive.od[(0x1400 + n - 1, 2)] == 255
    assert md.running and _last_command(drive) == multidrive.code("JG")


def test_no_free_goes_through_a_written_rpdo_until_prepare_finds_the_command_set_again(level3):
    """Codex 0d1c72c (3b): the stops kept the RPDO number from before the write."""
    controller, motor, drive = level3
    md, n, _ = _jogging(level3)
    motor.write_object(_entry(0x1400 + n - 1, 2), 255, confirm=True)
    frames = len(drive.rpdo_log)
    errors = controller.run_stops([motor])
    assert list(errors) == [6] and "FREE not sent" in errors[6][0] and len(drive.rpdo_log) == frames
    with pytest.raises(SafetyError, match="prepare"):
        md.jog(60, confirm=True)
    assert md.prepare() == n
    assert controller.run_stops([motor]) == {} and _last_command(drive) == multidrive.code("FREE")


def _remap_in_the_od_tab(motor, n):
    mapping = 0x1600 + n - 1
    motor.write_object(_entry(mapping, 0), 0, confirm=True)
    motor.write_object(_entry(mapping, 1), pdo.MapEntry(0x3014, 0, 16).to_u32(), confirm=True)
    motor.write_object(_entry(mapping, 0), 1, confirm=True)


def _remap_in_a_script(motor, n):
    motor.set_pdo_mapping("rpdo", n, [pdo.MapEntry(0x3014, 0, 16)], confirm=True)


@pytest.mark.parametrize("remap", [_remap_in_the_od_tab, _remap_in_a_script])
def test_no_stop_goes_through_a_remapped_multi_drive_rpdo(level3, remap):
    """Codex 0d1c72c (3b): after a remap Esc and close packed FREE for 3051h and sent it through an RPDO that
    carried other objects by then (here Net IO X). The NMT that sends FREE first is not refused for it."""
    controller, motor, drive = level3
    md, n, rpdo = _jogging(level3)
    controller.nmt_pre_operational(6, confirm=True)  # the mock takes mapping edits only outside Operational
    remap(motor, n)
    controller.nmt_start(6, confirm=True)
    start = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {}
    controller.nmt_pre_operational(6, confirm=True)
    assert rpdo not in [f.can_id for f in controller.transport.sent[start:]] and drive.rpdo_errors == []


def test_a_write_the_drive_aborts_leaves_the_multi_drive_rpdo_its_stop(level3):
    """The drive refused the write, so the RPDO is as it was: Esc still sends FREE through it."""
    controller, motor, drive = level3
    md, n, _ = _jogging(level3)
    with pytest.raises(SdoAbortError):
        motor.write_object(_entry(0x1600 + n - 1, 0), 0, confirm=True)  # Operational: the mock aborts it
    assert controller.run_stops([motor]) == {} and _last_command(drive) == multidrive.code("FREE")


@pytest.mark.parametrize(
    "write",
    [
        lambda motor: motor.write_raw("09-16", 1, "ram"),
        lambda motor: motor.write_raw("09-16", 1, "eep", confirm=True),
        lambda motor: motor.write_many({"09-16": 1}, "ram"),
    ],
)
def test_09_16_is_written_while_x_is_on_with_no_x_0_first(level3, write):
    """User 2026-12-11 (as A_HMI): the row is written as asked. Fix round 2 sent X = 0 before it. Once RAM
    09-16 is not 0 the stops refuse their X = 0 (it would switch inputs on) and say so."""
    controller, motor, drive = level3
    controller.unrestricted = True
    motor.write_net_io(1, confirm=True)
    start = len(controller.transport.sent)
    write(motor)
    assert len(_downloads(controller, start)) == 1 and (0x3014, 0) not in _downloads(controller, start)
    assert drive.od[(0x3014, 0)] == 1 and motor.net_io_on
    assert 1 in (drive.ram[(9, 16)], drive.eep[(9, 16)])
    assert ("09-16" in str(controller.run_stops([motor]))) == bool(drive.ram[(9, 16)])


def test_09_16_is_written_when_x_is_on_under_logic_that_is_already_inverted(level3):
    """No X = 0 there (it would switch inputs on) and no stop to keep: the write goes out as asked."""
    controller, motor, drive = level3
    controller.unrestricted = True
    drive.ram[(9, 16)] = 1
    motor.write_net_io(1, confirm=True)
    assert motor.write_raw("09-16", 3, "ram") == 3
    assert drive.od[(0x3014, 0)] == 1 and motor.net_io_on


def test_a_lower_level_leaves_a_preparation_that_needed_no_lift(level3):
    """Codex 60e7cfd (5): the level drop cleared every preparation, so the zero set-point of a velocity run
    was refused and the HMI fell back to a quick stop."""
    controller, motor, drive = level3
    controller.unrestricted = True
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.prepare()
    c.set_velocity_limit(1000)
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    c.set_velocity(100, confirm=True)
    controller.access_level = 0
    c.set_velocity(0, confirm=True)
    assert drive.od[(0x60FF, 0)] == 0 and c.prepared
    c.disable_voltage()


def test_a_multi_drive_preparation_that_needed_no_lift_outlives_the_level(level3):
    controller, motor, drive = level3
    drive.ram[(1, 11)] = 2
    controller.nmt_start(6, confirm=True)
    controller.unrestricted = True
    md = motor.multidrive()
    md.prepare()
    md.set_speed_limit(100)
    md.jog(60, confirm=True)
    controller.access_level = 0
    md.jog(0, confirm=True)
    assert drive.rpdo_log[-1][1] == {(0x3051, 1): multidrive.code("JG"), (0x3051, 2): 0, (0x3051, 3): 0}
    md.free()


@pytest.mark.parametrize("velocity", [True, False])
def test_stop_target_does_not_consult_level_after_lifted_prepare(level3, velocity, monkeypatch):
    controller, motor, drive = level3
    controller.unrestricted = True
    drive.ram[(1, 11)] = 6
    c = motor.cia402()
    c.prepare()
    c.set_mode(cia402.PROFILE_VELOCITY if velocity else cia402.PROFILE_TORQUE, confirm=True)
    c.enable_operation(confirm=True)
    controller.unrestricted = False
    assert not c.prepared
    start = len(controller.transport.sent)
    with monkeypatch.context() as patch:
        patch.setattr(
            Motor, "unrestricted", property(lambda self: pytest.fail("stop read level")), raising=False
        )
        if velocity:
            c.zero_velocity()
        else:
            c.zero_torque()
    assert _downloads(controller, start) == [(0x60FF if velocity else 0x6071, 0)]
    assert not c.prepared


def test_failed_free_remains_reportable_after_level3_remap(level3):
    controller, motor, _ = level3
    md, n, _ = _jogging(level3)
    controller.transport.fail_send = True
    try:
        with pytest.raises(DexmartError):
            md.free()
    finally:
        controller.transport.fail_send = False
    motor.write_object(_entry(0x1400 + n - 1, 2), 255, confirm=True)
    assert md.running
    assert "FREE not sent" in controller.run_stops([motor])[6][0]


def test_a_returning_free_does_not_clear_a_newer_run(level3, monkeypatch):
    controller, motor, drive = level3
    md, _, _ = _jogging(level3)
    send = motor._session.send_best_effort

    def after_send(frame):
        send(frame)
        md.jog(30, confirm=True)

    with monkeypatch.context() as patch:
        patch.setattr(motor._session, "send_best_effort", after_send)
        md.free()
    assert md.running and _last_command(drive) == multidrive.code("JG")
    assert controller.run_stops([motor]) == {}
    assert not md.running and _last_command(drive) == multidrive.code("FREE")


def test_registered_stops_never_read_the_level(level3, monkeypatch):
    controller, motor, drive = level3
    md, _, _ = _jogging(level3)
    motor.write_net_io(1, confirm=True)
    c = motor.cia402()
    c.quick_stop()
    with monkeypatch.context() as patch:
        for attr in ("unrestricted", "access_level"):
            patch.setattr(Motor, attr, property(lambda self: pytest.fail("stop read level")), raising=False)
        assert controller.run_stops([motor]) == {}
    assert not md.running and not c.enabled and not motor.net_io_on
    assert drive.od[(0x3014, 0)] == 0 and _last_command(drive) == multidrive.code("FREE")


def test_unrestricted_does_not_turn_wrong_mode_zero_into_success(cia):
    controller, _, _, c = cia
    controller.unrestricted = True
    c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="PV or CSV"):
        c.zero_velocity()
    assert not _downloads(controller, start)


def test_free_commit_cancels_a_request_captured_after_stop_announcement(level3, monkeypatch):
    from dexmart.errors import MotionCancelled

    controller, motor, _ = level3
    md, _, _ = _jogging(level3)
    submit = controller.session.send_stop
    captured = []

    def after_announcement(node, frame):
        captured.append(motor.stop_count)
        submit(node, frame)

    with monkeypatch.context() as patch:
        patch.setattr(controller.session, "send_stop", after_announcement)
        md.free()
    assert len(captured) == 1 and not md.running
    with pytest.raises(MotionCancelled):
        motor._gate.check(captured[0])
