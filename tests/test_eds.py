"""EDS reader (dexmart.eds): the bundled files, the tolerant parser, file choice by firmware, and the rule
that says which objects are parameters the 參數 page can write. No bus except the two Motor.read_object tests
(mock)."""

import threading
import time
from collections import Counter
from importlib.resources import files

import pytest

from dexmart import eds
from dexmart.driverlist import driver_file_for
from dexmart.errors import ConfigError, SdoAbortError
from dexmart.params import ParamId, parameter_at

FW = "OMS2MD1V100b 2026070210T11"
BUNDLED = sorted(
    p.name for p in files("dexmart").joinpath("data", "eds").iterdir() if p.name.endswith(".eds")
)


def _entries(dictionary):
    return [e for o in dictionary.objects.values() for e in o.entries]


def test_thirteen_files_are_bundled_and_none_from_the_old_folder():
    assert len(BUNDLED) == 13
    found = eds.scan(external=None)
    assert found.problems == []
    assert sorted(f.name for f in found.files) == BUNDLED
    assert {f.model for f in found.files} == {
        "OMS2MD1",
        "OMS1MD1",
        "RMS1MD1",
        "J06VDU1",
        "I04VDU1",
        "M01VDU1",
    }
    assert all(f.origin == "bundled" for f in found.files)


def test_the_files_ship_in_the_package_and_the_frozen_build():
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    data = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]
    assert "data/eds/*.eds" in data["dexmart"]
    spec = (root / "packaging" / "dexmart_hmi.spec").read_text().splitlines()
    assert 'DEXMART_DATA += ["data/eds/*.eds"]' in spec  # the whole line: not a comment


@pytest.mark.parametrize("name", BUNDLED)
def test_every_bundled_file_parses_without_a_problem(name):
    found = next(f for f in eds.scan().files if f.name == name)
    dictionary = eds.load(found)
    assert dictionary.problems == ()
    assert dictionary.objects and list(dictionary.objects) == sorted(dictionary.objects)
    for obj in dictionary.objects.values():
        assert obj.name and obj.kind in ("VAR", "ARRAY", "RECORD") and obj.entries
        assert [e.sub for e in obj.entries] == sorted({e.sub for e in obj.entries})
        for e in obj.entries:
            assert e.index == obj.index and e.name and e.type_name
            assert e.access in ("ro", "rw", "rww", "wo", "const")


def test_oms2md1_v0100_counts():
    d = eds.dictionary_for(FW)
    assert (d.file.model, d.file.version, d.file.revision, d.file.date) == ("OMS2MD1", 100, "", "20260506")
    by_range = Counter(index >> 12 for index in d.objects)
    assert len(d.objects) == 156 and by_range == {1: 33, 3: 53, 6: 70}
    subs = [e for o in d.objects.values() if not o.is_var for e in o.entries]
    assert len(subs) == 1802
    assert Counter(e.access for e in _entries(d)) == {"ro": 1111, "rww": 581, "rw": 178, "wo": 6, "const": 3}
    assert Counter(o.kind for o in d.objects.values()) == {"VAR": 77, "ARRAY": 61, "RECORD": 18}


def test_objects_and_sub_indexes_carry_what_the_file_says():
    d = eds.dictionary_for(FW)
    name = d.objects[0x1008]
    assert name.is_var and name.name == "Manufacturer Device Name"
    assert [(e.sub, e.type_name, e.access) for e in name.entries] == [(0, "VISIBLE_STRING", "const")]
    p1 = d.objects[0x3001]
    assert p1.kind == "ARRAY" and p1.name == "Dexmart - P1 Parameter Value" and len(p1.entries) == 33
    assert [e.sub for e in p1.entries] == list(range(33))  # 3001sub20 is sub-index 20h = 32
    assert (p1.entries[0].name, p1.entries[0].type_name, p1.entries[0].access) == (
        "NrOfObjects",
        "UNSIGNED8",
        "ro",
    )
    assert (p1.entries[1].name, p1.entries[1].type_name, p1.entries[1].access) == (
        "M1: Motor-Sensor Type",
        "UNSIGNED16",
        "rww",
    )
    command = d.objects[0x300A].entries[0]
    assert command.access == "wo" and not command.readable
    assert d.objects[0x6040].entries[0].readable


