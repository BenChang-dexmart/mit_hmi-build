"""CANopen EDS files (CiA 306) of the Dexmart drives: the object dictionary as data. Pure: nothing here
touches the bus. An EDS says what the firmware's author listed; whether the drive answers every object is
UNKNOWN until read (docs/ACCEPTANCE.md).

The firmware version is only in the file name (`[DeviceInfo]` has none):
`<MODEL+FW>_V<version>[letter]_<date>_R<n>[_<variant>].eds`, e.g. `OMS2MD1_V0100_20260506_R10_MultiCMD.eds`.
A firmware with two files has one per power-on PDO mapping (CiA 402 or Multi-Drive, EEP 01-11); they hold
the same objects and differ only in `DefaultValue`s."""

import re
import sys
from dataclasses import dataclass, field
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path, PurePath

from .driverlist import DriverFile
from .errors import ConfigError
from .params import WRITE_TARGETS, parameter_at

DATA_TYPES = {  # CiA 301 §7.4.7
    0x0001: "BOOLEAN",
    0x0002: "INTEGER8",
    0x0003: "INTEGER16",
    0x0004: "INTEGER32",
    0x0005: "UNSIGNED8",
    0x0006: "UNSIGNED16",
    0x0007: "UNSIGNED32",
    0x0008: "REAL32",
    0x0009: "VISIBLE_STRING",
    0x000A: "OCTET_STRING",
    0x000B: "UNICODE_STRING",
    0x000F: "DOMAIN",
    0x0011: "REAL64",
    0x0015: "INTEGER64",
    0x001B: "UNSIGNED64",
}
_INTEGERS = {  # data type -> (bytes, signed)
    0x0001: (1, False),
    0x0002: (1, True),
    0x0003: (2, True),
    0x0004: (4, True),
    0x0005: (1, False),
    0x0006: (2, False),
    0x0007: (4, False),
}
BOOLEAN, VISIBLE_STRING = 0x0001, 0x0009
VAR, ARRAY, RECORD = 0x7, 0x8, 0x9
OBJECT_TYPES = {VAR: "VAR", ARRAY: "ARRAY", RECORD: "RECORD"}
_READABLE = frozenset({"ro", "rw", "rww", "rwr", "const"})
_PARAMETER_WRITABLE = frozenset({"rw", "rww", "rwr"})
_OBJECT_WRITABLE = _PARAMETER_WRITABLE | {"wo"}

# The folder next to the frozen exe (the release folder ships the files there for the customer's CANopen
# master); when run from source, eds/ under the working directory.
EXTERNAL_DIR = Path(sys.executable).parent / "eds" if getattr(sys, "frozen", False) else Path("eds")

_NAME = re.compile(r"([A-Za-z0-9]+)_V(\d+)([A-Za-z]?)_(\d{8})_R\d+(?:_(.+))?\.eds", re.IGNORECASE)
_OBJECT = re.compile(r"([0-9A-Fa-f]{4})(?:sub([0-9A-Fa-f]{1,2}))?", re.IGNORECASE)
_HEADERS = frozenset(
    {
        "fileinfo",
        "deviceinfo",
        "dummyusage",
        "comments",
        "mandatoryobjects",
        "optionalobjects",
        "manufacturerobjects",
    }
)
_KEYS = frozenset(
    {
        "parametername",
        "objecttype",
        "datatype",
        "accesstype",
        "defaultvalue",
        "pdomapping",
        "subnumber",
        "lowlimit",
        "highlimit",
        "objflags",
        "compactsubobj",
    }
)


