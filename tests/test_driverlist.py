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


def test_driver_file_keeps_its_positional_field_order():
    from dataclasses import fields

    from dexmart.driverlist import DriverFile

    assert [f.name for f in fields(DriverFile)][-3:] == ["optables", "hw_info", "watch_page"]


def test_a_column_group_without_pages_is_skipped_before_its_cells_are_read():
    from dexmart.driverlist import _pages

    header = ["Reg", "Index", "Page", "0", "Type", "Page", "", "Type"]
    row = ["8100h", "HW01", "name", "text", "Unsigned"]  # no cells for the second group
    assert sorted(_pages(header, [row])) == [0]


def test_hw_info_address_accepts_only_region_81h_rows():
    from dexmart.monitor import hw_info_address

    assert hw_info_address(0x811F) == (0x3081, 0x20)
    for bad in (0x8120, 0x8200, 0x4510):
        with pytest.raises(ConfigError):
            hw_info_address(bad)


def test_oms2_hw_info_pages_and_watch_page():
    d = driver_file_for("OMS2MD1V100b 2026070210T11")
    assert d.watch_page == 0x4510  # .ddi2 Dynamic "WatchPage Address": RAM 09-17 (3045h sub 11h)
    assert sorted(d.hw_info) == list(range(11))
    bus = d.hw_info[0][2]
    assert (bus.key, bus.modbus, bus.name, bus.description) == ("HW03", 0x8102, "BusV校正值1", "單位：0.01V")
    assert d.hw_info[1][2].name == "MosOT過溫值" and d.hw_info[2] is d.hw_info[10]
    assert d.hw_info[0][0].name == "-"


def test_every_bundled_ddi2_has_hw_info_as_a_hmi_reads_it():
    """A_HMI shows pages 0..TotalPages (Advance_L1.h, `i <= Total_Pages`) and reads row n at 8100h + n."""
    import re

    from dexmart import driverlist
    from dexmart.driverlist import _load

    for lang in ("CH", "EN"):
        driverlist.set_language(lang)
        try:
            for key, found in scan_files().files.items():
                text = found.ddi2.read_text("utf-8-sig")
                total = int(re.search(r"^DataType,HWInfor,TotalPages,(\d+)", text, re.M)[1])
                d = _load(found)
                assert sorted(d.hw_info) == list(range(total + 1)), (lang, key)
                rows = [[(i.key, i.modbus) for i in items] for items in d.hw_info.values()]
                assert all(r == rows[0] for r in rows), (lang, key)
                assert [m for _, m in rows[0]] == [0x8100 + n for n in range(len(rows[0]))], (lang, key)
                assert d.watch_page in (0x4508, 0x4509, 0x450A, 0x4510), (lang, key)
        finally:
            driverlist.set_language("CH")


def test_hw_info_follows_the_text_language():
    from dexmart import driverlist

    driverlist.set_language("EN")
    try:
        d = load_driver_file("OMS2", "MD1", 101)
    finally:
        driverlist.set_language("CH")
    assert d.hw_info[0][2].name == "BusV Calibration Value 1"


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


def test_external_files_in_series_subfolders_are_found(tmp_path):
    (tmp_path / "OMS2MD1").mkdir()
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "OMS2MD1/OMS2MD1_V0100_Note_CH")
    d = driver_file_for("OMS2MD1V100b", external=tmp_path)
    assert (d.origin, d.has_ddi2) == ("external", True)
    assert d.source == str(tmp_path / "OMS2MD1" / "OMS2MD1_V0100_Note_CH.mdi2")


def test_top_level_and_subfolder_files_are_both_used(tmp_path):
    (tmp_path / "OMS2MD1").mkdir()
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "OMS2MD1/OMS2MD1_V0100_Note_CH")
    _copy_bundled(tmp_path, "OMS1MD1_V0101_Note_CH", "new firmware")
    r = scan_files(tmp_path)
    assert r.problems == []
    assert r.files[("OMS2", "MD1", 100)].mdi2 == tmp_path / "OMS2MD1" / "OMS2MD1_V0100_Note_CH.mdi2"
    assert r.files[("OMS1", "MD1", 101)].mdi2 == tmp_path / "new firmware.mdi2"
    assert r.files[("OMS1", "MD1", 101)].origin == "external"