def test_lines_without_a_key_are_remarks_of_the_entry_above():
    """The files carry text between sections: `Reserved` after 1006h, the mapped object after a PDO mapping
    entry, `0000h =Alarm Reset` under 300Ah. They are remarks, not problems."""
    d = eds.dictionary_for(FW)
    assert d.objects[0x1006].entries[0].notes == ("Reserved",)
    assert d.objects[0x1017].entries[0].notes == (
        "Initial value =Read from parameter 09-29 during power-up.",
    )
    assert (
        d.objects[0x300A].entries[0].notes[0] == "0000h =Alarm Reset"
        and len(d.objects[0x300A].entries[0].notes) == 4
    )
    assert d.objects[0x1A03].entries[1].notes == ("BusV",)
    assert d.objects[0x1000].entries[0].notes == () and d.objects[0x1A03].notes == ()
    two_motor = eds.dictionary_for(
        "I04VDU1V503 20251210"
    )  # a remark under an ARRAY head stays with the object
    assert two_motor.objects[0x1003].notes == ("( alarm_m1 << 24 ) | ( alarm_m0 << 16 ) | error_code",)


def test_the_two_variants_of_a_firmware_differ_only_in_default_values():
    """So which one the tab shows changes nothing it displays (it has no default column)."""
    by_firmware = {}
    for f in eds.scan().files:
        by_firmware.setdefault((f.model, f.version), []).append(f)
    pairs = [group for group in by_firmware.values() if len(group) > 1]
    assert len(pairs) == 5 and all(len(group) == 2 for group in pairs)
    for a, b in pairs:
        da, db = eds.load(a), eds.load(b)
        strip = lambda d: [(e.index, e.sub, e.name, e.data_type, e.access, e.notes) for e in _entries(d)]  # noqa: E731
        assert strip(da) == strip(db)
        assert [(o.index, o.name, o.object_type) for o in da.objects.values()] == [
            (o.index, o.name, o.object_type) for o in db.objects.values()
        ]
        assert [e.default for e in _entries(da)] != [e.default for e in _entries(db)]


def test_file_for_a_firmware_and_the_variant_it_picks():
    f = eds.eds_file_for(FW)
    assert f.name == "OMS2MD1_V0100_20260506_R10_CIA402CAN.eds"  # of two variants: CiA 402 first, by name
    assert eds.eds_file_for("M01VDU1V300 20250711").name == "M01VDU1_V0300_20250711_R10.eds"
    assert eds.eds_file_for("OMS2MD1V1000").version == 100  # no V1000 file: the nearest, see below
    assert eds.eds_file_for("UNKNOWN") is None and eds.dictionary_for("") is None


def test_a_revision_letter_in_the_file_name_matches_like_the_firmware_string():
    assert eds.parse_name("J06VDU1_V0204b_20251125_R10_Cia402_CAN.eds") == (
        "J06VDU1",
        204,
        "b",
        "20251125",
        "Cia402_CAN",
    )
    assert eds.parse_name("OMS2MD1_V0100_20260506_R10_MultiCMD.eds") == (
        "OMS2MD1",
        100,
        "",
        "20260506",
        "MultiCMD",
    )
    assert eds.parse_name("M01VDU1_V0300_20250711_R10.eds") == ("M01VDU1", 300, "", "20250711", "")
    assert eds.parse_name("notes.eds") is None and eds.parse_name("OMS2MD1_V0100.eds") is None
    f = eds.eds_file_for("J06VDU1V204b 2025112510T11")
    assert f.name == "J06VDU1_V0204b_20251125_R10_Cia402_CAN.eds" and f.revision == "b"
    assert eds.eds_file_for("J06VDU1V2040").name == f.name  # no V2040 file: the nearest older one


V101 = "OMS2MD1V101b 2026112010T2"  # the bench PJI106 of 2026-11-27; no V0101 EDS is bundled


