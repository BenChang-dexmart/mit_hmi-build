"""Parameter copy without Tk and without a drive: exclusion menus, the difference table, what is written
to which target, and the one-line result of a target."""

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from dexmart.catalog import build_catalog
from dexmart.driverlist import load_driver_file
from dexmart.motor import write_refusal
from dexmart.params import load_params
from dexmart.snapshot import Snapshot
from dexmart_hmi import copy_plan
from dexmart_hmi.copy_plan import Comparison, Report, TargetView


@pytest.fixture(scope="module")
def oms2():
    return build_catalog(load_driver_file("OMS2", "MD1", 100), load_params())


def _menus(catalog, level=0, offsets=("01-07",)):
    """The menus as the copy window builds them: locked are the rows Motor refuses at this access level."""
    locked = {pid for pid, e in catalog.items() if write_refusal(e, level)}
    return copy_plan.menus(catalog, locked=locked, offsets=offsets)


def test_menus_follow_the_parameter_file_and_start_from_the_defaults(oms2):
    menus = _menus(oms2)
    assert list(menus) == [1, 2, 3, 4, 5, 6, 7, 8, 9] and [len(m) for m in menus.values()] == [32] * 9
    by_id = {c.id: c for group in menus.values() for c in group}
    assert (by_id["01-04"].name, by_id["01-04"].excluded, by_id["01-04"].kind) == (
        "M1: 無載全轉速",
        False,
        "free",
    )
    assert (by_id["01-07"].excluded, by_id["01-07"].kind) == (True, "locked")  # engineer-level at level 0
    assert all(c.excluded for c in menus[9])  # communication group
    assert (by_id["09-19"].excluded, by_id["09-19"].kind) == (True, "locked")  # node id: never copied
    assert (by_id["01-23"].name, by_id["01-23"].excluded, by_id["01-23"].kind) == ("-", True, "locked")
    assert (by_id["06-27"].excluded, by_id["06-27"].kind) == (True, "locked")
    assert copy_plan.default_excluded(menus) == {c.id for c in by_id.values() if c.excluded}


def test_at_access_level_3_engineer_rows_are_copied_and_reserved_rows_only_by_hand(oms2):
    menus = _menus(oms2, level=3)
    by_id = {c.id: c for group in menus.values() for c in group}
    assert {c.id for c in by_id.values() if c.kind == "locked"} == {"09-19"}
    assert (by_id["06-27"].name, by_id["06-27"].excluded, by_id["06-27"].kind) == ("-", True, "reserved")
    assert (by_id["01-23"].excluded, by_id["01-23"].kind) == (False, "free")
    assert (by_id["01-07"].excluded, by_id["01-07"].kind) == (True, "free")  # an offset row: can be unticked
    start = copy_plan.default_excluded(menus)
    assert "06-27" in copy_plan.set_group(start, menus[6], False)
    assert "06-27" not in copy_plan.set_group(start - {"06-27"}, menus[6], False)
    assert "06-27" in copy_plan.set_group(start - {"06-27"}, menus[6], True)


def test_menus_list_only_the_rows_of_a_smaller_file():
    small = build_catalog(load_driver_file("F01", "VDU1", 300), load_params())
    menus = _menus(small, offsets=())
    assert sum(len(m) for m in menus.values()) == len(small) == 144
    assert {c.id for group in menus.values() for c in group} == set(small)


def test_select_all_and_clear_move_the_whole_group_except_locked_rows(oms2):
    menus = _menus(oms2)
    start = copy_plan.default_excluded(menus)
    everything = copy_plan.set_group(start, menus[1], True)
    assert {pid for pid in everything if pid.startswith("01-")} == {c.id for c in menus[1]}
    nothing = copy_plan.set_group(everything, menus[1], False)
    reserved = {pid for pid, e in oms2.items() if pid.startswith("01-") and e.unnamed}
    locked_1 = {c.id for c in menus[1] if c.kind == "locked"}
    assert {pid for pid in nothing if pid.startswith("01-")} == locked_1 >= {"01-23"} | reserved
    locked_9 = {c.id for c in menus[9] if c.kind == "locked"}
    assert copy_plan.set_group(start, menus[9], False) & {c.id for c in menus[9]} == locked_9 >= {"09-19"}
    assert {pid for pid in nothing if not pid.startswith("01-")} == {pid for pid in start if pid[:2] != "01"}


def test_copy_values_keeps_rows_of_the_file_and_never_the_node_id(oms2):
    source = {"01-04": 3500, "02-01": 800, "09-19": 6, "10-01": 9, "09-01": 5}
    assert copy_plan.copy_values(source, oms2, {"09-01"}) == {"01-04": 3500, "02-01": 800}
    assert copy_plan.copy_values(source, {"02-01": oms2["02-01"]}, set()) == {"02-01": 800}
    # the node id differs on every drive by design: it is not counted among the excluded rows that differ
    assert copy_plan.left_out(source, oms2, {"09-01", "09-19"}) == {"09-01": 5}


