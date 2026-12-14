import contextlib
import sys
import threading
import time

import pytest

from dexmart import cia402
from dexmart.errors import ConfigError, SafetyError, SdoTimeoutError, SessionClosedError, StaleStateError
from dexmart.session import SDO_TIMEOUTS_A_STOP_KEEPS_OTHERS_WAITING, SECONDS_A_TRANSFER_WAITS_FOR_STOPS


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


def _downloads(controller, motor) -> int:
    return sum(1 for f in controller.transport.sent if f.can_id == 0x600 + motor.node and f.data[0] >> 5 == 1)


@pytest.mark.parametrize(
    "after, state",
    [
        ("mode read", "switch_on_disabled"),
        ("ready_to_switch_on", "ready_to_switch_on"),
        ("switched_on", "switched_on"),
    ],
)
def test_enable_operation_writes_nothing_once_stop_says_so(cia, monkeypatch, after, state):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    sent_at_stop: list[int] = []
    real_mode, real_wait = c.mode_display, c._wait_state

    def mode_display():
        value = real_mode()
        if after == "mode read" and not sent_at_stop:
            sent_at_stop.append(_downloads(controller, motor))
        return value

    def wait_state(wanted, timeout):
        real_wait(wanted, timeout)
        if wanted == after:
            sent_at_stop.append(_downloads(controller, motor))

    monkeypatch.setattr(c, "mode_display", mode_display)
    monkeypatch.setattr(c, "_wait_state", wait_state)
    with pytest.raises(SafetyError, match="stopped before"):
        c.enable_operation(confirm=True, stop=lambda: bool(sent_at_stop))
    assert _downloads(controller, motor) == sent_at_stop[0] and c.state() == state
    assert c.enabled is (after != "mode read")
    with pytest.raises(SafetyError, match="stop"):
        c.switch_on(confirm=True, stop=lambda: True)
    assert _downloads(controller, motor) == sent_at_stop[0]


@pytest.mark.parametrize("setter", ["set_mode", "set_velocity", "set_position", "fault_reset"])
def test_a_cia402_setter_writes_nothing_once_stop_says_so_after_its_reads(cia, monkeypatch, setter):
    controller, motor, drive, c = cia
    mode = {"set_velocity": cia402.PROFILE_VELOCITY, "set_position": cia402.CSP}.get(setter)
    if mode is not None:
        c.set_mode(mode, confirm=True)
        c.enable_operation(confirm=True)
    value = {"set_mode": cia402.PROFILE_VELOCITY, "set_velocity": 100, "set_position": c.csp_target}
    before, reads = _downloads(controller, motor), []
    real = c.read_object
    monkeypatch.setattr(c, "read_object", lambda *a: reads.append(a) or real(*a))
    with pytest.raises(SafetyError, match="stopped before"):
        if setter == "fault_reset":
            c.fault_reset(stop=lambda: True)
        else:
            getattr(c, setter)(value[setter], confirm=True, stop=lambda: bool(reads))
    assert _downloads(controller, motor) == before and (reads or setter == "fault_reset")


_STOPS_FROM_ANOTHER_THREAD = {
    "disable voltage": lambda motor, c: c.disable_voltage(),
    "quick stop": lambda motor, c: c.quick_stop(),
    "the stop actions, CiA 402 off": lambda motor, c: motor.run_stop_actions(),
    "FD": lambda motor, c: motor.disable(),
}


@pytest.mark.parametrize("stop", sorted(_STOPS_FROM_ANOTHER_THREAD))
def test_a_stop_while_enable_operation_reads_the_mode_ends_the_walk_before_its_first_word(cia, stop):
    controller, motor, drive, c = cia
    real = c.mode_display

    def mode_display():
        mode = real()
        c.mode_display = real
        _STOPS_FROM_ANOTHER_THREAD[stop](motor, c)
        return mode

    c.mode_display = mode_display
    with pytest.raises(SafetyError, match="stop"):
        c.enable_operation(confirm=True)
    assert not {0x06, 0x07, 0x0F} & set(drive.controlwords) and c.state() == "switch_on_disabled"


def test_a_stop_that_sends_no_cia402_word_between_two_steps_ends_the_walk(cia):
    controller, motor, drive, c = cia
    real = c._wait_state

    def wait_state(wanted, timeout):
        real(wanted, timeout)
        if wanted == "ready_to_switch_on":
            motor.disable()

    c._wait_state = wait_state
    with pytest.raises(SafetyError, match="stop"):
        c.enable_operation(confirm=True)
    assert drive.controlwords == [0x06]


