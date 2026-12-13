import sys
from pathlib import Path

import pytest

from dexmart.errors import ConfigError, SafetyError
from dexmart.snapshot import PELB_COLUMNS, Snapshot, load_pelb, save_pelb


def test_snapshot_diff_and_writable_values():
    a = Snapshot("ram", {"01-04": 4188, "07-23": 0, "10-01": 4})
    b = Snapshot("ram", {"01-04": 4000, "07-23": 0})
    assert a.diff(b) == [("01-04", 4188, 4000), ("10-01", 4, None)]
    assert a.writable_values() == {"01-04": 4188, "07-23": 0}


def test_snapshot_json_roundtrip(tmp_path):
    snap = Snapshot("eep", {"01-04": 4188}, firmware="OMS2MD1V100b", taken_at="2026-10-02T00:00:00Z")
    snap.save_json(tmp_path / "s.json")
    assert Snapshot.load_json(tmp_path / "s.json") == snap


def test_snapshot_json_optional_metadata_defaults(tmp_path):
    path = tmp_path / "s.json"
    path.write_text('{"target": "ram", "values": {"07-23": 65535}}', encoding="utf-8")
    assert Snapshot.load_json(path) == Snapshot("ram", {"07-23": 65535})


def test_read_all_every_target(bench):
    motor, drive, *_ = bench
    drive.ram[(1, 4)] = 4000
    ram = motor.read_all("ram")
    assert len(ram.values) == 288 and ram.values["01-04"] == 4000 and ram.target == "ram"
    assert ram.firmware == motor.identity.firmware_version and ram.taken_at
    assert motor.read_all("max").values["07-23"] == 0  # MIT ranges fixed on this firmware (bench 2026-10-05)
    assert motor.read_all("eep").diff(ram) == [
        ("01-04", 0, 4000)
    ]  # mock EEP starts at 0, not the file default


def test_write_many_writes_and_skips_unchanged(bench):
    motor, drive, *_ = bench
    drive.max.update(dict.fromkeys(((7, 23), (7, 24), (7, 25)), 0xFFFF))  # firmware with writable MIT ranges
    results = motor.write_many({"07-23": 33, "01-04": 4000}, "ram")
    assert [(r.id, r.status) for r in results] == [("01-04", "written"), ("07-23", "written")]
    assert (drive.ram[(1, 4)], drive.ram[(7, 23)]) == (4000, 33)
    again = motor.write_many({"07-23": 33}, "ram")
    assert [r.status for r in again] == ["unchanged"]


def test_write_many_validates_everything_before_sending(bench):
    motor, drive, transport, _ = bench
    motor.identity
    for values, target, error in (
        ({"01-04": 4000, "09-19": 99}, "ram", ConfigError),
        ({"01-04": 4000, "10-01": 1}, "ram", ConfigError),
        ({"01-04": 4000}, "eep", SafetyError),
    ):
        with pytest.raises(error):
            motor.write_many(values, target)
    assert not [f for f in transport.sent if f.data[:1] == b"\x2b"]
    assert drive.ram[(1, 4)] == 0


def test_write_many_stops_at_first_failure(bench):
    motor, drive, *_ = bench
    motor.identity
    drive.inject = "sdo_abort"  # hits the first read of the current value
    results = motor.write_many({"01-04": 4000, "05-23": 500}, "ram")
    assert [(r.id, r.status) for r in results] == [("01-04", "failed"), ("05-23", "not_run")]
    assert "abort" in results[0].error
    assert drive.ram[(5, 23)] == 0


PELB_SAMPLE = (
    "\tvalue\t\tdef\t\tmax\t\tmin\t\tRam\r\n"
    "01-01:\t28\t\t28\t\t65535\t\t0\t\t28\r\n"
    "01-11:\t0\t\t6\t\t6\t\t0\t\t0\r\n"
    "\tvalue\t\tdef\t\tmax\t\tmin\t\tRam\r\n"
    "10-01:\t4\t\t0\t\t0\t\t0\t\t0\r\n"
)  # rows copied from robot_dog/docs/evidence/106.PELB
REAL_PELB = Path(__file__).parent / "data" / "106.PELB"  # copy of robot_dog/docs/evidence/106.PELB


