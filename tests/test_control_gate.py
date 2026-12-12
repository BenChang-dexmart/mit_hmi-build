"""A stop lands while a checked command is waiting to enter the transport."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from dexmart import mit
from dexmart.errors import SafetyError
from dexmart.frame import Frame


@pytest.mark.parametrize("kind", ["enable", "mit", "zero", "net", "cia", "multi"])
def test_stop_invalidates_motion_already_waiting_to_send(rig, kind):
    controller, motor, drive = rig
    motor.set_watchdog(None)
    if kind == "multi":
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
