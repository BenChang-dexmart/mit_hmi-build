"""A_HMI DRIVERLIST files (.mdi2 parameters, .ddi2 data pages) and the Modbus -> CANopen address rule."""

import csv
import functools
import hashlib
import io
import itertools
import re
import sys
from dataclasses import dataclass, field, replace
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path, PurePath
from typing import NamedTuple

from .errors import ConfigError

# CANopen v8 §8.2 and §14.3: Modbus register 0xHHLL is object 0x3000+HH, sub-index LL+1, for these HH only.
_MAPPED_HIGH = frozenset([0x00, *range(0x01, 0x0A), 0x33, *range(0x3D, 0x4B)])
_FIRMWARE = re.compile(r"(OM[A-Z]\d)(MD\d)V0*(\d+)")
_PARAM_ROW = re.compile(r"(\d\d-\d\d):")
_PARAM_ID = re.compile(r"(?<![0-9A-Za-z-])\d\d-\d\d(?![0-9A-Za-z-])")
_BAD_FILE = (OSError, ValueError, IndexError, KeyError, csv.Error)  # what a broken .mdi2 or .ddi2 raises
# File languages by the stem's _CH / _CHS / _EN token. Numbers (Default/Max/Min, registers, signedness) always
# come from the CH file: some EN files carry other ranges (E02VDU1 V0405, I04VDU1 V0503, J06VDU1 V0204), and the
# interface language must never change a write range. The chosen language only supplies names and descriptions.
LANGUAGES = ("CH", "CHS", "EN")
_LANG_TOKEN = re.compile(r"_(CHS|CH|EN)(?![A-Z])")
_language = "CH"


def set_language(code: str) -> None:
    """Text language for files loaded from now on: CH, CHS or EN (falls back to CH when a model has none)."""
    global _language
    if code not in LANGUAGES:
        raise ConfigError(f"DRIVERLIST language must be one of {LANGUAGES}, not {code!r}")
    _language = code


def language() -> str:
    return _language


def file_language(name: str) -> str:
    """'EN' for 'OMS2MD1_V0101_Note_EN.mdi2'; files without a token count as CH."""
    m = _LANG_TOKEN.search(PurePath(name).stem)
    return m[1] if m else "CH"


# The folder next to the frozen exe; when run from source, driverlist/ under the working directory.
EXTERNAL_DIR = (
    Path(sys.executable).parent / "driverlist" if getattr(sys, "frozen", False) else Path("driverlist")
)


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
        return self.description in ("保留", "Reserved") and self.max == 0 and self.min == 0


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
    function: str = ""  # "Special Function" column; ReadOpTable rows are resolved by optable.py
    arguments: tuple[str, ...] = ()  # the argument columns up to the first empty cell

    @property
    def signed(self) -> bool:
        return self.data_type == "Signed"

    @property
    def hidden(self) -> bool:
        return self.data_type == "Hide"


@dataclass(frozen=True)
class DiagTable:
    """One 'TableNN' block of a .ddi2 Diagnosis section, as A_HMI's Struct_Diagnosis_Table holds it."""

    name: str
    rows: tuple[str, ...]  # first cell of every data row read (A_HMI D1)
    columns: tuple[str, ...]  # header cells after the first, up to the first empty one (D2)
    cells: tuple[tuple[str, ...], ...]  # len(columns) cells for each row kept (Dimension_1)


@dataclass(frozen=True)
class OpTables:
    """What the rule of ReadOpTable rows needs from a .ddi2: its Code, the five Digital* lists
    ('Speed', 'Duty', 'ACC', 'DEC', 'Torque') and the tables in file order (Table03 is tables[2])."""

    code: str = ""
    digital: dict[str, tuple[str, ...]] = field(default_factory=dict)
    tables: tuple[DiagTable, ...] = ()
    trusted: bool = True  # False when the Diag rows A_HMI counts are not our items in order: positions differ
    # positions of Diag rows whose register A_HMI reads otherwise than we do (a quoted newline, an address not
    # four hex digits first): the rule gets no value there
    unreadable: frozenset[int] = frozenset()


