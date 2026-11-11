from importlib.resources import files

import pytest

from dexmart.driverlist import (
    driver_file_for,
    load_driver_file,
    modbus_to_sdo,
    parse_firmware,
    scan_files,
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


def _copy_bundled(tmp_path, stem_from, stem_to, ddi2=True):
    src = files("dexmart").joinpath("data", "driverlist")
    text = src.joinpath(f"{stem_from}.mdi2").read_text(encoding="utf-8-sig")
    (tmp_path / f"{stem_to}.mdi2").write_text(text, encoding="utf-8")
    if ddi2:
        text = src.joinpath(f"{stem_from}.ddi2").read_text(encoding="utf-8-sig")
        (tmp_path / f"{stem_to}.ddi2").write_text(text, encoding="utf-8")


def test_external_file_matches_by_header_not_name(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "whatever (1)")
    d = driver_file_for("OMS2MD1V100b 2026070210T11", external=tmp_path)
    assert (d.origin, d.has_ddi2) == ("external", True) and d.source.endswith("whatever (1).mdi2")


def test_external_overrides_bundled_and_mdi2_only_is_accepted(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "x", ddi2=False)
    d = driver_file_for("OMS2MD1V100b", external=tmp_path)
    assert d.origin == "external" and not d.has_ddi2 and d.dynamic == {} and d.diagnosis == []
    assert len(d.params) == 288


def test_duplicate_external_header_is_an_error(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "a")
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "b")
    with pytest.raises(ConfigError, match="duplicate"):
        scan_files(tmp_path)


def test_bad_external_file_is_skipped_and_reported(tmp_path):
    (tmp_path / "junk.mdi2").write_text("not,a,header\n", encoding="utf-8")
    r = scan_files(tmp_path)
    assert ("OMS2", "MD1", 100) in r.files and r.problems and "junk.mdi2" in r.problems[0]


