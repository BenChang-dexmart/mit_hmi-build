"""A stop lands while a checked command is waiting to enter the transport."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from dexmart import mit
from dexmart.errors import SafetyError
from dexmart.frame import Frame


@pytest.mark.parametrize("kind", ["enable", "mit", "zero", "net", "cia", "multi", "sync", "nmt", "reset"])
def test_stop_invalidates_motion_already_waiting_to_send(rig, kind):
    controller, motor, drive = rig
    motor.set_watchdog(None)
    if kind in ("sync", "nmt", "reset"):
        command = {
            "sync": lambda: controller.send_sync(confirm=True),
            "nmt": lambda: controller.nmt_start(6, confirm=True),
            "reset": lambda: motor.alarm_reset(confirm=True),
        }[kind]
    elif kind == "multi":
        drive.ram[(1, 11)] = 2
        controller.nmt_start(6, confirm=True)
        md = motor.multidrive()
        md.prepare()

        def command():
            return md.svon(confirm=True)
    elif kind == "cia":
        drive.ram[(1, 11)] = 5
        cia = motor.cia402()
        cia.prepare()

        def command():
            return cia.switch_on(confirm=True)
    elif kind == "net":

        def command():
            return motor.write_net_io(1, confirm=True)
    else:
        motor.prepare()
        command = {
            "enable": motor.enable,
            "mit": lambda: motor.send_mit(0, 0, 0, 0, 0),
            "zero": lambda: motor.set_zero(confirm=True),
        }[kind]
    session = controller.session
    reached = threading.Event()
    old = session._control_lock

    class Gate:
        def __enter__(self):
            reached.set()
            return old.__enter__()

        def __exit__(self, *args):
            return old.__exit__(*args)

    session._control_lock = Gate()
    with ThreadPoolExecutor(1) as pool:
        with old:
            work = pool.submit(command)
            assert reached.wait(1)
            motor.disable()
            sent = len(controller.transport.sent)
            assert controller.transport.sent[-1] == Frame(6, mit.EXIT_MOTOR_MODE)
        with pytest.raises(SafetyError, match="stop"):
            work.result(timeout=2)
    assert controller.transport.sent[sent:] == []
    assert not motor.mit_on and not motor._write_blocked


def test_stop_of_one_node_does_not_cancel_another(rig):
    controller, motor, drive = rig
    motor.prepare()
    controller.add_motor(7).disable()
    motor.enable()
    assert drive.enabled


def test_batch_keeps_the_epoch_from_before_the_first_send():
    from dexmart import Controller, MockDrive

    with Controller.mock(MockDrive(6), MockDrive(7)) as controller:
        first, second = [controller.add_motor(n, watchdog=None) for n in (6, 7)]
        first.prepare()
        second.prepare()
        send = first.send_mit

        def stop_next(*args, **kwargs):
            send(*args, **kwargs)
            second.disable()

        first.send_mit = stop_next
        assert controller.send_mit_many(dict.fromkeys((6, 7), (0, 0, 0, 0, 0))) == {6: True, 7: False}
        assert isinstance(controller.last_mit_errors[7], SafetyError)
        assert controller.transport.sent[-1].data == mit.EXIT_MOTOR_MODE


def test_stream_cannot_refresh_its_epoch_after_an_external_disable(rig):
    from dexmart_hmi.worker import MitStreamer

    controller, motor, drive = rig
    motor.prepare()
    first = threading.Event()
    send = motor.send_mit

    def disable_after_first(*args, **kwargs):
        send(*args, **kwargs)
        if not first.is_set():
            motor.disable()
            first.set()

    motor.send_mit = disable_after_first
    stream = MitStreamer(motor)
    stream.start()
    try:
        assert first.wait(1)
        stream._thread.join(0.2)
        assert not stream.running
        assert len(drive.mit_frames) == 2 and drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE
    finally:
        stream.stop()


def test_download_submission_keeps_the_original_epoch_and_axis(rig, monkeypatch):
    from dataclasses import FrozenInstanceError

    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.prepare()
    client = motor._sdo_gated
    submit = client.submit_download
    original = motor.stop_count
    seen = []

    def stop_before_queue(request):
        seen.append((request.node, request.index, request.sub, request.value, request.epoch))
        with pytest.raises(FrozenInstanceError):
            request.epoch = original + 1
        motor.disable()
        return submit(request)

    monkeypatch.setattr(client, "submit_download", stop_before_queue)
    with pytest.raises(SafetyError, match="stop"):
        c.switch_on(confirm=True)
    assert seen == [(6, 0x6040, 0, 7, original)]
    assert 7 not in drive.controlwords
    assert not motor._write_blocked