def test_an_enable_operation_refused_by_its_callers_stop_sends_nothing_and_keeps_the_stop_before_it(cia):
    controller, motor, drive, c = cia
    c.quick_stop()
    with pytest.raises(SafetyError, match="stop"):
        c.enable_operation(confirm=True, stop=lambda: True)
    assert drive.controlwords == [0x02] and c.stopped


def test_a_callers_stop_that_turns_true_once_enable_operation_began_keeps_its_first_word_off_the_bus(cia):
    controller, motor, drive, c = cia
    asked: list[int] = []

    def stop() -> bool:
        asked.append(1)
        return len(asked) > 1

    with pytest.raises(SafetyError, match="stop"):
        c.enable_operation(confirm=True, stop=stop)
    assert drive.controlwords == [] and c.state() == "switch_on_disabled"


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
    c.disable_voltage()
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    c.set_velocity(-100, confirm=True)
    assert c.velocity() == -100
    c.disable_voltage()
    c.set_mode(cia402.PROFILE_TORQUE, confirm=True)
    c.enable_operation(confirm=True)
    c.set_torque(-50, confirm=True)
    assert c.read_object(0x6071) == -50


def test_cyclic_modes_use_the_same_caps(cia, monkeypatch):
    controller, motor, drive, c = cia
    c.set_mode(cia402.CSV, confirm=True)
    c.enable_operation(confirm=True)
    with pytest.raises(SafetyError, match="exceeds"):
        c.set_velocity(1001, confirm=True)
    c.set_velocity(-200, confirm=True)
    assert c.velocity() == -200
    with pytest.raises(SafetyError, match="mode"):
        c.set_torque(10, confirm=True)
    c.disable_voltage()
    c.set_mode(cia402.CST, confirm=True)
    c.enable_operation(confirm=True)
    c.set_torque(20, confirm=True)
    assert c.read_object(0x6071) == 20
    c.disable_voltage()


def test_csp_steps_at_most_one_period_of_the_velocity_cap(cia, monkeypatch):
    controller, motor, drive, c = cia
    now = [128.0]
    monkeypatch.setattr(cia402.time, "monotonic", lambda: now[0])
    drive.od[(0x6064, 0)] = 5000
    c.set_mode(cia402.CSP, confirm=True)
    with pytest.raises(SafetyError, match="operation_enabled"):
        c.set_position(5000, confirm=True)
    c.enable_operation(confirm=True)
    assert c.read_object(0x607A) == 5000
    now[0] += 1.0  # a pause does not allow a bigger step: 1000 inc/s x 10 ms = 10 inc
    with pytest.raises(SafetyError, match="more than 10"):
        c.set_position(5011, confirm=True)
    c.set_position(5010, confirm=True)
    now[0] += 2**-7  # under one period: 7.8 inc
    with pytest.raises(SafetyError, match="more than 8"):
        c.set_position(5018, confirm=True)
    c.set_position(5003, confirm=True)
    assert c.position() == 5003
    c.disable_voltage()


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
        c.set_profile(acceleration=10, confirm=True)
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

    def download(index, sub, value, what, size=2, **kwargs):
        if index == 0x6040 and not fired:
            fired.append(1)
            c.quick_stop()  # another thread's stop lands after _write's check, before its frame
        real(index, sub, value, what, size=size, **kwargs)

    motor._download = download
    with pytest.raises(SafetyError, match="stop"):
        c.move_to(1000, confirm=True)
    assert drive.controlwords[-1] == 0x02  # the stop was not left undone by the controlword that followed it


def test_a_stop_landing_while_switch_on_goes_out_ends_with_disable_voltage(cia):
    controller, motor, drive, c = cia
    real = motor._download
    fired = []

    def download(index, sub, value, what, size=2, **kwargs):
        if index == 0x6040 and value == cia402.SWITCH_ON and not fired:
            fired.append(1)
            controller.run_stops([motor])
        real(index, sub, value, what, size=size, **kwargs)

    motor._download = download
    with pytest.raises(SafetyError, match="stop"):
        c.switch_on(confirm=True)
    assert cia402.SWITCH_ON not in drive.controlwords
    assert fired and drive.controlwords[-1] == 0x00 and not c.enabled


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

    def download(index, sub, value, what, size=2, **kwargs):
        if index == 0x6040 and not fired:
            fired.append(1)
            c._stopped = True  # a new stop is mid-flight (e.g. halt() still reading the state)
        real(index, sub, value, what, size=size, **kwargs)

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

    def download(index, sub, value, what, size=2, **kwargs):
        if index == 0x6040 and not fired:
            fired.append(1)
            c.quick_stop()  # lands right after enable_operation cleared its flags
        real(index, sub, value, what, size=size, **kwargs)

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
    assert drive.controlwords == [0x02, 0x02]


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


