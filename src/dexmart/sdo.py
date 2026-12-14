"""CANopen SDO client per DEXMART CANopen v8 §4: expedited download, expedited and segmented upload."""

import struct
import threading
from collections.abc import Callable
from dataclasses import dataclass

from .errors import ConfigError, SdoAbortError, SdoProtocolError, SdoTimeoutError

TX_BASE = 0x600  # client -> server (§4.1)
RX_BASE = 0x580  # server -> client
MAX_UPLOAD = 256  # bytes; guards against a corrupt size field

ABORT_CODES = {  # §4.4
    0x05030000: "Toggle bit not alternated.",
    0x05040000: "SDO protocol timed out.",
    0x05040001: "Client/server command specifier not valid or unknown.",
    0x05040005: "Out of memory.",
    0x06010000: "Unsupported access to an object.",
    0x06010001: "Attempt to read a write only object.",
    0x06010002: "Attempt to write a read only object.",
    0x06020000: "Object does not exist in the object dictionary.",
    0x06040041: "Object cannot be mapped to the PDO.",
    0x06040042: "The number and length of the objects to be mapped would exceed PDO length.",
    0x06040043: "General parameter incompatibility reason.",
    0x06040047: "General internal incompatibility in the device.",
    0x06060000: "Access failed due to an hardware error.",
    0x06070010: "Data type does not match, length of service parameter does not match",
    0x06070012: "Data type does not match, length of service parameter too high",
    0x06070013: "Data type does not match, length of service parameter too low",
    0x06090011: "Sub-index does not exist.",
    0x06090030: "Invalid value for parameter (download only).",
    0x06090031: "Value of parameter written too high (download only).",
    0x06090032: "Value of parameter written too low (download only).",
    0x06090036: "Maximum value is less than minimum value.",
    0x060A0023: "Resource not available: SDO connection",
    0x08000000: "General error",
    0x08000020: "Data cannot be transferred or stored to the application.",
    0x08000021: "Data cannot be transferred or stored to the application because of local control.",
    0x08000022: "Data cannot be transferred or stored to the application because of the present device state.",
    0x08000023: "Object dictionary dynamic generation fails or no object dictionary is present.",
    0x08000024: "No data available",
}

Exchange = Callable[..., bytes]


@dataclass(frozen=True, slots=True)
class Download:
    """One immutable expedited write, including the generation captured by the caller."""

    node: int
    index: int
    sub: int
    data: bytes
    epoch: int | None

    @property
    def value(self) -> int:
        return int.from_bytes(self.data, "little")

    def encode(self) -> bytes:
        return download_request(self.index, self.sub, self.data)


class _ToggleError(SdoProtocolError):
    """Segment toggle bit not alternated; the client abort then carries 05030000h."""


def _mux(index: int, sub: int) -> bytes:
    if not (0 <= index <= 0xFFFF and 0 <= sub <= 0xFF):
        raise ConfigError(f"bad SDO address 0x{index:X}:0x{sub:X}")
    return struct.pack("<HB", index, sub)


def upload_request(index: int, sub: int) -> bytes:
    return b"\x40" + _mux(index, sub) + bytes(4)  # ccs=2


def abort_request(index: int, sub: int, code: int) -> bytes:
    """Client abort (ccs=4, §4.4): sent when this client gives up a segmented transfer."""
    return bytes([0x80]) + _mux(index, sub) + struct.pack("<I", code)


def segment_request(toggle: int) -> bytes:
    return bytes([0x60 | toggle << 4]) + bytes(7)  # ccs=3


def _pack(value: int, size: int) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << (8 * size):
        raise ConfigError(f"u{8 * size} value {value!r} out of range")
    return value.to_bytes(size, "little")


def download_request(index: int, sub: int, data: bytes) -> bytes:
    """Expedited download (§4.2) of 1, 2 or 4 bytes: ccs=1, e=1, s=1, n = 4 - len(data)."""
    if len(data) not in (1, 2, 4):
        raise ConfigError(f"expedited download needs 1, 2 or 4 bytes, not {len(data)}")
    return bytes([0x23 | (4 - len(data)) << 2]) + _mux(index, sub) + data.ljust(4, b"\0")


def download_u16_request(index: int, sub: int, value: int) -> bytes:
    return download_request(index, sub, _pack(value, 2))


