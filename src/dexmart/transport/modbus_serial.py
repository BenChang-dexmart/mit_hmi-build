"""UART (USB to RS-485, Modbus RTU) link to a drive, as a Transport.

The drive's UART port has no CAN frames, only registers. This transport answers the SDO requests the SDK
sends (COB-ID 600h + node) by reading or writing the matching Modbus register of one slave, and queues the
SDO reply (580h + node) for Session. One drive per link, as in A_HMI: every node's requests go to `slave`, and
the HMI takes the node number from the drive's 09-19 (read_node()). So parameters, monitor data, history, diagnosis, Net IO and the
maintenance commands work unchanged, and everything that needs a CAN frame (MIT, NMT, PDO, SYNC, CiA 402,
Multi-Drive) is refused here: send() raises OSError for it. A MIT disable (FD) is dropped without an error,
so Controller.close() and an emergency stop still end cleanly: nothing on this link can have enabled MIT.

What one request becomes:
- upload of a register object (modbus.register_of): FC3. A whole block of the group is read and kept for
  CACHE_S, so the SDK's 32 single reads of a group cost one exchange. Any write drops the kept blocks.
- download to a register object: FC6. 300Ah sub 00h = code becomes FC6 to 0A00h + code, value 1.
- 100Ah / 1008h / 1009h: the firmware string (6200h), the driver string (6300h) and the hardware version
  number of the code version block (8000h), read as A_HMI does for the slave's COM code (83 and 84: one
  44-character 6300h read, 16 driver + 28 firmware). That these equal the CAN strings is UNKNOWN.
- 1001h: no such register; the slave is asked for its code version and the answer is an SDO abort, so
  Controller.probe_node() still tells a present slave from an absent one.
- The first request to a slave reads its code version (8000h). A reply equal to the request is the adapter's
  own echo or TXD/RXD shorted (A_HMI's check): every request then fails with OSError, since an echoed FC6
  would look like a write the drive did.
- a Modbus exception becomes an SDO abort; no answer, a bad CRC on a write or a foreign reply becomes no
  SDO reply, so the SDK reports a timeout with the result unknown. A read is tried twice.

pyserial is optional: only this module imports it. Serial settings other than the baud rate are 8N1, the
ones in A_HMI's shipped Init.txt. No RS-485 direction control and no echo removal (A_HMI has neither).
"""

import logging
import queue
import struct
import threading
import time

from .. import modbus
from ..frame import Frame

SDO_TX, SDO_RX = 0x600, 0x580
QUIET_S, DRAIN_MAX_S = 0.05, 0.5  # after a request with no whole answer: line silent this long, at most that
CACHE_S = 0.2  # a block read is reused this long; ponytail: time-based, not event-based (any write clears it)
WRITE_TIMEOUT_S = 1.0
MAX_FRAME = {"rtu": 256, "ascii": 513}
_FD = b"\xff" * 7 + b"\xfd"
_NO_OBJECT, _WRITE_ONLY, _BAD_LENGTH = 0x06020000, 0x06010001, 0x06070010
_ABORT_OF_EXCEPTION = {1: 0x06010000, 2: _NO_OBJECT, 3: 0x06090030, 4: 0x08000000}
NODE_REGISTER = 0x0912  # 09-19 node id
_ECHO = "the request came back unchanged: the adapter echoes what it sends, or TXD and RXD are shorted"
log = logging.getLogger(__name__)
_SHORT_STRINGS = (83, 84)  # COM codes whose 6300h holds 16 driver + 28 firmware characters (A_HMI)


class _NoAnswer(Exception):
    """No (complete, valid) Modbus reply: the SDO request gets no reply either."""

    def __init__(self, received: bytes = b""):
        super().__init__(received.hex(" "))
        self.received = received


