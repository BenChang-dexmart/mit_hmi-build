import threading
import time
from typing import NamedTuple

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


class SdoRequest(NamedTuple):
    node: int
    kind: str
    index: int


@pytest.fixture
def press_beside(rig):
    controller, _, _ = rig
    transport = controller.transport
    bus_send, requests_from_the_one_in_flight_on, busy_on = transport.send, [], threading.Event()
    long_enough_for_the_stop_to_begin = 0.05
    long_enough_for_the_busy_thread_to_get_in = 0.02

    def send_node_6_requests_slowly(frame):
        kind = {2: "read", 1: "write"}.get(frame.data[0] >> 5) if 0x600 < frame.can_id < 0x680 else None
        if kind:
            index = int.from_bytes(frame.data[1:3], "little")
            requests_from_the_one_in_flight_on.append(SdoRequest(frame.can_id - 0x600, kind, index))
            if frame.can_id == 0x606 and threading.current_thread() is threads[0]:
                time.sleep(long_enough_for_the_stop_to_begin)
            elif frame.can_id == 0x606:
                time.sleep(long_enough_for_the_busy_thread_to_get_in)
        bus_send(frame)

    threads = []

    def press(busy, stop):
        def keep_busy():
            while busy_on.is_set():
                busy()

        threads[:] = [threading.Thread(target=keep_busy), threading.Thread(target=stop)]
        transport.send = send_node_6_requests_slowly
        busy_on.set()
        threads[0].start()
        try:
            deadline = time.monotonic() + 2.0
            while not requests_from_the_one_in_flight_on:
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
        return requests_from_the_one_in_flight_on

    return press


@pytest.fixture(autouse=True)
def _language_zh_tw():
    """An HMI test that switches to English sets the module-wide interface and DRIVERLIST language;
    start and end each test in Traditional Chinese, so a test without a window does not inherit English."""
    from dexmart_hmi.i18n import set_lang

    set_lang("zh_TW")  # also sets the DRIVERLIST language to CH
    yield
    set_lang("zh_TW")
