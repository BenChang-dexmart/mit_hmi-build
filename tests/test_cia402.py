import pytest

from dexmart import cia402
from dexmart.errors import ConfigError, SafetyError, SessionClosedError, StaleStateError


@pytest.mark.parametrize(
    "word, state",
    [  # CANopen v8 §17.1.4.2 state table (bits that are 'x' set to 1 where it matters)
        (0x0000, "not_ready_to_switch_on"),
        (0x0040, "switch_on_disabled"),
        (0x0221, "ready_to_switch_on"),
        (0x0223, "switched_on"),
        (0x0227, "operation_enabled"),
        (0x0207, "quick_stop_active"),
        (0x000F, "fault_reaction_active"),
        (0x0008, "fault"),
        (0xFFF0, "switch_on_disabled"),  # high/ms/oms bits must not change the decoded state
    ],
)
def test_decode_state(word, state):
    assert cia402.decode_state(word) == state


def test_object_conversion():
    assert cia402.to_raw(-1, 0x607A) == 0xFFFFFFFF and cia402.from_raw(0xFFFFFFFF, 0x607A) == -1
    assert cia402.to_raw(-5, 0x6060) == 0xFB and cia402.from_raw(0xFB, 0x6060) == -5
    assert cia402.to_raw(1000, 0x6081) == 1000
    for bad in ((1 << 31, 0x607A), (-1, 0x6081), (128, 0x6060)):
        with pytest.raises(ConfigError):
            cia402.to_raw(*bad)
    with pytest.raises(ConfigError, match="unknown"):
        cia402.to_raw(1, 0x6FFF)


