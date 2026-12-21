"""What a parameter copy does, without Tk and without a drive: the selection menus, how the source differs
from each target, what goes to which target, and how a finished target is summed up."""

from dataclasses import dataclass, field
from typing import Literal

from dexmart.driverlist import DriverFile
from dexmart.errors import ConfigError
from dexmart.motor import NODE_ID_PARAM

from .i18n import T
from .worker import brief

COMM_GROUP = 9

Kind = Literal["free", "reserved", "locked"]
Cell = Literal["same", "change", "refused", "none"]


@dataclass(frozen=True)
class Choice:
    """One row of a group's selection menu.

    kind "reserved": an unnamed row left out until the user ticks it at level 3.
    "locked": never copied (the node id and rows hidden at this access level)."""

    id: str
    name: str
    selected: bool
    kind: Kind = "free"


def menus(catalog, *, locked: set[str], offsets) -> dict[int, list[Choice]]:
    """The selection menus of a parameter file, one per group it holds, with the state they open in: the
    communication group, the per-motor offset rows and every locked row are left out."""
    offsets = set(offsets)
    out: dict[int, list[Choice]] = {}
    for pid, entry in sorted(catalog.items()):
        group = int(pid[:2])
        if not 1 <= group <= 9:
            continue
        kind: Kind = (
            "locked" if pid == NODE_ID_PARAM or pid in locked else "reserved" if entry.unnamed else "free"
        )
        name = "-" if pid in locked else entry.name
        selected = kind == "free" and group != COMM_GROUP and pid not in offsets
        out.setdefault(group, []).append(Choice(pid, name, selected, kind))
    return out


def default_selected(menus: dict[int, list[Choice]]) -> set[str]:
    return {c.id for group in menus.values() for c in group if c.selected}


def set_group(selected: set[str], menu: list[Choice], on: bool) -> set[str]:
    """Select-all (on) or clear of one group; only manual ticks can add reserved rows."""
    if on:
        return selected | {c.id for c in menu if c.kind == "free"}
    return selected - {c.id for c in menu}


def _copyable(values: dict[str, int], catalog) -> dict[str, int]:
    """The source rows a copy is about: rows of the source's parameter file, never the node id (it differs
    on every drive by design)."""
    return {pid: v for pid, v in values.items() if pid in catalog and pid != NODE_ID_PARAM}


def copy_values(values: dict[str, int], catalog, selected: set[str]) -> dict[str, int]:
    return {pid: v for pid, v in _copyable(values, catalog).items() if pid in selected}


def left_out(values: dict[str, int], catalog, selected: set[str]) -> dict[str, int]:
    return {pid: v for pid, v in _copyable(values, catalog).items() if pid not in selected}


@dataclass(frozen=True)
class TargetView:
    """One target when it was compared: its EEP, and the differing rows it would refuse (row -> why).
    With `error` nothing was read or the drive takes no write at all: nothing is written to it."""

    node: int
    values: dict[str, int] = field(default_factory=dict)
    refused: dict[str, str] = field(default_factory=dict)
    error: str = ""
    driver: DriverFile | None = None


@dataclass(frozen=True)
class Comparison:
    """The source against every chosen target, read at one time. `wanted` are the source rows to copy,
    `left_out` the excluded ones."""

    wanted: dict[str, int]
    left_out: dict[str, int]
    targets: tuple[TargetView, ...]

    def cell(self, pid: str, target: TargetView) -> Cell:
        """ "change": written when the row is ticked. "none": the target has an error."""
        if target.error:
            return "none"
        if target.values.get(pid) == self.wanted[pid]:
            return "same"
        return "refused" if pid in target.refused else "change"

    def writable(self, pid: str) -> bool:
        return any(self.cell(pid, t) == "change" for t in self.targets)

    def rows(self) -> list[str]:
        """The copied rows that differ on at least one target, in id order."""
        return sorted(
            pid
            for pid in self.wanted
            if any(self.cell(pid, t) in ("change", "refused") for t in self.targets)
        )


def plan(c: Comparison, unticked: set[str]) -> dict[int, dict[str, int]]:
    """What is written, per target node: its ticked rows that differ and that it accepts."""
    out = {}
    for target in c.targets:
        values = {
            pid: c.wanted[pid] for pid in c.rows() if pid not in unticked and c.cell(pid, target) == "change"
        }
        if values:
            out[target.node] = values
    return out


