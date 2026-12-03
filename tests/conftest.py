import pytest

from dexmart.models import ModelSpec, load_params
from dexmart.motor import Motor
from dexmart.session import Session
from dexmart.transport.mock import MockDrive, MockTransport

FW = "OMS2MD1V100b 2026070210T11"


@pytest.fixture
def verified_model():
    """A model whose firmware list matches the mock drive, peak torque 10 Nm, PJI106 currents."""
    return ModelSpec(
        name="TEST106", peak_torque_nm=10.0, rated_current_a=5.2, peak_current_a=45.0, verified_firmware=(FW,)
    )


@pytest.fixture
def bench(verified_model):
    """(motor, drive, transport, session) on an in-process mock bus."""
    drive = MockDrive(6, firmware_version=FW)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=0.2)
    motor = Motor(session, 6, verified_model, load_params())
    yield motor, drive, transport, session
    session.close()


@pytest.fixture
def rig(verified_model):
    """(controller, motor, drive) through the public Controller API."""
    from dexmart import Controller

    drive = MockDrive(6, firmware_version=FW)
    controller = Controller.mock(drive, sdo_timeout=0.2)
    motor = controller.add_motor(6, verified_model)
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