def answers(request: bytes, reply: bytes, mux: bytes | None = None) -> bool:
    """Route identifiable replies only. Leave malformed frames to the client's protocol checks."""
    if len(reply) != 8 or len(request) != 8:
        return True
    cmd, response = request[0] >> 5, reply[0] >> 5
    if response == 4:
        expected = mux if cmd == 3 else request[1:4]
        return expected is None or reply[1:4] == expected
    if cmd == 3:
        return response == 0 and (request[0] ^ reply[0]) & 0x10 == 0
    return response == {1: 3, 2: 2}.get(cmd) and reply[1:4] == request[1:4]


class SdoClient:
    """SDO client for one node. `exchange` sends one request and returns the matching 8-byte reply."""

    def __init__(
        self,
        exchange: Exchange,
        node: int,
        lock=None,
        send: Callable[[int, bytes], None] | None = None,
        upload_retries: int = 2,
        let_stops_go: Callable[[], None] = lambda: None,
        transfer=None,
    ):
        if type(upload_retries) is not int or upload_retries < 0:
            raise ConfigError(f"upload_retries must be an int >= 0, not {upload_retries!r}")
        self._exchange = exchange
        self._send = send  # one request without waiting for a reply (client abort); None = never sent
        self._let_stops_go = let_stops_go
        self._transfer = transfer or self._locked
        self.node = node
        # Extra upload attempts after an SdoTimeoutError (a lost frame). Downloads are never retried.
        self.upload_retries = upload_retries
        # One transfer at a time per node: segments of two uploads must never interleave.
        self._lock = lock if lock is not None else threading.RLock()

    def _locked(self, action, *args):
        self._let_stops_go()
        with self._lock:
            return action(*args)

    def _call(self, index: int, sub: int, request: bytes | Download) -> bytes:
        reply = self._exchange(self.node, request)
        if len(reply) != 8:
            raise SdoProtocolError(f"node {self.node}: SDO reply length {len(reply)}")
        if reply[0] == 0x80:
            code = struct.unpack_from("<I", reply, 4)[0]
            if reply[1:4] != _mux(index, sub):
                # Real aborts echo the request mux (bench candump 2026-10-05; the v8 §4.4 example does not).
                # A late or foreign abort must not pass for "refused", since the write may have happened.
                raise SdoProtocolError(
                    f"node {self.node}: SDO abort 0x{code:08X} is for another object ({reply[1:4].hex(' ')})"
                )
            raise SdoAbortError(self.node, index, sub, code, ABORT_CODES.get(code, "unknown abort code"))
        return reply

    def _check_initiate(self, index: int, sub: int, reply: bytes, command: int, *, mask: int = 0xFF) -> None:
        if reply[0] & mask != command:
            raise SdoProtocolError(f"node {self.node}: unexpected SDO command byte 0x{reply[0]:02X}")
        if reply[1:4] != _mux(index, sub):
            raise SdoProtocolError(
                f"node {self.node}: SDO reply is for another object ({reply[1:4].hex(' ')})"
            )

    def upload(self, index: int, sub: int) -> bytes:
        """Every read goes through here. An SdoTimeoutError restarts the upload from its initiate, up to
        upload_retries times; any other error is raised at once. The node lock is held per attempt, not across
        the retries."""
        # ponytail: fixed count, no backoff; a loss burst longer than ~3 sdo_timeouts still fails
        for _ in range(self.upload_retries):
            try:
                return self._transfer(self._upload, index, sub)
            except SdoTimeoutError:
                pass
        return self._transfer(self._upload, index, sub)

    def _upload(self, index: int, sub: int) -> bytes:
        reply = self._call(index, sub, upload_request(index, sub))
        self._check_initiate(index, sub, reply, 0x40, mask=0xE0)
        cmd = reply[0]
        expedited, sized = bool(cmd & 0x02), bool(cmd & 0x01)
        if expedited:
            return reply[4 : 8 - ((cmd >> 2) & 0x3)] if sized else reply[4:8]
        size = struct.unpack_from("<I", reply, 4)[0] if sized else None
        try:
            if size is not None and size > MAX_UPLOAD:  # the server opened the transfer: abort it too
                raise SdoProtocolError(f"node {self.node}: upload size {size} exceeds {MAX_UPLOAD}")
            return self._segments(index, sub, size)
        except (SdoProtocolError, SdoTimeoutError) as exc:
            self._abort(index, sub, exc)
            raise

    def _abort(self, index: int, sub: int, exc: Exception) -> None:
        """Tell the drive this client gave up, so its segmented transfer does not stay open (§4.4)."""
        if self._send is None:
            return
        code = (
            0x05040000  # SDO protocol timed out
            if isinstance(exc, SdoTimeoutError)
            else 0x05030000  # toggle bit not alternated
            if isinstance(exc, _ToggleError)
            else 0x08000000  # general error
        )
        try:
            self._send(self.node, abort_request(index, sub, code))
        except Exception:
            pass  # best effort: the original error is what the caller needs

    def _segments(self, index: int, sub: int, size: int | None) -> bytes:
        data, toggle = bytearray(), 0
        for _ in range(MAX_UPLOAD // 7 + 2):  # a device that keeps sending empty segments must not hang us
            seg = self._call(index, sub, segment_request(toggle))
            if seg[0] >> 5 != 0:
                raise SdoProtocolError(f"node {self.node}: unexpected SDO command byte 0x{seg[0]:02X}")
            if (seg[0] >> 4) & 1 != toggle:
                raise _ToggleError(f"node {self.node}: segment toggle bit not alternated")
            payload = seg[1 : 8 - ((seg[0] >> 1) & 0x7)]
            if not payload and not seg[0] & 0x01:
                raise SdoProtocolError(f"node {self.node}: empty SDO segment that is not the last one")
            data += payload
            if len(data) > MAX_UPLOAD:
                raise SdoProtocolError(f"node {self.node}: upload exceeds {MAX_UPLOAD} bytes")
            if seg[0] & 0x01:
                break
            toggle ^= 1
        else:
            raise SdoProtocolError(
                f"node {self.node}: segmented upload did not end within {MAX_UPLOAD} bytes"
            )
        if size is not None and len(data) != size:
            raise SdoProtocolError(f"node {self.node}: upload size {len(data)} != announced {size}")
        return bytes(data)

    def read_u16(self, index: int, sub: int) -> int:
        data = self.upload(index, sub)
        if len(data) == 2 or (len(data) == 4 and data[2:] == b"\0\0"):
            return struct.unpack_from("<H", data)[0]
        raise SdoProtocolError(f"node {self.node} {index:04X}h:{sub:02X}h: expected u16, got {data.hex(' ')}")

    def read_string(self, index: int, sub: int) -> str:
        """ASCII string with trailing NUL and space padding removed."""
        return self.upload(index, sub).decode("ascii", errors="replace").strip("\x00 ")

    def read_u8(self, index: int, sub: int) -> int:
        data = self.upload(index, sub)
        if len(data) == 1 or (len(data) == 4 and data[1:] == b"\0\0\0"):
            return data[0]
        raise SdoProtocolError(f"node {self.node} {index:04X}h:{sub:02X}h: expected u8, got {data.hex(' ')}")

    def read_u32(self, index: int, sub: int) -> int:
        data = self.upload(index, sub)
        if len(data) == 4:
            return struct.unpack("<I", data)[0]
        raise SdoProtocolError(f"node {self.node} {index:04X}h:{sub:02X}h: expected u32, got {data.hex(' ')}")

    def write_u8(self, index: int, sub: int, value: int, *, epoch=None) -> None:
        self._download(index, sub, _pack(value, 1), epoch)

    def write_u16(self, index: int, sub: int, value: int, *, epoch=None) -> None:
        self._download(index, sub, _pack(value, 2), epoch)

    def write_u32(self, index: int, sub: int, value: int, *, epoch=None) -> None:
        self._download(index, sub, _pack(value, 4), epoch)

    def _download(self, index: int, sub: int, data: bytes, epoch) -> None:
        self.submit_download(Download(self.node, index, sub, data, epoch))

    def submit_download(self, request: Download) -> None:
        """Queue one write and return only after checking its acknowledgement."""
        if request.node != self.node:
            raise ConfigError("download belongs to a different node")
        # Standalone SDO clients retain their bytes-only exchange callback.
        payload = request.encode() if request.epoch is None else request
        reply = self._transfer(self._call, request.index, request.sub, payload)
        self._check_initiate(request.index, request.sub, reply, 0x60)
