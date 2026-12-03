import pytest

from dexmart.motor import Motor
from dexmart.params import load_params
from dexmart.session import Session
from dexmart.transport.mock import MockDrive, MockTransport

FW = "OMS2MD1V100b 2026070210T11"  # the bundled OMS2MD1 V0100 file, published, with its .ddi2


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


@pytest.fixture(autouse=True)
def _language_zh_tw():
    """An HMI test that switches to English sets the module-wide interface and DRIVERLIST language;
    start and end each test in Traditional Chinese, so a test without a window does not inherit English."""
    from dexmart_hmi.i18n import set_lang

    set_lang("zh_TW")  # also sets the DRIVERLIST language to CH
    yield
    set_lang("zh_TW")
