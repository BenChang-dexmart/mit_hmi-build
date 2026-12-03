"""CANopen PDO definitions and pure pack/unpack (DEXMART CANopen v8 §5, §14.2, §16)."""

import time
from dataclasses import dataclass

from .errors import ConfigError

KINDS = ("rpdo", "tpdo")
COMM_BASE = {"rpdo": 0x1400, "tpdo": 0x1800}
MAP_BASE = {"rpdo": 0x1600, "tpdo": 0x1A00}
_COB_BASE = {"tpdo": (0x180, 0x280, 0x380, 0x480), "rpdo": (0x200, 0x300, 0x400, 0x500)}
SYNC_ID = 0x080
MAX_ENTRIES = 8


def check(kind: str, n: int) -> None:
    if kind not in KINDS:
        raise ConfigError(f"PDO kind must be 'rpdo' or 'tpdo', not {kind!r}")
    if n not in (1, 2, 3, 4):
        raise ConfigError(f"PDO number {n!r} outside 1..4")


def default_cob_id(kind: str, n: int, node: int) -> int:
    """Pre-defined COB-ID (§3). OMSX COB-IDs are read-only (§14.2.1)."""
    check(kind, n)
    return _COB_BASE[kind][n - 1] + node


def default_cob_owner(cob_id: int) -> int | None:
    """The node (1..127) whose pre-defined PDO COB-ID (§3) this is, else None. Bits 30 (no RTR) and 31 (not
    valid) are ignored; bit 29 (29-bit frame) makes it no pre-defined COB-ID."""
    can_id = cob_id & 0x3FFFFFFF
    return next(
        (can_id - base for bases in _COB_BASE.values() for base in bases if 0 < can_id - base <= 0x7F), None
    )


@dataclass(frozen=True)
class MapEntry:
    index: int
    sub: int
    bits: int

    def __post_init__(self):
        if self.bits not in (8, 16, 32):
            raise ConfigError(f"PDO mapping supports 8, 16 or 32 bits, not {self.bits}")
        if not (0 <= self.index <= 0xFFFF and 0 <= self.sub <= 0xFF):
            raise ConfigError(f"bad mapped object {self.index:#x}:{self.sub:#x}")

    @classmethod
    def from_u32(cls, raw: int) -> "MapEntry":
        return cls(raw >> 16, (raw >> 8) & 0xFF, raw & 0xFF)

    def to_u32(self) -> int:
        return self.index << 16 | self.sub << 8 | self.bits


@dataclass(frozen=True)
class PdoMapping:
    entries: tuple[MapEntry, ...]

    def __post_init__(self):
        if len(self.entries) > MAX_ENTRIES:
            raise ConfigError(f"PDO mapping has {len(self.entries)} entries; at most {MAX_ENTRIES}")
        if sum(e.bits for e in self.entries) > 64:
            raise ConfigError("PDO mapping exceeds 8 bytes")

    @property
    def length(self) -> int:
        return sum(e.bits for e in self.entries) // 8

    def pack(self, values, signed=None) -> bytes:
        """`signed`: the (index, sub) keys that are signed; the others are unsigned. None = signedness
        UNKNOWN, so any value that fits the width either way is accepted."""
        values = list(values)
        if len(values) != len(self.entries):
            raise ConfigError(f"PDO needs {len(self.entries)} values, got {len(values)}")
        out = bytearray()
        for e, v in zip(self.entries, values):
            if signed is None:
                low, high = -(1 << (e.bits - 1)), (1 << e.bits) - 1
            elif (e.index, e.sub) in signed:
                low, high = -(1 << (e.bits - 1)), (1 << (e.bits - 1)) - 1
            else:
                low, high = 0, (1 << e.bits) - 1
            if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
                raise ConfigError(f"{e.index:04X}h:{e.sub:02X}h value {v!r} outside {low}..{high}")
            out += (v & ((1 << e.bits) - 1)).to_bytes(e.bits // 8, "little")
        return bytes(out)

    def unpack(self, data: bytes, signed=frozenset()) -> dict[tuple[int, int], int]:
        if len(data) < self.length:
            raise ConfigError(f"PDO has {len(data)} bytes; mapping needs {self.length}")
        out, pos = {}, 0
        for e in self.entries:
            n = e.bits // 8
            raw = int.from_bytes(data[pos : pos + n], "little")
            if (e.index, e.sub) in signed and raw & (1 << (e.bits - 1)):
                raw -= 1 << e.bits
            out[(e.index, e.sub)] = raw
            pos += n
        return out


@dataclass(frozen=True)
class PdoConfig:
    kind: str
    number: int
    cob_id: int | None
    transmission_type: int | None
    inhibit_time: int | None  # raw; unit conflicts between §5.1 (0.1 ms) and §14.2.1 (0.1 us)
    event_time: int | None  # ms
    sync_start: int | None
    mapping: PdoMapping | None

    @property
    def valid(self) -> bool | None:
        return None if self.cob_id is None else not (self.cob_id >> 31) & 1


@dataclass(frozen=True)
class TpdoSample:
    number: int
    values: dict[tuple[int, int], int] | None  # None while the mapping is unknown
    raw: str
    received_at: float
    seq: int
    note: str = ""  # why values is None, if it is

    @property
    def age(self) -> float:
        return time.monotonic() - self.received_at
