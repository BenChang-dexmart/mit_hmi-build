from dataclasses import dataclass
from enum import Enum

from . import pdo as _pdo
from .eds import OdEntry
from .params import (
    EEP_BASE,
    MAX_BASE,
    MIN_BASE,
    RAM_BASE,
)

MAINTENANCE_INDEX = 0x300A  # CANopen v8 §14.3, write-only, sub 00h
NET_IO_X, NET_IO_Y = 0x3014, 0x301E  # VAR objects, sub 00h
# controlword, mode, targets, offsets (§17)
_CIA402_COMMANDS = frozenset({0x6040, 0x6060, 0x60FF, 0x6071, 0x607A, 0x60B0, 0x60B1, 0x60B2})
_MULTI_DRIVE_OBJECTS = (0x3051, 0x305B, 0x3052, 0x305C)  # M1 and M2 Multi-Drive / -Lite (CANopen v8 §15)
# Never written by RPDO (CANopen v8 §8.2): EEP 3001h..3009h, maintenance 300Ah, Default 300Bh..3013h, Max 3015h..301Dh,
# Min 301Fh..3027h (the drive's own range, which _check_drive_range trusts), RAM 303Dh..3045h. 3014h/301Eh are Net IO.
_PARAMETER_OBJECTS = frozenset(
    (
        *range(EEP_BASE + 1, MAX_BASE),
        *range(MAX_BASE + 1, MIN_BASE),
        *range(MIN_BASE + 1, MIN_BASE + 10),
        *range(RAM_BASE + 1, RAM_BASE + 10),
    )
)


class ObjectPath(Enum):
    """How write_object() writes an object: the path that already owns its rules, and so its stop."""

    PARAMETER = "parameter"
    MAINTENANCE = "maintenance"
    NET_IO = "net_io"
    PDO = "pdo"
    CIA402 = "cia402"
    PLAIN = "plain"

    @property
    def moves(self) -> bool:
        """The write can start motion or energize the drive (the HMI warns more strongly). An alarm reset
        (300Ah) may resume a run."""
        return self in (ObjectPath.MAINTENANCE, ObjectPath.NET_IO, ObjectPath.CIA402)


@dataclass(frozen=True)
class ObjectRefusal:
    """No path of write_object() covers the object."""

    reason: str


_PARAMETER_TABLES = frozenset((*range(EEP_BASE + 1, EEP_BASE + 10), *range(RAM_BASE + 1, RAM_BASE + 10)))
# CiA 402 objects of the second axis (+800h, I04VDU1 V0503): the close stop writes disable voltage to 6040h only
_SECOND_AXIS_COMMANDS = frozenset(index + 0x800 for index in _CIA402_COMMANDS)
_PDO_OBJECTS = range(_pdo.COMM_BASE["rpdo"], _pdo.MAP_BASE["tpdo"] + 0x200)  # 1400h..1BFFh (v8 §8.1.2)
_OBJECT_ROUTES: tuple[tuple[frozenset[int] | range, ObjectPath | ObjectRefusal], ...] = (
    (frozenset({MAINTENANCE_INDEX}), ObjectPath.MAINTENANCE),
    (frozenset({NET_IO_X}), ObjectPath.NET_IO),
    (_PARAMETER_TABLES, ObjectPath.PARAMETER),
    (_PARAMETER_OBJECTS, ObjectRefusal("a Default, Max or Min table: the drive's own reference")),
    (_PDO_OBJECTS, ObjectPath.PDO),
    (_CIA402_COMMANDS, ObjectPath.CIA402),
    (_SECOND_AXIS_COMMANDS, ObjectRefusal("a second-axis CiA 402 command: no stop covers that axis")),
    (
        frozenset(_MULTI_DRIVE_OBJECTS),
        ObjectRefusal("a Multi-Drive command written by SDO: no stop covers it (FREE goes by RPDO)"),
    ),
)


def object_route(index: int) -> ObjectPath | ObjectRefusal:
    return next((route for indexes, route in _OBJECT_ROUTES if index in indexes), ObjectPath.PLAIN)


# the frames the SDK's own stops send: X = 0, disable voltage, quick stop. Shutdown, switch on and halt are not
# here: 0x06 advances from switch on disabled, 0x07 energizes from ready to switch on, 0x10F enables operation.
_STOP_WRITES = frozenset({(NET_IO_X, 0), (0x6040, 0x00), (0x6040, 0x02)})


def object_is_stop(index: int, raw: int) -> bool:
    """The write is itself a stop: no overlapping stop refuses it."""
    return (index, raw) in _STOP_WRITES


def entry_is_cia402_stop(entry: OdEntry, raw: int) -> bool:
    return (entry.index, entry.sub, entry.size) == (0x6040, 0, 2) and object_is_stop(entry.index, raw)


def _send_rpdo_allowed(mapping, values) -> bool:
    """True when the mapping carries no Multi-Drive object, or carries only its CMD set to NULL (no action,
    asks for the echo, §15.1). Anything else must go through MultiDrive and its limits and stops."""
    entries = [(e.index, e.sub) for e in mapping.entries]
    if not any(index in _MULTI_DRIVE_OBJECTS for index, _ in entries):
        return True
    null = {
        (0x3051, 1): (99,),
        (0x305B, 1): (0x63,),
        (0x3052, 1): (99,),
        (0x305C, 1): (0x63,),
    }  # NoEcho NULL (199) does not fit the 8-bit CMD
    md = [(key, value) for key, value in zip(entries, values, strict=False) if key[0] in _MULTI_DRIVE_OBJECTS]
    commands = [(key, value) for key, value in md if key in null]
    return (
        bool(commands)
        and all(value in null[key] for key, value in commands)
        and all(key in null or value == 0 for key, value in md)
    )