@pytest.mark.parametrize("first, second", [("A/x", "B/x"), ("x", "A/x")])
def test_same_header_in_two_folders_is_a_duplicate_naming_both(tmp_path, first, second):
    for stem in (first, second):
        (tmp_path / stem).parent.mkdir(exist_ok=True)
        _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", stem)
    with pytest.raises(ConfigError, match="duplicate") as exc:
        scan_files(tmp_path)
    assert f"{first}.mdi2" in str(exc.value) and f"{second}.mdi2" in str(exc.value)


def test_ddi2_pairs_by_header_across_folders_same_folder_first(tmp_path):
    (tmp_path / "A").mkdir()
    (tmp_path / "B").mkdir()
    _copy_bundled(tmp_path, "OMS1MD1_V0101_Note_CH", "x", ddi2=False)
    ddi2 = files("dexmart").joinpath("data", "driverlist", "OMS1MD1_V0101_Note_CH.ddi2")
    (tmp_path / "A" / "data.ddi2").write_text(ddi2.read_text(encoding="utf-8-sig"), encoding="utf-8")
    assert scan_files(tmp_path).files[("OMS1", "MD1", 101)].ddi2 == tmp_path / "A" / "data.ddi2"
    # the same stem in two folders: the .mdi2's own folder wins, though A/ sorts first
    (tmp_path / "x.mdi2").rename(tmp_path / "B" / "x.mdi2")
    for folder in ("A", "B"):
        (tmp_path / folder / "x.ddi2").write_text(ddi2.read_text(encoding="utf-8-sig"), encoding="utf-8")
    assert scan_files(tmp_path).files[("OMS1", "MD1", 101)].ddi2 == tmp_path / "B" / "x.ddi2"


def test_same_file_name_in_two_folders_with_other_headers_is_not_a_mismatch(tmp_path):
    for folder, stem in (("A", "OMS1MD1_V0100_Note_CH"), ("B", "OMS1MD1_V0101_Note_CH")):
        (tmp_path / folder).mkdir()
        _copy_bundled(tmp_path, stem, f"{folder}/same")
    r = scan_files(tmp_path)
    assert r.problems == []
    assert r.files[("OMS1", "MD1", 100)].ddi2 == tmp_path / "A" / "same.ddi2"
    assert r.files[("OMS1", "MD1", 101)].ddi2 == tmp_path / "B" / "same.ddi2"


def test_problems_name_the_path_inside_the_folder(tmp_path):
    (tmp_path / "OMS2MD1" / "old").mkdir(parents=True)
    (tmp_path / "OMS2MD1" / "junk.mdi2").write_text("not,a,header\n", encoding="utf-8")
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "OMS2MD1/old/deep")
    r = scan_files(tmp_path)
    assert ("OMS2", "MD1", 100) in r.files and r.files[("OMS2", "MD1", 100)].origin == "bundled"
    junk, deep = sorted(r.problems)
    assert junk.startswith("OMS2MD1/junk.mdi2: ")
    assert deep.startswith("OMS2MD1/old: ")  # two levels down is not read, and says so


