import time

import pytest

from dexmart import Controller, MockDrive, mit
from dexmart.errors import ConfigError, SafetyError, SendTimeoutError, SessionClosedError, TransportError
from dexmart.frame import Frame
from dexmart.transport import WriteTimeoutError
from dexmart.transport.mock import MockTransport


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


def test_nmt_sends_no_frame_once_stop_says_so_after_its_stops(rig):
    controller, motor, drive = rig
    motor.cia402().enabled = True
    sent = controller.transport.sent
    with pytest.raises(SafetyError, match="not sent"):
        controller.nmt(0x81, 6, confirm=True, stop=lambda: sent[-1].data[1:3] == b"\x40\x60")
    assert sent[-1].can_id == 0x606 and not [f for f in sent if f.can_id == 0]


@pytest.mark.parametrize("command", [0x02, 0x80, 0x81, 0x82])
def test_nmt_other_than_start_clears_a_written_net_io_x_first(rig, command):
    """Gemini 66e5827 #1: in Stopped the drive takes no SDO, so a later X = 0 stop would time out."""
    controller, motor, drive = rig
    motor.write_net_io(1, confirm=True)
    controller.nmt(command, 6, confirm=True)
    *_, nmt = controller.transport.sent
    assert nmt.data == bytes([command, 6])
    assert drive.od[(0x3014, 0)] == 0 and not motor.net_io_on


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


def test_probe_nodes_asks_every_node_first_and_names_the_ones_that_answer():
    drives = [MockDrive(3), MockDrive(100), MockDrive(127)]
    del drives[1].od[(0x1001, 0)]  # an abort counts
    bus = MockTransport(drives)
    with Controller(bus, sdo_timeout=0.1) as controller:
        assert controller.probe_nodes(range(1, 128), wait=0.05) == [3, 100, 127]
        assert not controller.motors and not set(controller._session._handlers) & set(range(0x581, 0x600))
        assert controller.probe_node(3)


def test_probe_nodes_raises_a_failed_send_only_when_nobody_answered():
    class Full(MockTransport):
        def send(self, frame):
            if frame.can_id > 0x604:
                raise OSError("No buffer space available")
            super().send(frame)

    with Controller(Full([MockDrive(3)]), sdo_timeout=0.1) as controller:
        assert controller.probe_nodes(range(1, 128), wait=0.05) == [3]
    with Controller(Full([MockDrive(9)]), sdo_timeout=0.1) as controller:
        with pytest.raises(TransportError, match="No buffer space"):
            controller.probe_nodes(range(1, 128), wait=0.05)


def test_probe_nodes_counts_only_sdo_replies_about_1001h():
    """Another device on 580h+n, or a stray SDO frame, is not a node that answered the read."""

    class Foreign(MockTransport):
        JUNK = {
            1: bytes.fromhex("60 01 10 00 00 00 00 00"),  # download response
            2: bytes.fromhex("43 00 10 00 92 01 02 00"),  # upload response about 1000h
            3: bytes.fromhex("80 18 10 00 00 00 02 06"),  # abort about 1018h
            4: bytes.fromhex("43 01 10 01 00 00 00 00"),  # upload response about 1001h sub 1
            5: bytes.fromhex("4f 01"),  # too short to name an object
            6: bytes.fromhex("00 01 10 00 00 00 00 00"),  # upload segment
        }

        def send(self, frame):
            super().send(frame)
            if (junk := self.JUNK.get(frame.can_id - 0x600)) is not None:
                self._rx.put(Frame(0x580 + frame.can_id - 0x600, junk))

    drives = [MockDrive(20), MockDrive(21)]
    del drives[1].od[(0x1001, 0)]  # an abort about 1001h counts
    with Controller(Foreign(drives), sdo_timeout=0.1) as controller:
        assert controller.probe_nodes(range(1, 30), wait=0.05) == [20, 21]


def test_probe_nodes_asks_the_other_nodes_after_a_failed_send():
    class OneFails(MockTransport):
        def send(self, frame):
            if frame.can_id == 0x602:
                raise OSError("No buffer space available")
            super().send(frame)

    with Controller(OneFails([MockDrive(3)]), sdo_timeout=0.1) as controller:
        assert controller.probe_nodes(range(1, 10), wait=0.05) == [3]


def test_probe_nodes_asks_every_node_when_failed_sends_return_at_once():
    """SocketCAN fails a send at once with ENOBUFS while higher-priority traffic holds the bus: only the nodes
    in that jam are missed, the scan goes on to node 100."""

    class Jammed(MockTransport):
        tries = 0

        def send(self, frame):
            self.tries += 1
            if 0x601 <= frame.can_id <= 0x610:
                raise OSError("No buffer space available")
            super().send(frame)

    bus = Jammed([MockDrive(100)])
    with Controller(bus, sdo_timeout=0.1) as controller:
        assert controller.probe_nodes(range(1, 128), wait=0.05) == [100]
    assert bus.tries == 127


def test_probe_nodes_stops_sending_after_three_write_timeouts_in_a_row():
    """A gs_usb adapter off the motor bus: its queue fills, then every write fails after
    pyusb's 1 s timeout. The scan must not wait that out for all 127 nodes."""

    class Dead(MockTransport):
        tries = 0

        def send(self, frame):
            self.tries += 1
            if self.tries > 5:
                raise WriteTimeoutError("The message could not be sent")
            super().send(frame)

    bus = Dead([])
    with Controller(bus, sdo_timeout=0.1) as controller:
        with pytest.raises(SendTimeoutError, match="could not be sent"):
            controller.probe_nodes(range(1, 128), wait=0.02)
    assert bus.tries == 5 + 3


def test_probe_nodes_raises_when_the_receive_thread_failed_and_nobody_answered():
    bus = MockTransport([MockDrive(3)])
    with Controller(bus, sdo_timeout=0.1) as controller:
        bus.rx_broken = True
        deadline = time.monotonic() + 2
        while controller._session.failure is None and time.monotonic() < deadline:
            time.sleep(0.01)
        with pytest.raises(TransportError, match="receive failed"):
            controller.probe_nodes(range(1, 10), wait=0.02)
