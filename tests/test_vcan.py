import os
import threading
import time

import pytest

from dexmart import Controller, mit
from dexmart.transport.mock import MockDrive, serve

CHANNEL = os.environ.get("DEXMART_TEST_VCAN", "")
# Only a vcan: this test sends FC and an MIT frame with kp = 10, which must never reach a real can0.
pytestmark = pytest.mark.skipif(
    not CHANNEL.startswith("vcan"), reason="run scripts/check-vcan.sh (sets DEXMART_TEST_VCAN=vcan*)"
)


def test_identity_prepare_mit_and_close_over_vcan(verified_model):
    from dexmart.transport.socketcan import SocketCanTransport

    drive = MockDrive(6, firmware_version=verified_model.verified_firmware[0])
    server = SocketCanTransport(CHANNEL)
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(drive, server, stop), daemon=True)
    thread.start()
    try:
        with Controller.socketcan(CHANNEL, sdo_timeout=0.5) as controller:
            motor = controller.add_motor(6, verified_model)
            assert motor.identity.device_name == "01-OMS2C-N015RE"
            motor.prepare()
            motor.enable()
            seq = motor.wait_state(1.0).seq  # the mock answers enable with feedback too
            motor.send_mit(0.5, 0.0, 10.0, 1.0, 0.0)
            assert abs(motor.wait_state(1.0, after_seq=seq).pos - 0.5) < 0.001
        deadline = time.monotonic() + 1.0
        while drive.enabled and time.monotonic() < deadline:
            time.sleep(0.01)
        assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE and not drive.enabled
    finally:
        stop.set()
        thread.join(1.0)
        server.close()