def test_scan_of_a_mixed_folder_pairs_and_reports_in_order(tmp_path):
    """Subfolders, two languages, a .ddi2 with another header and a junk file: the scan's result and its
    problems, in order. Frozen from the scan before it indexed the .ddi2 files (2026-11-27)."""
    from dexmart import driverlist

    for folder in ("A", "B", "C"):
        (tmp_path / folder).mkdir()
    _copy_bundled(tmp_path, "OMS1MD1_V0101_Note_CH", "OMS1MD1_V0101_Note_CH")
    _copy_bundled(tmp_path, "OMS1MD1_V0101_Note_EN", "C/OMS1MD1_V0101_Note_EN")
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "A/x", ddi2=False)
    src = files("dexmart").joinpath("data", "driverlist")
    for name, data in (
        ("A/x", "OMS1MD1_V0100_Note_CH"),
        ("B/x", "OMS2MD1_V0100_Note_CH"),
        ("B/y", "OMS2MD1_V0100_Note_CH"),
    ):
        (tmp_path / f"{name}.ddi2").write_text(
            src.joinpath(f"{data}.ddi2").read_text(encoding="utf-8-sig"), encoding="utf-8"
        )
    _copy_bundled(tmp_path, "OMS1MD1_V0100_Note_EN", "C/z", ddi2=False)
    (tmp_path / "C" / "z.ddi2").write_text("not,a,header\n", encoding="utf-8")
    (tmp_path / "junk.mdi2").write_text("not,a,header\n", encoding="utf-8")

    def rel(p):
        return None if p is None else p.relative_to(tmp_path).as_posix()

    driverlist.set_language("EN")
    r = scan_files(tmp_path)
    external = {h: f for h, f in r.files.items() if f.origin == "external"}
    assert {h: tuple(map(rel, (f.mdi2, f.ddi2, f.text_mdi2, f.text_ddi2))) for h, f in external.items()} == {
        ("OMS1", "MD1", 100): ("C/z.mdi2", "A/x.ddi2", None, None),
        ("OMS1", "MD1", 101): (
            "OMS1MD1_V0101_Note_CH.mdi2",
            "OMS1MD1_V0101_Note_CH.ddi2",
            "C/OMS1MD1_V0101_Note_EN.mdi2",
            "C/OMS1MD1_V0101_Note_EN.ddi2",
        ),
        ("OMS2", "MD1", 100): ("A/x.mdi2", "B/x.ddi2", None, None),
    }
    assert r.problems == [
        "C/z.ddi2: no Model, FW or Version row in the first 8 rows",
        "A/x.ddi2: header OMS1MD1 V0100 does not match A/x.mdi2; not used",
        "junk.mdi2: no Model, FW or Version row in the first 8 rows",
    ]
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "B/x", ddi2=False)
    with pytest.raises(ConfigError) as exc:
        scan_files(tmp_path)
    assert str(exc.value) == "duplicate driver file for OMS2MD1 V0100: A/x.mdi2 and B/x.mdi2"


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


@pytest.mark.parametrize("lang", ["EN", "CHS"])
def test_bundled_translations_sit_on_their_own_rows(lang):
    """RD's OMS2MD1 and RMS1MD1 V0101 EN files had names one or two rows off (repaired 2026-11-17)."""
    from dataclasses import replace

    from dexmart import driverlist
    from dexmart.driverlist import _text, misaligned_groups, parse_group_titles, parse_mdi2

    driverlist.set_language(lang)
    sets = [f for f in scan_files().files.values() if f.text_mdi2 is not None]
    assert sets
    for found in sets:
        base, other = _text(found.mdi2), _text(found.text_mdi2)
        params, texts = parse_mdi2(base)[1], parse_mdi2(other)[1]
        texts = {
            pid: replace(p, name=texts[pid].name, description=texts[pid].description)
            for pid, p in params.items()
            if pid in texts
        }
        bad = misaligned_groups(params, parse_group_titles(base), texts, parse_group_titles(other))
        assert not bad, (found.text_mdi2.name, bad)
        if found.text_ddi2 is not None:  # monitor, history and diagnosis: reserved items in the same places
            key = (found.model, found.fw, found.version)
            there = {(i.key, i.modbus): i.name for i in _monitor_items(load_driver_file(*key))}
            driverlist.set_language("CH")
            here = {(i.key, i.modbus): i.name for i in _monitor_items(load_driver_file(*key))}
            driverlist.set_language(lang)
            off = [k for k in here if (here[k] == "-") != (there[k] == "-")]
            assert not off, (found.text_ddi2.name, off)


def test_every_bundled_file_has_english_texts():
    """User 2026-11-17: the offline view in English showed Chinese for every drive family without an EN file."""
    import re

    from dexmart import driverlist
    from dexmart.driverlist import _load

    cjk = re.compile("[\u4e00-\u9fff]")
    driverlist.set_language("EN")
    for key, found in scan_files().files.items():
        assert found.text_mdi2 is not None and (found.ddi2 is None or found.text_ddi2 is not None), key
        d = _load(found)
        texts = [p.name + p.description for p in d.params.values()] + list(d.groups.values())
        texts += [i.name for i in _monitor_items(d)]
        assert not [t for t in texts if cjk.search(t)], key