def test_a_version_without_a_file_takes_the_same_model_s_nearest_older_file():
    f = eds.eds_file_for(V101)
    assert f.name == "OMS2MD1_V0100_20260506_R10_CIA402CAN.eds" and f.origin == "bundled"
    assert eds.dictionary_for(V101).file == f
    assert eds.eds_file_for("J06VDU1V203 2025010110T1").name == "J06VDU1_V0202_20230518_R10.eds"
    assert eds.eds_file_for("I04VDU1V502").version == 501 and eds.eds_file_for("I04VDU1V9999").version == 503


def test_a_drive_older_than_every_file_takes_the_lowest_newer_one():
    assert eds.eds_file_for("OMS2MD1V99 2026010110T1").name == "OMS2MD1_V0100_20260506_R10_CIA402CAN.eds"
    assert eds.eds_file_for("J06VDU1V100").name == "J06VDU1_V0202_20230518_R10.eds"


def test_the_nearest_file_is_one_of_the_same_model_only():
    assert eds.eds_file_for("OMS3MD1V100 2026010110T1") is None
    assert (
        eds.eds_file_for("OMS1MD1V100").model == "OMS1MD1"
        and eds.eds_file_for("OMS2MD1V101").model == "OMS2MD1"
    )
    assert eds.eds_file_for("OMS2MD1 V101") is None and eds.eds_file_for("XOMS2MD1V101") is None


def test_an_older_file_wins_over_a_closer_newer_one(tmp_path):
    folder = tmp_path / "eds"
    _write(folder, "OMS2MD1_V0103_20270101_R10.eds")
    assert eds.eds_file_for("OMS2MD1V102", folder).version == 100  # V0100 is 2 below, V0103 only 1 above
    assert eds.eds_file_for("OMS2MD1V104", folder).version == 103


def test_the_nearest_version_keeps_the_external_and_variant_order(tmp_path):
    folder = tmp_path / "eds"
    _write(folder, "OMS2MD1_V0100_20270101_R10_MultiCMD.eds")  # sorts after the bundled CIA402CAN by name
    _write(folder, "OMS2MD1_V0099_20270101_R10.eds")
    assert eds.eds_file_for(V101, folder).source.endswith("OMS2MD1_V0100_20270101_R10_MultiCMD.eds")
    assert eds.eds_file_for(V101, folder).origin == "external"
    _write(folder, "OMS2MD1_V0101_20270101_R10.eds")
    assert eds.eds_file_for("OMS2MD1V1000", folder).version == 101  # V1000 is read as 1000, not as V100
    assert eds.eds_file_for("OMS2MD1V100b", folder).version == 100  # an exact file still wins


def test_an_older_eds_on_a_newer_drive_writes_only_what_the_drive_s_own_file_defines():
    """A V0100 EDS on a V0101 drive: the V0101 DRIVERLIST file alone decides which rows are parameters."""
    dictionary, driver = eds.dictionary_for(V101), driver_file_for(V101)
    assert dictionary.file.version == 100 and driver is not None
    writable = {eds.writable_parameter(e, driver) for e in _entries(dictionary)} - {None}
    assert writable and all(p in driver.params and not driver.params[p].reserved for p, _ in writable)
    assert {p for p, _ in writable} == {p for p, row in driver.params.items() if not row.reserved}
    reserved = [
        e
        for e in _entries(dictionary)
        if (at := parameter_at(e.index, e.sub)) and at[0] in driver.params and driver.params[at[0]].reserved
    ]
    assert len(reserved) > 100 and {e.access for e in reserved} & {"rw", "rww"}
    assert all(eds.writable_parameter(e, driver) is None for e in reserved)  # the EDS says rww: not enough
    assert all(eds.writable_parameter(e, None) is None for e in _entries(dictionary))
    for index in (0x6040, 0x300A, 0x3051, 0x1017):
        assert all(eds.writable_parameter(e, driver) is None for e in dictionary.objects[index].entries)


def _write(folder, name, text="[1000]\nParameterName=Device Type\nDataType=0x0007\nAccessType=ro\n"):
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")


