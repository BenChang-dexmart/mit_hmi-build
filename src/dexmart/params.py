"""Drive parameter addressing (CANopen v8 §8.2, §14.3) and the MIT overlay record (data/params.json)."""

import json
import re
from dataclasses import dataclass
from importlib.resources import files

from .errors import ConfigError

EEP_BASE = 0x3000  # 3001h..3009h = EEP groups 01..09
DEFAULT_BASE = 0x300A  # 300Bh..3013h = default values
MAX_BASE = 0x3014  # 3015h..301Dh = maximum values
MIN_BASE = 0x301E  # 301Fh..3027h = minimum values
RAM_BASE = 0x303C  # 303Dh..3045h = RAM groups 01..09
_BASES = {"ram": RAM_BASE, "eep": EEP_BASE, "default": DEFAULT_BASE, "max": MAX_BASE, "min": MIN_BASE}
READ_TARGETS = tuple(_BASES)
WRITE_TARGETS = ("ram", "eep")
LIMIT_TABLES = ("default", "max", "min")
_ID = re.compile(r"(\d{2})-(\d{2})")


@dataclass(frozen=True)
class ParamId:
    """Parameter 'GG-II'. Only groups 01..09 have a CAN mapping; 300Ah (maintenance) is never produced."""

    group: int
    item: int

    @classmethod
    def parse(cls, text: str) -> "ParamId":
        m = _ID.fullmatch(text)
        if not m:
            raise ConfigError(f"parameter id {text!r} must look like '07-23'")
        group, item = int(m[1]), int(m[2])
        if not 1 <= group <= 9:
            raise ConfigError(f"group {group:02d} has no CAN mapping (only 01..09)")
        if not 1 <= item <= 32:
            raise ConfigError(f"item {item:02d} outside 01..32")
        return cls(group, item)

    def __str__(self) -> str:
        return f"{self.group:02d}-{self.item:02d}"

    def address(self, target: str) -> tuple[int, int]:
        """(index, sub-index) for a target in READ_TARGETS. Sub-index equals the item number."""
        if target not in _BASES:
            raise ConfigError(f"target must be one of {', '.join(READ_TARGETS)}, not {target!r}")
        return _BASES[target] + self.group, self.item


def parameter_at(index: int, sub: int) -> tuple[str, str] | None:
    """('07-23', 'ram') for the object and sub-index that hold a parameter in one of the five tables (the
    inverse of ParamId.address), else None."""
    if not 1 <= sub <= 32:
        return None
    for target, base in _BASES.items():
        if 1 <= index - base <= 9:
            return f"{index - base:02d}-{sub:02d}", target
    return None


@dataclass(frozen=True)
class ParamSpec:
    """MIT overlay row from params.json: conversion data plus the range used when the file says reserved."""

    id: str
    name: str
    unit: str | None = None
    scale: float = 1.0
    zero_means: float | None = None
    writable_mask: int = 0xFFFF  # bits the SDK may change; other bits must keep their current value
    enum: dict[int, str] | None = None
    raw_min: int = 0
    raw_max: int | None = None  # used only for rows the DRIVERLIST file marks reserved
    source: str = ""


def _read() -> dict:
    return json.loads(files("dexmart").joinpath("data", "params.json").read_text(encoding="utf-8"))


def _param(entry: dict) -> ParamSpec:
    ParamId.parse(entry["id"])  # reject ids without a CAN mapping
    if "enum" in entry:
        entry["enum"] = {int(k): v for k, v in entry["enum"].items()}
    return ParamSpec(**entry)


def load_params() -> dict[str, ParamSpec]:
    """A malformed data/params.json raises ConfigError, not KeyError/TypeError."""
    try:
        specs = [_param(entry) for entry in _read()["params"]]
    except ConfigError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ConfigError(f"data/params.json: malformed entry: {type(exc).__name__}: {exc}") from None
    return {p.id: p for p in specs}