def expected(c: Comparison, unticked: set[str], target: TargetView) -> dict[str, int]:
    """The rows that equal the source once the write is done: every copied row but the unticked ones and
    those this target refuses."""
    return {pid: v for pid, v in c.wanted.items() if pid not in unticked and pid not in target.refused}


@dataclass(frozen=True)
class Counts:
    write: int  # ticked rows with at least one target to write
    unticked: int
    refused: int  # cells of ticked rows a target would refuse
    left_out: int  # excluded rows that differ on some target


def counts(c: Comparison, unticked: set[str]) -> Counts:
    ticked = [pid for pid in c.rows() if pid not in unticked]
    readable = [t for t in c.targets if not t.error]
    return Counts(
        write=sum(c.writable(pid) for pid in ticked),
        unticked=len(c.rows()) - len(ticked),
        refused=sum(c.cell(pid, t) == "refused" for pid in ticked for t in c.targets),
        left_out=sum(any(t.values.get(pid) != v for t in readable) for pid, v in c.left_out.items()),
    )


@dataclass
class Report:
    """What happened to one target. `diff` lists (row, source value, value read back) for the rows that
    should equal the source and do not."""

    node: int
    backup: str = ""
    written: int = 0
    unchanged: int = 0
    not_run: int = 0
    refused: int = 0
    failed_at: str = ""
    error: str = ""
    stopped: bool = False  # the emergency stop came before this target: nothing was sent to it
    idle: bool = False  # no row to write to this target: nothing was sent to it
    read_back: bool = False
    diff: list[tuple[str, int, int | None]] = field(default_factory=list)


def succeeded(rep: Report) -> bool:
    """Nothing about this target needs a look."""
    return rep.idle or (rep.read_back and not (rep.error or rep.stopped or rep.not_run or rep.diff))


def outcome(rep: Report) -> str:
    """One line for the result table."""
    if rep.stopped:
        return T("已按緊急停止，未寫入")
    parts = []
    if rep.idle:
        parts.append(T("沒有要寫入的列"))
    elif rep.failed_at:
        parts.append(T("停在 {pid}：{e}", pid=rep.failed_at, e=rep.error))
    elif rep.error:
        parts.append(rep.error)
    elif rep.not_run:
        parts.append(T("已按緊急停止，{x} 列未寫入", x=rep.not_run))
    if rep.diff:
        parts.append(T("讀回仍有 {k} 列不同", k=len(rep.diff)))
    elif rep.read_back and not parts:
        parts.append(T("讀回與來源相同"))
    if rep.refused:
        parts.append(T("目標拒絕 {r} 列", r=rep.refused))
    return "；".join(parts)


def details(rep: Report) -> str:
    """Everything about one target, for the box under the result table."""
    if rep.stopped or rep.idle:
        return f"Node {rep.node}　" + outcome(rep)
    lines = [
        f"Node {rep.node}　"
        + T(
            "寫入 {w}、相同 {u}、未執行 {x}、目標拒絕 {r}",
            w=rep.written,
            u=rep.unchanged,
            x=rep.not_run,
            r=rep.refused,
        ),
        outcome(rep),
    ]
    if rep.diff:
        lines.append(
            T("讀回仍不同：")
            + "、".join(
                T("{pid} 來源 {a}／目標 {b}", pid=k, a=v, b="?" if b is None else b) for k, v, b in rep.diff
            )
        )
    if rep.backup:
        lines.append(T("備份：{p}", p=rep.backup))
    return "\n".join(lines)


def refusal(entry, raw: int, exc: Exception, unrestricted: bool) -> str:
    if isinstance(exc, ConfigError) and entry and entry.enum is None and not unrestricted:
        value = raw & entry.writable_mask
        if not entry.raw_min <= value <= entry.raw_max:
            return T("{v} 超出範圍 {lo}～{hi}", v=value, lo=entry.raw_min, hi=entry.raw_max)
    return brief(exc)


def target_counts(c: Comparison, unticked: set[str]) -> dict[int, str]:
    """What the write does on each target that could be read, for its row of the target table."""
    writes = plan(c, unticked)
    return {
        t.node: T("寫入 {w}，拒絕 {r}", w=len(writes.get(t.node, {})), r=len(t.refused.keys() - unticked))
        for t in c.targets
        if not t.error
    }