def test_an_external_folder_adds_files_and_replaces_the_bundled_one(tmp_path):
    folder = tmp_path / "eds"
    _write(folder, "OMS2MD1_V0100_20270101_R10_CIA402CAN.eds")
    _write(folder, "OMS2MD1_V0101_20270101_R10.eds")
    found = eds.scan(folder)
    assert found.problems == []
    assert len(found.files) == 14  # one replaced, one added
    assert eds.eds_file_for(FW, folder).origin == "external"
    assert list(eds.dictionary_for(FW, folder).objects) == [0x1000]
    assert eds.dictionary_for("OMS2MD1V101b 2026111110T11", folder).file.source.endswith(
        "OMS2MD1_V0101_20270101_R10.eds"
    )
    assert eds.scan(tmp_path / "missing").problems == []  # no folder is not a problem


def test_an_external_file_is_taken_before_a_bundled_one_of_another_variant(tmp_path):
    two = tmp_path / "two"
    _write(two, "OMS2MD1_V0100_20270101_R10_MultiCMD.eds")  # the bundled CIA402CAN sorts before it
    assert eds.eds_file_for(FW, two).origin == "external"
    one = tmp_path / "one"
    _write(one, "M01VDU1_V0300_20270101_R10_CIA402CAN.eds")  # the bundled file has no variant
    assert eds.eds_file_for("M01VDU1V300 20250711", one).origin == "external"
    assert [f.origin for f in eds.scan(two).files if (f.model, f.version) == ("OMS2MD1", 100)] == [
        "external",
        "bundled",
    ]


def test_an_external_folder_reports_what_it_cannot_use(tmp_path):
    folder = tmp_path / "eds"
    _write(folder, "OMS2MD1_V0100_20270101_R10_MultiCMD.eds")
    _write(
        folder, "OMS2MD1_V0100_20260101_R10_MultiCMD.eds"
    )  # an older copy of the same firmware and variant
    _write(folder, "my notes.eds")
    found = eds.scan(folder)
    assert [f.date for f in found.files if f.origin == "external"] == ["20270101"]
    assert len(found.problems) == 2
    assert any("my notes.eds" in p for p in found.problems)
    assert any("OMS2MD1_V0100_20260101_R10_MultiCMD.eds" in p and "20270101" in p for p in found.problems)


def test_parse_reports_sections_it_cannot_read_and_keeps_the_rest():
    text = "\r\n".join(
        [
            "stray=1",
            "[FileInfo]",
            "FileName=x.eds",
            "[1000]",
            "ParameterName=Device Type",
            "ObjectType=0x7",
            "DataType=0x0007",
            "AccessType=ro",
            "[1001]",  # no ParameterName
            "DataType=0x0005",
            "AccessType=ro",
            "[1002]",  # no DataType
            "ParameterName=Status",
            "AccessType=ro",
            "[1018]",
            "ParameterName=Identity Object",
            "ObjectType=0x9",
            "SubNumber=3",  # two follow
            "[1018sub0]",
            "ParameterName=Number of elements",
            "DataType=0x0005",
            "AccessType=ro",
            "[1018sub1]",
            "ParameterName=Vendor ID",
            "DataType=0x0007",
            "AccessType=ro",
            "[2000sub1]",  # no [2000]
            "ParameterName=Orphan",
            "DataType=0x0007",
            "AccessType=ro",
            "[1000]",  # twice
            "ParameterName=Again",
            "DataType=0x0007",
            "AccessType=ro",
            "[Tools]",
            "Items=0",
            "[1003]",
            "ParameterName=Bad type",
            "DataType=sixteen",
            "AccessType=ro",
            "[1000sub1]",  # 1000h is a VAR
            "ParameterName=Under a VAR",
            "DataType=0x0007",
            "AccessType=ro",
        ]
    )
    objects, problems = eds.parse(text)
    assert list(objects) == [0x1000, 0x1018]
    assert objects[0x1000].name == "Device Type" and [e.sub for e in objects[0x1018].entries] == [0, 1]
    assert [e.sub for e in objects[0x1000].entries] == [0]
    assert len(problems) == 9
    for part in (
        "stray=1",
        "[1001]",
        "[1002]",
        "[1018]",
        "[2000sub1]",
        "[1000]",
        "[Tools]",
        "[1003]",
        "[1000sub1]",
    ):
        assert any(part in p for p in problems), part


