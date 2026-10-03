import pytest

from dexmart.errors import ConfigError, MotorFaultError, SdoAbortError
from dexmart.frame import Frame


def test_frame_accepts_classic_ids_and_up_to_8_bytes():
    frame = Frame(0x7FF, bytes(8))
    assert frame.can_id == 0x7FF and frame.data == bytes(8)


@pytest.mark.parametrize("can_id", [-1, 0x800, 0x1FFFFFFF])
def test_frame_rejects_non_11_bit_ids(can_id):
    with pytest.raises(ValueError):
        Frame(can_id, b"")


def test_frame_rejects_long_data():
    with pytest.raises(ValueError):
        Frame(1, bytes(9))


def test_config_error_is_value_error():
    assert issubclass(ConfigError, ValueError)


def test_sdo_abort_error_message_and_fields():
    err = SdoAbortError(6, 0x3007, 0x17, 0x06020000, "Object does not exist in the object dictionary.")
    assert (err.node, err.index, err.sub, err.code) == (6, 0x3007, 0x17, 0x06020000)
    assert "3007h:17h" in str(err) and "0x06020000" in str(err)


def test_motor_fault_error_keeps_state():
    class State:
        error_code = 0xA
        error_name = "overcurrent"

    err = MotorFaultError(State())
    assert err.state.error_code == 0xA and "overcurrent" in str(err)