@dataclass(frozen=True)
class DriverFile:
    model: str
    fw: str
    version: int
    params: dict[str, FileParam]
    dynamic: dict[int, list[DataItem]] = field(default_factory=dict)  # all empty without a .ddi2
    monitor_user: list[DataItem] = field(default_factory=list)
    monitor_engineer: list[DataItem] = field(default_factory=list)
    # every Monitor section by its name in file order: User, Engineer, and on some boards Motor1, Motor2, "HIMI, GW"
    monitor: dict[str, list[DataItem]] = field(default_factory=dict)
    alarm_history: list[DataItem] = field(default_factory=list)
    com_error_history: list[DataItem] = field(default_factory=list)
    diagnosis: list[DiagItem] = field(default_factory=list)
    groups: dict[int, str] = field(default_factory=dict)  # 1 -> "Motor", the .mdi2 section titles
    origin: str = ""  # "external" (EXTERNAL_DIR) or "bundled"
    source: str = ""  # the .mdi2 path, or its file name when bundled
    has_ddi2: bool = True
    published: bool = True
    optables: OpTables = field(default_factory=OpTables)
    # HWInfor rows by page (A_HMI 進階設定 HWEEP list); every page has the same rows at 8100h + n
    hw_info: dict[int, list[DataItem]] = field(default_factory=dict)
    watch_page: int | None = None  # Modbus register of the page Dynamic and HWInfor show (WatchPage Address)


def parse_firmware(firmware: str) -> tuple[str, str, int] | None:
    """('OMS2', 'MD1', 100) from 'OMS2MD1V100b 2026070210T11'; None if the string has another form."""
    m = _FIRMWARE.match(firmware)
    return (m[1], m[2], int(m[3])) if m else None


def _header(rows: list[list[str]]) -> tuple[str, str, int] | None:
    """(Model, FW, Version) from the first 8 rows, or None when one of them is missing or not an integer."""
    head = {r[0]: r[1] for r in rows[:8] if len(r) > 1}
    try:
        return head["Model"], head["FW"], int(head["Version"])
    except (KeyError, ValueError):
        return None


def parse_mdi2(text: str) -> tuple[tuple[str, str, int] | None, dict[str, FileParam]]:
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