@pytest.fixture
def cia(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5  # CIA402_CAN
    c = motor.cia402()
    c.prepare()
    c.set_velocity_limit(1000)
    return controller, motor, drive, c


def test_prepare_refuses_other_modes(rig):
    controller, motor, drive = rig
    with pytest.raises(SafetyError, match="01-11"):
        motor.cia402().prepare()


def test_enable_operation_walks_the_state_machine(cia):
    controller, motor, drive, c = cia
    assert c.state() == "switch_on_disabled"
    with pytest.raises(SafetyError, match="confirm"):
        c.enable_operation()
    c.enable_operation(confirm=True)
    assert c.state() == "operation_enabled"
    assert [w for w in drive.controlwords] == [0x06, 0x07, 0x0F]
    c.disable_voltage()
    assert c.state() == "switch_on_disabled"


def test_enable_refuses_in_fault_and_fault_reset_recovers(cia):
    controller, motor, drive, c = cia
    drive.od[(0x6041, 0)] = 0x0008
    with pytest.raises(SafetyError, match="fault"):
        c.enable_operation(confirm=True)
    c.fault_reset()
    assert c.state() == "switch_on_disabled"


def test_enable_times_out_when_the_drive_does_not_follow(cia):
    controller, motor, drive, c = cia
    drive.cia_frozen = True
    with pytest.raises(StaleStateError):
        c.enable_operation(confirm=True, timeout=0.2)


def test_profile_position_handshake(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    assert c.mode_display() == 1
    with pytest.raises(SafetyError, match="operation_enabled"):
        c.move_to(1000, confirm=True)
    c.enable_operation(confirm=True)
    c.move_to(1000, confirm=True)
    assert c.position() == 1000 and c.target_reached()
    c.move_to(-300, relative=True, confirm=True)
    assert c.position() == 700
    assert drive.controlwords[-3:] == [0x2F, 0x3F, 0x2F] or drive.controlwords[-3:] == [0x6F, 0x7F, 0x6F]


def test_velocity_torque_and_wrong_mode(cia):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    with pytest.raises(SafetyError, match="mode"):
        c.set_velocity(100, confirm=True)  # mode is still 0
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.set_velocity(-100, confirm=True)
    assert c.velocity() == -100
    c.set_mode(cia402.PROFILE_TORQUE, confirm=True)
    c.set_torque(-50, confirm=True)
    assert c.read_object(0x6071) == -50


def test_homing(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.HOMING, confirm=True)
    c.enable_operation(confirm=True)
    c.start_homing(method=35, confirm=True)
    assert c.read_object(0x6098) == 35 and c.homing_status() == "attained"


def test_stops_bypass_write_gates_and_close_disables(cia):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    motor._write_blocked = True
    with pytest.raises(SafetyError, match="result unknown"):
        c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.quick_stop()
    assert c.state() == "quick_stop_active" or c.state() == "switch_on_disabled"
    motor._write_blocked = False
    c.enable_operation(confirm=True)
    controller.close()
    assert drive.controlwords[-1] == 0x00


def test_factor_group(cia):
    controller, motor, drive, c = cia
    factors = c.read_factors()
    assert set(factors) >= {"608Fh:01h", "6091h:01h", "6092h:01h", "6096h:01h", "6097h:01h"}
    c.write_factor(0x6091, 1, 9, confirm=True)
    assert c.read_object(0x6091, 1) == 9
    with pytest.raises(ConfigError):
        c.write_factor(0x607A, 0, 1, confirm=True)  # not a factor object


def _wait_controlword(drive, word, timeout=1.0):
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if drive.controlwords and drive.controlwords[-1] == word:
            return True
        time.sleep(0.01)
    return False


@pytest.mark.parametrize("status", [0x0221, 0x0223])  # ready_to_switch_on, switched_on
def test_halt_never_enables_a_drive_that_is_not_operating(cia, status):
    controller, motor, drive, c = cia
    drive.od[(0x6041, 0)] = status
    c.halt()
    assert c.state() != "operation_enabled"
    assert 0x10F not in drive.controlwords  # 0x0F would be "switch on + enable operation" (§17.1.4.1)


def test_halt_in_operation_enabled_sets_the_halt_bit_and_close_disables(cia):
    controller, motor, drive, c = cia
    motor._write_blocked = False
    drive.od[(0x6041, 0)] = 0x0227  # enabled by someone else
    c.halt()
    assert drive.controlwords[-1] == 0x10F
    controller.close()
    assert drive.controlwords[-1] == 0x00


def test_enable_from_quick_stop_active_uses_disable_voltage_first(cia):
    controller, motor, drive, c = cia
    drive.od[(0x6041, 0)] = 0x0207  # quick_stop_active: Shutdown is not a legal command here (§17.1.4.1)
    c.enable_operation(confirm=True)
    assert drive.controlwords == [0x00, 0x06, 0x07, 0x0F]
    assert c.state() == "operation_enabled"


def test_stop_still_goes_out_after_an_rx_failure(cia):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    controller.session.failure = OSError("rx dead")  # SDO exchanges are refused from now on
    c.disable_voltage()
    assert _wait_controlword(drive, 0x00)


def test_no_sdo_write_after_close_started(cia):
    controller, motor, drive, c = cia
    controller.session.stop_control()
    with pytest.raises(SessionClosedError):
        c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)


def test_set_points_refused_after_a_stop_until_enable_operation(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    c.halt()  # drive stays in operation_enabled
    with pytest.raises(SafetyError, match="stop"):
        c.set_velocity(10, confirm=True)
    c.enable_operation(confirm=True)
    c.set_velocity(10, confirm=True)


def test_move_to_does_not_undo_a_stop_sent_while_waiting_for_the_ack(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    c.enable_operation(confirm=True)
    real = c.statusword
    halted = []

    def statusword():
        if drive.controlwords[-1] & 0x10 and not halted:  # inside the set-point acknowledge wait
            halted.append(1)
            c.statusword = real
            c.halt()  # another thread's stop, simulated
            c.statusword = statusword
            return 0
        return real() if not halted else 0  # the drive never acknowledges the set-point

    c.statusword = statusword
    with pytest.raises(StaleStateError):
        c.move_to(1000, timeout=0.1, confirm=True)
    assert drive.controlwords[-1] == 0x10F


def test_set_point_marks_an_externally_enabled_drive_for_close(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    drive.od[(0x6041, 0)] = 0x0227
    c.set_velocity(5, confirm=True)
    assert c.enabled
    controller.close()
    assert drive.controlwords[-1] == 0x00


def test_stop_landing_between_the_check_and_the_download_is_sent_again_after_the_write(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    c.enable_operation(confirm=True)
    real = motor._download
    fired = []

    def download(index, sub, value, what, size=2):
        if index == 0x6040 and not fired:
            fired.append(1)
            c.quick_stop()  # another thread's stop lands after _write's check, before its frame
        real(index, sub, value, what, size=size)

    motor._download = download
    with pytest.raises(SafetyError, match="stop"):
        c.move_to(1000, confirm=True)
    assert drive.controlwords[-1] == 0x02  # the stop was not left undone by the controlword that followed it


def test_halt_falls_back_to_quick_stop_when_the_state_cannot_be_read(cia):
    controller, motor, drive, c = cia

    def broken():
        raise StaleStateError("no reply")

    c.state = broken
    c.halt()
    assert drive.controlwords[-1] == 0x02 and c.enabled  # unknown state: close() must disable voltage


def test_quick_stop_marks_the_drive_for_close(cia):
    controller, motor, drive, c = cia
    assert not c.enabled
    c.quick_stop()
    assert c.enabled
    controller.close()
    assert drive.controlwords[-1] == 0x00


def test_resend_never_uses_a_stop_word_from_before_the_last_enable(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    c.enable_operation(confirm=True)
    c.halt()  # _last_stop = 0x10F
    c.enable_operation(confirm=True)
    sent = len(drive.controlwords)
    real = motor._download
    fired = []

    def download(index, sub, value, what, size=2):
        if index == 0x6040 and not fired:
            fired.append(1)
            c._stopped = True  # a new stop is mid-flight (e.g. halt() still reading the state)
        real(index, sub, value, what, size=size)

    motor._download = download
    with pytest.raises(SafetyError, match="stop"):
        c.move_to(1000, confirm=True)
    assert 0x10F not in drive.controlwords[sent:]  # the new stop's own frame follows; the old one is stale


def test_close_marks_the_stop_so_a_racing_write_is_followed_by_disable_voltage(cia):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    controller.close()
    assert c._stopped and drive.controlwords[-1] == 0x00


def test_a_stop_during_enable_operation_is_not_undone_by_the_walk(cia):
    controller, motor, drive, c = cia
    real = motor._download
    fired = []

    def download(index, sub, value, what, size=2):
        if index == 0x6040 and not fired:
            fired.append(1)
            c.quick_stop()  # lands right after enable_operation cleared its flags
        real(index, sub, value, what, size=size)

    motor._download = download
    with pytest.raises((SafetyError, StaleStateError)):
        c.enable_operation(confirm=True, timeout=0.2)
    assert 0x0F not in drive.controlwords and drive.controlwords[-1] == 0x02


def test_halt_never_follows_a_stronger_stop(cia):
    controller, motor, drive, c = cia
    c.quick_stop()
    drive.od[(0x6041, 0)] = 0x0227  # reads as operating again
    c.halt()
    assert 0x10F not in drive.controlwords  # halt word re-enables from quick stop (transition 16)


def test_velocity_needs_a_limit_and_respects_it(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.prepare()
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    with pytest.raises(SafetyError, match="set_velocity_limit"):
        c.set_velocity(10, confirm=True)
    for bad in (0, -5, 1.5, True):
        with pytest.raises(ConfigError):
            c.set_velocity_limit(bad)
    c.set_velocity_limit(100)
    with pytest.raises(SafetyError, match="exceeds"):
        c.set_velocity(-101, confirm=True)
    with pytest.raises(SafetyError, match="exceeds"):
        c.set_profile(velocity=101, confirm=True)
    c.set_velocity(-100, confirm=True)
    assert c.read_object(0x60FF) == -100


def test_torque_capped_at_peak_over_rated_current(cia):
    controller, motor, drive, c = cia
    limit = c.torque_limit()
    assert limit == int(motor.model.peak_current_a / motor.model.rated_current_a * 1000)
    c.set_mode(cia402.PROFILE_TORQUE, confirm=True)
    c.enable_operation(confirm=True)
    with pytest.raises(SafetyError, match="peak current cap"):
        c.set_torque(limit + 1, confirm=True)
    c.set_torque(-limit, confirm=True)


def test_shutdown_and_disable_operation_are_ungated_stops(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    motor._write_blocked = True  # an earlier unknown write result blocks gated writes
    c.disable_operation()
    assert drive.controlwords[-1] == 0x07
    c.shutdown()
    assert drive.controlwords[-1] == 0x06 and c._stopped  # motion stays refused until enable_operation


def test_write_factor_refused_while_operating(cia):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    with pytest.raises(SafetyError, match="disable voltage first"):
        c.write_factor(0x6091, 1, 2, confirm=True)


def test_mode_write_or_configure_clears_prepared(cia):
    controller, motor, drive, c = cia
    motor.write_raw("01-11", 5, "ram")
    assert not c.prepared
    with pytest.raises(SafetyError, match="prepare"):
        c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.prepare()
    motor.configure(confirm=True)
    assert not c.prepared


def test_shutdown_from_a_lower_state_sends_nothing(cia):
    controller, motor, drive, c = cia
    before = list(drive.controlwords)
    c.shutdown()  # switch_on_disabled: 0x06 would advance to ready_to_switch_on
    c.disable_operation()
    assert drive.controlwords == before and c.state() == "switch_on_disabled"
