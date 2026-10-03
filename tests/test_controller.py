import pytest

from dexmart import Controller, MockDrive, mit
from dexmart.errors import ConfigError, SessionClosedError


def test_public_api_round_trip(rig):
    controller, motor, drive = rig
    assert controller.motors == {6: motor}
    motor.prepare()
    motor.enable()
    seq = motor.wait_state(1.0).seq  # the mock answers enable with feedback too
    motor.send_mit(pos=0.5, vel=0.0, kp=10.0, kd=1.0, tau=0.0)
    assert abs(motor.wait_state(1.0, after_seq=seq).pos - 0.5) < 0.001


def test_close_disables_motors_that_were_enabled(rig):
    controller, motor, drive = rig
    motor.prepare()
    motor.enable()
    controller.close()
    assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE
    assert controller.transport.closed


def test_close_sends_nothing_for_motors_never_enabled(rig):
    controller, motor, drive = rig
    motor.read_param("07-23", "ram")
    controller.close()
    assert drive.mit_frames == []


def test_close_survives_send_failure_and_is_idempotent(rig):
    controller, motor, _ = rig
    motor.prepare()
    motor.enable()
    controller.transport.fail_send = True
    controller.close()
    controller.close()
    assert controller.transport.closed
    with pytest.raises(SessionClosedError):
        controller.add_motor(7, "PJI78")


def test_user_exception_is_not_masked():
    drive = MockDrive(6)
    with pytest.raises(RuntimeError, match="user"):
        with Controller.mock(drive, sdo_timeout=0.2) as controller:
            controller.transport.fail_send = True
            controller.add_motor(6, "PJI106").enable_attempted = True
            raise RuntimeError("user")
    assert controller.transport.closed


def test_add_motor_errors():
    with Controller.mock() as controller:
        controller.add_motor(6, "PJI106")
        with pytest.raises(ConfigError, match="already"):
            controller.add_motor(6, "PJI106")
        with pytest.raises(ConfigError, match="unknown model"):
            controller.add_motor(7, "PJI999")
        with pytest.raises(ConfigError, match="motor_id"):
            controller.add_motor(0x10, "PJI106")


def test_two_motors_share_one_bus():
    with Controller.mock(MockDrive(6), MockDrive(7), sdo_timeout=0.2) as controller:
        a = controller.add_motor(6, "PJI106")
        b = controller.add_motor(7, "PJI78")
        assert a.read_raw("09-19", "eep") == 6
        assert b.read_raw("09-19", "eep") == 7


def test_close_refuses_new_control_frames_once_started(rig):
    controller, motor, drive = rig
    motor.prepare()
    motor.enable()
    refused = []
    original = controller.transport.send

    def send(frame):
        original(frame)
        if frame.data == mit.EXIT_MOTOR_MODE:  # another thread re-enables right after the disable
            try:
                motor.enable()
            except SessionClosedError as exc:
                refused.append(exc)

    controller.transport.send = send
    controller.close()
    assert refused and drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE
