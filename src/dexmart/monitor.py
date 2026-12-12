"""Read data registers described by a DRIVERLIST .ddi2 file: monitor, history, dynamic pages, diagnosis."""

import re
from dataclasses import dataclass, replace

from .driverlist import DataItem, DiagItem, DriverFile, OpTables, modbus_to_sdo
from .errors import ConfigError
from .optable import resolve_op_source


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
    resolved: str | None = None  # a ReadOpTable row's Source for the current values (optable.py)
    hidden: bool = False  # DataType Hide: a status register the IO rows read; A_HMI does not list it
    state: bool | None = None  # an IOFunction row's input/output bit; None when the file does not name it
    functions: str = ""  # an IOFunction row's function list, "0 = NC, 1 = SPD-OUT, ..."; `value` is the code

    @property
    def shown_source(self) -> str:
        return self.source if self.resolved is None else self.resolved


@dataclass(frozen=True)
class HwInfo:
    page: int  # the watch page the drive showed during the whole read
    readings: list[Reading]  # in file order: some files repeat an Index key, so not a dict by key


def hw_info_address(modbus: int) -> tuple[int, int]:
    """HWInfor row 81xxh -> 3081h sub xx + 1: A_HMI's UART region 81h (COM_HW_INFO_INDEX) under the 3000h +
    region rule, which CANopen v8 does not list for 81h. PJI106 answered it on CAN (bench 2026-12-02)."""
    if modbus >> 8 != 0x81 or modbus & 0xFF > 0x1F:
        raise ConfigError(f"HWInfor register {modbus:04X}h is not a row of region 81h (8100h..811Fh)")
    return 0x3081, (modbus & 0xFF) + 1


def read_rows(sdo, items: list[DataItem], address=modbus_to_sdo) -> list[Reading]:
    out = []
    for item in items:
        if item.name == "-":  # not present on this page
            continue
        raw = sdo.read_u16(*address(item.modbus))
        out.append(Reading(item.key, item.name, raw, item.decode(raw), item.description))
    return out


def read_items(sdo, items: list[DataItem]) -> dict[str, Reading]:
    return {r.key: r for r in read_rows(sdo, items)}


def read_diagnosis(sdo, items: list[DiagItem], optables: OpTables | None = None) -> list[DiagReading]:
    """One reading per item, Hide rows included (the IO rows read them). An IOFunction row carries its state
    and function list; with the file's `optables`, a ReadOpTable row also carries its resolved Source."""
    out = []
    for d in items:
        hidden = d.hidden
        try:
            address = modbus_to_sdo(d.modbus)
        except ConfigError:
            out.append(
                DiagReading(d.key, d.name, d.group, None, None, d.description, d.source, hidden=hidden)
            )
            continue
        raw = sdo.read_u16(*address)
        value = raw - 0x10000 if d.signed and raw & 0x8000 else raw
        out.append(DiagReading(d.key, d.name, d.group, raw, value, d.description, d.source, hidden=hidden))
    raws = [r.raw for r in out]
    for i, d in enumerate(items):
        if d.function == "ReadOpTable" and optables is not None:
            out[i] = replace(out[i], resolved=resolve_op_source(d, raws, optables))
        elif d.data_type == "IOFunction" and len(d.arguments) >= 3:
            out[i] = replace(out[i], state=_io_state(d, items, raws), functions=d.arguments[2])
    return out


def _io_state(d: DiagItem, items: list[DiagItem], raws: list[int | None]) -> bool | None:
    """A_HMI FormManage.cpp (IOFunction): bit arguments[1] of the row that arguments[0] names, found by its
    number as A_HMI finds it. None unless that row is a Hide status row with that key and a value, and the bit
    is 0..15. K04MDS* Diag20 names an IO row and RMS1MD1 V0100/V0101 write 'Dia21': A_HMI shows another row's
    bit there."""
    row, bit = d.arguments[0], d.arguments[1]
    number = re.fullmatch(r"Diag([0-9]{2})", row)
    index = int(number[1]) - 1 if number else -1
    if not (0 <= index < len(items) and items[index].key == row and items[index].hidden):
        return None
    raw = raws[index]
    if raw is None or not re.fullmatch(r"[0-9]{1,2}", bit) or int(bit) > 15:
        return None
    return bool(raw >> int(bit) & 1)


def _monitor_signed(driver: DriverFile):
    """(index, sub) of signed monitor registers, from the .ddi2 file."""
    for item in (i for items in driver.monitor.values() for i in items):
        if item.signed:
            yield modbus_to_sdo(item.modbus)