def _enabled_without_a_cap(rig, mode):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.prepare()
    c.set_mode(mode, confirm=True)
    c.enable_operation(confirm=True)
    return drive, c


def test_without_a_caller_cap_velocity_is_capped_at_the_drives_607fh_read_each_time(rig):
    drive, c = _enabled_without_a_cap(rig, cia402.PROFILE_VELOCITY)
    drive.od[(0x607F, 0)] = 500
    c.set_velocity(-500, confirm=True)
    with pytest.raises(SafetyError, match="607Fh = 500"):
        c.set_velocity(501, confirm=True)
    drive.od[(0x607F, 0)] = 200
    with pytest.raises(SafetyError, match="607Fh = 200"):
        c.set_velocity(201, confirm=True)
    assert c.read_object(0x60FF) == -500
    c.set_velocity_limit(1000)
    c.set_velocity(900, confirm=True)
    c.disable_voltage()


def test_without_a_caller_cap_a_607fh_of_0_or_an_abort_refuses_velocity(rig):
    drive, c = _enabled_without_a_cap(rig, cia402.PROFILE_VELOCITY)
    drive.od[(0x607F, 0)] = 0
    with pytest.raises(SafetyError, match="no velocity cap"):
        c.set_velocity(1, confirm=True)
    del drive.od[(0x607F, 0)]
    with pytest.raises(SafetyError, match="no velocity cap"):
        c.set_velocity(1, confirm=True)
    assert drive.od[(0x60FF, 0)] == 0
    c.disable_voltage()


@pytest.mark.parametrize(
    "mode, target, move",
    [
        (cia402.PROFILE_VELOCITY, 0x60FF, lambda c: c.set_velocity(400, confirm=True)),
        (cia402.CSP, 0x607A, lambda c: c.set_position(c.csp_target + 4, confirm=True)),
    ],
)
def test_a_607fh_write_cannot_land_between_the_cap_check_and_the_target(rig, monkeypatch, mode, target, move):
    """Codex 2026-12-04: the cap was read before _op_lock, so a lower 607Fh written in that gap let the target
    go out against the old cap."""
    import threading
    import time

    controller, _motor, _drive = rig
    drive, c = _enabled_without_a_cap(rig, mode)
    drive.od[(0x607F, 0)] = 500
    lower = threading.Thread(target=c._write, args=(0x607F, 0, 100, "607Fh = 100"))
    read = c.read_object

    def racing(index, sub=0):
        value = read(index, sub)
        if index == 0x607F and lower.ident is None:
            lower.start()
            lower.join(0.2)
        return value

    monkeypatch.setattr(c, "read_object", racing)
    start = len(controller.transport.sent)
    time.sleep(0.02)
    move(c)
    lower.join()
    downloads = [
        f.data[1] | f.data[2] << 8
        for f in controller.transport.sent[start:]
        if f.can_id == 0x606 and f.data[0] >> 5 == 1
    ]
    assert downloads == [target, 0x607F]
    c.disable_voltage()


def test_a_pp_move_without_a_caller_cap_needs_6081h_within_607fh(rig):
    drive, c = _enabled_without_a_cap(rig, cia402.PROFILE_POSITION)
    drive.od[(0x607F, 0)] = 1000
    drive.od[(0x6081, 0)] = 1001
    with pytest.raises(SafetyError, match="6081h:00h = 1001 exceeds the drive's 607Fh = 1000"):
        c.move_to(10, confirm=True)
    c.disable_voltage()