def _comparison():
    wanted = {"01-04": 3500, "02-01": 800, "03-05": 10, "05-12": 7}
    return Comparison(
        wanted=wanted,
        left_out={"09-01": 5, "09-02": 1, "01-07": 40},
        targets=(
            TargetView(
                7, {"01-04": 3000, "02-01": 800, "03-05": 10, "05-12": 7, "09-01": 5, "09-02": 0, "01-07": 1}
            ),
            TargetView(
                8,
                {"01-04": 3500, "02-01": 900, "03-05": 10, "05-12": 5, "09-01": 5, "09-02": 1, "01-07": 40},
                refused={"05-12": "outside 0..5"},
            ),
            TargetView(9, error="no answer"),
        ),
    )


def test_rows_are_the_copied_rows_that_differ_on_some_target():
    c = _comparison()
    assert c.rows() == ["01-04", "02-01", "05-12"]  # 03-05 is equal everywhere; excluded rows never show
    t7, t8, t9 = c.targets
    assert [c.cell("01-04", t) for t in c.targets] == ["change", "same", "none"]
    assert [c.cell("05-12", t) for t in c.targets] == ["same", "refused", "none"]
    assert c.cell("02-01", t8) == "change" and c.cell("02-01", t9) == "none"


def test_plan_gives_each_target_its_ticked_rows_that_differ_and_that_it_accepts():
    c = _comparison()
    assert copy_plan.plan(c, set()) == {7: {"01-04": 3500}, 8: {"02-01": 800}}
    assert copy_plan.plan(c, {"01-04"}) == {8: {"02-01": 800}}  # a target with nothing to write is left alone
    assert copy_plan.plan(c, {"01-04", "02-01"}) == {}


def test_expected_after_the_write_is_every_copied_row_but_the_unticked_and_the_refused():
    c = _comparison()
    t7, t8, _ = c.targets
    assert copy_plan.expected(c, set(), t7) == c.wanted
    assert copy_plan.expected(c, {"02-01"}, t8) == {"01-04": 3500, "03-05": 10}


def test_counts_tell_rows_to_write_unticked_refused_cells_and_excluded_rows_that_differ():
    c = _comparison()
    n = copy_plan.counts(c, set())
    assert (n.write, n.unticked, n.refused, n.left_out) == (2, 0, 1, 2)  # 05-12 has no cell left to write
    n = copy_plan.counts(c, {"01-04"})
    assert (n.write, n.unticked, n.refused, n.left_out) == (1, 1, 1, 2)
    assert copy_plan.counts(c, {"05-12"}).refused == 0  # an unticked row is not sent, so nothing refuses it


def test_outcome_is_one_line_per_target():
    ok = Report(7, backup="/b/eep-node7.json", written=3, read_back=True)
    assert copy_plan.outcome(ok) == "讀回與來源相同"
    kept_back = Report(7, written=3, refused=2, read_back=True)
    assert copy_plan.outcome(kept_back) == "讀回與來源相同；目標拒絕 2 列"  # the target still differs there
    assert copy_plan.succeeded(kept_back)  # shown before the write, so not a failure of the write
    differs = Report(7, written=3, read_back=True, diff=[("01-04", 3500, 3000), ("02-01", 800, 900)])
    assert copy_plan.outcome(differs) == "讀回仍有 2 列不同"
    failed = Report(
        7,
        written=1,
        not_run=2,
        failed_at="05-12",
        error="drive said no",
        read_back=True,
        diff=[("05-12", 7, 5)],
    )
    line = copy_plan.outcome(failed)
    assert line.startswith("停在 05-12：drive said no") and "讀回仍有 1 列不同" in line
    assert copy_plan.outcome(Report(7, error="備份失敗，未寫入：disk")) == "備份失敗，未寫入：disk"
    assert "緊急停止" in copy_plan.outcome(Report(7, stopped=True))
    cut = Report(7, written=1, not_run=4, read_back=True, diff=[("02-01", 800, 900)])
    assert "4" in copy_plan.outcome(cut) and "未寫入" in copy_plan.outcome(cut)  # e-stop part-way
    assert not copy_plan.succeeded(cut) and not copy_plan.succeeded(failed) and copy_plan.succeeded(ok)
    idle = Report(7, idle=True)
    assert copy_plan.outcome(idle) == "沒有要寫入的列" and copy_plan.succeeded(idle)
    only_refused = Report(7, idle=True, refused=1)
    assert copy_plan.outcome(only_refused) == "沒有要寫入的列；目標拒絕 1 列"
    assert "目標拒絕 1 列" in copy_plan.details(only_refused)
    assert not copy_plan.succeeded(Report(7, stopped=True))


