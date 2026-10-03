"""Read data registers described by a DRIVERLIST .ddi2 file: monitor, history, dynamic pages, diagnosis."""

from dataclasses import dataclass

from .driverlist import DataItem, DiagItem, modbus_to_sdo
from .errors import ConfigError


@dataclass(frozen=True)
class Reading:
    key: str
    name: str
    raw: int
    value: int  # raw decoded as signed or unsigned per the .ddi2 file; units are in `description`
    description: str


@dataclass(frozen=True)
class DiagReading:
    key: str
    name: str
    group: str
    raw: int | None  # None when the register has no CANopen mapping
    value: int | None
    description: str
    source: str


def read_items(sdo, items: list[DataItem]) -> dict[str, Reading]:
    out = {}
    for item in items:
        if item.name == "-":  # not present on this page
            continue
        raw = sdo.read_u16(*modbus_to_sdo(item.modbus))
        out[item.key] = Reading(item.key, item.name, raw, item.decode(raw), item.description)
    return out


def read_diagnosis(sdo, items: list[DiagItem]) -> list[DiagReading]:
    out = []
    for d in items:
        try:
            address = modbus_to_sdo(d.modbus)
        except ConfigError:
            out.append(DiagReading(d.key, d.name, d.group, None, None, d.description, d.source))
            continue
        raw = sdo.read_u16(*address)
        value = raw - 0x10000 if d.signed and raw & 0x8000 else raw
        out.append(DiagReading(d.key, d.name, d.group, raw, value, d.description, d.source))
    return out
