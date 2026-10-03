import pytest

from dexmart import pdo
from dexmart.errors import ConfigError


def test_map_entry_u32_roundtrip():
    e = pdo.MapEntry.from_u32(0x30460510)  # CANopen v8 §5.4 / §16.1 TPDO1 entry 3
    assert (e.index, e.sub, e.bits) == (0x3046, 0x05, 16) and e.to_u32() == 0x30460510
    with pytest.raises(ConfigError):
        pdo.MapEntry(0x3046, 5, 24)  # only 8/16/32 bits (§16)


def test_default_cob_ids():
    assert pdo.default_cob_id("tpdo", 1, 6) == 0x186
    assert pdo.default_cob_id("rpdo", 4, 6) == 0x506
    for kind, n in (("xpdo", 1), ("tpdo", 0), ("rpdo", 5)):
        with pytest.raises(ConfigError):
            pdo.default_cob_id(kind, n, 6)


def test_mapping_pack_unpack():
    m = pdo.PdoMapping((pdo.MapEntry(0x3051, 1, 8), pdo.MapEntry(0x3051, 2, 16), pdo.MapEntry(0x3051, 3, 16)))
    assert m.length == 5
    data = m.pack([16, -1, 0x1234])
    assert data == bytes([16, 0xFF, 0xFF, 0x34, 0x12])
    assert m.unpack(data) == {(0x3051, 1): 16, (0x3051, 2): 0xFFFF, (0x3051, 3): 0x1234}
    assert m.unpack(data, signed={(0x3051, 2)})[(0x3051, 2)] == -1


@pytest.mark.parametrize("values", [[300, 0, 0], [0, 70000, 0], [0, -40000, 0], [0, 0], [True, 0, 0]])
def test_pack_rejects_bad_values(values):
    m = pdo.PdoMapping((pdo.MapEntry(0x3051, 1, 8), pdo.MapEntry(0x3051, 2, 16), pdo.MapEntry(0x3051, 3, 16)))
    with pytest.raises(ConfigError):
        m.pack(values)


def test_mapping_limits():
    with pytest.raises(ConfigError):
        pdo.PdoMapping(tuple(pdo.MapEntry(0x3046, s, 16) for s in range(1, 6)))  # 80 bits > 8 bytes
    with pytest.raises(ConfigError):
        pdo.PdoMapping(tuple(pdo.MapEntry(0x3046, s, 8) for s in range(1, 10)))  # 9 entries
    with pytest.raises(ConfigError):
        pdo.PdoMapping((pdo.MapEntry(0x3046, 1, 16),)).unpack(b"\x01")


def test_pdo_config_valid_bit():
    cfg = pdo.PdoConfig("tpdo", 1, 0x80000186, 0xFE, 10, 10, 0, None)
    assert cfg.valid is False
    assert pdo.PdoConfig("tpdo", 1, 0x186, 0xFE, 10, 10, 0, None).valid is True
    assert pdo.PdoConfig("tpdo", 1, None, None, None, None, None, None).valid is None