def test_details_name_the_rows_that_still_differ_and_the_backup():
    rep = Report(
        7,
        backup="/b/eep-node7.json",
        written=3,
        unchanged=1,
        refused=1,
        read_back=True,
        diff=[("01-04", 3500, 3000)],
    )
    text = copy_plan.details(rep)
    assert "Node 7" in text and "01-04" in text and "3500" in text and "3000" in text
    assert "/b/eep-node7.json" in text


def test_backups_for_the_same_node_and_timestamp_keep_each_snapshot(monkeypatch, tmp_path):
    from dexmart_hmi import copy_params

    monkeypatch.setattr(copy_params, "backup_dir", lambda: tmp_path)
    original = Snapshot("eep", {"01-04": 1})
    stamp = "20261212-120000"
    first = copy_params.save_eep_backup(original, 7, stamp)
    assert first.name == "eep-node7-20261212-120000.json"

    def save(raw):
        return copy_params.save_eep_backup(Snapshot("eep", {"01-04": raw}), 7, stamp)

    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(save, range(2, 6)))
    assert len(set(paths + [first])) == 5
    assert Snapshot.load_json(first) == original
    assert [Snapshot.load_json(p).values["01-04"] for p in paths] == [2, 3, 4, 5]


def test_copy_does_not_write_when_the_backup_cannot_be_flushed(monkeypatch, tmp_path):
    from dexmart_hmi import copy_params

    def no_space(_fd):
        raise OSError("disk full")

    monkeypatch.setattr(copy_params, "backup_dir", lambda: tmp_path)
    monkeypatch.setattr(copy_params.os, "fsync", no_space)
    target = SimpleNamespace(
        node=7,
        read_all=lambda _target: Snapshot("eep", {"01-04": 1}),
        write_many=lambda *_args, **_kwargs: pytest.fail("copy must wait for a successful backup"),
    )
    report = copy_params.copy_to({"01-04": 2}, target, "20261212-120000")
    assert not report.backup and "disk full" in report.error
    assert list(tmp_path.iterdir()) == []


def test_the_comparison_refuses_net_io_input_rows_of_a_target_whose_x_may_be_on():
    from dexmart import Controller, MockDrive
    from dexmart_hmi.copy_params import read_comparison

    drives = [MockDrive(6), MockDrive(7)]
    drives[0].eep.update({(1, 4): 3500, (9, 5): 1})
    with Controller.mock(*drives, sdo_timeout=0.2) as controller:
        source, target = (controller.add_motor(n) for n in (6, 7))
        controller.access_level = 3
        target.write_net_io(0b10, confirm=True)
        excluded = set(source.catalog) - {"01-04", "09-05"}
        (view,) = read_comparison(source, [target], excluded).targets
        assert set(view.refused) == {"09-05"} and "Net IO X" in view.refused["09-05"]


def test_a_row_locked_in_the_targets_own_file_is_refused_for_that_target():
    """On mock drives, without a window. 08-04 is reserved in OMS2MD1 V0100 and engineer-level in V0101:
    each target's own file and the access level decide (Motor.check_many)."""
    from dexmart import Controller, MockDrive
    from dexmart_hmi.copy_params import read_comparison

    drives = [MockDrive(6), MockDrive(7), MockDrive(8, firmware_version="OMS2MD1V101b 2026070210T11")]
    drives[0].eep.update({(1, 4): 3500, (2, 1): 20000, (8, 4): 5})  # 02-01: the files allow 1..10000
    with Controller.mock(*drives, sdo_timeout=0.2) as controller:
        source, *targets = (controller.add_motor(n) for n in (6, 7, 8))
        copied = {"01-04", "02-01", "08-04"}
        excluded = set(source.catalog) - copied
        c = read_comparison(source, targets, excluded)
        t7, t8 = c.targets
        assert "reserved" in t7.refused["08-04"] and "access level 3" in t8.refused["08-04"]
        assert "10000" in t8.refused["02-01"]  # the reason is the range: it holds at every level
        assert [c.cell("08-04", t) for t in c.targets] == ["refused", "refused"]
        assert copy_plan.plan(c, set()) == {7: {"01-04": 3500}, 8: {"01-04": 3500}}
        assert "08-04" not in copy_plan.expected(c, set(), t8) and copy_plan.counts(c, set()).refused == 4
        controller.access_level = 3
        unlocked = read_comparison(source, targets, excluded)
        wanted = {"01-04": 3500, "08-04": 5}
        assert copy_plan.plan(unlocked, set()) == {7: wanted, 8: wanted}
