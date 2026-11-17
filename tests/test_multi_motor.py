"""Several motors on one bus (mock only)."""

import logging
import threading
import time

import pytest

from dexmart import Controller, MockDrive, mit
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


def test_disable_all_sends_fd_to_every_motor_even_if_one_fails(pair, monkeypatch):
    controller, motors, drives = pair
    _prepared(motors)
    real = motors[6].disable

    def broken():
        raise OSError("no buffer")

    monkeypatch.setattr(motors[6], "disable", broken)
    errors = controller.disable_all()
    assert drives[7].mit_frames[-1] == mit.EXIT_MOTOR_MODE and not drives[7].enabled
    assert "OSError" in errors[6][0] and 7 not in errors
    monkeypatch.setattr(motors[6], "disable", real)
    controller.disable_all(stops=False)
    assert not drives[6].enabled
    assert not controller.session.control_stopped  # the controller stays usable
    motors[7].enable()


def test_read_monitor_reads_only_the_requested_keys(pair):
    controller, motors, drives = pair
    assert motors[6].driver is not None  # identity and driver file first: their SDO reads are not counted
    before = len(controller.transport.sent)
    values = motors[6].read_monitor(keys=("Data01", "Data02", "Data08"))
    assert set(values) == {"Data01", "Data02", "Data08"}
    assert len(controller.transport.sent) - before == 3


def test_mit_notes_are_appended_to_01_11_and_09_19(pair):
    controller, motors, drives = pair
    m = motors[6]
    assert m.param_info("01-11").description.endswith("；6 = MIT_Mode（MIT v7 §6）")
    assert m.param_info("09-19").description.endswith(
        "；MIT 只能用 1～15（MIT 合法 ID 與參數檔 Max 32 的交集）"
    )
    from dexmart import driverlist

    driverlist.set_language("EN")
    m.reload_driver_texts()
    assert m.param_info("01-11").description.endswith("; 6 = MIT_Mode (MIT v7 §6)")
    assert m.param_info("09-19").description.endswith("(the MIT IDs within the file's Max 32)")


def test_disable_all_reports_a_started_sdo_only_node(verified_model):
    controller = Controller.mock(MockDrive(6), MockDrive(20), sdo_timeout=0.2)
    m20 = controller.add_motor(20, verified_model)
    controller.add_motor(6, verified_model)
    m20.write_net_io(1, confirm=True)  # Net IO X bits can start the motor; no FD exists for id 0x14
    sent = len(controller.transport.sent)
    errors = controller.disable_all(stops=False)
    assert "cannot stop" in errors[20][0] and 6 not in errors
    assert all(f.can_id != 20 for f in controller.transport.sent[sent:])
    controller.close()


def test_send_mit_many_survives_a_malformed_command(pair):
    controller, motors, drives = pair
    _prepared(motors)
    sent = controller.send_mit_many({6: (0, 0, 10, 1), 7: (0, 0, 10, 1, 0)})
    assert sent == {6: False, 7: True} and isinstance(controller.last_mit_errors[6], (TypeError, ValueError))
