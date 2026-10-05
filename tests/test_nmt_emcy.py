import time

import pytest

from dexmart import Controller, MockDrive
from dexmart.errors import ConfigError, SafetyError, SdoTimeoutError, SessionClosedError
from dexmart.frame import Frame


def wait_until(cond, timeout=1.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def test_emcy_decoded_and_kept(bench):
    motor, drive, transport, _ = bench
    transport.inject_rx(drive.emcy_frame(0x2310, 0x02, 5, 0))
    event = motor.wait_emcy(1.0)
    assert (event.error_code, event.error_register, event.m1_alarm, event.m2_alarm) == (0x2310, 0x02, 5, 0)
    assert "Current" in event.description and not event.error_reset
    transport.inject_rx(Frame(0x86, bytes(8)))
    assert motor.wait_emcy(1.0, after_seq=event.seq).error_reset
    assert len(motor.emcy_events) == 2 and motor.last_emcy.error_reset


def test_emcy_history_is_bounded(bench):
    motor, drive, transport, _ = bench
    for i in range(70):
        transport.inject_rx(drive.emcy_frame(0x1000, 0x01, i, 0))
    wait_until(lambda: motor.last_emcy is not None and motor.last_emcy.m1_alarm == 69)
    assert len(motor.emcy_events) == 64 and motor.emcy_events[0].m1_alarm == 6


def test_malformed_emcy_and_heartbeat_are_dropped(bench):
    motor, drive, transport, session = bench
    transport.inject_rx(Frame(0x86, bytes(3)))
    transport.inject_rx(Frame(0x706, bytes(2)))
    transport.inject_rx(drive.heartbeat_frame())
    hb = motor.wait_heartbeat(1.0)
    assert hb.state == 0x7F and motor.emcy_events == []
    assert session.failure is None


def test_heartbeat_states(bench):
    motor, drive, transport, _ = bench
    transport.inject_rx(Frame(0x706, b"\x05"))
    hb = motor.wait_heartbeat(1.0)
    assert (hb.state, hb.name) == (0x05, "operational") and hb.age < 1.0
    transport.inject_rx(Frame(0x706, b"\x00"))
    assert motor.wait_heartbeat(1.0, after_seq=hb.seq).name == "boot-up"


def test_error_register_and_history(bench):
    motor, drive, *_ = bench
    drive.od[(0x1001, 0)] = 0x02
    drive.od[(0x1003, 0)] = 2
    drive.od[(0x1003, 1)] = (5 << 16) | 0x2310
    drive.od[(0x1003, 2)] = (0 << 16) | 0x8130
    assert motor.read_error_register() == 0x02
    history = motor.read_error_history()
    assert [(h.alarm, h.error_code) for h in history] == [(5, 0x2310), (0, 0x8130)]
    with pytest.raises(SafetyError, match="confirm"):
        motor.clear_error_history()
    motor.clear_error_history(confirm=True)
    assert drive.od[(0x1003, 0)] == 0 and motor.read_error_history() == []


def test_error_history_count_is_capped(bench):
    motor, drive, *_ = bench
    drive.od[(0x1003, 0)] = 40  # a corrupt count must not make us read past sub-index 10h
    assert len(motor.read_error_history()) == 16


def test_heartbeat_time(bench):
    motor, drive, *_ = bench
    assert motor.read_heartbeat_time() == 0
    with pytest.raises(SafetyError, match="confirm"):
        motor.set_heartbeat_time(100)
    motor.set_heartbeat_time(100, confirm=True)
    assert drive.od[(0x1017, 0)] == 100


def test_nmt_commands(rig):
    controller, motor, drive = rig
    with pytest.raises(SafetyError, match="confirm"):
        controller.nmt_start(6)
    controller.nmt_start(6, confirm=True)
    assert controller.transport.sent[-1] == Frame(0x000, bytes([0x01, 6]))
    assert drive.nmt_state == 0x05
    controller.nmt_pre_operational(0, confirm=True)  # broadcast
    assert drive.nmt_state == 0x7F
    for node in (-1, 128):
        with pytest.raises(ConfigError):
            controller.nmt_stop(node, confirm=True)


def test_stopped_drive_does_not_answer_sdo(rig):
    controller, motor, drive = rig
    controller.nmt_stop(6, confirm=True)
    assert drive.nmt_state == 0x04
    with pytest.raises(SdoTimeoutError):
        motor.read_raw("07-23", "ram")
    controller.nmt_pre_operational(6, confirm=True)
    assert motor.read_raw("07-23", "ram") == 0


def test_reset_node_reboots_and_announces(rig):
    controller, motor, drive = rig
    drive.ram[(7, 23)] = 33
    controller.nmt_reset_node(6, confirm=True)
    assert motor.wait_heartbeat(1.0).name == "boot-up"
    assert drive.ram[(7, 23)] == drive.eep[(7, 23)]


def test_nmt_refused_after_close_starts():
    controller = Controller.mock(MockDrive(6))
    controller.close()
    with pytest.raises(SessionClosedError):
        controller.nmt_start(6, confirm=True)


def test_nmt_reset_clears_prepare_and_blocks_control(rig):
    controller, motor, drive = rig
    drive.ram[(7, 23)] = 50
    motor.prepare()
    assert motor.limits.p_max == 5.0
    controller.nmt_reset_node(6, confirm=True)  # RAM reloads from EEP: 07-23 back to 0 (12.5 rad)
    assert motor.limits is None and motor.state is None
    with pytest.raises(SafetyError, match="prepare"):
        motor.send_mit(4.0, 0, 0, 0, 0)
    motor.wait_heartbeat(1.0)  # a prepare() racing the boot-up is refused
    assert motor.prepare().p_max == 12.5


@pytest.mark.parametrize(
    "command", ["nmt_start", "nmt_stop", "nmt_pre_operational", "nmt_reset_communication"]
)
def test_every_nmt_command_clears_prepare(rig, command):
    controller, motor, drive = rig
    motor.prepare()
    getattr(controller, command)(0, confirm=True)  # broadcast reaches every motor
    assert motor.limits is None


def test_boot_up_heartbeat_clears_prepare(rig):
    controller, motor, drive = rig
    motor.prepare()
    controller.transport.inject_rx(Frame(0x706, b"\x00"))
    motor.wait_heartbeat(1.0)
    assert motor.limits is None


def test_nmt_node_is_required(rig):
    controller, *_ = rig
    before = len(controller.transport.sent)
    with pytest.raises(TypeError):
        controller.nmt_reset_node(confirm=True)
    for node in (-1, 128):
        with pytest.raises(ConfigError):
            controller.nmt_stop(node, confirm=True)
    assert len(controller.transport.sent) == before


def test_power_cycle_loads_heartbeat_time_from_09_29(rig):
    controller, motor, drive = rig
    drive.eep[(9, 29)] = 200
    controller.nmt_reset_node(6, confirm=True)
    assert motor.read_heartbeat_time() == 200


def test_wait_emcy_returns_events_in_order(bench):
    motor, drive, transport, _ = bench
    for code in (0x2310, 0x3210, 0x4210):
        transport.inject_rx(drive.emcy_frame(code, 0x01, 0, 0))
    deadline = time.monotonic() + 1.0
    while len(motor.emcy_events) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    seq, codes = 0, []
    for _ in range(3):
        event = motor.wait_emcy(1.0, after_seq=seq)
        codes.append(event.error_code)
        seq = event.seq
    assert codes == [0x2310, 0x3210, 0x4210]


def test_malformed_frames_are_counted_and_warned_once(bench, caplog):
    motor, drive, transport, _ = bench
    for _ in range(5):
        transport.inject_rx(Frame(0x706, bytes(2)))
    transport.inject_rx(drive.heartbeat_frame())
    motor.wait_heartbeat(1.0)
    assert motor.malformed_frames == 5
    assert sum("malformed" in r.message for r in caplog.records) == 1
