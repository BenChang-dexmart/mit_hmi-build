"""A_HMI DRIVERLIST files (.mdi2 parameters, .ddi2 data pages) and the Modbus -> CANopen address rule."""

import csv
import io
import re
from dataclasses import dataclass, field
from importlib.resources import files

from .errors import ConfigError

# CANopen v8 §8.2 and §14.3: Modbus register 0xHHLL is object 0x3000+HH, sub-index LL+1, for these HH only.
_MAPPED_HIGH = frozenset([0x00, *range(0x01, 0x0A), 0x33, *range(0x3D, 0x4B)])
_FIRMWARE = re.compile(r"(OM[A-Z]\d)(MD\d)V0*(\d+)")
_PARAM_ROW = re.compile(r"(\d\d-\d\d):")


def modbus_to_sdo(address: int) -> tuple[int, int]:
    """(index, sub-index) for a Modbus register. Raises ConfigError if CANopen has no mapping for it."""
    high, low = address >> 8, address & 0xFF
    if high not in _MAPPED_HIGH or low > 0x1F:
        raise ConfigError(f"Modbus register {address:04X}h has no CANopen mapping")
    return 0x3000 + high, low + 1


def _hex(text: str) -> int:
    return int(text.rstrip("h"), 16)


@dataclass(frozen=True)
class FileParam:
    """One .mdi2 row. `eep_modbus` is the EEP register; RAM lives at a separate register range."""

    id: str
    name: str
    description: str
    default: int
    max: int
    min: int
    eep_modbus: int
    lv: str
    apply: str
    category: str

    @property
    def reserved(self) -> bool:
        return self.description == "保留" and self.max == 0 and self.min == 0


@dataclass(frozen=True)
class DataItem:
    """One 16-bit data register described by a .ddi2 file."""

    key: str
    name: str
    description: str
    signed: bool
    modbus: int

    def decode(self, raw: int) -> int:
        return raw - 0x10000 if self.signed and raw & 0x8000 else raw


@dataclass(frozen=True)
class DiagItem:
    key: str
    name: str
    group: str
    data_type: str
    modbus: int
    description: str
    source: str

    @property
    def signed(self) -> bool:
        return self.data_type == "Signed"


@dataclass(frozen=True)
class DriverFile:
    model: str
    fw: str
    version: int
    params: dict[str, FileParam]
    dynamic: dict[int, list[DataItem]]
    monitor_user: list[DataItem]
    monitor_engineer: list[DataItem]
    alarm_history: list[DataItem]
    com_error_history: list[DataItem]
    diagnosis: list[DiagItem]
    groups: dict[int, str] = field(default_factory=dict)  # 1 -> "Motor", the .mdi2 section titles


def parse_firmware(firmware: str) -> tuple[str, str, int] | None:
    """('OMS2', 'MD1', 100) from 'OMS2MD1V100b 2026070210T11'; None if the string has another form."""
    m = _FIRMWARE.match(firmware)
    return (m[1], m[2], int(m[3])) if m else None


def _header(rows: list[list[str]]) -> tuple[str, str, int]:
    head = {r[0]: r[1] for r in rows[:8] if len(r) > 1}
    return head["Model"], head["FW"], int(head["Version"])


def parse_mdi2(text: str) -> tuple[tuple[str, str, int], dict[str, FileParam]]:
    rows = list(csv.reader(io.StringIO(text)))
    params = {}
    for r in rows:
        m = _PARAM_ROW.fullmatch(r[0]) if r else None
        if m:
            params[m[1]] = FileParam(
                id=m[1],
                name=r[9],
                description=r[10],
                default=int(r[2]),
                max=int(r[3]),
                min=int(r[4]),
                eep_modbus=_hex(r[6]),
                lv=r[7],
                apply=r[11],
                category=r[8],
            )
    return _header(rows), params


def parse_group_titles(text: str) -> dict[int, str]:
    """Section rows of a .mdi2 file (',value,def,max,min,Ram,,,,1,Motor,...') as {1: 'Motor', ...}."""
    out = {}
    for r in csv.reader(io.StringIO(text)):
        if len(r) > 10 and r[0] == "" and r[1] == "value" and r[9].isdigit():
            out[int(r[9])] = r[10]
    return out


def _sections(rows: list[list[str]]):
    """Yield (kind, subkind, header_row, data_rows) for each DataType ... DataEnd block."""
    i = 0
    while i < len(rows):
        r = rows[i]
        if r and r[0] == "DataType":
            j = i + 2
            while not (rows[j] and rows[j][0] == "DataEnd"):
                j += 1
            yield r[1], r[2], rows[i + 1], rows[i + 2 : j]
            i = j
        i += 1


def _item(key: str, name: str, description: str, kind: str, modbus: int) -> DataItem:
    return DataItem(key, name, description, kind == "Signed", modbus)


def parse_ddi2(text: str) -> dict:
    rows = list(csv.reader(io.StringIO(text)))
    out = {
        "dynamic": {},
        "monitor_user": [],
        "monitor_engineer": [],
        "alarm_history": [],
        "com_error_history": [],
        "diagnosis": [],
    }
    for kind, sub, header, data in _sections(rows):
        if kind == "Dynamic":
            # header: Reg, Index, then (Page, "<page numbers>", Type) per column group
            for g in range((len(header) - 2) // 3):
                pages = [int(p) for p in header[3 + 3 * g].split()]
                items = [_item(r[1], r[2 + 3 * g], r[3 + 3 * g], r[4 + 3 * g], _hex(r[0])) for r in data]
                for page in pages:
                    out["dynamic"][page] = items
        elif kind == "Monitor":
            key = {"User": "monitor_user", "Engineer": "monitor_engineer"}[sub]
            out[key] = [_item(r[1], r[2], r[3], r[4], _hex(r[0])) for r in data]
        elif kind == "History":
            key = {"Alarm": "alarm_history", "COM_Error": "com_error_history"}[sub]
            out[key] = [_item(r[1], r[2], r[3], "Unsigned", _hex(r[0])) for r in data]
        elif kind == "Diagnosis":
            out["diagnosis"] = [
                DiagItem(r[0], r[1], r[2], r[3], _hex(r[4]), r[5], r[6])
                for r in data
                if re.fullmatch(r"Diag\d+", r[0])
            ]
    return out


def _read(name: str) -> str | None:
    path = files("dexmart").joinpath("data", "driverlist", name)
    return path.read_text(encoding="utf-8-sig") if path.is_file() else None


def load_driver_file(model: str, fw: str, version: int) -> DriverFile | None:
    """The bundled files for this exact model, FW and version, or None."""
    stem = f"{model}{fw}_V{version:04d}_Note_CH"
    mdi2, ddi2 = _read(stem + ".mdi2"), _read(stem + ".ddi2")
    if mdi2 is None or ddi2 is None:
        return None
    header, params = parse_mdi2(mdi2)
    if header != (model, fw, version):
        raise ConfigError(f"{stem}.mdi2 header {header} does not match its file name")
    return DriverFile(model, fw, version, params, **parse_ddi2(ddi2), groups=parse_group_titles(mdi2))


def driver_file_for(firmware: str) -> DriverFile | None:
    """Exact model, FW and version only, with no fallback to a nearby version (spec A §4). The revision letter
    and build stamp after the version ('b 2026070210T11') are ignored here: the files carry none. The
    verified_firmware gate in models.json compares the full string."""
    parsed = parse_firmware(firmware)
    return load_driver_file(*parsed) if parsed else None