@dataclass(frozen=True)
class OdEntry:
    """One value of the dictionary: a VAR object (sub-index 0) or one sub-index of an ARRAY or RECORD."""

    index: int
    sub: int
    name: str
    data_type: int
    access: str  # as the file says: ro, rw, rww, wo, const
    default: str = ""  # the file's DefaultValue text, not a drive value
    notes: tuple[str, ...] = ()  # remark lines the file has under the entry ("Reserved", the mapped object)
    low: str = ""  # the file's LowLimit and HighLimit texts; "" when it gives none
    high: str = ""

    @property
    def readable(self) -> bool:
        return self.access in _READABLE

    @property
    def writable(self) -> bool:
        return self.access in _OBJECT_WRITABLE

    @property
    def size(self) -> int:
        """Bytes of an integer type, 0 for the others."""
        return _INTEGERS.get(self.data_type, (0, False))[0]

    @property
    def type_name(self) -> str:
        return DATA_TYPES.get(self.data_type, f"0x{self.data_type:04X}")

    def _type_range(self) -> tuple[int, int] | None:
        if self.data_type not in _INTEGERS:
            return None
        if self.data_type == BOOLEAN:
            return 0, 1
        size, signed = _INTEGERS[self.data_type]
        bits = size * 8
        return (-(1 << bits - 1), (1 << bits - 1) - 1) if signed else (0, (1 << bits) - 1)

    def value_range(self) -> tuple[int, int] | None:
        """(lowest, highest) value that is written: an integer type's range, narrowed by the file's LowLimit
        and HighLimit. None for the other types, and when a limit is not a number, lies outside the type or
        leaves no value (how the file means such a limit is not known, so nothing is written)."""
        bounds = self._type_range()
        if bounds is None:
            return None
        try:
            low = int(self.low, 0) if self.low else bounds[0]
            high = int(self.high, 0) if self.high else bounds[1]
        except ValueError:
            return None
        return (low, high) if bounds[0] <= low <= high <= bounds[1] else None

    def encode(self, value: int) -> int:
        """The unsigned word an SDO download of `value` carries, `size` bytes. Raises ConfigError for an
        entry the file does not call writable, a type that is not an integer, limits that give no range, or
        a value outside value_range()."""
        if not self.writable:
            raise ConfigError(f"{self.index:04X}h:{self.sub:02X}h is not writable (access {self.access!r})")
        bounds = self.value_range()
        if bounds is None and self._type_range() is not None:
            raise ConfigError(
                f"{self.index:04X}h:{self.sub:02X}h {self.type_name}: the file's limits {self.low!r}.."
                f"{self.high!r} give no range of the type; not written"
            )
        if bounds is None:
            raise ConfigError(
                f"{self.index:04X}h:{self.sub:02X}h is {self.type_name}: only integer types are written"
            )
        if isinstance(value, bool) or not isinstance(value, int) or not bounds[0] <= value <= bounds[1]:
            raise ConfigError(
                f"{self.index:04X}h:{self.sub:02X}h {self.type_name}: {value!r} outside {bounds[0]}..{bounds[1]}"
            )
        return value & (1 << self.size * 8) - 1

    def decode(self, data: bytes) -> int | str | bytes:
        """An uploaded value by this entry's data type: int for the integer types, str for VISIBLE_STRING.
        Four bytes for a shorter integer are taken when the rest is padding (zero, or the sign). Anything
        else comes back as the bytes it was."""
        if self.data_type == VISIBLE_STRING:
            return data.decode("ascii", errors="replace").strip("\x00 ")
        size, signed = _INTEGERS.get(self.data_type, (0, False))
        if not size:
            return data
        head, rest = data[:size], data[size:]
        if len(head) != size or len(data) not in (size, 4):
            return data
        value = int.from_bytes(head, "little", signed=signed)
        padding = (b"\0" * len(rest), b"\xff" * len(rest)) if value < 0 else (b"\0" * len(rest),)
        return value if rest in padding else data


@dataclass(frozen=True)
class OdObject:
    index: int
    name: str
    object_type: int
    entries: tuple[OdEntry, ...]  # a VAR has one (sub-index 0); ARRAY and RECORD their sub-indexes in order
    notes: tuple[str, ...] = ()  # remark lines under an ARRAY or RECORD head (a VAR's are on its entry)

    @property
    def kind(self) -> str:
        return OBJECT_TYPES.get(self.object_type, f"0x{self.object_type:X}")

    @property
    def is_var(self) -> bool:
        return self.object_type == VAR


@dataclass(frozen=True)
class EdsFile:
    """One EDS file, described by its name."""

    model: str  # "OMS2MD1": DRIVERLIST Model + FW
    version: int
    revision: str  # the letter after the version in the name ("b"), usually ""
    date: str
    variant: str  # "CIA402CAN", "MultiCMD", or "" when the firmware has one file
    path: Path | Traversable
    origin: str  # "external" or "bundled"

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def source(self) -> str:
        """The path, or the file name when bundled."""
        return str(self.path) if self.origin == "external" else self.name

    @property
    def key(self) -> tuple[str, int, str]:
        """One file per key is used; the variant is compared without case or punctuation."""
        return self.model, self.version, re.sub(r"[^a-z0-9]", "", self.variant.lower())