def test_decode_follows_the_data_type():
    def entry(data_type):
        return eds.OdEntry(0x2000, 0, "x", data_type, "ro")

    assert entry(0x0006).decode(b"\xe8\x03") == 1000
    assert entry(0x0006).decode(b"\xe8\x03\x00\x00") == 1000  # the drive may answer in four bytes
    assert entry(0x0003).decode(b"\xfb\xff") == -5
    assert entry(0x0003).decode(b"\xfb\xff\xff\xff") == -5
    assert entry(0x0004).decode(b"\xfe\xff\xff\xff") == -2
    assert entry(0x0007).decode(b"\x92\x01\x02\x00") == 0x20192
    assert entry(0x0005).decode(b"\x07") == 7
    assert entry(0x0002).decode(b"\xff") == -1
    assert entry(0x0009).decode(b"01-OMS2C-N015RE\x00 ") == "01-OMS2C-N015RE"
    assert (
        entry(0x0005).decode(b"\x07\x01") == b"\x07\x01"
    )  # more than the type holds: the bytes as they came
    assert entry(0x0007).decode(b"\x01\x02") == b"\x01\x02"
    assert (
        entry(0x0008).decode(b"\x00\x00\x80\x3f") == b"\x00\x00\x80\x3f"
    )  # a type this reader does not decode


def test_the_write_range_is_the_data_type_narrowed_by_the_files_limits():
    d = eds.dictionary_for(FW)

    def bounds(index, sub=0):
        return next(e for e in d.objects[index].entries if e.sub == sub).value_range()

    assert bounds(0x1017) == (0, 0xFFFF)  # no limits in the file: the type's range
    assert bounds(0x1600) == (0, 8)
    assert bounds(0x1005) == (1, 0xFFFFFFFF)  # LowLimit alone
    assert bounds(0x1400, 1) == (1, 0xFFFFFFFF)
    assert bounds(0x6060) == (-128, 127)


_LIMITED = """
[2000]
ParameterName=x
DataType={type}
AccessType=rw
LowLimit={low}
HighLimit={high}
"""


@pytest.mark.parametrize(
    ("data_type", "low", "high", "want"),
    [
        ("0x0005", "0x02", "0x05", (2, 5)),
        ("0x0003", "-100", "100", (-100, 100)),
        ("0x0005", "5", "5", (5, 5)),
        ("0x0005", "6", "5", None),  # no value fits
        ("0x0005", "0", "256", None),  # a limit the type cannot hold
        ("0x0003", "0x8000", "0xFFFF", None),  # whether hex means two's complement here is not known
        ("0x0005", "$NODEID+1", "8", None),  # not a number
        ("0x0009", "0", "8", None),  # not an integer type
    ],
)
def test_limits_that_give_no_range_make_the_entry_unwritable_and_keep_it_readable(data_type, low, high, want):
    objects, problems = eds.parse(_LIMITED.format(type=data_type, low=low, high=high))
    [entry] = objects[0x2000].entries
    assert problems == [] and entry.readable and entry.value_range() == want
    if want is None:
        with pytest.raises(ConfigError):
            entry.encode(5)
    else:
        assert entry.encode(want[0]) == want[0] & 0xFFFF
        for outside in (want[0] - 1, want[1] + 1):
            with pytest.raises(ConfigError, match="outside"):
                entry.encode(outside)


def test_parameter_at_is_the_inverse_of_the_address_rule():
    for target in ("eep", "ram", "default", "max", "min"):
        for pid in ("01-01", "07-23", "09-32"):
            assert parameter_at(*ParamId.parse(pid).address(target)) == (pid, target)
    for index, sub in (
        (0x3001, 0),
        (0x3001, 33),
        (0x3000, 1),
        (0x300A, 0),
        (0x300A, 1),
        (0x3014, 0),
        (0x301E, 1),
    ):
        assert parameter_at(index, sub) is None, f"{index:04X}h:{sub}"
    for index in (0x1017, 0x3028, 0x303C, 0x3046, 0x3051, 0x6040):
        assert parameter_at(index, 1) is None


