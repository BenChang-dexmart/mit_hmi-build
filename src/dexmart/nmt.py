"""CANopen NMT, heartbeat and EMCY definitions (DEXMART CANopen v8 §6, §7)."""

import time
from dataclasses import dataclass

EMCY_BASE = 0x80
HEARTBEAT_BASE = 0x700
NMT_ID = 0x000


class NmtCommand:
    START = 0x01
    STOP = 0x02
    PRE_OPERATIONAL = 0x80
    RESET_NODE = 0x81
    RESET_COMMUNICATION = 0x82


NMT_STATES = {0x00: "boot-up", 0x04: "stopped", 0x05: "operational", 0x7F: "pre-operational"}

EMCY_CODES = {  # §6
    0x0000: "Error reset or no error",
    0x1000: "Generic error",
    0x2000: "Current - generic error",
    0x2100: "Current, CANopen device input side - generic",
    0x2200: "Current inside the CANopen device - generic",
    0x2300: "Current, CANopen device output side - generic",
    0x3000: "Voltage - generic error",
    0x3100: "Mains voltage - generic",
    0x3200: "Voltage inside the CANopen device - generic",
    0x3300: "Output voltage - generic",
    0x4000: "Temperature - generic error",
    0x4100: "Ambient temperature - generic",
    0x4200: "Device temperature - generic",
    0x5000: "CANopen device hardware - generic error",
    0x6000: "CANopen device software - generic error",
    0x6100: "Internal software - generic",
    0x6200: "User software - generic",
    0x6300: "Data set - generic",
    0x7000: "Additional modules - generic error",
    0x8000: "Monitoring - generic error",
    0x8100: "Communication - generic",
    0x8110: "CAN overrun (objects lost)",
    0x8120: "CAN in error passive mode",
    0x8130: "Life guard error or heartbeat error",
    0x8140: "recovered from bus off",
    0x8150: "CAN-ID collision",
    0x8200: "Protocol error - generic",
    0x8210: "PDO not processed due to length error",
    0x8220: "PDO length exceeded",
    0x8230: "DAM MPDO not processed, destination object not available",
    0x8240: "Unexpected SYNC data length",
    0x8250: "RPDO timeout",
    0x9000: "External error - generic error",
    0xF000: "Additional functions - generic error",
    0xFF00: "Device specific - generic error",
}

ERROR_REGISTER_BITS = (
    "Generic error",
    "Current",
    "Voltage",
    "Temperature",
    "Communication error",
    "Device profile specific",
    "Reserved",
    "Manufacturer specific",
)


def describe_emcy(code: int) -> str:
    """Exact §6 text, else the text of the code's group (high byte, then high nibble)."""
    for key in (code, code & 0xFFF0, code & 0xFF00, code & 0xF000):
        if key in EMCY_CODES:
            return EMCY_CODES[key]
    return "unknown"


@dataclass(frozen=True)
class EmcyEvent:
    """One EMCY frame. Bytes 6 and 7 carry the M1/M2 alarm codes (§6; UNKNOWN for OMS until checked)."""

    error_code: int
    error_register: int
    m1_alarm: int
    m2_alarm: int
    raw: str
    received_at: float
    seq: int

    @property
    def error_reset(self) -> bool:
        return self.error_code == 0

    @property
    def description(self) -> str:
        return describe_emcy(self.error_code)


@dataclass(frozen=True)
class Heartbeat:
    state: int
    name: str
    received_at: float
    seq: int

    @property
    def age(self) -> float:
        return time.monotonic() - self.received_at


@dataclass(frozen=True)
class ErrorHistoryEntry:
    alarm: int  # high 16 bits of the 1003h entry
    error_code: int  # low 16 bits
    raw: int


def decode_emcy(data: bytes, received_at: float, seq: int) -> EmcyEvent:
    if len(data) != 8:
        raise ValueError(f"EMCY needs 8 bytes, got {len(data)}")
    return EmcyEvent(data[0] | data[1] << 8, data[2], data[6], data[7], data.hex(" "), received_at, seq)
