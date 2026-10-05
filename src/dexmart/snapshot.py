"""Parameter snapshots: diff, JSON, and A_HMI .PELB files."""

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .errors import ConfigError

_PID = re.compile(r"\d\d-\d\d")


@dataclass
class Snapshot:
    """Raw register values of one storage target, keyed 'GG-II'."""

    target: str
    values: dict[str, int]
    firmware: str = ""
    taken_at: str = ""

    def diff(self, other: "Snapshot") -> list[tuple[str, int | None, int | None]]:
        keys = sorted(self.values.keys() | other.values.keys())
        return [
            (k, self.values.get(k), other.values.get(k))
            for k in keys
            if self.values.get(k) != other.values.get(k)
        ]

    def writable_values(self) -> dict[str, int]:
        """Groups 01..09 only: groups 10..12 have no CAN mapping and are never written."""
        return {k: v for k, v in self.values.items() if 1 <= int(k[:2]) <= 9}

    def save_json(self, path) -> None:
        text = json.dumps(asdict(self), ensure_ascii=False, indent=2, sort_keys=True)
        Path(path).write_text(text + "\n", encoding="utf-8")

    @classmethod
    def load_json(cls, path) -> "Snapshot":
        try:
            snap = cls(**json.loads(Path(path).read_text(encoding="utf-8")))
        except (ValueError, TypeError) as exc:  # bad JSON or unknown/missing fields
            raise ConfigError(f"{path}: not a snapshot file: {exc}") from None
        values = snap.values
        if not isinstance(snap.target, str) or not isinstance(values, dict):
            raise ConfigError(f"{path}: not a snapshot file")
        for pid, raw in values.items():
            if not _PID.fullmatch(pid) or isinstance(raw, bool) or not isinstance(raw, int):
                raise ConfigError(f"{path}: bad entry {pid!r}: {raw!r}")
        return snap


# File columns value/def/max/min/Ram. 'value' is taken as EEP and 'Ram' as RAM (spec A §6; UNKNOWN until checked).
PELB_COLUMNS = ("eep", "default", "max", "min", "ram")
_PELB_HEADER = "\tvalue\t\tdef\t\tmax\t\tmin\t\tRam"
_PELB_ROW = re.compile(r"(\d\d)-(\d\d):")


def load_pelb(path) -> dict[str, Snapshot]:
    """Read an A_HMI .PELB file into one Snapshot per column. Rows of groups 10..12 are kept."""
    columns: dict[str, dict[str, int]] = {name: {} for name in PELB_COLUMNS}
    try:
        text = Path(path).read_bytes().decode("ascii")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path}: not an A_HMI PELB file (non-ASCII byte at {exc.start})") from None
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.split() == ["value", "def", "max", "min", "Ram"]:
            continue
        parts = line.split("\t")
        m = _PELB_ROW.fullmatch(parts[0])
        fields = [p for p in parts[1:] if p != ""]
        if not m or len(fields) != len(PELB_COLUMNS) or not all(f.isdigit() for f in fields):
            raise ConfigError(f"{path}:{number}: not a PELB row: {line!r}")
        pid = f"{m[1]}-{m[2]}"
        if pid in columns["eep"]:
            raise ConfigError(f"{path}:{number}: duplicate {pid}")
        for name, field in zip(PELB_COLUMNS, fields):
            columns[name][pid] = int(field)
    missing = [f"{g:02d}-{i:02d}" for g in range(1, 10) for i in range(1, 33)]
    missing = [pid for pid in missing if pid not in columns["eep"]]
    if missing:  # A_HMI always writes groups 01..09 in full: a short file was cut off
        raise ConfigError(
            f"{path}: truncated, {len(missing)} rows of groups 01..09 missing (first {missing[0]})"
        )
    return {name: Snapshot(name, values) for name, values in columns.items()}


def save_pelb(path, snapshots: dict[str, Snapshot]) -> None:
    """Write groups 01..09 in A_HMI layout: a header line before each group, CRLF line ends."""
    missing = [name for name in PELB_COLUMNS if name not in snapshots]
    if missing:
        raise ConfigError(f"PELB needs every column; missing {missing}")
    lines = []
    for group in range(1, 10):
        lines.append(_PELB_HEADER)
        for item in range(1, 33):
            pid = f"{group:02d}-{item:02d}"
            try:
                row = [snapshots[name].values[pid] for name in PELB_COLUMNS]
            except KeyError:
                raise ConfigError(f"snapshots have no value for {pid}") from None
            lines.append(f"{pid}:\t" + "\t\t".join(str(v) for v in row))
    Path(path).write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
