"""Modbus RTU codec for the drive's UART port: FC3 (read holding registers) and FC6 (write one register), the
two functions A_HMI V3.02 uses for parameters, monitor data and commands (tmUART.cpp). Pure: no I/O.

Register address = region << 8 | item (A_HMI tmDriverCom.h COM_*_INDEX). For the regions CANopen v8 also
documents, object 0x3000 + region, sub-index item + 1 is the same register (driverlist.modbus_to_sdo). Three
objects differ and are mapped by hand in register_of() and command_register()."""

import struct

from .errors import DexmartError

READ, WRITE = 3, 6
MAX_READ = 32  # registers per FC3 request, the largest block A_HMI asks for
CODE_VERSION = 0x8000  # 5 registers: COM, HWE, FWE, HWV, FWV (tmDriverCom.h)
FIRMWARE_STRING, DRIVER_STRING, STRING_REGISTERS = 0x6200, 0x6300, 14  # 28 characters, 2 per register
COMMAND_REGION = 0x0A00  # FC6 to 0A00h + code with value 1 (CAN: 300Ah sub 00h = code)
NET_IO_X, NET_IO_Y, ACCESS_LEVEL = 0x1400, 0x1E00, 0x647B
EXCEPTIONS = {
    1: "illegal function",
    2: "illegal data address",
    3: "illegal data value",
    4: "slave device failure",
}


class ModbusError(DexmartError):
    """The drive answered with a Modbus exception: the request was refused."""

    def __init__(self, slave: int, function: int, code: int):
        self.slave, self.function, self.code = slave, function, code
        text = EXCEPTIONS.get(code, "unknown exception code")
        super().__init__(f"slave {slave}: Modbus exception {code} to function {function}: {text}")


class ModbusFrameError(DexmartError):
    """A reply with a bad CRC or one that does not belong to the request."""


def crc16(data: bytes) -> int:
    """CRC-16/MODBUS: init FFFFh, reflected polynomial A001h. On the wire the low byte goes first."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def _frame(body: bytes) -> bytes:
    return body + struct.pack("<H", crc16(body))


def read_request(slave: int, address: int, count: int) -> bytes:
    if not 1 <= count <= MAX_READ:
        raise ValueError(f"register count {count} outside 1..{MAX_READ}")
    return _frame(struct.pack(">BBHH", slave, READ, address, count))


def write_request(slave: int, address: int, value: int) -> bytes:
    return _frame(struct.pack(">BBHH", slave, WRITE, address, value))


def reply_length(head: bytes) -> int:
    """Whole length of the reply that starts with these 3 bytes (slave, function, third byte)."""
    if head[1] & 0x80:
        return 5  # slave, function | 80h, exception code, CRC
    if head[1] == READ:
        return 5 + head[2]  # slave, function, byte count, data, CRC
    return 8  # FC6 echoes the request


def parse_reply(request: bytes, reply: bytes) -> list[int]:
    """Registers of an FC3 reply, [] for an FC6 reply. A_HMI checks only the CRC and the function byte; here
    the slave id, the byte count and the FC6 echo are checked too, so a reply to another request never passes."""
    slave, function = request[0], request[1]
    if len(reply) < 5 or crc16(reply[:-2]) != struct.unpack("<H", reply[-2:])[0]:
        raise ModbusFrameError(f"slave {slave}: bad CRC or short reply ({reply.hex(' ')})")
    if reply[0] != slave or reply[1] & 0x7F != function:
        raise ModbusFrameError(f"slave {slave}: the reply is for another request ({reply.hex(' ')})")
    if reply[1] & 0x80:
        raise ModbusError(slave, function, reply[2])
    if function == WRITE:
        if reply != request:
            raise ModbusFrameError(f"slave {slave}: the write echo differs ({reply.hex(' ')})")
        return []
    count = struct.unpack_from(">H", request, 4)[0]
    if reply[2] != 2 * count or len(reply) != 5 + 2 * count:
        raise ModbusFrameError(f"slave {slave}: {count} registers asked, {reply[2]} data bytes in the reply")
    return list(struct.unpack(f">{count}H", reply[3:-2]))


def register_of(index: int, sub: int) -> int | None:
    """Modbus register of a CANopen object the SDK reads or writes with one 16-bit value; None when the UART
    port has no such register. Net IO X/Y are sub 00h on CAN; the access level register is 647Bh (sub 7Bh on
    CAN, not 7Ch). 300Ah (maintenance) is a command, see command_register()."""
    if (index, sub) == (0x3014, 0):
        return NET_IO_X
    if (index, sub) == (0x301E, 0):
        return NET_IO_Y
    if (index, sub) == (0x3064, 0x7B):
        return ACCESS_LEVEL
    if 0x3000 <= index <= 0x30FF and index not in (0x300A, 0x3014, 0x301E, 0x3064) and 1 <= sub <= 0x100:
        return (index - 0x3000) << 8 | (sub - 1)
    return None


def command_register(code: int) -> int:
    """A_HMI sends a command as FC6 to 0A00h + code with value 1; on CAN the code is the value of 300Ah."""
    if not 0 <= code <= 0xFF:
        raise ValueError(f"command code {code} outside 0..255")
    return COMMAND_REGION + code


def block_size(com_code: int) -> int:
    """Registers per group the drive serves, from the COM code at 8000h (A_HMI tmHMIProcess.cpp): 83 -> 14,
    84 and 85 -> 16, anything else -> 32."""
    return {83: 14, 84: 16, 85: 16}.get(com_code, 32)


# ---------------------------------------------------------------- Modbus ASCII (A_HMI tmUART.cpp)
ASCII_START, ASCII_END = b":", b"\r\n"


def _nibble(c: int) -> int:
    """A_HMI tmUART_ASCII2UNCHAR: any byte above '@' is a letter (uppercase only), else a digit."""
    return c - 55 if c > 64 else c - 48


def ascii_byte(frame: bytes, at: int) -> int:
    return (_nibble(frame[at]) << 4) + _nibble(frame[at + 1]) & 0xFF


def lrc(body: bytes) -> int:
    return -sum(body) & 0xFF


def ascii_frame(body: bytes) -> bytes:
    """':' + body and LRC as uppercase hex + CR LF (A_HMI tmUART_Modbus_FC3_Master_ASCII)."""
    return ASCII_START + (body + bytes([lrc(body)])).hex().upper().encode() + ASCII_END


def ascii_body(frame: bytes) -> bytes:
    """The binary body of an ASCII frame without its LRC; ModbusFrameError when the frame or LRC is bad. The
    check is A_HMI's: every hex pair plus the LRC sums to 0."""
    if (
        not (frame.startswith(ASCII_START) and frame.endswith(ASCII_END))
        or len(frame) % 2 == 0
        or len(frame) < 9
    ):
        raise ModbusFrameError(f"not a Modbus ASCII frame ({frame!r})")
    data = bytes(ascii_byte(frame, i) for i in range(1, len(frame) - 2, 2))
    if sum(data) & 0xFF:
        raise ModbusFrameError(f"bad LRC ({frame!r})")
    return data[:-1]


