import pytest

from dexmart import sdo
from dexmart.errors import ConfigError, SdoProtocolError


class Script:
    def __init__(self, *pairs):
        self.pairs = [(bytes.fromhex(a), bytes.fromhex(b)) for a, b in pairs]

    def __call__(self, node, request):
        want, reply = self.pairs.pop(0)
        assert request == want
        return reply


@pytest.mark.parametrize(
    "data, command",
    [(b"\x00", 0x2F), (b"\x21\x00", 0x2B), (b"\x06\x02\x00\x80", 0x23)],  # CANopen v8 §4.2: n = 4 - len
)
def test_download_request_command_byte(data, command):
    assert sdo.download_request(0x1400, 1, data)[0] == command


def test_download_request_rejects_other_lengths():
    with pytest.raises(ConfigError):
        sdo.download_request(0x1400, 1, b"\x00\x00\x00")


def test_write_u8_and_u32():
    ex = Script(
        ("2F 03 10 00 00 00 00 00", "60 03 10 00 00 00 00 00"),  # clear 1003h error history
        ("23 00 14 01 06 02 00 80", "60 00 14 01 00 00 00 00"),
    )
    c = sdo.SdoClient(ex, 6)
    c.write_u8(0x1003, 0, 0)
    c.write_u32(0x1400, 1, 0x80000206)
    with pytest.raises(ConfigError):
        c.write_u8(0x1003, 0, 256)
    with pytest.raises(ConfigError):
        c.write_u32(0x1400, 1, 1 << 32)


def test_read_u8_and_u32():
    ex = Script(
        ("40 01 10 00 00 00 00 00", "4F 01 10 00 02 00 00 00"),
        ("40 03 10 01 00 00 00 00", "43 03 10 01 10 23 05 00"),
        ("40 01 10 00 00 00 00 00", "4B 01 10 00 02 00 00 00"),
    )
    c = sdo.SdoClient(ex, 6)
    assert c.read_u8(0x1001, 0) == 2
    assert c.read_u32(0x1003, 1) == 0x00052310
    with pytest.raises(SdoProtocolError, match="expected u8"):
        c.read_u8(0x1001, 0)
