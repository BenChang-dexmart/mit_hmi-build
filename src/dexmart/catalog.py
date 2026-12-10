"""Effective parameter definitions: a DRIVERLIST file merged with the MIT overlay (spec A §4)."""

import math
from dataclasses import dataclass

from .driverlist import DriverFile, language
from .errors import ConfigError
from .params import ParamSpec

ENGINEER_LEVEL = 3  # A_HMI: .mdi2 Lv 1 rows need master level 3 (password)


@dataclass(frozen=True)
class Entry:
    """What the SDK enforces for one parameter. Engineering value = raw * scale.

    `default` is the DRIVERLIST file's default, not the drive's own default table (they differ on the
    PJI106 bench drive); read_all("default") gives the drive's."""

    id: str
    name: str
    description: str
    default: int
    raw_min: int
    raw_max: int
    apply: str
    lv: str
    eep_modbus: int
    unit: str | None = None
    scale: float = 1.0
    zero_means: float | None = None
    enum: dict[int, str] | None = None
    writable_mask: int = 0xFFFF
    note: str = ""
    check_drive_range: bool = False  # range came from params.json: also enforce the drive's own Max/Min
    unnamed: bool = False  # reserved in the file and given no name by params.json: the name is "-"

    def to_value(self, raw: int) -> float | int:
        if raw == 0 and self.zero_means is not None:
            return self.zero_means
        return raw if self.scale == 1 else raw * self.scale

    def check_raw(self, raw: int, *, table: bool = False, ranged: bool = True) -> int:
        """Validate a raw register value. With a partial mask only the masked bits are range-checked.
        An enum row takes any member. With table=True (a Default/Max/Min write) the whole word must lie within
        the file's Min..Max, mask or not: an MIT enum member can exceed it (01-11 = 6 against Max 5), and a
        table word with reserved bits set is outside it (05-30: 65534 against 0..1). ranged=False
        (Motor.unrestricted) keeps only what the register can hold: an int of 16 bits."""
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ConfigError(f"{self.id}: raw value must be an int, got {raw!r}")
        if not 0 <= raw <= 0xFFFF:
            raise ConfigError(f"{self.id}: raw {raw} outside 0..65535")
        if not ranged:
            return raw
        if self.enum is not None:
            if raw not in self.enum:
                raise ConfigError(f"{self.id}: {raw} not in {sorted(self.enum)}")
            if not table:
                return raw
        checked = raw if table else raw & self.writable_mask
        if not self.raw_min <= checked <= self.raw_max:
            raise ConfigError(f"{self.id}: raw {checked} outside {self.raw_min}..{self.raw_max}")
        return raw

    def to_raw(self, value: float, *, ranged: bool = True) -> int:
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise ConfigError(f"{self.id}: {value!r} is not a finite number")
        raw = round(value / self.scale)
        if not math.isclose(raw * self.scale, value, rel_tol=0, abs_tol=self.scale * 1e-6):
            raise ConfigError(
                f"{self.id}: {value} is not a multiple of {self.scale} {self.unit or ''}".rstrip()
            )
        return self.check_raw(raw, ranged=ranged)


def write_refusal(entry: Entry, access_level: int) -> str | None:
    """Why a parameter row is not written at this access level, or None. A row the file marks reserved and
    gives no name (its meaning is UNKNOWN) and an engineer-level row (.mdi2 Lv 1) both need access level 3,
    as A_HMI writes every PA at a master level above 0."""
    if entry.unnamed and access_level < ENGINEER_LEVEL:
        return f"{entry.id} is reserved in the parameter file; it needs access level {ENGINEER_LEVEL}"
    if entry.lv == "1" and access_level < ENGINEER_LEVEL:
        return f"{entry.id} is an engineer-level parameter; it needs access level {ENGINEER_LEVEL}"
    return None