def encode(body: bytes, ascii: bool = False) -> bytes:
    """A request body (slave, function, data) as it goes on the line: RTU with CRC, or ASCII."""
    return ascii_frame(body) if ascii else _frame(body)


def as_rtu(frame: bytes) -> bytes:
    """An ASCII frame as the RTU frame with the same body, so parse_reply checks both the same way."""
    return _frame(ascii_body(frame))


# ---------------------------------------------------------------- Multi-Drive over UART (A_HMI tmMultiDrive.cpp)
BROADCAST = 0
MULTI_DRIVE_FC, LITE_FC = 0x65, 0x41  # A_HMI MULTIDRIVE_FC_101 / MULTIDRIVE_FC_65
MULTI_DRIVE_MAX = 8
UART_MULTI_DRIVE = {  # A_HMI tmMultiDrive.h / MultiDrive.h: the UART command list (CAN §15.1 differs)
    "ISTOP": 0,
    "JGF": 1,
    "JGR": 2,
    "JGS": 3,
    "JG0": 4,
    "FREE": 5,
    "SVON": 6,
    "SVOFF": 7,
    "JG": 10,
    "IMR": 11,
    "MR": 12,
    "MA": 13,
    "CS": 14,
    "CMR": 15,
    "CMA": 16,
    "NULL": 99,
}
UART_LITE = {"ISTOP": 0, "JG": 1, "FREE": 5, "SVON": 6, "SVOFF": 7, "ALM_RST": 8, "BRAKE": 9, "NULL": 99}
UART_STOPS = frozenset({"ISTOP", "FREE", "SVOFF", "BRAKE", "JG0"})
NOECHO = 100  # Multi-Drive CMD + 100: no feedback (A_HMI MULTI_CMD_NOECHO); Lite has none


def multidrive_body(rows: list[tuple[int, int, int, int]], lite: bool = False) -> bytes:
    """Broadcast body (slave 0, FC 65h or 41h, N) for rows of (SubID, CMD, Data1, Data2): each 16-bit value
    is sent as A_HMI does, value & FFFFh, high byte first. The drive's reply layout is UNKNOWN."""
    if not 1 <= len(rows) <= MULTI_DRIVE_MAX:
        raise ValueError(f"{len(rows)} Multi-Drive rows; 1..{MULTI_DRIVE_MAX}")
    out = bytearray([BROADCAST, LITE_FC if lite else MULTI_DRIVE_FC, len(rows)])
    for sub_id, cmd, d1, d2 in rows:
        if not 0 <= sub_id <= 0xFF or not 0 <= cmd <= 0xFF:
            raise ValueError(f"SubID {sub_id} or CMD {cmd} outside 0..255")
        out += bytes([sub_id, cmd]) + struct.pack(">HH", d1 & 0xFFFF, d2 & 0xFFFF)
    return bytes(out)


def parse_multidrive(body: bytes) -> tuple[bool, list[tuple[int, int, int, int]]] | None:
    """(lite, rows) of a Multi-Drive broadcast body, None when the body is not one."""
    if len(body) < 3 or body[0] != BROADCAST or body[1] not in (MULTI_DRIVE_FC, LITE_FC):
        return None
    n = body[2]
    if not 1 <= n <= MULTI_DRIVE_MAX or len(body) != 3 + 6 * n:
        return None
    rows = [(body[3 + 6 * i], body[4 + 6 * i], *struct.unpack_from(">HH", body, 5 + 6 * i)) for i in range(n)]
    return body[1] == LITE_FC, rows
