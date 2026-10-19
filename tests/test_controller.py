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
        with pytest.raises(ConfigError, match="CANopen range"):
            controller.add_motor(0x80, "PJI106")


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


def test_nmt_forgets_drive_state_even_when_the_send_fails(rig):
    from dexmart.errors import TransportError

    controller, motor, drive = rig
    motor.prepare()
    assert motor.limits is not None

    def failing_send(frame):
        raise TransportError("CAN send failed")

    controller._session.send = failing_send
    with pytest.raises(TransportError):
        controller.nmt_pre_operational(6, confirm=True)
    assert motor.limits is None  # the frame may have reached the bus


def test_stop_control_refuses_sdo_downloads_but_not_reads(rig):
    from dexmart.errors import SessionClosedError

    controller, motor, drive = rig
    controller._session.stop_control()
    with pytest.raises(SessionClosedError, match="closing"):
        motor.write_raw("09-17", 1, "ram")
    assert motor.read_raw("09-17", "ram") == 0


def test_gated_download_cannot_follow_the_close_fd(rig):
    controller, motor, drive = rig
    motor.write_raw("09-17", 0, "ram")  # identity and catalog loaded
    real = motor._check_mask

    def racing(*args):
        controller.session.stop_control()  # close() starts between the gate check and the download
        motor.disable()
        return real(*args)

    motor._check_mask = racing
    with pytest.raises(SessionClosedError):
        motor.write_raw("09-17", 1, "ram")
    assert drive.ram[(9, 17)] == 0


def test_nmt_sends_multidrive_free_first(rig):
    controller, motor, drive = rig
    md = motor.multidrive()
    md.rpdo, md.prepared, md.motion_sent = 1, True, True
    controller.nmt_pre_operational(6, confirm=True)
    free, nmt = controller.transport.sent[-2:]
    assert (free.can_id, free.data[0], nmt.can_id) == (0x206, 5, 0x000)


def test_close_sends_every_fd_before_the_stop_actions():
    d6, d7 = MockDrive(6), MockDrive(7)
    controller = Controller.mock(d6, d7, sdo_timeout=0.2)
    m6, m7 = controller.add_motor(6, "PJI106"), controller.add_motor(7, "PJI106")
    m6.enable_attempted = m7.enable_attempted = True
    seen = []
    m6._register_stop(lambda: seen.append(mit.EXIT_MOTOR_MODE in d7.mit_frames))  # e.g. a slow SDO stop
    controller.close()
    assert seen == [True]


def test_close_sends_free_before_a_cia402_sdo_stop():
    d6, d7 = MockDrive(6), MockDrive(7)
    controller = Controller.mock(d6, d7, sdo_timeout=0.2)
    m6, m7 = controller.add_motor(6, "PJI106"), controller.add_motor(7, "PJI106")
    m6.cia402().enabled = True
    md = m7.multidrive()
    md.rpdo, md.prepared, md.motion_sent = 1, True, True
    m7._register_stop(md._stop_on_close)  # what prepare() registers
    controller.close()
    sent = controller.transport.sent
    free = next(i for i, f in enumerate(sent) if f.can_id == 0x207 and f.data[0] == 5)
    dv = next(i for i, f in enumerate(sent) if f.can_id == 0x606 and f.data[1:3] == b"\x40\x60")
    assert free < dv


def test_nmt_stop_disables_cia402_voltage_first(rig):
    controller, motor, drive = rig
    motor.cia402().enabled = True
    controller.nmt_stop(6, confirm=True)
    *_, dv, nmt = controller.transport.sent
    assert dv.data[1:3] == b"\x40\x60" and dv.data[4] == 0 and nmt.data == bytes([0x02, 6])


def test_close_reaches_every_motor_after_a_non_dexmart_error():
    d6, d7 = MockDrive(6), MockDrive(7)
    controller = Controller.mock(d6, d7, sdo_timeout=0.2)
    for node in (6, 7):
        controller.add_motor(node, "PJI106").enable_attempted = True
    real = controller.transport.send

    def send(frame):
        if frame.can_id == 6:
            raise RuntimeError("driver bug")
        real(frame)

    controller.transport.send = send
    controller.close()
    assert d7.mit_frames == [mit.EXIT_MOTOR_MODE]


def test_params_error_closes_the_transport(monkeypatch):
    from dexmart import controller as controller_module
    from dexmart.transport.mock import MockTransport

    def broken():
        raise ValueError("bad params.json")

    monkeypatch.setattr(controller_module, "load_params", broken)
    transport = MockTransport()
    with pytest.raises(ValueError):
        Controller(transport)
    assert transport.closed


def test_probe_node_counts_abort_as_alive(rig):
    controller, _, drive = rig
    assert controller.probe_node(6) is True
    del drive.od[(0x1001, 0)]
    assert controller.probe_node(6) is True
    assert controller.probe_node(9) is False
    assert 9 not in controller.motors