def _full_pelb(extra: str = "") -> str:
    """Groups 01..09 in full (A_HMI always writes them), the sample rows first, then `extra`."""
    rows = PELB_SAMPLE
    for g in range(1, 10):
        for i in range(1, 33):
            pid = f"{g:02d}-{i:02d}"
            if f"{pid}:" not in rows:
                rows += f"{pid}:\t0\t\t0\t\t0\t\t0\t\t0\r\n"
    return rows + extra


def test_load_pelb_sample(tmp_path):
    path = tmp_path / "a.PELB"
    path.write_bytes(_full_pelb().encode("ascii"))
    snaps = load_pelb(path)
    assert set(snaps) == set(PELB_COLUMNS)
    assert len(snaps["eep"].values) == 289  # 288 + 10-01
    assert (snaps["eep"].values["01-01"], snaps["eep"].values["01-11"], snaps["eep"].values["10-01"]) == (
        28,
        0,
        4,
    )
    assert (snaps["default"].values["01-11"], snaps["max"].values["01-11"]) == (6, 6)
    assert len(snaps["ram"].writable_values()) == 288  # group 10 is never written back


def test_load_pelb_rejects_truncated_and_non_ascii(tmp_path):
    path = tmp_path / "short.PELB"
    path.write_bytes(PELB_SAMPLE.encode("ascii"))
    with pytest.raises(ConfigError, match="truncated.*first 01-02"):
        load_pelb(path)
    path.write_bytes("01-01:\t28\t\t28\t\t65535\t\t0\t\t28 備註\r\n".encode())
    with pytest.raises(ConfigError, match="non-ASCII"):
        load_pelb(path)


@pytest.mark.parametrize(
    "bad, match",
    [
        ("01-01:\t28\t\t28\r\n01-01:\t1\t\t1\t\t1\t\t1\t\t1\r\n", ":1:"),
        ("01-01:\t28\t\t28\t\t65535\t\t0\t\t28\r\n01-01:\t28\t\t28\t\t65535\t\t0\t\t28\r\n", "duplicate"),
        ("hello\r\n", ":1:"),
        ("01-01:\t-1\t\t28\t\t65535\t\t0\t\t28\r\n", ":1:"),
    ],
)
def test_load_pelb_rejects_bad_files(tmp_path, bad, match):
    path = tmp_path / "bad.PELB"
    path.write_bytes(bad.encode("ascii"))
    with pytest.raises(ConfigError, match=match):
        load_pelb(path)


def test_load_real_106_pelb():
    snaps = load_pelb(REAL_PELB)
    assert len(snaps["eep"].values) == 384
    assert snaps["eep"].values["09-19"] == 6 and snaps["ram"].values["07-23"] == 32
    assert len(snaps["eep"].writable_values()) == 288


def test_pelb_roundtrip_from_drive(bench, tmp_path):
    motor, drive, *_ = bench
    drive.ram[(1, 4)] = 4000
    columns = motor.read_pelb_columns()
    save_pelb(tmp_path / "out.PELB", columns)
    raw = (tmp_path / "out.PELB").read_bytes()
    assert raw.count(b"\tvalue\t\tdef\t\tmax\t\tmin\t\tRam\r\n") == 9 and raw.endswith(b"\r\n")
    back = load_pelb(tmp_path / "out.PELB")
    assert all(back[c].values == columns[c].values for c in PELB_COLUMNS)
    assert back["ram"].values["01-04"] == 4000


def test_save_pelb_needs_every_column(tmp_path):
    with pytest.raises(ConfigError, match="missing"):
        save_pelb(tmp_path / "x.PELB", {"eep": Snapshot("eep", {})})


def test_write_many_rejects_masked_bit_changes_before_any_write(bench):
    motor, drive, transport, _ = bench
    drive.ram[(5, 30)] = 1
    with pytest.raises(SafetyError, match="only bits"):
        motor.write_many({"01-04": 4000, "05-30": 3}, "ram")  # 3 = bit1 set: outside the 05-30 mask
    assert not [f for f in transport.sent if f.data[:1] == b"\x2b"]


def test_write_many_checks_firmware_and_block_before_any_write(bench):
    from dexmart.motor import Motor
    from dexmart.params import load_params

    motor, drive, transport, session = bench
    drive.strings[0x100A] = "ZZZ9MD1V999"  # no DRIVERLIST file: refused before any frame (2026-10-16)
    no_file = Motor(session, 6, load_params())
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        no_file.write_many({"01-04": 4000}, "ram")
    assert not [f for f in transport.sent if f.data[:1] == b"\x2b"]


