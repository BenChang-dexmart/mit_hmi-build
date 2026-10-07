"""Several motors on one bus (mock only)."""

import pytest

from dexmart import Controller, MockDrive
from dexmart.errors import ConfigError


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
