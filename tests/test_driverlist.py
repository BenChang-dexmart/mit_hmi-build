import pytest

from dexmart.driverlist import (
    driver_file_for,
    load_driver_file,
    modbus_to_sdo,
    parse_firmware,
)
from dexmart.errors import ConfigError


@pytest.mark.parametrize(
    "address, expected",
    [
        (0x3D0A, (0x303D, 0x0B)),  # RAM 01-11 (CANopen v8 §14.3)
        (0x4604, (0x3046, 0x05)),  # monitor speed; TPDO default mapping 30460510h
        (0x3300, (0x3033, 0x01)),  # alarm history
        (0x0100, (0x3001, 0x01)),  # EEP 01-01
        (0x0000, (0x3000, 0x01)),  # dynamic data
        (0x4A1F, (0x304A, 0x20)),
        (0x4200, (0x3042, 0x01)),  # RAM 06-01; diagnosis item STO1 names "參數 06-01" as its source
    ],
)
def test_modbus_to_sdo(address, expected):
    assert modbus_to_sdo(address) == expected


@pytest.mark.parametrize("address", [0x8100, 0x0A00, 0x4620, 0x3200, 0x4B00])
def test_modbus_without_mapping(address):
    with pytest.raises(ConfigError, match="no CANopen mapping"):
        modbus_to_sdo(address)


@pytest.mark.parametrize(
    "firmware, expected",
    [
        ("OMS2MD1V100b 2026070210T11", ("OMS2", "MD1", 100)),  # node 6 capture
        ("OMS1MD1V0100b 2025081910 ", ("OMS1", "MD1", 100)),  # CANopen v8 OMSX example
        ("OMS1MD1V0101b", ("OMS1", "MD1", 101)),
        ("OMJ1MD1V0100", ("OMJ1", "MD1", 100)),
        ("M01VDU1_V0301b", None),
    ],
)
def test_parse_firmware(firmware, expected):
    assert parse_firmware(firmware) == expected


@pytest.mark.parametrize(
    "model, version, n_diag",
    [("OMS2", 100, 23), ("OMS1", 100, 23), ("OMS1", 101, 23), ("OMJ1", 100, 29)],
)
def test_all_bundled_files_parse(model, version, n_diag):
    d = load_driver_file(model, "MD1", version)
    assert (d.model, d.version, len(d.params)) == (model, version, 288)
    assert sorted(d.dynamic) == list(range(11))
    assert all(len(items) == 32 for items in d.dynamic.values())
    for table in (d.monitor_user, d.monitor_engineer, d.alarm_history, d.com_error_history):
        assert len(table) == 32
    assert len(d.diagnosis) == n_diag


def test_oms2_contents():
    d = driver_file_for("OMS2MD1V100b 2026070210T11")
    p = d.params["01-04"]
    assert (p.name, p.default, p.max, p.min, p.eep_modbus, p.apply) == (
        "M1: 無載全轉速",
        4188,
        65535,
        0,
        0x0103,
        "C",
    )
    assert d.params["07-23"].reserved and not d.params["01-11"].reserved
    assert d.params["09-19"].max == 32
    speed = d.monitor_user[4]
    assert (speed.key, speed.modbus, speed.signed) == ("Data05", 0x4604, True)
    assert speed.decode(0xFFF6) == -10 and d.monitor_user[0].decode(0xFFF6) == 0xFFF6
    assert d.dynamic[3] is d.dynamic[6]  # header groups pages "3 4 5 6"
    assert d.diagnosis[0].key == "Diag01" and d.diagnosis[0].modbus == 0x4600


def test_oms1_v0101_has_mit_rows():
    d = load_driver_file("OMS1", "MD1", 101)
    assert not d.params["07-23"].reserved and d.params["07-23"].max == 65535
    assert d.params["05-30"].max == 1


def test_no_fallback_to_other_versions():
    assert driver_file_for("OMS2MD1V0200b") is None
    assert driver_file_for("OMS3MD1V0100") is None
    assert driver_file_for("garbage") is None
    assert driver_file_for("OMS2MD1V100c 2099").version == 100  # revision letter and stamp are not matched