def _monitor_items(d):
    groups = [*d.monitor.values(), d.alarm_history, d.com_error_history, d.diagnosis]
    return [i for items in groups for i in items]


def test_a_misaligned_translation_group_keeps_the_base_language(tmp_path):
    from dexmart import driverlist

    _copy_bundled(tmp_path, "OMS2MD1_V0101_Note_CH", "OMS2MD1_V0101_Note_CH")
    src = files("dexmart").joinpath("data", "driverlist")
    en = src.joinpath("OMS2MD1_V0101_Note_EN.mdi2").read_text(encoding="utf-8-sig")
    # group 2 as RD's file had it: the section row carries the first name; group 3: a name on a reserved row
    assert ",2,General," in en and "\n03-16:" in en
    en = en.replace(",2,General,", ",Speed Control Upper Limit,Upper limit,")
    row = next(line for line in en.splitlines() if line.startswith("03-16:"))
    en = en.replace(row, row.replace(",-,Reserved,", ",M1: Something,Unit: 1ms,"))
    (tmp_path / "OMS2MD1_V0101_Note_EN.mdi2").write_text(en, encoding="utf-8")

    ch = load_driver_file("OMS2", "MD1", 101, external=tmp_path)
    driverlist.set_language("EN")
    d = load_driver_file("OMS2", "MD1", 101, external=tmp_path)
    assert d.params["01-11"].name == "M1: Control Mode" and d.params["04-01"].name != ch.params["04-01"].name
    for pid in ("02-01", "02-02", "03-01", "03-16"):
        assert d.params[pid].name == ch.params[pid].name
    assert d.groups[2] == ch.groups[2]


def test_bundled_english_names_of_the_repaired_files():
    from dexmart import driverlist

    driverlist.set_language("EN")
    for model in ("OMS2", "RMS1"):
        p = load_driver_file(model, "MD1", 101).params
        assert p["02-01"].name.endswith("Upper Limit") and p["05-23"].name == "CAN Communication Timeout"
        assert p["06-01"].name.startswith("X0") and p["07-01"].name == "M1: Control Algorithm"
        assert p["09-19"].name == "RS485/CAN ID" and p["09-32"].name == "RS485/CAN Selection"


def test_every_joint_module_file_has_english_texts():
    """User 2026-11-17: parameter texts follow the interface language. RD supplied EN files for OMS2 V0101 and
    RMS1 V0101 only; the others were made from their own CH files (same rows and numbers, texts translated)."""
    import re

    from dexmart import driverlist
    from dexmart.catalog import MIT_FILES, build_catalog
    from dexmart.models import load_params

    cjk = re.compile(r"[\u4e00-\u9fff]")
    for key in sorted(MIT_FILES):
        ch = load_driver_file(*key)
        driverlist.set_language("EN")
        en = load_driver_file(*key)
        notes = [e.description for e in build_catalog(en, load_params()).values()]  # MIT notes follow it too
        driverlist.set_language("CH")
        texts = notes + [t for p in en.params.values() for t in (p.name, p.description)]
        texts += [t for i in _monitor_items(en) for t in (i.name, i.description)]
        texts += [t for items in en.dynamic.values() for i in items for t in (i.name, i.description)]
        texts += [i.source for i in en.diagnosis]
        assert not [t for t in texts if cjk.search(t)], key
        numbers = [[(p.default, p.max, p.min, p.reserved) for p in d.params.values()] for d in (ch, en)]
        assert numbers[0] == numbers[1], key
        assert any(cjk.search(i.source) for i in ch.diagnosis)  # the Chinese load keeps its own source texts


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


def test_bundled_files_are_trusted():
    assert load_driver_file("OMS2", "MD1", 100).published


def test_an_exact_copy_of_a_published_file_is_trusted_even_with_a_bom_and_crlf(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "copy")
    for name in ("copy.mdi2", "copy.ddi2"):
        path = tmp_path / name
        path.write_bytes(
            b"\xef\xbb\xbf" + path.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8")
        )
    d = driver_file_for("OMS2MD1V100b", external=tmp_path)
    assert d.origin == "external" and d.published