class ModbusSerialTransport:
    can_frames = False  # Controller.can_frames: this is not a CAN bus

    def __init__(
        self,
        port: str = "/dev/ttyUSB0",
        baudrate: int = 115200,
        *,
        slave: int = 255,
        protocol: str = "rtu",
        bytesize: int = 8,
        parity: str = "N",
        stopbits: int = 1,
        timeout: float = 0.3,
        gap: float = 0.002,
        serial_port=None,
    ):
        """slave: the drive's Modbus id (A_HMI: the SlaveID box with RS485 checked, shipped 255; 17 without).
        What the drive answers to is UNKNOWN. protocol "rtu" or "ascii", bytesize 7/8, parity N/E/O, stopbits
        1/2: A_HMI's UART settings. timeout: seconds to wait for a whole reply. gap: silence kept before the
        next request (at least 3.5 characters; what the drive needs is UNKNOWN). serial_port: an open port
        object (write, read, reset_input_buffer, close, dtr) instead of opening `port` with pyserial."""
        if not 1 <= slave <= 255:
            raise ValueError(f"Modbus slave id {slave} outside 1..255")
        if protocol not in ("rtu", "ascii") or bytesize not in (7, 8) or parity not in ("N", "E", "O"):
            raise ValueError(f"serial settings {protocol} {bytesize}{parity} not supported")
        if stopbits not in (1, 2):
            raise ValueError(f"stop bits {stopbits} not supported")
        if serial_port is None:
            try:
                import serial
            except ImportError as exc:
                raise OSError("pyserial is not installed: pip install pyserial") from exc
            char_bits = 1 + bytesize + (parity != "N") + stopbits
            try:
                serial_port = serial.Serial(
                    port,
                    baudrate,
                    bytesize=bytesize,
                    parity=parity,
                    stopbits=stopbits,
                    timeout=0.02,
                    exclusive=True,  # POSIX flock: a listener or another link on this port is refused
                    write_timeout=WRITE_TIMEOUT_S + MAX_FRAME[protocol] * char_bits / baudrate,
                )
            except Exception as exc:  # pyserial raises SerialException (an OSError) or ValueError
                raise OSError(f"cannot open serial port {port}: {exc}") from exc
        self._port = serial_port
        self.slave = slave
        self.ascii = protocol == "ascii"
        self._timeout, self._gap = timeout, max(gap, 38.5 / baudrate)  # at least 3.5 characters of 11 bits
        self._lock = threading.Lock()  # one exchange on the line at a time, whatever the slave
        self._last = 0.0
        self._stale = False  # a request got no whole answer: its reply may still come
        self._replies: queue.Queue = queue.Queue()
        self._closed = False
        self._com: int | None = None  # COM code from 8000h; 0 = the slave has no code version block
        self._echo = False
        self._cache: dict[int, tuple[float, list[int]]] = {}  # block start -> (time, values)
        self._in_hw_rows = False  # the last register read was in region 81h (HWEEP)
        self._single: set[int] = set()  # blocks the drive refused as a whole
        self._upload: tuple[bytes, int, tuple[int, int]] | None = None  # segmented upload state

    # ------------------------------------------------------------------ Modbus on the line
    def _read_exact(self, data: bytes, count: int, deadline: float) -> bytes:
        """`data` extended to `count` bytes; _NoAnswer (with what came) when the deadline passes first."""
        while len(data) < count:
            if time.monotonic() > deadline:  # every pass: bytes that keep coming must not hold the line lock
                raise _NoAnswer(data)
            chunk = self._port.read(count - len(data))
            if chunk:
                data += chunk
            else:
                time.sleep(0.001)  # a port object whose read() does not block
        return data

    def _transact(self, request: bytes, *, listen: float | None = None) -> bytes:
        """Write `request`, return the reply bytes: one whole Modbus reply (RTU by its length, ASCII up to LF),
        or with `listen` everything that arrives in that many seconds (Mini-Master, Multi-Drive). Raises
        _NoAnswer, or OSError when the port fails."""
        if self._echo:
            raise OSError(_ECHO)
        with self._lock:
            wait = self._last + self._gap - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                if self._stale:
                    self._drain()
                self._port.reset_input_buffer()
                self._port.write(request)
                if listen is not None:
                    return self._collect(time.monotonic() + listen)
                deadline = time.monotonic() + self._timeout
                if self.ascii:
                    return self._read_line(deadline)
                head = self._read_exact(b"", 3, deadline)
                return self._read_exact(head, modbus.reply_length(head), deadline)
            except _NoAnswer:
                self._stale = True
                raise
            except Exception as exc:  # the port failed (adapter unplugged): the link is gone
                self._stale = True
                raise OSError(f"serial port failed: {exc}") from exc
            finally:
                self._last = time.monotonic()

    def _drain(self) -> None:
        """Wait until the line has been silent for QUIET_S (at most DRAIN_MAX_S), dropping what comes. A reply
        that comes after its request timed out would otherwise pass for the answer to the next request of the
        same length (bench 2026-11-16: 17 of 50 FC3 reads took a stray earlier reply). ponytail: a reply later
        than timeout + QUIET_S still slips through; the drive answered within 18 ms on the bench."""
        end = time.monotonic() + DRAIN_MAX_S
        quiet_until = time.monotonic() + QUIET_S
        while time.monotonic() < min(end, quiet_until):
            if self._port.read(256):
                quiet_until = time.monotonic() + QUIET_S
            else:
                time.sleep(0.001)
        self._stale = False

    def _read_line(self, deadline: float) -> bytes:
        """ASCII: from the last ':' up to LF, as A_HMI's receiver (a ':' starts the frame again)."""
        data = b""
        while not data.endswith(b"\n"):
            if time.monotonic() > deadline:  # every pass: noise without an LF must not hold the line lock
                raise _NoAnswer(data)
            chunk = self._port.read(1)
            if chunk == b":":
                data = b""
            if chunk:
                data += chunk
            else:
                time.sleep(0.001)
        return data

    def _collect(self, until: float) -> bytes:
        data = b""
        while time.monotonic() < until:
            chunk = self._port.read(256)
            if chunk:
                data += chunk
            else:
                time.sleep(0.001)
        return data

    def _exchange(self, body: bytes) -> list[int]:
        """One request (body without CRC/LRC) and its reply. Raises modbus.ModbusError (the drive refused) or
        _NoAnswer."""
        reply = self._transact(modbus.encode(body, self.ascii))
        try:
            return modbus.parse_reply(modbus.encode(body), modbus.as_rtu(reply) if self.ascii else reply)
        except modbus.ModbusFrameError as exc:
            self._stale = True  # a broken or foreign reply: its tail or the real one may still come
            raise _NoAnswer(reply) from exc

    def _read(self, address: int, count: int) -> list[int]:
        body = modbus.read_request(self.slave, address, count)[:-2]
        try:
            return self._exchange(body)
        except _NoAnswer:
            return self._exchange(body)  # a read changes nothing: one more try

    def _read_chars(self, address: int, chars: int) -> str:
        """A string region (6200h, 6300h) as A_HMI reads it: RTU 2 characters per register; ASCII sends the
        characters themselves in place of the hex digits, 4 per register (tmUART_ReceivedChar_Process_*).
        Padding is kept: the caller cuts fixed fields first."""
        if not self.ascii:
            return b"".join(r.to_bytes(2, "big") for r in self._read(address, chars // 2)).decode(
                "ascii", errors="replace"
            )
        body = modbus.read_request(self.slave, address, chars // 4)[:-2]
        reply = b""
        for _attempt in (0, 1):
            reply = self._transact(modbus.encode(body, True))
            try:
                head = modbus.ascii_body(reply)  # A_HMI's LRC check, over the characters as hex pairs
            except modbus.ModbusFrameError:
                continue
            if head[0] != self.slave or head[1] & 0x7F != modbus.READ:
                continue
            if head[1] & 0x80:
                raise modbus.ModbusError(self.slave, modbus.READ, head[2])
            return reply[7 : 7 + chars].decode("ascii", errors="replace")
        raise _NoAnswer(reply)

    def _write(self, address: int, value: int) -> None:
        self._com_code()  # the echo check runs before any write
        self._cache.clear()
        body = modbus.write_request(self.slave, address, value)[:-2]
        self._exchange(body)  # never repeated: it may have been done

    def _com_code(self) -> int:
        """COM code at 8000h, read once (A_HMI's first request). Sets the echo latch: see the module doc."""
        if self._com is None:
            body = modbus.read_request(self.slave, modbus.CODE_VERSION, 5)[:-2]
            request = modbus.encode(body, self.ascii)
            try:
                try:
                    self._com = self._exchange(body)[0]
                except _NoAnswer as exc:
                    if exc.received.startswith(request):
                        self._echo = True
                        raise OSError(_ECHO) from None
                    self._com = self._exchange(body)[0]  # one more try, as _read()
            except modbus.ModbusError:
                self._com = 0  # no code version block: single reads only
            log.info("Modbus slave %d: COM code %d", self.slave, self._com)
        return self._com

    def send_raw(self, frame: bytes, listen: float = 0.1) -> bytes:
        """Mini-Master and Multi-Drive: `frame` exactly as given (check value included), and every byte that
        arrives within `listen` seconds (A_HMI keeps its receive window open about 50 ms and shows the bytes
        as they came). Kept blocks are dropped: the frame may write. The caller decides what may be sent."""
        try:
            self._com_code()  # the echo check runs before anything is sent
        except _NoAnswer as exc:
            raise OSError(f"Modbus slave {self.slave}: no answer") from exc
        self._cache.clear()
        return self._transact(bytes(frame), listen=listen)

    def pulse_dtr(self) -> None:
        """A_HMI 重置驅動器 on a UART link: DTR set and cleared at once. What it does depends on the adapter's
        wiring (UNKNOWN for USB to RS-485 adapters)."""
        with self._lock:
            try:
                self._port.dtr = True
                self._port.dtr = False
            except Exception as exc:
                raise OSError(f"serial port failed: {exc}") from exc

    def read_node(self) -> int:
        """The drive's node id (09-19, EEP), for the HMI's node number. Raises OSError on no answer."""
        try:
            self._com_code()
            return self._read(NODE_REGISTER, 1)[0]
        except _NoAnswer as exc:
            raise OSError(f"Modbus slave {self.slave}: no answer") from exc

    def _register(self, address: int) -> int:
        """One register, from a kept block or a new block read; a block the drive refuses is read singly."""
        com = self._com_code()
        hw_rows = address >> 8 == 0x81
        if hw_rows != self._in_hw_rows:  # the HWEEP rows depend on the watch page: no block may span them
            self._cache.clear()
            self._in_hw_rows = hw_rows
        size = modbus.block_size(com) if com else 1
        start = address - (address & 0xFF) % size
        if size == 1 or (start & 0xFF) + size > 0x100 or start in self._single:
            return self._read(address, 1)[0]
        kept = self._cache.get(start)
        if kept is None or time.monotonic() - kept[0] > CACHE_S:
            try:
                kept = (time.monotonic(), self._read(start, size))
            except modbus.ModbusError:
                self._single.add(start)
                return self._read(address, 1)[0]
            self._cache[start] = kept
        return kept[1][address - start]

    def _strings(self) -> tuple[str, str]:
        """(driver string, firmware string) as A_HMI reads them for this COM code."""
        if self._com_code() in _SHORT_STRINGS:
            text = self._read_chars(modbus.DRIVER_STRING, 44)  # 16 driver + 28 firmware, each padded
            return text[:16].strip("\x00 "), text[16:].strip("\x00 ")
        chars = 2 * modbus.STRING_REGISTERS
        return (
            self._read_chars(modbus.DRIVER_STRING, chars).strip("\x00 "),
            self._read_chars(modbus.FIRMWARE_STRING, chars).strip("\x00 "),
        )

    # ------------------------------------------------------------------ SDO server
    @staticmethod
    def _abort(index: int, sub: int, code: int) -> bytes:
        return struct.pack("<BHBI", 0x80, index, sub, code)

    def _upload_initiate(self, index: int, sub: int) -> bytes:
        mux = struct.pack("<HB", index, sub)
        if sub == 0 and index in (0x1008, 0x1009, 0x100A):
            if index == 0x1009:
                text = str(self._read(modbus.CODE_VERSION, 5)[3])
            else:
                text = self._strings()[index == 0x100A]
            payload = text.encode("ascii", errors="replace")
            if len(payload) <= 4:
                return bytes([0x43 | (4 - len(payload)) << 2]) + mux + payload.ljust(4, b"\0")
            self._upload = (payload, 0, (index, sub))
            return b"\x41" + mux + struct.pack("<I", len(payload))
        if (index, sub) == (0x1001, 0):
            self._com_code()
            self._read(modbus.CODE_VERSION, 1)  # a real exchange: is the slave there now
            return self._abort(index, sub, _NO_OBJECT)
        address = modbus.register_of(index, sub)
        if address is None:
            return self._abort(index, sub, _NO_OBJECT)
        if address == modbus.ACCESS_LEVEL:
            return self._abort(index, sub, _WRITE_ONLY)  # as on CAN (bench 2026-11-12)
        return b"\x4b" + mux + struct.pack("<HH", self._register(address), 0)

    def _upload_segment(self, toggle: int) -> bytes:
        upload, self._upload = self._upload, None
        if upload is None:
            return self._abort(0, 0, 0x05040001)
        payload, expected, mux = upload
        if toggle != expected:
            return self._abort(*mux, 0x05030000)
        chunk, rest = payload[:7], payload[7:]
        if rest:
            self._upload = (rest, expected ^ 1, mux)
        return bytes([toggle << 4 | (7 - len(chunk)) << 1 | (not rest)]) + chunk.ljust(7, b"\0")

    def _download(self, index: int, sub: int, data: bytes) -> bytes:
        cmd = data[0]
        size = 4 - ((cmd >> 2) & 0x3) if cmd & 0x01 else 4
        if not cmd & 0x02 or size != 2:  # every UART register is one 16-bit word
            known = (index, sub) == (0x300A, 0) or modbus.register_of(index, sub) is not None
            return self._abort(index, sub, _BAD_LENGTH if known else _NO_OBJECT)
        value = struct.unpack_from("<H", data, 4)[0]
        if (index, sub) == (0x300A, 0):
            if value > 0xFF:
                return self._abort(index, sub, 0x06090030)
            self._write(modbus.command_register(value), 1)
        else:
            address = modbus.register_of(index, sub)
            if address is None:
                return self._abort(index, sub, _NO_OBJECT)
            self._write(address, value)
        return b"\x60" + data[1:4] + bytes(4)

    def _serve(self, data: bytes) -> bytes | None:
        if len(data) != 8:
            return None
        index, sub = struct.unpack_from("<HB", data, 1)
        ccs = data[0] >> 5
        try:
            if ccs == 2:
                self._upload = None
                return self._upload_initiate(index, sub)
            if ccs == 3:
                return self._upload_segment((data[0] >> 4) & 1)
            if ccs == 1:
                return self._download(index, sub, data)
            if ccs == 4:  # client abort: ends a segmented upload, no reply
                self._upload = None
                return None
            return self._abort(index, sub, 0x05040001)
        except modbus.ModbusError as exc:
            if ccs == 1 and exc.code not in (1, 2, 3):  # slave failure or busy: was it written? unknown
                return None
            return self._abort(index, sub, _ABORT_OF_EXCEPTION.get(exc.code, 0x08000000))
        except _NoAnswer:
            return None

    # ------------------------------------------------------------------ Transport
    def send(self, frame: Frame) -> None:
        if self._closed:
            raise OSError("serial port is closed")
        node = frame.can_id - SDO_TX
        if not 1 <= node <= 127:
            if bytes(frame.data) == _FD:
                return  # MIT disable from close() or a stop: nothing on this link can be enabled
            raise OSError(
                f"a UART (Modbus) link carries no CAN frame (id {frame.can_id:03X}h): use a CAN link"
            )
        reply = self._serve(bytes(frame.data))
        if reply is not None:
            self._replies.put(Frame(SDO_RX + node, reply))

    def recv(self, timeout: float) -> Frame | None:
        try:
            return self._replies.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._port.close()


PROBE_WAIT_S = 0.06  # s LineProbe waits for a reply to begin: the PJI106 sent its whole reply within 18 ms
_PROBE_KEEP = 128


def probe_seconds(baudrate: int, ascii: bool) -> float:
    """How long LineProbe.ask() spends on one slave that does not answer: the request on the wire (8 bytes, 17
    characters in ASCII, 11 bits each) plus PROBE_WAIT_S."""
    return (17 if ascii else 8) * 11 / baudrate + PROBE_WAIT_S


class LineProbe:
    """A serial port kept open while link settings nobody knows are searched for: set_line() changes the baud
    rate and the framing, ask() sends one FC3 read of 09-19 to each slave id in turn. Reads only. A slave is
    asked a second time only when bytes other than the echo came back and none of them was a valid reply. What
    a drive answers at a wrong setting is UNKNOWN; nothing is expected."""

    def __init__(self, port: str, serial_port=None):
        """serial_port: an object with pyserial's baudrate, bytesize, parity and stopbits attributes (the mock)
        instead of opening `port`."""
        self._name, self._port = port, serial_port
        self._baudrate = 115200

    def set_line(self, baudrate: int, bytesize: int = 8, parity: str = "N", stopbits: int = 1) -> None:
        """OSError when the port cannot be opened or refuses the setting."""
        self._baudrate = baudrate
        try:
            if self._port is None:
                try:
                    import serial
                except ImportError as exc:
                    raise OSError("pyserial is not installed: pip install pyserial") from exc
                self._port = serial.Serial(
                    self._name,
                    baudrate,
                    bytesize=bytesize,
                    parity=parity,
                    stopbits=stopbits,
                    timeout=0.005,
                    write_timeout=WRITE_TIMEOUT_S,
                )
                return
            port = self._port
            port.baudrate, port.bytesize, port.parity, port.stopbits = baudrate, bytesize, parity, stopbits
        except OSError:
            raise
        except Exception as exc:  # pyserial: SerialException (an OSError) or ValueError
            raise OSError(f"cannot open serial port {self._name}: {exc}") from exc

    def ask(self, slaves, ascii: bool = False) -> tuple[int, int | None] | None:
        """(slave id, its 09-19) for the first of `slaves` whose reply holds a node id, 1..127. Otherwise the
        first slave that gave any other answer, a Modbus exception or a value that is no node id, with None for
        the 09-19: any Modbus device can answer so, and the slaves after it are still asked. None when none
        answered. The id is the one in the reply, so a reply that comes late, during the wait for the next
        slave, still names its sender."""
        other = None
        for slave in slaves:
            request = modbus.encode(modbus.read_request(slave, NODE_REGISTER, 1)[:-2], ascii)
            hit, garbled = self._ask_one(request, ascii)
            if hit is None and garbled:
                hit, _ = self._ask_one(request, ascii)
            if hit is None:
                continue
            if hit[1] is not None and 1 <= hit[1] <= 127:
                return hit
            other = other or (hit[0], None)
        return other

    def _ask_one(self, request: bytes, ascii: bool) -> tuple[tuple[int, int | None] | None, bool]:
        """(the reply or None, whether bytes other than the echo of the request came back)."""
        char = 11 / self._baudrate
        try:
            self._port.reset_input_buffer()
            self._port.write(request)
            deadline = time.monotonic() + probe_seconds(self._baudrate, ascii)
            data, begun = b"", False
            while True:
                chunk = self._port.read(64)
                if chunk:
                    if not begun:  # room for an adapter's echo of the request and the whole reply
                        begun, deadline = True, deadline + (len(request) + 20) * char + 0.03
                    data = (data + chunk)[-_PROBE_KEEP:]
                    hit = _probe_reply(data, request, ascii)
                    if hit is not None:
                        return hit, True
                if time.monotonic() >= deadline:
                    break
                if not chunk:
                    time.sleep(0.001)
        except Exception as exc:
            raise OSError(f"serial port failed: {exc}") from exc
        return None, bool(data.replace(request, b""))

    def close(self) -> None:
        if self._port is not None:
            self._port.close()
            self._port = None


def _probe_reply(data: bytes, request: bytes, ascii: bool) -> tuple[int, int | None] | None:
    """The (slave, 09-19) of a whole, valid FC3 reply in `data`, else None (not yet whole, or noise). The reply
    may start at any offset (RTU: the CRC decides; ASCII: any ':', the LRC decides), and an echo of the request
    is skipped."""
    if ascii:
        start = data.find(b":")
        while start >= 0:
            end = data.find(b"\n", start)
            if end < 0:
                return None
            if not data.startswith(request, start):
                try:
                    hit = _rtu_reply(modbus.as_rtu(data[start : end + 1]))
                except modbus.ModbusFrameError:
                    hit = None
                if hit is not None:
                    return hit
            start = data.find(b":", start + 1)
        return None
    i = 0
    while i < len(data):
        if data.startswith(request, i):
            i += len(request)
            continue
        hit = _rtu_reply(data[i:])
        if hit is not None:
            return hit
        i += 1
    return None


def _rtu_reply(data: bytes) -> tuple[int, int | None] | None:
    """The reply that `data` starts with, if it is whole and its CRC is right."""
    if len(data) < 5 or data[1] & 0x7F != modbus.READ:
        return None
    frame = data[: modbus.reply_length(data[:3])]
    if len(frame) < modbus.reply_length(data[:3]) or modbus.crc16(frame[:-2]) != int.from_bytes(
        frame[-2:], "little"
    ):
        return None
    if frame[1] & 0x80:
        return frame[0], None
    return (frame[0], int.from_bytes(frame[3:5], "big")) if frame[2] == 2 else None
