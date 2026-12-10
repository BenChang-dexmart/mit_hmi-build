"""One CAN frame as the listener records it, and its candump text. Pure: no I/O, no adapter, no thread.

`dexmart.frame.Frame` stays the 11-bit data frame of the control path; this one also holds 29-bit, remote and
error frames, which the listener only ever receives.
"""

from dataclasses import dataclass
from enum import Enum

# can_id layout of Linux SocketCAN (struct can_frame) and of the gs_usb host frame
EFF_FLAG, RTR_FLAG, ERR_FLAG = 0x80000000, 0x40000000, 0x20000000
SFF_MASK, EFF_MASK = 0x7FF, 0x1FFFFFFF

# linux/can/error.h: (class bit in the id, name, data byte with the detail, detail bits)
ERR_CRTL, ERR_CNT = 0x004, 0x200
ERR_CRTL_RX_OVERFLOW = 0x01
_CLASSES: tuple[tuple[int, str, int, dict[int, str]], ...] = (
    (0x001, "tx-timeout", 0, {}),
    (0x002, "lost-arbitration", 0, {}),
    (
        ERR_CRTL,
        "controller",
        1,
        {
            ERR_CRTL_RX_OVERFLOW: "rx-overflow",
            0x02: "tx-overflow",
            0x04: "rx-warning",
            0x08: "tx-warning",
            0x10: "rx-passive",
            0x20: "tx-passive",
            0x40: "active",
        },
    ),
    (
        0x008,
        "protocol",
        2,
        {
            0x01: "bit-error",
            0x02: "form-error",
            0x04: "stuff-error",
            0x08: "bit0-error",
            0x10: "bit1-error",
            0x20: "overload",
            0x40: "active-error",
            0x80: "tx",
        },
    ),
    (0x010, "transceiver", 0, {}),
    (0x020, "no-ack", 0, {}),
    (0x040, "bus-off", 0, {}),
    (0x080, "bus-error", 0, {}),
    (0x100, "restarted", 0, {}),
)


class FrameKind(Enum):
    DATA = "data"
    REMOTE = "remote"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class BusRecord:
    """Built by `from_wire` at the adapter; nothing after it validates again.

    t: receive time, epoch seconds.
    can_id: DATA / REMOTE: the identifier (11 or 29 bits, see `extended`). ERROR: the error class bits.
    dlc: as received; a REMOTE frame has a dlc and no data.
    """

    t: float
    kind: FrameKind
    can_id: int
    extended: bool
    dlc: int
    data: bytes

    @classmethod
    def from_wire(cls, raw_id: int, dlc: int, payload: bytes, t: float) -> "BusRecord":
        """raw_id carries EFF, RTR and ERR in its top three bits; ERR wins over the other two."""
        data = bytes(payload[: min(dlc, 8)])
        if raw_id & ERR_FLAG:
            return cls(t, FrameKind.ERROR, raw_id & EFF_MASK, False, dlc, data)
        extended = bool(raw_id & EFF_FLAG)
        can_id = raw_id & (EFF_MASK if extended else SFF_MASK)
        if raw_id & RTR_FLAG:
            return cls(t, FrameKind.REMOTE, can_id, extended, dlc, b"")
        return cls(t, FrameKind.DATA, can_id, extended, dlc, data)

    @property
    def lost(self) -> bool:
        """Frames were lost before this record (the adapter's or the kernel's receive overflow)."""
        return (
            self.kind is FrameKind.ERROR
            and bool(self.can_id & ERR_CRTL)
            and len(self.data) > 1
            and bool(self.data[1] & ERR_CRTL_RX_OVERFLOW)
        )

    def log_line(self, channel: str) -> str:
        """One `candump -l` line, no newline: 3 hex digits for an 11-bit id, 8 for a 29-bit id and for an
        error frame (ERR flag kept in the id), `R` and the dlc for a remote frame."""
        if self.kind is FrameKind.ERROR:
            ident = f"{self.can_id | ERR_FLAG:08X}"
        else:
            ident = f"{self.can_id:08X}" if self.extended else f"{self.can_id:03X}"
        body = f"R{min(self.dlc, 8) or ''}" if self.kind is FrameKind.REMOTE else self.data.hex().upper()
        return f"({self.t:.6f}) {channel} {ident}#{body}"


def rx_overflow(t: float) -> BusRecord:
    """The error frame SocketCAN uses for frames lost before the host read them: a gap is a line in the file."""
    return BusRecord.from_wire(ERR_FLAG | ERR_CRTL, 8, bytes([0, ERR_CRTL_RX_OVERFLOW, 0, 0, 0, 0, 0, 0]), t)


def error_text(record: BusRecord) -> str:
    """Short names of an ERROR record's classes, for a screen."""
    data = record.data.ljust(8, b"\x00")
    words = []
    for bit, name, at, details in _CLASSES:
        if record.can_id & bit:
            words += [detail for mask, detail in details.items() if data[at] & mask] or [name]
    if record.can_id & ERR_CNT:
        words.append(f"tec={data[6]} rec={data[7]}")
    return " ".join(words) or "error"