@dataclass(frozen=True)
class Dictionary:
    file: EdsFile
    objects: dict[int, OdObject]  # by index, ascending
    problems: tuple[str, ...] = ()  # sections that could not be read, as "[section]: reason"


@dataclass
class ScanResult:
    # sorted by model and version; of one firmware the external files first, then by variant
    files: list[EdsFile]
    problems: list[str] = field(default_factory=list)  # files not used, as "path: reason"


def parse_name(name: str) -> tuple[str, int, str, str, str] | None:
    """(model, version, revision, date, variant) from an EDS file name, or None when it has another form."""
    m = _NAME.fullmatch(PurePath(name).name)
    return (m[1], int(m[2]), m[3], m[4], m[5] or "") if m else None


def _sections(text: str, problems: list[str]) -> list[tuple[str, dict[str, str], list[str]]]:
    """(name, fields by lower-case key, remarks) per section, in file order. The files are not clean INI: a
    line without a known key (`Reserved`, `BusV`, `0000h =Alarm Reset`) is a remark on the section above."""
    sections: list[tuple[str, dict[str, str], list[str]]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            sections.append((line[1:-1].strip(), {}, []))
            continue
        if not sections:
            problems.append(f"{line}: before the first section")
            continue
        key, eq, value = line.partition("=")
        key = key.strip().lower()
        _name, fields, remarks = sections[-1]
        if eq and key in _KEYS:
            fields.setdefault(key, value.strip())
        else:
            remarks.append(line)
    return sections


def _entry(index: int, sub: int, fields: dict[str, str], remarks: list[str]) -> OdEntry:
    """Raises ValueError naming what the section lacks."""
    for key in ("parametername", "datatype", "accesstype"):
        if not fields.get(key):
            raise ValueError(f"no {key}")
    return OdEntry(
        index,
        sub,
        fields["parametername"],
        int(fields["datatype"], 0),
        fields["accesstype"].lower(),
        fields.get("defaultvalue", ""),
        tuple(remarks),
        fields.get("lowlimit", ""),
        fields.get("highlimit", ""),
    )


def parse(text: str) -> tuple[dict[int, OdObject], list[str]]:
    """The objects of an EDS text by index, and what could not be read. A section that is not usable (no
    name, no data type, a sub-index without its object, a second copy) is left out and listed; nothing is
    guessed."""
    problems: list[str] = []
    heads: dict[int, tuple[str, int, int | None, tuple[str, ...]]] = {}  # name, type, SubNumber, remarks
    entries: dict[int, dict[int, OdEntry]] = {}
    for name, fields, remarks in _sections(text, problems):
        m = _OBJECT.fullmatch(name)
        if m is None:
            if name.lower() not in _HEADERS:
                problems.append(f"[{name}]: not an object section")
            continue
        index = int(m[1], 16)
        try:
            if m[2] is not None:
                sub = int(m[2], 16)
                if index not in heads:
                    raise ValueError(f"no [{m[1]}] section before it")
                if heads[index][1] == VAR:
                    raise ValueError(f"[{m[1]}] is a VAR: it has no sub-index")
                if sub in entries[index]:
                    raise ValueError("a second section for this sub-index")
                entries[index][sub] = _entry(index, sub, fields, remarks)
                continue
            if index in heads:
                raise ValueError("a second section for this object")
            if not fields.get("parametername"):
                raise ValueError("no parametername")
            object_type = int(fields.get("objecttype", "0x7"), 0)  # CiA 306: VAR when the key is absent
            entry = _entry(index, 0, fields, remarks) if object_type == VAR else None
            count = int(fields["subnumber"], 0) if "subnumber" in fields else None
            heads[index] = (fields["parametername"], object_type, count, () if entry else tuple(remarks))
            entries[index] = {0: entry} if entry else {}
        except ValueError as exc:
            problems.append(f"[{name}]: {exc}")
    objects = {}
    for index in sorted(heads):
        name, object_type, count, notes = heads[index]
        found = entries[index]
        if object_type != VAR and count is not None and count != len(found):
            problems.append(
                f"[{index:04X}]: SubNumber is {count}, the file has {len(found)} sub-index sections"
            )
        if found:
            objects[index] = OdObject(index, name, object_type, tuple(found[s] for s in sorted(found)), notes)
        elif object_type != VAR:
            problems.append(f"[{index:04X}]: no sub-index section")
    return objects, problems


def _scan_dir(directory: Path | Traversable, origin: str, problems: list[str]) -> dict[tuple, EdsFile]:
    try:
        paths = sorted(directory.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        problems.append(f"{directory}: {exc}")
        return {}
    found: dict[tuple, EdsFile] = {}
    for path in paths:
        if PurePath(path.name).suffix.lower() != ".eds":
            continue
        parsed = parse_name(path.name)
        if parsed is None:
            problems.append(f"{path}: the name is not <model>_V<version>_<date>_R<n>[_<variant>].eds")
            continue
        file = EdsFile(*parsed, path, origin)
        other = found.get(file.key)
        if other is not None:  # two dates of one firmware and variant: the newer one
            file, older = (file, other) if file.date >= other.date else (other, file)
            problems.append(f"{older.path}: older than {file.name} ({file.date}); not used")
        found[file.key] = file
    return found


def scan(external: Path | None = None) -> ScanResult:
    """The external folder (EXTERNAL_DIR unless given) and the bundled files. An external file replaces the
    bundled one of the same model, version and variant, and comes before a bundled one of another variant.
    A missing external folder is skipped."""
    external = EXTERNAL_DIR if external is None else external  # read at call time: tests replace EXTERNAL_DIR
    problems: list[str] = []
    outside = _scan_dir(external, "external", problems) if external.is_dir() else {}
    bundled = _scan_dir(files("dexmart").joinpath("data", "eds"), "bundled", problems)
    merged = {**bundled, **outside}
    order = sorted(merged, key=lambda k: (k[0], k[1], merged[k].origin != "external", k[2]))
    return ScanResult([merged[key] for key in order], problems)


def eds_file_for(firmware: str, external: Path | None = None) -> EdsFile | None:
    """The file for this 100Ah string: of its model (DRIVERLIST Model + FW) the file of its version, else
    the highest version below it, else the lowest above it (user 2026-11-27: the model decides, not the
    version). The revision letter and build stamp are ignored. Of several files of the chosen version the
    first of scan() is taken: a file the user put in the external folder, else the first variant by name
    (CiA 402 before MultiCMD). The variants differ only in DefaultValue. Which rows can be written never
    depends on this choice: writable_parameter() asks the drive's own DRIVERLIST file."""
    best: tuple[tuple[bool, bool, int], EdsFile] | None = None
    for file in scan(external).files:
        m = re.match(rf"{re.escape(file.model)}V(\d+)", firmware)  # as driverlist.firmware_matches() reads it
        if m is None:
            continue
        version = int(m[1])
        rank = (file.version != version, file.version > version, abs(file.version - version))
        if best is None or rank < best[0]:  # strict: the first file of a version keeps its place
            best = (rank, file)
    return None if best is None else best[1]


def load(file: EdsFile) -> Dictionary:
    """Parse one file. An unreadable file gives an empty dictionary whose problems say why."""
    try:
        objects, problems = parse(file.path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        objects, problems = {}, [f"{file.source}: {type(exc).__name__}: {exc}"]
    return Dictionary(file, objects, tuple(problems))


def dictionary_for(firmware: str, external: Path | None = None) -> Dictionary | None:
    file = eds_file_for(firmware, external)
    return None if file is None else load(file)


def writable_parameter(entry: OdEntry, driver: DriverFile | None) -> tuple[str, str] | None:
    """(parameter id, "eep" | "ram") when this entry is a drive parameter that Motor.write_raw() writes, else
    None. Deny by default: only an EEP (3001h-3009h) or RAM (303Dh-3045h) group object, sub-index 01h-20h,
    that the EDS lists as writable and that the DRIVERLIST file in use names and does not mark reserved.
    Communication objects, CiA 402 objects, the maintenance command (300Ah), Net IO, the Default/Max/Min
    tables, monitor data and the Multi-Drive commands are never parameters."""
    found = parameter_at(entry.index, entry.sub)
    if (
        found is None
        or found[1] not in WRITE_TARGETS
        or entry.access not in _PARAMETER_WRITABLE
        or driver is None
    ):
        return None
    row = driver.params.get(found[0])
    return None if row is None or row.reserved else found