def test_write_many_timeout_on_second_item(bench):
    motor, drive, *_ = bench
    drive.max.update(dict.fromkeys(((7, 23), (7, 24), (7, 25)), 0xFFFF))  # firmware with writable MIT ranges
    motor.identity
    results_first = motor.write_many({"01-04": 4000}, "ram")
    assert results_first[0].status == "written"
    calls = {"n": 0}
    original = drive._sdo

    def drop_second_download(req):
        if req[0] == 0x2B:
            calls["n"] += 1
            if calls["n"] == 2:
                return []
        return original(req)

    drive._sdo = drop_second_download
    results = motor.write_many({"01-05": 1, "07-23": 33, "07-24": 10}, "ram")
    assert [r.status for r in results] == ["written", "failed", "not_run"]
    with pytest.raises(SafetyError, match="result unknown"):
        motor.write_raw("07-25", 50, "ram")


def test_real_snapshot_reserved_rows_are_written_back_at_access_level_3_only(bench):
    """06-27 = 50 and 9-25 = 8736 on the bench drive (106.PELB), within its own Max; the file marks both
    reserved without a name, so their meaning is UNKNOWN: below level 3 nothing is sent, at level 3 both are."""
    motor, drive, *_ = bench
    snap = load_pelb(REAL_PELB)["ram"]
    values = {pid: snap.values[pid] for pid in ("06-27", "09-25")}
    drive.max[(6, 27)], drive.max[(9, 25)] = 99, 65535
    before = (drive.ram.get((6, 27)), drive.ram.get((9, 25)))
    with pytest.raises(SafetyError, match="reserved"):
        motor.write_many(values, "ram")
    assert (drive.ram.get((6, 27)), drive.ram.get((9, 25))) == before
    motor.access_level = 3
    assert [r.status for r in motor.write_many(values, "ram")] == ["written", "written"]
    assert (drive.ram[(6, 27)], drive.ram[(9, 25)]) == (50, 8736)
    drive.max[(6, 27)] = 49
    with pytest.raises(ConfigError, match="drive's own range is 0..49"):
        motor.write_many({"06-27": 60, "09-25": 1}, "ram")
    assert (drive.ram[(6, 27)], drive.ram[(9, 25)]) == (50, 8736)  # refused before the first frame


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        '{"target": "ram"}',
        '{"target": "ram", "values": {"07-23": "33"}}',
        '{"target": "ram", "values": {"x": 1}}',
        '{"target": "ram", "values": {}, "firmware": null}',
        '{"target": "ram", "values": {}, "taken_at": []}',
    ],
)
def test_load_json_rejects_bad_files_with_config_error(tmp_path, text):
    path = tmp_path / "s.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        Snapshot.load_json(path)


def test_load_json_rejects_unknown_target(tmp_path):
    path = tmp_path / "s.json"
    Snapshot("other", {}).save_json(path)
    with pytest.raises(ConfigError, match="unknown snapshot target 'other'"):
        Snapshot.load_json(path)


@pytest.mark.parametrize(
    "text, field",
    [
        ('{"target": "ram", "target": "eep", "values": {}}', "target"),
        ('{"target": "ram", "values": {"07-23": 33, "07-23": 34}}', "07-23"),
    ],
)
def test_load_json_rejects_duplicate_fields(tmp_path, text, field):
    path = tmp_path / "s.json"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match=f"duplicate field '{field}'"):
        Snapshot.load_json(path)


def test_load_json_reports_excessive_nesting_as_config_error(tmp_path):
    depth = sys.getrecursionlimit() + 1
    path = tmp_path / "s.json"
    path.write_text("[" * depth + "0" + "]" * depth, encoding="utf-8")
    with pytest.raises(ConfigError, match="not a snapshot file"):
        Snapshot.load_json(path)


def test_write_many_refuses_a_different_node_id(bench):
    """A parameter file taken from another drive carries its 09-19: written in a batch it would give two
    drives the same node id after the power cycle (FC and MIT for that id then reach both motors)."""
    motor, drive, transport, _ = bench
    before = drive.eep[(9, 19)]
    with pytest.raises(SafetyError, match="09-19"):
        motor.write_many({"01-04": 4000, "09-19": before + 1}, "eep", confirm=True)
    assert drive.eep[(9, 19)] == before and drive.eep[(1, 4)] == 0
    results = motor.write_many({"09-19": before}, "eep", confirm=True)  # its own id passes
    assert [r.status for r in results] == ["unchanged"]