def test_an_edited_external_file_is_not_trusted(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "edited")
    path = tmp_path / "edited.mdi2"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("01-03:,40,40,40,2", "01-03:,40,40,400,2", 1), encoding="utf-8")
    d = driver_file_for("OMS2MD1V100b", external=tmp_path)
    assert d.origin == "external" and d.params["01-03"].max == 400 and not d.published


def test_an_edited_ddi2_alone_makes_the_file_set_untrusted(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "edited")
    path = tmp_path / "edited.ddi2"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("單位: RPM", "單位: rpm", 1), encoding="utf-8")
    d = driver_file_for("OMS2MD1V100b", external=tmp_path)
    assert d.has_ddi2 and not d.published


def test_the_offline_list_marks_an_unpublished_external_file(tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist
    from dexmart_hmi.pages import offline_files

    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "edited")
    path = tmp_path / "edited.mdi2"
    path.write_text(path.read_text(encoding="utf-8").replace("M1: 馬達極數", "M1: 極數", 1), encoding="utf-8")
    _copy_bundled(tmp_path, "OMS1MD1_V0101_Note_CH", "copy")
    monkeypatch.setattr(driverlist, "EXTERNAL_DIR", tmp_path)
    labels = offline_files()[0]
    assert "OMS2MD1 V0100（外部，未驗證）" in labels and "OMS1MD1 V0101（外部）" in labels


def test_a_published_mdi2_copied_as_the_ddi2_is_not_published(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "x", ddi2=False)
    (tmp_path / "x.ddi2").write_bytes((tmp_path / "x.mdi2").read_bytes())
    try:
        d = driver_file_for("OMS2MD1V100b", external=tmp_path)
    except ConfigError:
        return
    assert d.origin == "external" and not d.published


def test_the_published_check_uses_the_text_that_was_parsed(tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist

    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "x")
    real = driverlist._text
    reads = {"x.mdi2": 0}

    def text(path):
        out = real(path)
        if str(path).endswith("x.mdi2"):
            reads["x.mdi2"] += 1
            if reads["x.mdi2"] == 2:  # read 1 is the scan's header check, read 2 the parse
                return out.replace("M1: 馬達極數", "M1: 馬達極數 (edited)", 1)
        return out

    monkeypatch.setattr(driverlist, "_text", text)
    d = driver_file_for("OMS2MD1V100b", external=tmp_path)
    assert d.params["01-03"].name.endswith("(edited)") and not d.published


def test_a_file_whose_header_changed_after_the_scan_is_refused(tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist

    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "x")
    other = files("dexmart").joinpath("data", "driverlist")
    swapped = next(p for p in other.iterdir() if p.name.endswith("_CH.ddi2") and "OMS2MD1" not in p.name)
    real = driverlist._text
    reads = {"n": 0}

    def text(path):
        if str(path).endswith("x.ddi2"):
            reads["n"] += 1
            if reads["n"] == 2:  # read 1 is the scan's header check, read 2 the parse
                return real(swapped)
        return real(path)

    monkeypatch.setattr(driverlist, "_text", text)
    with pytest.raises(ConfigError, match="header"):
        driver_file_for("OMS2MD1V100b", external=tmp_path)


def test_the_published_list_ships_in_the_package_and_the_frozen_build():
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]
    assert "data/driverlist-trusted.txt" in data["dexmart"]
    spec = (root / "packaging" / "dexmart_hmi.spec").read_text().splitlines()
    assert 'DEXMART_DATA += ["data/driverlist-trusted.txt"]' in spec


def test_a_missing_published_list_makes_external_files_unpublished(tmp_path, monkeypatch):
    import dexmart.driverlist as driverlist

    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "copy")
    monkeypatch.setattr(driverlist, "TRUSTED_LIST", "no-such-list.txt")
    driverlist.published_hashes.cache_clear()
    try:
        d = driver_file_for("OMS2MD1V100b", external=tmp_path)
        assert d.origin == "external" and not d.published
        assert load_driver_file("OMS2", "MD1", 100).published
    finally:
        driverlist.published_hashes.cache_clear()


def test_the_trusted_list_names_every_bundled_file():
    import subprocess
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "scripts/driverlist_trusted.py", "--check"], cwd=root, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
