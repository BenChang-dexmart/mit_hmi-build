import pytest

from dexmart.catalog import build_catalog
from dexmart.driverlist import load_driver_file
from dexmart.errors import ConfigError
from dexmart.models import load_params

OVERLAY = load_params()


@pytest.fixture(scope="module")
def oms2():
    return build_catalog(load_driver_file("OMS2", "MD1", 100), OVERLAY)


def test_every_parameter_has_an_entry(oms2):
    assert len(oms2) == 288 and "02-01" in oms2


def test_reserved_mit_rows_use_overlay_range(oms2):
    e = oms2["07-23"]
    assert (e.name, e.raw_min, e.raw_max, e.scale, e.zero_means) == ("MIT_PMax", 0, 65535, 0.1, 12.5)
    assert "reserved" in e.note
    assert e.to_raw(3.3) == 33 and e.to_value(0) == 12.5


def test_reserved_row_without_overlay_defers_to_the_drive_range(oms2):
    e = oms2["06-27"]  # file: reserved 0..0; PJI106 drive: 50, Max 99
    assert (e.raw_min, e.raw_max, e.check_drive_range) == (0, 65535, True)
    assert e.check_raw(50) == 50 and "drive's own Max/Min" in e.note
    assert not oms2["09-19"].check_drive_range  # rows with a real file range keep it


def test_file_ranges_apply(oms2):
    assert oms2["09-19"].check_raw(32) == 32
    with pytest.raises(ConfigError, match="outside 0..32"):
        oms2["09-19"].check_raw(33)
    assert oms2["03-05"].to_raw(100.0) == 1000
    with pytest.raises(ConfigError, match="outside 0..1000"):
        oms2["03-05"].to_raw(100.1)


def test_control_mode_enum_overrides_stale_file_max(oms2):
    assert oms2["01-11"].raw_max == 5  # OMS2 V0100 file predates MIT
    assert oms2["01-11"].check_raw(6) == 6
    with pytest.raises(ConfigError, match="not in"):
        oms2["01-11"].check_raw(3)


def test_masked_parameter_checks_only_masked_bits(oms2):
    e = oms2["05-30"]
    assert e.check_raw(0b101) == 0b101  # bit2 is outside the mask; the motor checks it is unchanged
    assert e.check_raw(0) == 0


def test_conversion_rejections(oms2):
    e = oms2["07-23"]
    for bad in (3.33, float("nan"), float("inf"), True, "3.3"):
        with pytest.raises(ConfigError):
            e.to_raw(bad)
    with pytest.raises(ConfigError, match="int"):
        e.check_raw(3.0)
    with pytest.raises(ConfigError):
        oms2["02-01"].check_raw(-1)


def test_oms1_v0101_uses_file_rows():
    cat = build_catalog(load_driver_file("OMS1", "MD1", 101), OVERLAY)
    assert (cat["07-23"].raw_max, cat["07-23"].note, cat["07-23"].scale) == (65535, "", 0.1)
    assert cat["05-30"].raw_max == 1


def test_pre_mit_oms1_file_gets_no_mit_overrides():
    cat = build_catalog(load_driver_file("OMS1", "MD1", 100), OVERLAY)
    with pytest.raises(ConfigError):
        cat["01-11"].check_raw(6)  # OMS1 V0100 file max is 4 and predates MIT
    assert cat["01-11"].check_raw(4) == 4
    assert (cat["07-23"].raw_max, cat["07-23"].note) == (0, "")


def test_omj1_v0100_gets_mit_overrides():
    cat = build_catalog(load_driver_file("OMJ1", "MD1", 100), OVERLAY)
    assert cat["01-11"].check_raw(6) == 6 and cat["07-23"].raw_max == 65535