def test_broken_external_body_raises_config_error_naming_the_file(tmp_path):
    # the scan checks only the header; a broken parameter row fails when the file is loaded
    (tmp_path / "broken.mdi2").write_text("Model,OMS2\nFW,MD1\nVersion,100\n01-01:,1\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="broken.mdi2"):
        driver_file_for("OMS2MD1V100b", external=tmp_path)


def test_other_series_firmware_matches_its_header(tmp_path):
    text = files("dexmart").joinpath("data", "driverlist", "OMS2MD1_V0100_Note_CH.mdi2")
    text = text.read_text(encoding="utf-8-sig")
    # anchored on the row keys: line 1 is "Profile,MD1,..."
    text = text.replace("\nModel,OMS2,", "\nModel,M01,", 1).replace("\nFW,MD1,", "\nFW,VDU1,", 1)
    text = text.replace("\nVersion,100,", "\nVersion,200,", 1)
    (tmp_path / "m01.mdi2").write_text(text, encoding="utf-8")
    assert driver_file_for("M01VDU1V0200b 2023120610 ", external=tmp_path) is not None
    assert driver_file_for("M01VDU1V02000", external=tmp_path) is None  # (?!\d)


def test_mdi2_suffix_is_case_insensitive_and_ddi2_pairs_by_stem(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "upper")
    (tmp_path / "upper.mdi2").rename(tmp_path / "upper.MDI2")
    d = driver_file_for("OMS2MD1V100b", external=tmp_path)
    assert d.has_ddi2 and d.source.endswith("upper.MDI2")


def test_missing_external_dir_falls_back_to_bundled(tmp_path):
    assert driver_file_for("OMJ1MD1V0100", external=tmp_path / "none").origin == "bundled"


def test_ddi2_pairs_by_header_not_by_name(tmp_path):
    """User 2026-10-19: control needs the .mdi2 and the .ddi2 of the same model; the file name does not count."""
    _copy_bundled(tmp_path, "OMS1MD1_V0101_Note_CH", "OMS1MD1_V0101_Note_CH", ddi2=False)
    src = files("dexmart").joinpath("data", "driverlist")
    wrong = src.joinpath("OMS1MD1_V0100_Note_CH.ddi2").read_text(encoding="utf-8-sig")
    (tmp_path / "OMS1MD1_V0101_Note_CH.ddi2").write_text(wrong, encoding="utf-8")  # V0100 data, V0101 name
    r = scan_files(tmp_path)
    assert r.files[("OMS1", "MD1", 101)].origin == "external" and r.files[("OMS1", "MD1", 101)].ddi2 is None
    assert any("does not match" in p for p in r.problems)
    right = src.joinpath("OMS1MD1_V0101_Note_CH.ddi2").read_text(encoding="utf-8-sig")
    (tmp_path / "other-name.ddi2").write_text(right, encoding="utf-8")
    assert scan_files(tmp_path).files[("OMS1", "MD1", 101)].ddi2.name == "other-name.ddi2"


def test_every_bundled_file_set_has_its_ddi2(tmp_path):
    r = scan_files(tmp_path / "none")
    assert r.problems == [] and all(f.ddi2 is not None for f in r.files.values())


def test_monitor_sections_are_kept_by_name():
    """K04MDS2 V0103+ files have Monitor sections named "HIMI, GW" and Motor1 instead of User/Engineer."""
    from dexmart.driverlist import parse_ddi2

    text = (
        'DataType,Monitor,"HIMI, GW",AL0\n'
        "Reg,Index,Item,Description,Type,Version\n"
        "4A00h,Data01,報警狀態,,Unsigned,\n"
        "DataEnd\n"
        "DataType,Monitor,Motor1,AL0\n"
        "Reg,Index,Item,Description,Type,Version\n"
        "4600h,Data01,馬達狀態,,Unsigned,\n"
        "4601h,Data02,速度,,Signed,\n"
        "DataEnd\n"
    )
    out = parse_ddi2(text)
    assert list(out["monitor"]) == ["HIMI, GW", "Motor1"]
    assert [i.key for i in out["monitor"]["Motor1"]] == ["Data01", "Data02"]
    assert out["monitor"]["Motor1"][1].signed and out["monitor_user"] == []


def test_bundled_monitor_sections_are_user_and_engineer():
    d = load_driver_file("OMS2", "MD1", 100)
    assert list(d.monitor) == ["User", "Engineer"]
    assert d.monitor["User"] is d.monitor_user and d.monitor["Engineer"] is d.monitor_engineer


def test_every_bundled_file_set_loads():
    from dexmart.driverlist import _load

    r = scan_files()
    assert len(r.files) >= 100 and all(_load(f).params for f in r.files.values())


@pytest.mark.parametrize(
    "name, lang",
    [
        ("OMS2MD1_V0101_Note_EN.mdi2", "EN"),
        ("E02VDU1_V0402_Note_CHS.mdi2", "CHS"),
        ("OMS2MD1_V0101_Note_CH.ddi2", "CH"),
        ("F02MDB_V0500_Note_CH-1.mdi2", "CH"),
        ("H05MDS1_V0300_CH_Node.mdi2", "CH"),
        ("I02MDS1_V0100_Note.mdi2", "CH"),
    ],
)
def test_file_language(name, lang):
    from dexmart.driverlist import file_language

    assert file_language(name) == lang


def test_english_texts_but_chinese_numbers(tmp_path):
    """Some EN files carry other ranges than their CH file; the language must never change a write range."""
    from dexmart import driverlist

    _copy_bundled(tmp_path, "OMS2MD1_V0101_Note_CH", "OMS2MD1_V0101_Note_CH")
    src = files("dexmart").joinpath("data", "driverlist")
    en = src.joinpath("OMS2MD1_V0101_Note_EN.mdi2").read_text(encoding="utf-8-sig")
    row = next(line for line in en.splitlines() if line.startswith("01-11:"))
    cells = row.split(",")
    cells[3] = "2"  # Max 5 -> 2 in the EN copy only
    (tmp_path / "OMS2MD1_V0101_Note_EN.mdi2").write_text(en.replace(row, ",".join(cells)), encoding="utf-8")
    en_ddi2 = src.joinpath("OMS2MD1_V0101_Note_EN.ddi2").read_text(encoding="utf-8-sig")
    (tmp_path / "OMS2MD1_V0101_Note_EN.ddi2").write_text(en_ddi2, encoding="utf-8")

    ch = load_driver_file("OMS2", "MD1", 101, external=tmp_path)
    driverlist.set_language("EN")
    d = load_driver_file("OMS2", "MD1", 101, external=tmp_path)
    assert d.params["01-11"].name.startswith("M1: Control Mode") and d.params["01-11"].max == 5
    assert d.params["01-18"].reserved and ch.params["01-18"].reserved  # "Reserved" counts as 保留
    assert [(p.default, p.max, p.min) for p in d.params.values()] == [
        (p.default, p.max, p.min) for p in ch.params.values()
    ]
    assert d.monitor_user[0].name != ch.monitor_user[0].name and d.monitor["User"] is d.monitor_user
    assert [i.signed for i in d.monitor_user] == [i.signed for i in ch.monitor_user]
    driverlist.set_language("CHS")  # no CHS file: CH texts
    assert (
        load_driver_file("OMS2", "MD1", 101, external=tmp_path).params["01-11"].name
        == ch.params["01-11"].name
    )


def test_two_files_of_one_language_and_header_are_a_duplicate(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0101_Note_EN", "a_EN")
    _copy_bundled(tmp_path, "OMS2MD1_V0101_Note_EN", "b_EN")
    with pytest.raises(ConfigError, match="duplicate"):
        scan_files(tmp_path)


def test_motor_reloads_texts_after_a_language_change():
    from dexmart import driverlist
    from dexmart.models import ModelSpec, load_params
    from dexmart.motor import Motor
    from dexmart.session import Session
    from dexmart.transport.mock import MockDrive, MockTransport

    session = Session(
        MockTransport([MockDrive(6, firmware_version="OMS2MD1V101b 2026110110")]), sdo_timeout=0.2
    )
    try:
        motor = Motor(session, 6, ModelSpec(name="T", peak_torque_nm=1.0), load_params())
        ch_name, ch_max = motor.driver.params["01-11"].name, motor.catalog["01-11"].raw_max
        driverlist.set_language("EN")
        motor.reload_driver_texts()
        assert ch_name != "M1: Control Mode" and motor.driver.params["01-11"].name == "M1: Control Mode"
        assert motor.catalog["01-11"].name == "M1: Control Mode" and motor.catalog["01-11"].raw_max == ch_max
    finally:
        session.close()


@pytest.mark.parametrize("model, version", [("OMS2", 101), ("OMJ1", 101), ("OM21", 101), ("RMS1", 101)])
def test_new_files_with_max_5_still_offer_mit(model, version):
    """The 2026-11-11 files list 6 = MIT_Mode in 01-11 but give Max 5 (user 2026-11-11: let 6 through)."""
    from dexmart.catalog import build_catalog
    from dexmart.models import load_params

    d = load_driver_file(model, "MD1", version)
    entry = build_catalog(d, load_params())["01-11"]
    assert d.params["01-11"].max == 5 and 6 in entry.enum and entry.check_raw(6) == 6
    assert entry.description.count("MIT_Mode") == 1


def test_language_never_changes_a_catalog_number():
    """Reviewer 2026-11-11: I04VDU1 V0503 02-21..23 are plain rows in CH but "Reserved" in EN."""
    from dexmart import driverlist
    from dexmart.catalog import build_catalog
    from dexmart.models import load_params

    overlay = load_params()

    def numbers():
        out = {}
        for key, found in scan_files().files.items():
            d = driverlist._load(found)
            for pid, e in build_catalog(d, overlay).items():
                out[key, pid] = (e.raw_min, e.raw_max, e.default, e.check_drive_range, e.enum, e.eep_modbus)
            for g, items in d.monitor.items():
                out[key, g] = [(i.key, i.modbus, i.signed) for i in items]
        return out

    ch = numbers()
    for code in ("EN", "CHS"):
        driverlist.set_language(code)
        assert numbers() == ch, code
