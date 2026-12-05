import threading
import time

import pytest

from dexmart.motor import Motor
from dexmart.params import load_params
from dexmart.session import Session
from dexmart.transport.mock import MockDrive, MockTransport

FW = "OMS2MD1V100b 2026070210T11"


@pytest.fixture
def bench():
    """(motor, drive, transport, session) on an in-process mock bus."""
    drive = MockDrive(6, firmware_version=FW)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=0.2)
    motor = Motor(session, 6, load_params())
    yield motor, drive, transport, session
    session.close()


@pytest.fixture
def rig():
    """(controller, motor, drive) through the public Controller API."""
    from dexmart import Controller

    drive = MockDrive(6, firmware_version=FW)
    controller = Controller.mock(drive, sdo_timeout=0.2)
    motor = controller.add_motor(6)
    yield controller, motor, drive
    controller.close()


@pytest.fixture
def press_beside(rig):
    """press_beside(busy, stop) -> the SDO requests from the one in flight at the press on, as
    (node, "read" | "write", index). `busy()` runs again and again on one thread. Every SDO request to node 6
    stays 50 ms on its way out, so `stop()`, started on another thread once the first request left, begins
    while that exchange is in flight, and its own exchanges last long enough for the busy thread to get in
    between two of them."""
    controller, _, _ = rig
    transport = controller.transport
    bus_send, requests, busy_on = transport.send, [], threading.Event()

    def send_slowly(frame):
        kind = {2: "read", 1: "write"}.get(frame.data[0] >> 5) if 0x600 < frame.can_id < 0x680 else None
        if kind:
            requests.append((frame.can_id - 0x600, kind, int.from_bytes(frame.data[1:3], "little")))
            if frame.can_id == 0x606:
                time.sleep(0.05)
        bus_send(frame)

    def press(busy, stop):
        def keep_busy():
            while busy_on.is_set():
                busy()

        threads = [threading.Thread(target=keep_busy), threading.Thread(target=stop)]
        transport.send = send_slowly
        busy_on.set()
        threads[0].start()
        try:
            deadline = time.monotonic() + 2.0
            while not requests:
                assert time.monotonic() < deadline, "the busy thread sent nothing"
                time.sleep(0.002)
            threads[1].start()
            threads[1].join(3)
        finally:
            busy_on.clear()
            for thread in threads:
                if thread.ident is not None:
                    thread.join(5)
            transport.send = bus_send
        assert not any(thread.is_alive() for thread in threads)
        return requests

    return press


@pytest.fixture(autouse=True)
def _language_zh_tw():
    """An HMI test that switches to English sets the module-wide interface and DRIVERLIST language;
    start and end each test in Traditional Chinese, so a test without a window does not inherit English."""
    from dexmart_hmi.i18n import set_lang

    set_lang("zh_TW")  # also sets the DRIVERLIST language to CH
    yield
    set_lang("zh_TW")