@pytest.mark.parametrize("mode", [cia402.PROFILE_TORQUE, cia402.CST, cia402.BASIC_JOINT])
def test_torque_is_capped_at_the_drives_own_6072h(cia, mode):
    controller, motor, drive, c = cia
    drive.od[(0x6072, 0)] = 800
    c.set_mode(mode, confirm=True)
    c.enable_operation(confirm=True)
    assert c.torque_limit() == 800
    with pytest.raises(SafetyError, match="6072h"):
        c.set_torque(801, confirm=True)
    c.set_torque(-800, confirm=True)
    drive.od[(0x6072, 0)] = 300
    with pytest.raises(SafetyError, match="6072h"):
        c.set_torque(301, confirm=True)
    assert c.read_object(0x6071) == -800
    c.disable_voltage()


def test_torque_is_refused_when_6072h_is_0_or_unreadable(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_TORQUE, confirm=True)
    c.enable_operation(confirm=True)
    drive.od[(0x6072, 0)] = 0
    assert c.torque_limit() is None
    with pytest.raises(SafetyError, match="no torque cap"):
        c.set_torque(1, confirm=True)
    del drive.od[(0x6072, 0)]
    assert c.torque_limit() is None
    with pytest.raises(SafetyError, match="no torque cap"):
        c.set_torque(1, confirm=True)
    assert drive.od[(0x6071, 0)] == 0
    c.disable_voltage()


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
    with pytest.raises(SafetyError, match="not applied"):
        c.prepare()  # RAM 01-11 written but not applied yet (C2)
    motor.configure(confirm=True)
    c.prepare()
    motor.configure(confirm=True)
    assert not c.prepared


def test_shutdown_from_a_lower_state_sends_disable_voltage(cia):
    controller, motor, drive, c = cia
    c.shutdown()  # switch_on_disabled: 0x06 would advance to ready_to_switch_on
    c.disable_operation()
    assert drive.controlwords[-2:] == [cia402.DISABLE_VOLTAGE] * 2 and c.state() == "switch_on_disabled"