@pytest.mark.parametrize(
    ("index", "sub", "want"),
    [
        (0x3001, 0x01, ("01-01", "eep")),
        (0x303D, 0x01, ("01-01", "ram")),
        (0x3001, 0x0B, ("01-11", "eep")),
        (0x3045, 0x13, ("09-19", "ram")),
        (0x3001, 0x00, None),  # NrOfObjects
        (0x3008, 0x02, None),  # 08-02: reserved in the parameter file
        (0x3043, 0x17, None),  # RAM 07-23: reserved in the OMS2MD1 V0100 file (the 參數 page still writes it)
        (0x300B, 0x01, None),  # default table
        (0x3015, 0x01, None),  # max table
        (0x301F, 0x01, None),  # min table
        (0x300A, 0x00, None),  # maintenance commands (alarm reset, configure)
        (0x3014, 0x00, None),  # Net IO X
        (0x3046, 0x01, None),  # monitor data
        (0x3051, 0x01, None),  # Multi-Drive command
        (0x305B, 0x01, None),  # Multi-Drive Lite command
        (0x1017, 0x00, None),  # heartbeat time
        (0x1600, 0x01, None),  # RPDO mapping
        (0x6040, 0x00, None),  # controlword
        (0x6060, 0x00, None),  # mode of operation
        (0x60FF, 0x00, None),  # target velocity
        (0x607A, 0x00, None),  # target position
        (0x6071, 0x00, None),  # target torque
    ],
)
def test_only_named_eep_and_ram_parameters_are_writable(index, sub, want):
    d = eds.dictionary_for(FW)
    driver = driver_file_for(FW)
    entry = next(e for e in d.objects[index].entries if e.sub == sub)
    assert eds.writable_parameter(entry, driver) == want


def test_nothing_is_writable_without_a_parameter_file_or_against_the_access_type():
    d = eds.dictionary_for(FW)
    driver = driver_file_for(FW)
    entry = d.objects[0x3001].entries[1]
    assert eds.writable_parameter(entry, driver) == ("01-01", "eep")
    assert eds.writable_parameter(entry, None) is None
    for access in ("ro", "const", "wo", ""):
        read_only = eds.OdEntry(entry.index, entry.sub, entry.name, entry.data_type, access)
        assert eds.writable_parameter(read_only, driver) is None, access
    for index in (
        0x300B,
        0x3015,
        0x301F,
    ):  # a file that calls a Default, Max or Min row writable changes nothing
        wrong = eds.OdEntry(index, 1, entry.name, entry.data_type, "rw")
        assert eds.writable_parameter(wrong, driver) is None, f"{index:04X}h"
    writable = [e for e in _entries(d) if eds.writable_parameter(e, driver)]
    assert {e.index for e in writable} <= {*range(0x3001, 0x300A), *range(0x303D, 0x3046)}
    assert len(writable) == 2 * sum(not p.reserved for p in driver.params.values())


def test_read_object_returns_the_bytes_and_raises_the_abort(bench):
    motor, drive, *_ = bench
    assert motor.read_object(0x100A, 0) == FW.encode()
    drive.ram[(1, 11)] = 6
    assert motor.read_object(0x303D, 0x0B) == b"\x06\x00"
    with pytest.raises(SdoAbortError) as abort:
        motor.read_object(0x2FFF, 0)
    assert abort.value.code == 0x06020000


def test_a_slow_object_read_does_not_hold_up_mit_frames(bench):
    """An _op_lock holder blocks send_mit and can trip the watchdog: the tab's read must not be one."""
    motor, drive, *_ = bench
    motor.prepare()
    motor.enable()
    drive.inject = "sdo_timeout"  # the next SDO request gets no answer: 0.2 s, then the upload retry
    done = threading.Event()

    def read():
        motor.read_object(0x6041, 0)
        done.set()

    reader = threading.Thread(target=read)
    reader.start()
    slowest, sent = 0.0, 0
    try:
        while not done.is_set() and sent < 500:
            start = time.monotonic()
            motor.send_mit(0.0, 0.0, 0.0, 0.0, 0.0)
            slowest = max(slowest, time.monotonic() - start)
            sent += 1
            time.sleep(0.01)
    finally:
        reader.join(5)
        motor.disable()
    assert done.is_set() and sent >= 10  # the read really was slow, and frames went out meanwhile
    assert slowest < 0.05 and not motor.watchdog_tripped