def _pages(header: list[str], data: list[list[str]]) -> dict[int, list[DataItem]]:
    """A Dynamic or HWInfor block. Header: Reg, Index, then (Page, "<page numbers>", Type) per column group."""
    out = {}
    for g in range((len(header) - 2) // 3):
        pages = [int(p) for p in header[3 + 3 * g].split()]
        if not pages:
            continue
        items = [_item(r[1], r[2 + 3 * g], r[3 + 3 * g], r[4 + 3 * g], _hex(r[0])) for r in data]
        for page in pages:
            out[page] = items
    return out


def _watch_page(rows: list[list[str]]) -> int | None:
    """The 'WatchPage Address' of the Dynamic title row (DataType,Dynamic,TotalPages,10,...,WatchPage Address,4510h)."""
    title = next((r for r in rows if r[:2] == ["DataType", "Dynamic"]), [])
    address = dict(zip(title[2::2], title[3::2])).get("WatchPage Address", "")
    return _hex(address) if re.fullmatch(r"[0-9A-Fa-f]{4}h", address) else None


_DIGITAL_LISTS = {
    "DigitalSpeed": "Speed",
    "DigitalDuty": "Duty",
    "DigitalACC": "ACC",
    "DigitalDEC": "DEC",
    "DigitalTorque": "Torque",
}


def _ahmi_fields(line: str) -> list[str]:
    """The fields A_HMI's own CSV reader (tm_ReadCSV) makes of one line, including what it keeps when it
    gives up on a bad quote. It drops the empty field after the last comma, but a single final comma after
    a text stays in that text ('Speed,'): C05IDA1 V0300 and F02MDB V0203, V0300 and V0400 have such lines."""
    out: list[str] = []
    state, text, last = "start", "", len(line) - 1
    i = 0
    while i <= last:
        c = line[i]
        if state == "start":
            if c == '"':
                state = "quoted"
            elif c == ",":
                out.append(text)
            else:
                text += c
                if i == last:
                    out.append(text)
                else:
                    state = "plain"
        elif state == "quoted":
            if c != '"':
                text += c
            elif i == last:
                out.append(text)
                text, state = "", "start"
            elif line[i + 1] == '"':
                text += c
                i += 1
            elif line[i + 1] == ",":
                out.append(text)
                i += 1
                text, state = "", "start"
            else:
                return out
        elif c == '"':
            return out
        elif i == last:
            out.append(text + c)
            text, state = "", "start"
        elif c == ",":
            out.append(text)
            text, state = "", "start"
        else:
            text += c
        i += 1
    return out


def _diagnosis_lines(text: str) -> list[str]:
    """The lines of the Diagnosis section after its header line, up to DataEnd (A_HMI reads it line by line)."""
    lines = re.split(r"\r\n|\n|\r", text)
    start = next(
        (i for i, line in enumerate(lines) if _ahmi_fields(line)[:2] == ["DataType", "Diagnosis"]), None
    )
    if start is None:
        return []
    out = []
    for line in lines[start + 2 :]:
        if _ahmi_fields(line)[:1] == ["DataEnd"]:
            break
        out.append(line)
    return out


def _until_empty(cells: list[str]) -> tuple[str, ...]:
    return tuple(itertools.takewhile(lambda cell: cell != "", cells))


class _DiagRule(NamedTuple):
    """A Diag row as A_HMI's line reader sees it (tmReadDiagItemCode85)."""

    key: str
    address: str | None  # None when the row has too few fields: A_HMI then leaves the address unset
    function: str
    arguments: tuple[str, ...]


def _same_register(ahmi: str | None, ours: str) -> bool:
    """True when A_HMI's address field names the register we read: A_HMI (tmHMIProcess.cpp) takes its first
    four characters as two hex bytes, we parse the whole CSV field."""
    if ahmi != ours or ahmi is None or not re.fullmatch(r"[0-9A-Fa-f]{4}", ahmi[:4]):
        return False
    return int(ahmi[:4], 16) == _hex(ours)


def _parse_diagnosis(lines: list[str]) -> tuple[list[_DiagRule], OpTables]:
    """The Diag rows, the Digital* lists and the tables of a Diagnosis section, read as A_HMI's
    tmReadDiagnosisCode85 reads them: line by line with its CSV reader, Digital* lines appended, a table ending
    at TableEnd or at its first row that is too short. A_HMI counts every row whose first cell starts with
    'Diag' as an item, so the first list has one entry per such row. A table that runs to the end of the
    section is not trusted: A_HMI reads on past DataEnd there."""
    rules: list[_DiagRule] = []
    digital: dict[str, tuple[str, ...]] = {}
    tables: list[DiagTable] = []
    trusted = True
    pos = 0
    while pos < len(lines):
        line = lines[pos]
        pos += 1
        fields = _ahmi_fields(line)
        head = fields[0] if fields else ""
        if head in _DIGITAL_LISTS:
            key = _DIGITAL_LISTS[head]
            digital[key] = (*digital.get(key, ()), *_until_empty(fields[1:]))
        elif head.startswith("Diag"):
            function = fields[7] if len(fields) > 7 else ""
            address = fields[4] if len(fields) > 6 else None
            rules.append(_DiagRule(head, address, function, _until_empty(fields[8:]) if function else ()))
        elif head.startswith("Table"):
            if pos >= len(lines):
                trusted = False
                break
            columns = _until_empty(_ahmi_fields(lines[pos])[1:])
            pos += 1
            labels: list[str] = []
            cells: list[tuple[str, ...]] = []
            closed = False
            while pos < len(lines):
                cur = _ahmi_fields(lines[pos])
                pos += 1
                label = cur[0] if cur else ""
                if label == "TableEnd":
                    closed = True
                    break
                labels.append(label)
                if len(cur) < len(columns) + 1:
                    closed = True
                    break
                cells.append(tuple(cur[1 : 1 + len(columns)]))
            trusted = trusted and closed
            name = fields[1] if len(fields) > 1 else ""
            tables.append(DiagTable(name, tuple(labels), columns, tuple(cells)))
    return rules, OpTables("", digital, tuple(tables), trusted)


def parse_ddi2(text: str) -> dict:
    rows = list(csv.reader(io.StringIO(text)))
    # tmOpenDDI2File: the second line is the Code line, whatever its first cell says
    second = re.split(r"\r\n|\n|\r", text)[1:2]
    fields = _ahmi_fields(second[0]) if second else []
    code = fields[1] if len(fields) > 1 else ""
    out = {
        "dynamic": {},
        "hw_info": {},
        "watch_page": _watch_page(rows),
        "monitor_user": [],
        "monitor_engineer": [],
        "monitor": {},
        "alarm_history": [],
        "com_error_history": [],
        "diagnosis": [],
        "optables": OpTables(code),
    }
    for kind, sub, header, data in _sections(rows):
        if kind == "Dynamic":
            out["dynamic"] = _pages(header, data)
        elif kind == "HWInfor":
            out["hw_info"] = _pages(header, data)
        elif kind == "Monitor":
            items = [_item(r[1], r[2], r[3], r[4], _hex(r[0])) for r in data]
            out["monitor"][sub] = items
            if sub in ("User", "Engineer"):
                out[f"monitor_{sub.lower()}"] = items
        elif kind == "History":
            key = {"Alarm": "alarm_history", "COM_Error": "com_error_history"}[sub]
            out[key] = [_item(r[1], r[2], r[3], "Unsigned", _hex(r[0])) for r in data]
        elif kind == "Diagnosis":
            kept = [r for r in data if re.fullmatch(r"Diag\d+", r[0])]
            items = [DiagItem(r[0], r[1], r[2], r[3], _hex(r[4]), r[5], r[6]) for r in kept]
            rules, tables = _parse_diagnosis(_diagnosis_lines(text))
            # the rule reads Diag rows by A_HMI's positions: both readers must see the same rows in order
            trusted = tables.trusted and [u.key for u in rules] == [r[0] for r in kept]
            unreadable = frozenset(
                i for i, (u, r) in enumerate(zip(rules, kept)) if not _same_register(u.address, r[4])
            )
            if trusted:
                items = [
                    replace(d, function=u.function, arguments=u.arguments) if i not in unreadable else d
                    for i, (d, u) in enumerate(zip(items, rules))
                ]
            out["diagnosis"] = items
            out["optables"] = replace(tables, code=code, trusted=trusted, unreadable=unreadable)
    return out


def _text(path: Path | Traversable) -> str:
    return path.read_text(encoding="utf-8-sig")


TRUSTED_LIST = "driverlist-trusted.txt"


def _read_as_scanned(path: Path | Traversable, found: "FileSet") -> str:
    """The file's text, refused (ValueError) when its header is no longer the one the scan matched."""
    text = _text(path)
    header = _header(list(itertools.islice(csv.reader(io.StringIO(text)), 8)))
    if header != (found.model, found.fw, found.version):
        raise ValueError(f"{path.name}: header {header} changed after the scan")
    return text


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_hash(path: Path | Traversable) -> str:
    """SHA-256 of the decoded text: a copy with a BOM or other line endings has the same hash, any edit does not."""
    return _digest(_text(path))


def _suffix(name: str) -> str:
    return Path(name).suffix.lower()


@functools.cache
def published_hashes() -> dict[str, str]:
    """Content hash -> the published file's suffix (.mdi2 or .ddi2)."""
    text = files("dexmart").joinpath("data", TRUSTED_LIST).read_text(encoding="utf-8")
    rows = (line.split(None, 1) for line in text.splitlines() if line.strip() and not line.startswith("#"))
    return {digest: _suffix(name.strip()) for digest, name in rows}


def _all_published(read: list[tuple[Path | Traversable, str]]) -> bool:
    """Every (file, text) is a published file of the same kind. A list that cannot be read counts as not
    published."""
    try:
        listed = published_hashes()
    except _BAD_FILE:
        return False
    return all(listed.get(_digest(text)) == _suffix(path.name) for path, text in read)


def is_published(found: "FileSet") -> bool:
    """Bundled, or every file the set uses is a published file. A file that cannot be read counts as not
    published. _load() decides from the text it parsed; this reads the files again, for listings."""
    if found.origin == "bundled":
        return True
    used = (found.mdi2, found.ddi2, found.text_mdi2, found.text_ddi2)
    try:
        return _all_published([(p, _text(p)) for p in used if p is not None])
    except _BAD_FILE:
        return False


@dataclass(frozen=True)
class FileSet:
    """One DRIVERLIST file set: the .mdi2, and the .ddi2 with the same Model/FW/Version header, if any."""

    model: str
    fw: str
    version: int
    mdi2: Path | Traversable
    ddi2: Path | Traversable | None
    origin: str  # "external" or "bundled"
    # same header in the chosen language: names and descriptions only (see LANGUAGES)
    text_mdi2: Path | Traversable | None = None
    text_ddi2: Path | Traversable | None = None


@dataclass
class ScanResult:
    files: dict[tuple[str, str, int], FileSet]
    problems: list[str]  # skipped files as "path: reason", shown in the log and the info window


def _entries(directory: Path | Traversable, problems: list[str]) -> list[tuple[str, Path | Traversable]]:
    """(name inside the folder, file) for the files of a folder and of its subfolders, one level down
    (driverlist/<series>/<file>), sorted by that name. A folder deeper down is reported, not read."""
    out: list[tuple[str, Path | Traversable]] = []
    for entry in directory.iterdir():
        if not entry.is_dir():
            out.append((entry.name, entry))
            continue
        try:
            for inner in entry.iterdir():
                if inner.is_dir():
                    problems.append(f"{entry.name}/{inner.name}: a folder two levels down is not read")
                else:
                    out.append((f"{entry.name}/{inner.name}", inner))
        except OSError as exc:
            problems.append(f"{entry.name}: {exc}")
    return sorted(out, key=lambda e: e[0].split("/"))


def _scan_dir(
    directory: Path | Traversable, origin: str, problems: list[str]
) -> dict[tuple[str, str, int], FileSet]:
    """The .mdi2 files of one folder and its subfolders, keyed by header. Unreadable files and files without a
    header go to problems, named by their path inside the folder. Only the first 8 rows are read here; a broken
    body raises in _load() when the file is used. The same header twice (in one folder or in two) is an error."""
    found: dict[tuple[str, str, int], FileSet] = {}
    try:
        entries = _entries(directory, problems)
    except OSError as exc:
        problems.append(f"{directory}: {exc}")
        return found

    def read_header(name, path):
        try:
            header = _header(list(itertools.islice(csv.reader(io.StringIO(_text(path))), 8)))
        except _BAD_FILE as exc:
            problems.append(f"{name}: {type(exc).__name__}: {exc}")
            return None
        if header is None:
            problems.append(f"{name}: no Model, FW or Version row in the first 8 rows")
        return header

    def kind(name):
        return PurePath(name).suffix.lower()

    def stem(name):  # with the subfolder: A/x.mdi2 and B/x.ddi2 are not the same stem
        return name.rsplit(".", 1)[0]

    # a .ddi2 pairs with the .mdi2 of the same header (user 2026-10-19: same model, both files), in any
    # subfolder; the same stem in the same folder is preferred, then the same file name, then the same language,
    # so _Note_CH.mdi2 takes _Note_CH.ddi2 when two languages are present
    ddi2s = [(n, p, read_header(n, p)) for n, p in entries if kind(n) == ".ddi2"]
    # indexes keep the ddi2s order, so problems and min() ties come out as a scan of ddi2s would give them
    ddi2_by_stem: dict[str, list[tuple[str, tuple[str, str, int]]]] = {}
    ddi2_by_header: dict[tuple[str, str, int], list[tuple[str, Path | Traversable]]] = {}
    for n, p, h in ddi2s:
        if h is not None:
            ddi2_by_stem.setdefault(stem(n), []).append((n, h))
            ddi2_by_header.setdefault(h, []).append((n, p))
    by_header: dict[tuple[str, str, int], dict[str, tuple[str, Path | Traversable]]] = {}
    for name, path in entries:
        if kind(name) != ".mdi2":
            continue
        header = read_header(name, path)
        if header is None:
            continue
        langs = by_header.setdefault(header, {})
        lang = file_language(name)
        if lang in langs:
            raise ConfigError(
                f"duplicate driver file for {header[0]}{header[1]} V{header[2]:04d}: {langs[lang][0]} and {name}"
            )
        langs[lang] = name, path
        for n, h in ddi2_by_stem.get(stem(name), ()):
            if h != header:
                problems.append(f"{n}: header {h[0]}{h[1]} V{h[2]:04d} does not match {name}; not used")

    def pair(header, mdi2):
        def rank(e):
            n = e[0]
            return (
                stem(n) != stem(mdi2),
                PurePath(n).stem != PurePath(mdi2).stem,
                file_language(n) != file_language(mdi2),
            )

        same = ddi2_by_header.get(header)
        return min(same, key=rank)[1] if same else None

    for header, langs in by_header.items():
        base = langs.get("CH") or next(iter(langs.values()))
        text = langs.get(_language)
        text = None if text is base else text
        found[header] = FileSet(
            *header,
            base[1],
            pair(header, base[0]),
            origin,
            text[1] if text else None,
            pair(header, text[0]) if text else None,
        )
    return found


def scan_files(external: Path | None = None) -> ScanResult:
    """The external folder (EXTERNAL_DIR unless given) and the bundled files. An external file with the same
    header replaces the bundled one. A missing external folder is skipped."""
    external = EXTERNAL_DIR if external is None else external  # read at call time: tests replace EXTERNAL_DIR
    problems: list[str] = []
    outside = _scan_dir(external, "external", problems) if external.is_dir() else {}
    bundled = _scan_dir(files("dexmart").joinpath("data", "driverlist"), "bundled", problems)
    return ScanResult(files={**bundled, **outside}, problems=problems)


def firmware_matches(firmware: str, model: str, fw: str, version: int) -> bool:
    """True when the 100Ah string starts with this model, FW and version. The version must not run on into
    more digits: V02000 is not V200. The revision letter and build stamp after it are ignored."""
    return re.match(rf"{re.escape(model)}{re.escape(fw)}V0*{version}(?!\d)", firmware) is not None


def _texts_from(base: list, other: list) -> list:
    """Base items with the name and description of the other language's item with the same key and register."""
    names = {(i.key, i.modbus): i for i in other}
    out = []
    for item in base:
        o = names.get((item.key, item.modbus))
        if o is None:
            out.append(item)
        elif isinstance(item, DiagItem):  # its source column is text too ("參數 01-11" / "Parameter 01-11")
            source = item.source if item.function == "ReadOpTable" else o.source
            out.append(replace(item, name=o.name, description=o.description, source=source))
        else:
            out.append(replace(item, name=o.name, description=o.description))
    return out


def _localize_optables(base: OpTables, other: OpTables) -> OpTables:
    """The base tables with the other language's texts for the Digital* lists, a list only when it names the
    same parameters in the same places. Tables and keys stay from the base: they decide which cell is read."""
    digital = {}
    for key, cells in base.digital.items():
        theirs = other.digital.get(key, ())
        same = len(theirs) == len(cells) and all(
            _PARAM_ID.findall(a) == _PARAM_ID.findall(b) for a, b in zip(cells, theirs)
        )
        digital[key] = theirs if same else cells
    return replace(base, digital=digital)


def misaligned_groups(params: dict, groups: dict, texts: dict, titles: dict) -> set[int]:
    """Parameter groups whose translated texts do not sit on their own rows; such a group keeps the base
    language. Two signs, both seen in RD's files (OMS2MD1 and RMS1MD1 V0101 EN had names one or two rows off,
    so 02-01 was shown as the lower limit that 02-02 is): the group's section row does not carry its number,
    or a parameter the base file reserves has a name here.
    """
    # ponytail: a shift inside a group with a good section row and no reserved row is not seen; the bundled
    # files are covered by tests/test_driverlist.py, an external folder is not
    return {
        int(pid[:2])
        for pid, q in texts.items()
        if (int(pid[:2]) in groups and int(pid[:2]) not in titles)
        or (params[pid].reserved and not q.reserved)
    }


def _localize(params: dict, groups: dict, data: dict, found: FileSet) -> list[tuple[Path | Traversable, str]]:
    """Replace names and descriptions with the chosen language's file, in these (copied) containers. Numbers
    stay from the base. Returns the (file, text) pairs it read."""
    if found.text_mdi2 is None:
        return []
    text = _read_as_scanned(found.text_mdi2, found)
    read: list[tuple[Path | Traversable, str]] = [(found.text_mdi2, text)]
    other = parse_mdi2(text)[1]
    titles = parse_group_titles(text)
    texts = {
        pid: replace(p, name=other[pid].name, description=other[pid].description)
        for pid, p in params.items()
        if pid in other
    }
    bad = misaligned_groups(params, groups, texts, titles)
    for pid, q in texts.items():
        # the reserved flag is read from the text: a translation must not flip it
        if int(pid[:2]) not in bad and q.reserved == params[pid].reserved:
            params[pid] = q
    groups.update({g: t for g, t in titles.items() if g not in bad})
    if found.ddi2 is None or found.text_ddi2 is None:
        return read
    other_text = _read_as_scanned(found.text_ddi2, found)
    read.append((found.text_ddi2, other_text))
    odata = parse_ddi2(other_text)
    for key in ("monitor_user", "monitor_engineer", "alarm_history", "com_error_history", "diagnosis"):
        data[key] = _texts_from(data[key], odata[key])
    data["monitor"] = {
        g: _texts_from(items, odata["monitor"].get(g, [])) for g, items in data["monitor"].items()
    }
    for g, items in data["monitor"].items():  # keep monitor_user/engineer the same lists as monitor[...]
        if g in ("User", "Engineer"):
            data[f"monitor_{g.lower()}"] = items
    for key in ("dynamic", "hw_info"):
        data[key] = {pg: _texts_from(items, odata[key].get(pg, [])) for pg, items in data[key].items()}
    data["optables"] = _localize_optables(data["optables"], odata["optables"])
    return read


def _load(found: FileSet) -> DriverFile:
    """Parse one file set. A broken file raises ConfigError naming it: the scan checked only the headers."""
    source = str(found.mdi2) if found.origin == "external" else found.mdi2.name
    try:
        # published is decided from the texts parsed here, not from a second read the file may change under
        text = _read_as_scanned(found.mdi2, found)
        read: list[tuple[Path | Traversable, str]] = [(found.mdi2, text)]
        data = {}
        if found.ddi2 is not None:
            ddi2_text = _read_as_scanned(found.ddi2, found)
            read.append((found.ddi2, ddi2_text))
            data = parse_ddi2(ddi2_text)
        params, groups = parse_mdi2(text)[1], parse_group_titles(text)
        if found.text_mdi2 is not None:
            p2, g2, d2 = dict(params), dict(groups), dict(data)
            try:
                translated = _localize(p2, g2, d2, found)
                params, groups, data = p2, g2, d2
                read += translated
            except _BAD_FILE:
                pass  # a broken translation keeps the base (CH) texts; numbers never come from it
        return DriverFile(
            found.model,
            found.fw,
            found.version,
            params,
            **data,
            groups=groups,
            origin=found.origin,
            source=source,
            has_ddi2=found.ddi2 is not None,
            published=found.origin == "bundled" or _all_published(read),
        )
    except _BAD_FILE as exc:
        raise ConfigError(
            f"{source}: cannot parse this DRIVERLIST file: {type(exc).__name__}: {exc}"
        ) from exc


def driver_file_for(firmware: str, external: Path | None = None) -> DriverFile | None:
    """The file set whose header matches this exact 100Ah string, or None. No fallback to a nearby version
    (spec A §4). The revision letter and build stamp after the version ('b 2026070210T11') are ignored here:
    the files carry none. The verified_firmware list in models.json compares the full string."""
    for key, found in scan_files(external).files.items():
        if firmware_matches(firmware, *key):
            return _load(found)
    return None


def load_driver_file(model: str, fw: str, version: int, external: Path | None = None) -> DriverFile | None:
    """The file set for this exact model, FW and version, or None."""
    found = scan_files(external).files.get((model, fw, version))
    return None if found is None else _load(found)