def test_stop_down_reading_a_stale_lower_state_after_an_enable_still_stops(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    real = c._control

    def control(word, what, *, motion=False, stop=None, generation):
        real(word, what, motion=motion, stop=stop, generation=generation)
        if word == cia402.ENABLE_OPERATION:  # after the write and its resend check: another thread's stop
            c.state = lambda: "switched_on"  # 6041h has not caught up with the 0x0F
            c.disable_operation()
            del c.state

    c._control = control
    with pytest.raises(StaleStateError):  # the stop wins: operation enabled is never reached
        c.enable_operation(confirm=True, timeout=0.2)
    assert drive.controlwords[-1] == cia402.DISABLE_VOLTAGE and c.state() != "operation_enabled"


def test_a_stop_racing_enable_operation_still_refuses_motion(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    real = c.state

    def state():  # enable_operation() clears its stop record while halt() reads the state (R2)
        with c._stop_lock:
            c._stopped, c._last_stop, c._strong_stop = False, None, False
        return real()

    c.state = state
    c.halt()
    c.state = real
    assert drive.controlwords[-1] == 0x10F
    with pytest.raises(SafetyError, match="stop"):
        c.set_velocity(10, confirm=True)


def test_close_disables_voltage_after_a_stop_without_prepare(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.quick_stop()
    controller.close()
    assert drive.controlwords[-1] == 0x00


def test_switch_on_needs_confirm_and_marks_the_drive_for_close(cia):
    controller, motor, drive, c = cia
    drive.od[(0x6041, 0)] = 0x0221  # ready_to_switch_on
    with pytest.raises(SafetyError, match="confirm"):
        c.switch_on()
    c.switch_on(confirm=True)
    assert c.enabled and c.state() == "switched_on"
    controller.close()
    assert drive.controlwords[-1] == 0x00


def test_stop_down_with_unreadable_state_disables_voltage(cia):
    controller, motor, drive, c = cia

    def broken():
        raise StaleStateError("no reply")

    c.state = broken
    c.disable_operation()  # 0x07 could be transition 3 from ready_to_switch_on
    assert drive.controlwords[-1] == 0x00


def test_move_to_and_homing_check_the_drive_speed_against_the_limit(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    c.enable_operation(confirm=True)
    drive.od[(0x6081, 0)] = 1001  # profile velocity above the 1000 cap
    with pytest.raises(SafetyError, match="6081h"):
        c.move_to(10, confirm=True)
    c.disable_voltage()
    c.set_mode(cia402.HOMING, confirm=True)
    c.enable_operation(confirm=True)
    drive.od[(0x6099, 2)] = 1001
    with pytest.raises(SafetyError, match="6099h:02h"):
        c.start_homing(confirm=True)
    assert 0x1F not in drive.controlwords  # homing start never sent


def test_enable_zeroes_an_old_target_and_set_mode_refuses_while_operating(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    drive.od[(0x60FF, 0)] = 500  # left over from an earlier session
    c.enable_operation(confirm=True)
    assert c.read_object(0x60FF) == 0
    with pytest.raises(SafetyError, match="enabled"):
        c.set_mode(cia402.PROFILE_TORQUE, confirm=True)


def test_set_mode_is_refused_only_while_operation_is_enabled(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    with pytest.raises(SafetyError, match="operation is enabled"):
        c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    c.disable_operation()
    assert c.state() == "switched_on"
    c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    assert c.read_object(0x6060) == cia402.PROFILE_POSITION
    c.disable_voltage()


@pytest.mark.parametrize("mode", sorted(cia402.TORQUE_MODES))
def test_enable_operation_without_allow_torque_reads_6060h_when_6061h_lags(cia, mode):
    controller, motor, drive, c = cia
    drive.od[(0x6060, 0)] = mode & 0xFF
    drive.od[(0x6061, 0)] = cia402.PROFILE_POSITION
    words = list(drive.controlwords)
    with pytest.raises(SafetyError, match="allow_torque"):
        c.enable_operation(confirm=True, allow_torque=False)
    assert drive.controlwords == words and not c.enabled


def test_enable_operation_without_allow_torque_checks_the_mode_again_before_the_enable_word(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    real = motor._download

    def download(index, sub, value, what, size=2, **kwargs):
        real(index, sub, value, what, size=size, **kwargs)
        if index == 0x6040 and value == cia402.SWITCH_ON:
            drive.od[(0x6060, 0)] = cia402.PROFILE_TORQUE

    motor._download = download
    with pytest.raises(SafetyError, match="allow_torque"):
        c.enable_operation(confirm=True, allow_torque=False)
    assert cia402.ENABLE_OPERATION not in drive.controlwords and c.enabled
    c.disable_voltage()
    assert not c.enabled


@pytest.mark.parametrize("mode", sorted(cia402.TORQUE_MODES))
def test_enable_operation_without_allow_torque_leaves_a_torque_mode_drive_as_it_was(cia, mode):
    controller, motor, drive, c = cia
    c.set_mode(mode, confirm=True)
    words = list(drive.controlwords)
    with pytest.raises(SafetyError, match="allow_torque"):
        c.enable_operation(confirm=True, allow_torque=False)
    assert drive.controlwords == words and not c.enabled and c.state() == "switch_on_disabled"


def test_enable_operation_without_allow_torque_enables_a_position_mode(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_POSITION, confirm=True)
    c.enable_operation(confirm=True, allow_torque=False)
    assert c.state() == "operation_enabled"


def test_stop_down_in_a_lower_state_still_stops_a_racing_enable(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    real, fired = motor._download, []

    def hooked(index, sub, value, what, size=2, **kwargs):
        if index == 0x6040 and value == 0x0F and not fired:
            fired.append(1)
            c.disable_operation()  # another thread's stop reads switched_on: nothing to send yet
        return real(index, sub, value, what, size=size, **kwargs)

    motor._download = hooked
    with pytest.raises(SafetyError, match="stop"):
        c.enable_operation(confirm=True)
    assert 0x0F not in drive.controlwords
    assert drive.controlwords[-1] == cia402.DISABLE_VOLTAGE and c.state() == "switch_on_disabled"


def test_cyclic_modes_clear_old_targets_before_enable(cia):
    controller, motor, drive, c = cia
    c.set_mode(9, confirm=True)  # CSV
    drive.od[(0x60FF, 0)] = 500
    c.enable_operation(confirm=True)
    assert c.read_object(0x60FF) == 0
    c.disable_voltage()
    c.set_mode(8, confirm=True)  # CSP
    drive.od[(0x607A, 0)] = 123456
    c.enable_operation(confirm=True)
    assert c.read_object(0x607A) == c.position()
    c.disable_voltage()
    c.set_mode(10, confirm=True)  # CST
    drive.od[(0x6071, 0)] = 300
    c.enable_operation(confirm=True)
    assert c.read_object(0x6071) == 0


def test_shutdown_and_disable_operation_leave_quick_stop_active(cia):
    controller, motor, drive, c = cia
    c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
    for stop in (c.shutdown, c.disable_operation):
        c.enable_operation(confirm=True)
        c.quick_stop()
        assert c.state() == "quick_stop_active"
        stop()  # 0x06/0x07 have no transition from quick stop active
        assert drive.controlwords[-1] == cia402.DISABLE_VOLTAGE and c.state() == "switch_on_disabled"


def test_basic_joint_control_sends_torque_only_with_zero_gains(cia):
    """Bench 2026-11-12 (PJI106): 6071h produces torque only with 6060h = -1; Ks = 300 oscillated."""
    controller, motor, drive, c = cia
    limit = c.torque_limit()
    c.set_mode(cia402.BASIC_JOINT, confirm=True)
    drive.ram[(7, 22)] = 30
    sent = len(drive.controlwords)
    with pytest.raises(SafetyError, match="07-22"):
        c.enable_operation(confirm=True)
    assert len(drive.controlwords) == sent and not c.enabled  # refused before any controlword
    drive.ram[(7, 22)] = 0
    for index in (0x6071, 0x60B2, 0x60FF):
        drive.od[(index, 0)] = 77  # an old term must not act the moment operation is enabled
    drive.od[(0x6064, 0)] = 1234
    c.enable_operation(confirm=True)
    assert [drive.od[(i, 0)] for i in (0x6071, 0x60B2, 0x60FF, 0x607A)] == [0, 0, 0, 1234]
    with pytest.raises(SafetyError, match="6072h"):
        c.set_torque(limit + 1, confirm=True)
    c.set_torque(-150, confirm=True)
    assert c.read_object(0x6071) == -150
    c.disable_voltage()


def test_basic_joint_gains_are_refused_while_enabled_and_zero_torque_passes_a_stop(cia):
    """Reviewer 2026-11-12: the Kp = Ks = 0 check ran only at enable; a stop left 6071h where it was."""
    controller, motor, drive, c = cia
    controller.access_level = 3  # 07-21 / 07-22 are engineer-level
    for key in ((7, 21), (7, 22)):
        drive.max[key] = 1000
    c.set_mode(cia402.BASIC_JOINT, confirm=True)
    c.enable_operation(confirm=True)
    for pid in ("07-21", "07-22"):
        with pytest.raises(SafetyError, match="Basic Joint Control gain"):
            motor.write_raw(pid, 30, "ram")
        assert motor.write_raw(pid, 0, "ram") == 0
    with pytest.raises(SafetyError, match="CiA 402 control is in force"):
        motor.write_raw("03-05", 900, "max", confirm=True, expected=drive.max[(3, 5)])
    c.set_torque(50, confirm=True)
    c.halt()
    with pytest.raises(SafetyError, match="stop"):
        c.set_torque(0, confirm=True)
    c.zero_torque()
    assert drive.od[(0x6071, 0)] == 0
    c.disable_voltage()
    assert motor.write_raw("07-22", 30, "ram") == 30  # not enabled: the bench step sets gains here
    with pytest.raises(SafetyError, match="07-22"):
        c.enable_operation(confirm=True)
    c.enable_operation(confirm=True, allow_gains=True)
    c.disable_voltage()


def test_basic_joint_gain_write_and_enable_do_not_interleave(cia):
    """Review 2026-11-13: the `enabled` check ran before _op_lock and enable_operation() read the gains without
    it, so a Ks write waiting for the lock landed between that read and the enable word."""
    import threading
    import time

    controller, motor, drive, c = cia
    drive.max[(7, 22)] = 1000
    c.set_mode(cia402.BASIC_JOINT, confirm=True)
    errors = []

    def write():
        try:
            motor.write_raw("07-22", 500, "ram")
        except SafetyError as exc:
            errors.append(exc)

    with motor._op_lock:
        thread = threading.Thread(target=write)
        thread.start()
        time.sleep(0.1)  # the write waits for the lock; `enabled` was still False when it started
        c.enabled = True  # as enable_operation() sets it before its first frame
    thread.join()
    assert errors and drive.ram[(7, 22)] == 0
    c.enabled = False
    real, free = c._require_no_gains, []

    def checked():  # can another thread take _op_lock right after the gain check?
        real()
        got = []
        probe = threading.Thread(
            target=lambda: (
                got.append(motor._op_lock.acquire(timeout=0.05)) or got[0] and motor._op_lock.release()
            )
        )
        probe.start()
        probe.join()
        free.append(got[0])

    c._require_no_gains = checked
    c.enable_operation(confirm=True)
    assert free == [True, False]  # the check before any controlword, then the one held up to the enable word
    c.disable_voltage()


def test_homing_methods_reads_the_drive_list(rig):
    """60E3h, bench 2026-11-16 (PJI106) and 2026-10-19 (PJI78): the same 31 methods."""
    _controller, m, _drive = rig
    assert m.cia402().homing_methods() == [*range(1, 15), *range(17, 31), 33, 34, 37]


def test_a_stop_word_goes_out_between_two_attempts_of_a_read_that_retries(cia):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    controller.session.sdo_timeout = 0.5
    drive.nmt_state = 0x04  # stopped: the mock answers no SDO
    sent = controller.transport.sent
    before = len(sent)

    def read():
        with contextlib.suppress(SdoTimeoutError):
            c.read_object(0x6072)

    def stop_words():
        return [f for f in sent[before:] if f.data[:4] == bytes([0x2B, 0x40, 0x60, 0x00])]

    reader = threading.Thread(target=read)
    reader.start()
    end = time.monotonic() + 2.0
    while len(sent) == before:
        assert time.monotonic() < end, "the read never went out"
        time.sleep(0.005)
    pressed = time.monotonic()
    stopper = threading.Thread(target=c.quick_stop)
    stopper.start()
    while not stop_words() and time.monotonic() - pressed < 3.0:
        time.sleep(0.005)
    waited = time.monotonic() - pressed
    stopper.join(5)
    reader.join(5)
    assert stop_words() and waited < 0.9, f"the stop word left {waited:.2f} s after the press"


@pytest.mark.parametrize(
    "stop, its_requests",
    [
        ("disable_voltage", [0x6040]),
        ("quick_stop", [0x6040]),
        ("halt", [0x6041, 0x6040]),
        ("shutdown", [0x6041, 0x6040]),
        ("disable_operation", [0x6041, 0x6040]),
        ("zero_torque", [0x6071]),
    ],
)
def test_a_cia402_stop_goes_out_whole_right_after_the_exchange_in_flight_while_another_thread_reads_on(
    cia, press_beside, stop, its_requests
):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    requests = press_beside(lambda: motor.read_object(0x6064, 0), getattr(c, stop))
    first = [index for _, _, index in requests[: 1 + len(its_requests)]]
    assert first == [0x6064, *its_requests], [hex(index) for _, _, index in requests[:8]]


def test_a_stop_word_goes_out_right_after_the_probe_in_flight_while_a_search_probes_on(cia, press_beside):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    requests = press_beside(lambda: controller.probe_node(7), c.quick_stop)
    assert requests[:2] == [(7, "read", 0x1001), (6, "write", 0x6040)], requests[:8]


def test_a_stop_word_goes_out_right_after_the_write_in_flight_while_another_thread_writes_on(
    cia, press_beside
):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    requests = press_beside(lambda: motor.write_access_level(3), c.quick_stop)
    assert requests[:2] == [(6, "write", 0x3064), (6, "write", 0x6040)], requests[:8]


def test_a_stop_word_goes_out_when_the_segmented_upload_of_its_node_ends(cia):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    bus_send, segments_asked = controller.transport.send, threading.Event()

    def send_segments_slowly(frame):
        if frame.can_id == 0x606 and frame.data[0] in (0x60, 0x70):
            segments_asked.set()
            time.sleep(0.02)
        bus_send(frame)

    controller.transport.send = send_segments_slowly
    name = []
    upload = threading.Thread(target=lambda: name.append(motor.read_object(0x100A, 0)))
    upload.start()
    assert segments_asked.wait(2), "the upload never asked for a segment"
    pressed = time.monotonic()
    c.quick_stop()
    waited = time.monotonic() - pressed
    upload.join(5)
    two_segments_that_each_wait_for_the_stop = 2 * SECONDS_A_TRANSFER_WAITS_FOR_STOPS
    assert name and waited < two_segments_that_each_wait_for_the_stop, (
        f"the stop word left after {waited:.2f} s"
    )


def _a_stop_that_does_not_end(session):
    inside, over = threading.Event(), threading.Event()

    def hang():
        with session.stops_first():
            inside.set()
            over.wait()

    thread = threading.Thread(target=hang)
    thread.start()
    assert inside.wait(2)

    def end():
        over.set()
        thread.join(5)

    return end


def test_a_stop_does_not_wait_for_another_stop_that_is_under_way(cia):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    end = _a_stop_that_does_not_end(controller.session)
    try:
        pressed = time.monotonic()
        c.halt()
        waited = time.monotonic() - pressed
    finally:
        end()
    assert drive.controlwords[-1] == 0x10F
    assert waited < SECONDS_A_TRANSFER_WAITS_FOR_STOPS / 2, f"halt took {waited:.2f} s"


def _seconds(call) -> float:
    start = time.monotonic()
    call()
    return time.monotonic() - start


def test_a_stop_under_way_holds_each_read_back_a_tenth_of_a_second_and_after_two_sdo_timeouts_not_at_all(cia):
    controller, motor, drive, c = cia
    end = _a_stop_that_does_not_end(controller.session)
    try:
        first = _seconds(lambda: motor.read_object(0x6064, 0))
        second = _seconds(lambda: motor.read_object(0x6064, 0))
        time.sleep(SDO_TIMEOUTS_A_STOP_KEEPS_OTHERS_WAITING * controller.session.sdo_timeout)
        late = _seconds(lambda: motor.read_object(0x6064, 0))
    finally:
        end()
    one_wait = SECONDS_A_TRANSFER_WAITS_FOR_STOPS
    assert 0.8 * one_wait < first < 2 * one_wait and 0.8 * one_wait < second < 2 * one_wait, (first, second)
    assert late < one_wait / 2, (
        f"a read still waited {late:.2f} s for a stop that began over two SDO timeouts ago"
    )


def test_zero_torque_does_not_hold_up_the_write_it_waits_for(cia):
    controller, motor, drive, c = cia
    c.enable_operation(confirm=True)
    zero = threading.Thread(target=c.zero_torque)
    goes_out_from = []

    def zero_torque_starts_to_wait_for_this_write():
        zero.start()
        time.sleep(0.05)
        goes_out_from.append(time.monotonic())
        return False

    motor.write_access_level(3, stop=zero_torque_starts_to_wait_for_this_write)
    waited = time.monotonic() - goes_out_from[0]
    zero.join(5)
    assert not zero.is_alive()
    assert waited < SECONDS_A_TRANSFER_WAITS_FOR_STOPS / 2, f"the write took {waited:.2f} s"


_the_stop_itself_takes_the_lock_back_for_its_retries = pytest.mark.xfail(
    sys.version_info < (3, 13),
    reason="known limit, at 89e1026 too (.audit/stop-priority-advisory/others-pause-*.log): before Python 3.13 "
    "the thread that reads 6041h for the stop takes the SDO lock back for each of its retries, so reads of "
    "another node wait 3 to 4 SDO timeouts",
    strict=False,
)


@pytest.mark.parametrize(
    "stop",
    [
        pytest.param("halt", marks=_the_stop_itself_takes_the_lock_back_for_its_retries),
        pytest.param("shutdown", marks=_the_stop_itself_takes_the_lock_back_for_its_retries),
        "quick_stop",
    ],
)
def test_reads_of_another_node_pause_about_one_sdo_timeout_at_a_time_while_a_stop_gets_no_answer(stop):
    from dexmart import Controller, MockDrive

    sdo_timeout = 0.4
    controller = Controller.mock(MockDrive(6), MockDrive(7), sdo_timeout=sdo_timeout)
    reading = threading.Event()
    reading.set()
    try:
        silent, answering = (controller.add_motor(node, watchdog=None) for node in (6, 7))
        bus_send = controller.transport.send
        controller.transport.send = lambda frame: None if frame.can_id == 0x606 else bus_send(frame)
        read_at = []

        def read_on():
            while reading.is_set():
                answering.read_object(0x6041, 0)
                read_at.append(time.monotonic())

        reader = threading.Thread(target=read_on)
        reader.start()
        time.sleep(0.1)
        pressed = time.monotonic()
        getattr(silent.cia402(), stop)()
        ended = time.monotonic()
        time.sleep(0.1)
        reading.clear()
        reader.join(5)
        during = [at for at in read_at if pressed - 0.05 <= at <= ended + 0.1]
        longest = max(later - earlier for earlier, later in zip(during, during[1:], strict=False))
        assert longest < 1.6 * sdo_timeout, f"reads of node 7 stood still for {longest:.2f} s"
    finally:
        reading.clear()
        controller.close()