# Files for MIT firmware (spec A §4). OMS2/OMJ1 V0100 predate MIT in their text, so their reserved MIT rows
# take the overlay range and 01-11 takes the MIT enum. Other reserved rows take the drive's own Max/Min. OMS1 V0101 is already MIT. OMS1 V0100 is pre-MIT:
# no MIT overrides there.
# The 2026-11-11 files list "6 = MIT_Mode" in the 01-11 text, yet OMS2 V0101, OMJ1 V0101, OM21 V0101 and RMS1
# V0101 give Max 5 (a file error, docs/ACCEPTANCE.md); the MIT enum lets 6 through, as for the older files (the
# drive aborts values outside its own Max/Min).
MIT_FILES = frozenset(
    {
        ("OMS2", "MD1", 100),
        ("OMJ1", "MD1", 100),
        ("OMS1", "MD1", 101),
        ("OMS1", "MD1", 102),
        ("OMS2", "MD1", 101),
        ("OMJ1", "MD1", 101),
        ("OM11", "MD1", 102),
        ("OM21", "MD1", 101),
        ("RMS1", "MD1", 101),
    }
)

# params.json describes the joint-module drives only: in another drive family the same number is another
# parameter (B01VDU2 01-11 is a time in ms, LC1MDS1 05-30 a temperature), so those files get no overlay.
OVERLAY_FAMILY = frozenset((model, fw) for model, fw, _version in MIT_FILES)

# Shown after the file's own text on MIT firmware: the files predate MIT (spec 2026-10-07 multi-motor).
# (Chinese, English): by the DRIVERLIST text language, as the description they follow
MIT_NOTES = {
    "01-11": ("；6 = MIT_Mode（MIT v7 §6）", "; 6 = MIT_Mode (MIT v7 §6)"),
    "09-19": (
        "；MIT 只能用 1～15（MIT 合法 ID 與參數檔 Max 32 的交集）",
        "; MIT can use only 1 to 15 (the MIT IDs within the file's Max 32)",
    ),
}


def build_catalog(driver: DriverFile, overlay: dict[str, ParamSpec]) -> dict[str, Entry]:
    mit_file = (driver.model, driver.fw, driver.version) in MIT_FILES
    catalog = {}
    for pid, p in driver.params.items():
        o = overlay.get(pid) if (driver.model, driver.fw) in OVERLAY_FAMILY else None
        name, description, raw_min, raw_max, note = p.name, p.description, p.min, p.max, ""
        check_drive_range = False
        enum = o.enum if o else None
        if enum is not None and not mit_file:
            enum = {k: v for k, v in enum.items() if p.min <= k <= p.max}
        if mit_file and o is not None and p.reserved and o.raw_max is not None:
            name, description, raw_min, raw_max = o.name, o.source, o.raw_min, o.raw_max
            note = f"{driver.model} V{driver.version:04d} file marks {pid} reserved; range from params.json"
            check_drive_range = True
        elif p.reserved and (o is None or o.raw_max is None):
            # 0..0 in the file, yet the drive holds real values (PJI106: 06-27 = 50, 09-25 = 8736)
            raw_min, raw_max = 0, 0xFFFF
            note = f"{driver.model} V{driver.version:04d} file marks {pid} reserved; the drive's own Max/Min apply"
            check_drive_range = True
        if mit_file and pid in MIT_NOTES and not (pid == "01-11" and "MIT" in description):
            description += MIT_NOTES[pid][1 if language() == "EN" else 0]
        catalog[pid] = Entry(
            id=pid,
            name=name,
            description=description,
            default=p.default,
            raw_min=raw_min,
            raw_max=raw_max,
            apply=p.apply,
            lv=p.lv,
            eep_modbus=p.eep_modbus,
            unit=o.unit if o else None,
            scale=o.scale if o else 1.0,
            zero_means=o.zero_means if o else None,
            enum=enum,
            writable_mask=o.writable_mask if o else 0xFFFF,
            note=note,
            check_drive_range=check_drive_range,
            unnamed=p.reserved and name == p.name,
        )
    return catalog
