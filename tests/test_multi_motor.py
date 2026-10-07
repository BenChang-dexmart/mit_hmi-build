"""Several motors on one bus (mock only)."""

import logging
import threading
import time

import pytest

from dexmart import Controller, MockDrive
from dexmart.errors import BusyError, ConfigError, SafetyError


@pytest.fixture
def pair(verified_model):
    """(controller, {node: motor}, {node: drive}) with nodes 6 and 7; MockDrive's default firmware is verified."""
    drives = {n: MockDrive(n) for n in (6, 7)}
    controller = Controller.mock(*drives.values(), sdo_timeout=0.2)
    motors = {n: controller.add_motor(n, verified_model, watchdog=None) for n in drives}  # no FD mid-test
    yield controller, motors, drives
    controller.close()


def test_non_mit_node_reads_sdo_but_refuses_mit(verified_model):
    drive = MockDrive(20)
    controller = Controller.mock(drive, sdo_timeout=0.2)
    m = controller.add_motor(20, verified_model)
    assert not m.mit_capable
    assert m.read_raw("01-11", "ram") == 6
    for call in (m.prepare, m.enable, lambda: m.set_zero(confirm=True), lambda: m.send_mit(0, 0, 0, 0, 0)):
        with pytest.raises(ConfigError, match="MIT"):
            call()
    sent_before = len(controller.transport.sent)
    m.disable()  # stop path: never raises, sends nothing on CAN ID 0x14
    controller.close()
    assert len(controller.transport.sent) == sent_before


def test_node_outside_canopen_range_is_refused(verified_model):
    controller = Controller.mock(sdo_timeout=0.2)
    for node in (0, 128):
        with pytest.raises(ConfigError):
            controller.add_motor(node, verified_model)
    controller.close()


def _prepared(motors):
    for m in motors.values():
        m.prepare()
        m.enable()
    return {n: m.wait_state(1.0).seq for n, m in motors.items()}


def test_send_mit_many_sends_every_motor(pair):
    controller, motors, drives = pair
    seqs = _prepared(motors)
    sent = controller.send_mit_many({6: (0.5, 0, 10, 1, 0), 7: (-0.5, 0, 10, 1, 0)})
    assert sent == {6: True, 7: True} and controller.last_mit_errors == {}
    states = controller.wait_states(1.0, after=seqs)
    assert abs(states[6].pos - 0.5) < 0.001 and abs(states[7].pos + 0.5) < 0.001


def test_send_mit_many_skips_a_busy_or_refused_motor(pair):
    controller, motors, drives = pair
    _prepared(motors)
    held, release = threading.Event(), threading.Event()

    def hold():
        with motors[6]._op_lock:  # what an SDO write on node 6 does
            held.set()
            release.wait(2.0)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(1.0)
    start = time.monotonic()
    sent = controller.send_mit_many(
        {6: (0, 0, 10, 1, 0), 7: (0, 0, 10, 1, 15.0)}
    )  # 15 Nm: inside the 18 Nm range, above the 10 Nm peak
    assert time.monotonic() - start < 0.05  # node 6 did not delay the batch
    release.set()
    t.join()
    assert sent == {6: False, 7: False}
    assert isinstance(controller.last_mit_errors[6], BusyError)
    assert isinstance(controller.last_mit_errors[7], SafetyError)  # tau above peak torque


def test_wait_states_returns_none_for_a_silent_motor(pair):
    controller, motors, drives = pair
    seqs = _prepared(motors)
    controller.send_mit_many({6: (0, 0, 10, 1, 0)})
    states = controller.wait_states(0.1, after=seqs)
    assert states[6] is not None and states[7] is None


def test_bus_load_warning_is_logged_once(pair, caplog, monkeypatch):
    import dexmart.controller as ctl

    controller, motors, drives = pair
    _prepared(motors)
    monkeypatch.setattr(ctl, "BUS_BITRATE", 1000)  # 2 motors x 2 frames x 125 bit = 500 bit per call
    with caplog.at_level(logging.WARNING, logger="dexmart.controller"):
        for _ in range(3):
            controller.send_mit_many({6: (0, 0, 10, 1, 0), 7: (0, 0, 10, 1, 0)})
    assert len([r for r in caplog.records if "bus load" in r.message]) == 1
