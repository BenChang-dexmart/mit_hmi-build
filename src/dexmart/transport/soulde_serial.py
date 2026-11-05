"""SOULDE Studio / DingLAB USB2CAN adapter: a USB CDC serial port with two CAN channels at a fixed 1 Mbit/s.
USB ids: VID 0x1483, PID 0x1110-0x1113 (the PID is set by a DIP switch, per the vendor usb_can.rules; only 0x1110
was seen on the bench). Linux uses only the standard library (termios); Windows needs pyserial, imported only there.
Frame format from the bench 2026-10-12 (bench_evidence/20261012-soulde-*.json), not from a SOULDE document. Every
bench frame had DLC 8:
  TX 17 bytes: A8 | channel 1|2 | CAN id u32 LE | type 0 std, 1 ext | dlc | data[8] | crc8(0..15)
  RX 17 bytes: A9 | channel     | CAN id u32 LE | type            | dlc | data[8] | crc8(0..15)
crc8: reflected poly 0x8C, init 0xFF, no final xor.

Rules from the bench:
- Every TX frame is one write call. The adapter reads one USB packet as one frame, so two frames in one write, or a
  stray byte in front, drop the frame whole. A short write is never resumed: OSError, not retried.
- Frames are paced: at least _MIN_GAP between the starts of two writes (more than 4 back to back were dropped,
  and replies that arrive close together are dropped by the adapter; see _MIN_GAP).
- The adapter checks the TX CRC, sends a valid CRC on RX, and does not echo our own frames.
- One transport is bound to one channel. The two CAN channels of one adapter cannot be used at the same time: the
  port has one owner (TIOCEXCL + flock), so use one Controller per adapter and pick the channel when opening it.
- RX frames of the other channel, extended frames (type != 0), ids above 0x7FF and dlc > 8 are consumed and dropped.
- Baud 4000000, as the vendor library sets it; it is a virtual port, so the rate is not checked by the adapter.
- Controller.soulde_serial sends NMT Pre-operational (node 0) on the channel of a TPDO (COB-ID 0x181-0x4FF), at most
  once a second per channel; nothing at open (MIT-mode drives send no TPDO and never get NMT). A drive that is Operational streams TPDOs, and the
  adapter then drops SDO replies: bench 2026-10-15 (bench_evidence/20261015-soulde-node4-rate*.json) lost 1.3-2.2 %
  per rate with TPDOs running, and no reply was lost in 4291 reads after a manual Pre-operational. A single-channel
  transport sees only its own channel, so a TPDO on the other channel is not seen. send_on_channel writes to any
  channel; only that Pre-operational frame uses it.

BOTH mode (channel = BOTH, 0): one transport drives both CAN channels of the adapter, so one Controller can run
every motor on it. The port has one owner, so this is the only way to use both channels at once.
- RX: frames of channel 1 and 2 are both delivered; the channel of each frame is in Deframer.last_channel.
- Routing: a node is learned from its SDO replies (CAN id 0x581-0x5FF) and its channel is kept in `route`. A node
  whose replies arrive on both channels is in `conflicts` for the life of the transport. Node ids must be unique
  across the two buses; a conflicting node is refused, except FD (always sent, to both channels when unknown).
- TX: NMT (0x000) and SYNC (0x080) go to both channels. A node that is not routed yet gets only an SDO upload
  request or client abort, sent on both channels, so its reply names the channel. Everything else for an unknown
  node is refused (OSError) and nothing is written.
- Every channel write is a separate write call. Pacing is one clock for the whole port: _MIN_GAP between writes to
  the same channel, _CROSS_GAP when the previous write went to the other channel. The adapter can drop one of two
  replies that arrive on both channels at almost the same time, so the longer cross-channel gap keeps them apart.
  UNKNOWN: whether the adapter's frame limit is per channel or per adapter. A failure on the second channel of a
  broadcast leaves the first channel's frame sent.
- Thread note: recv (the Session RX thread) writes `route` and `conflicts`, send reads them; only single dict and
  set operations are used, which the GIL makes safe here.

UNKNOWN (docs/ACCEPTANCE.md):
- TX length for dlc < 8. The 17-byte zero-padded TX follows the vendor USB2CAN library; the vendor manual example and
  the FD library use 9 + dlc. If the adapter wants 9 + dlc, the frames sent with the 17-byte TX are wrong for: NMT
  (2 bytes), SYNC (0 bytes), Multi-Drive RPDO (5 bytes) and Lite (3 bytes). SDO, FC, FD and MIT are DLC 8 and are
  not affected.
- RX length for dlc < 8. The vendor library always reads 17 bytes. The deframer accepts the 17-byte CRC first, then
  the 9 + dlc CRC, so a short reply is not held back. Two limits: if RX is really 9 + dlc, a short frame directly
  followed by another frame can be mis-framed by the 17-byte CRC check (about 1 in 256); and a 17-byte frame split
  across reads can match a 9 + dlc CRC by chance (1/256).
"""

import errno
import os
import select
import sys
import threading
import time

from ..frame import Frame
from ..mit import EXIT_MOTOR_MODE

BAUD = 4000000
BOTH = 0  # channel of a transport that drives both CAN channels (BOTH mode)
NMT_ID = 0x000
SYNC_ID = 0x080
TX_LEN = 17
RX_LEN = 17
# Bench 2026-10-12. TX: with 0.2 ms between writes no frame was lost; more than 4 back to back were
# dropped silently. RX: the adapter drops one of two frames that arrive close together, also on one channel: read
# requests to two nodes on one bus lost 14 replies in 7000 with the writes 0.3 ms apart, 0 in 11000 with a
# sleep of 0.4 ms or more between the two sends. Replies follow the commands, so the write gap is what keeps them apart.
# Tuning knob: raise it if frames go missing under load.
_MIN_GAP = 0.001
# s between two writes to different CAN channels: replies arriving on both channels at once are dropped by the
# adapter (bench 2026-10-12: 19 lost in 4000 at 0.3 ms, 0 in 9000 with >= 0.3 ms more)
_CROSS_GAP = 0.001


def crc8(data: bytes) -> int:
    crc = 0xFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8C if crc & 1 else crc >> 1
    return crc


def _check_channel(channel: int, *, allow_both: bool = False) -> None:
    ok = (1, 2, BOTH) if allow_both else (1, 2)
    if type(channel) is not int or channel not in ok:
        raise ValueError(
            f"SOULDE channel must be {'1, 2 or BOTH' if allow_both else '1 or 2'}, not {channel!r}"
        )


def route_channels(frame: Frame, route: dict[int, int], conflicts: set[int]) -> list[int]:
    """BOTH mode: the adapter channel(s) one TX frame goes out on, or OSError when it cannot be routed (then
    nothing is written). route maps node -> channel, learned from SDO replies; conflicts holds the nodes that
    answered on both channels. Ids: 0x000 NMT and 0x080 SYNC go to both channels; 0x001-0x07F are OMX MIT
    commands (node = id); any other id is node = id & 0x7F. FD (EXIT_MOTOR_MODE on the node id) is always
    allowed and goes to both channels when the node is unknown or in conflict: a disable must never be blocked."""
    can_id, data = frame.can_id, bytes(frame.data)
    if can_id in (NMT_ID, SYNC_ID):
        return [1, 2]
    node = can_id if 0x001 <= can_id <= 0x07F else can_id & 0x7F
    if node == 0:
        raise OSError(f"CAN id {can_id:#x} has no node id: it cannot be routed to a channel")
    if can_id == node and data == EXIT_MOTOR_MODE:
        channel = route.get(node)
        return [channel] if channel is not None and node not in conflicts else [1, 2]
    if node in conflicts:
        raise OSError(
            f"node {node} answers on both CAN channels: node ids must be unique across the two buses"
        )
    if node in route:
        return [route[node]]
    if can_id == 0x600 + node and len(data) == 8 and data[0] in (0x40, 0x60, 0x70, 0x80):
        return [1, 2]  # SDO upload request or client abort: the reply names the channel
    raise OSError(
        f"no SDO reply was seen from node {node} yet, so its CAN channel is unknown (id {can_id:#x})"
    )


def encode(frame: Frame, channel: int) -> bytes:
    _check_channel(channel)
    out = bytearray(TX_LEN)
    out[0] = 0xA8
    out[1] = channel
    out[2:6] = frame.can_id.to_bytes(4, "little")
    out[7] = len(frame.data)  # out[6] = 0: standard frame
    out[8 : 8 + len(frame.data)] = frame.data
    out[16] = crc8(out[:16])
    return bytes(out)


class Deframer:
    """Byte stream -> classic 11-bit data frames of one channel. Bad CRC: drop one byte and resync."""

    def __init__(self, channel: int):
        self.channel = channel
        self.accept = (1, 2) if channel == BOTH else (channel,)
        self.last_channel = 0  # channel of the frame take() returned last
        self.buf = bytearray()

    def feed(self, data: bytes) -> None:
        self.buf += data

    def take(self) -> Frame | None:
        buf = self.buf
        while True:
            start = buf.find(0xA9)
            if start < 0:
                buf.clear()
                return None
            del buf[:start]
            if len(buf) < 8:
                return None  # need the dlc byte
            dlc = buf[7]
            if len(buf) >= RX_LEN and crc8(buf[:16]) == buf[16]:
                size = RX_LEN
            elif dlc <= 8 and len(buf) >= 9 + dlc and crc8(buf[: 8 + dlc]) == buf[8 + dlc]:
                size = 9 + dlc
            elif len(buf) >= RX_LEN:
                del buf[:1]  # neither CRC verifies: not a frame start here
                continue
            else:
                return None  # wait for more bytes
            raw = bytes(buf[:size])
            del buf[:size]
            can_id = int.from_bytes(raw[2:6], "little")
            if raw[1] not in self.accept or raw[6] != 0 or dlc > 8 or can_id > 0x7FF:
                continue  # other channel, extended, or not a classic 11-bit data frame
            self.last_channel = raw[1]
            return Frame(can_id, raw[8 : 8 + dlc])


_WRITE_TIMEOUT = 0.1  # write budget; a write that cannot complete in time raises OSError
_READ_SLICE = 0.02  # Windows: pyserial read timeout, looped up to the recv timeout
_DRAIN_TIMEOUT = 0.5


class SouldeSerialTransport:
    def __init__(self, port: str, channel: int, baud: int = BAUD):
        _check_channel(channel, allow_both=True)  # before the port is opened
        self.port = port
        self.channel = channel
        self._rx = Deframer(channel)
        self.route: dict[int, int] = {}  # BOTH mode: node -> channel, from SDO replies (recv writes it)
        self.conflicts: set[int] = set()  # BOTH mode: nodes that answered on both channels
        self._last_start = float("-inf")  # monotonic() time of the last write start
        self._last_channel = 0  # channel of the last write; 0: no write yet
        self._send_lock = threading.Lock()  # the watchdog thread and callers both send
        self._closed = False
        if sys.platform == "win32":
            try:
                import serial
            except ImportError as exc:
                raise OSError("pyserial is not installed: pip install -r requirements-windows.txt") from exc
            try:
                # fixed short read timeout: setting it per read reconfigures the port each time (pyserial)
                self._ser = serial.Serial(port, baud, timeout=_READ_SLICE, write_timeout=_WRITE_TIMEOUT)
            except Exception as exc:
                raise OSError(f"cannot open {port}: {exc}") from exc
            self._fd = None
        else:
            self._ser = None
            self._fd = _open_tty(port, baud)

    def send(self, frame: Frame) -> None:
        with self._send_lock:
            if self._closed:
                raise OSError("soulde_serial transport is closed")
            if self.channel == BOTH:
                # the routing is decided before anything is written: a refused frame writes nothing
                for channel in route_channels(frame, self.route, self.conflicts):
                    self._write(encode(frame, channel), channel)
            else:
                self._write(encode(frame, self.channel), self.channel)

    def send_on_channel(self, frame: Frame, channel: int) -> None:
        """One frame on the given adapter channel (1 or 2), whatever channel this transport is bound to. Only the
        auto Pre-operational of Controller.soulde_serial uses it; send() keeps its routing."""
        with self._send_lock:
            if self._closed:
                raise OSError("soulde_serial transport is closed")
            self._write(encode(frame, channel), channel)  # encode() refuses any channel but 1 and 2

    def _pace(self, channel: int) -> None:
        # the cross-channel gap applies only when the previous write went to the other channel
        gap = _CROSS_GAP if self._last_channel not in (0, channel) else _MIN_GAP
        wait = self._last_start + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)

    def _write(self, data: bytes, channel: int) -> None:
        """Called under _send_lock. One write call per frame; no resume of a short write. _last_start is stamped
        right before every os.write attempt, so the gap to the next frame counts from the write that went out."""
        self._pace(channel)
        self._last_channel = channel
        if self._ser is not None:
            self._last_start = time.monotonic()
            try:
                if self._ser.write(data) != len(data):
                    raise OSError("short write: the frame is lost, not retried")
            except Exception as exc:
                raise OSError(f"{self.port} write failed: {exc}") from exc
            return
        deadline = time.monotonic() + _WRITE_TIMEOUT
        while True:
            self._last_start = time.monotonic()
            try:
                sent = os.write(self._fd, data)
            except BlockingIOError:  # nothing written: the whole frame may be tried again
                left = deadline - time.monotonic()
                if left <= 0 or not select.select([], [self._fd], [], left)[1]:
                    raise OSError(f"{self.port} write timed out") from None
                continue
            if sent != len(data):
                raise OSError(f"{self.port} short write ({sent} of {len(data)} bytes): the frame is lost")
            return

    def recv(self, timeout: float) -> Frame | None:
        deadline = time.monotonic() + timeout
        while True:
            frame = self._rx.take()
            if frame is not None:
                if self.channel == BOTH:
                    self._learn(frame, self._rx.last_channel)
                return frame
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            chunk = self._read(left)
            if chunk is None:
                return None
            self._rx.feed(chunk)

    @property
    def last_rx_channel(self) -> int:
        """Adapter channel of the frame that recv() returned last; 0 before any frame. The RX thread reads it right
        after recv(), so it is the channel of that frame."""
        return self._rx.last_channel

    def _learn(self, frame: Frame, channel: int) -> None:
        """BOTH mode: an SDO reply (0x581-0x5FF) says which channel node N is on. A node that answers on the other
        channel as well is a conflict and stays one."""
        if not 0x581 <= frame.can_id <= 0x5FF:
            return
        node = frame.can_id - 0x580
        known = self.route.get(node)
        if known is None:
            self.route[node] = channel
        elif known != channel:
            self.conflicts.add(node)

    def _read(self, timeout: float) -> bytes | None:
        """Bytes that arrived within `timeout`, None when none did. Raises OSError when the adapter is gone."""
        if self._ser is not None:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    chunk = self._ser.read(max(1, self._ser.in_waiting))
                except Exception as exc:
                    raise OSError(f"{self.port} read failed: {exc}") from exc
                if chunk:
                    return chunk
                if time.monotonic() >= deadline:
                    return None
        if not select.select([self._fd], [], [], timeout)[0]:
            return None
        try:
            chunk = os.read(self._fd, 4096)
        except BlockingIOError:
            return None
        if not chunk:  # readable but empty: hung up (USB unplugged)
            raise OSError(f"{self.port} disconnected")
        return chunk

    def close(self) -> None:
        """Waits up to _DRAIN_TIMEOUT for queued bytes (the disables Controller.close just sent) to leave, then
        closes. Bounded: an adapter that stops taking USB OUT data must not hang close(). Safe twice."""
        with self._send_lock:
            if self._closed:
                return
            self._closed = True
            deadline = time.monotonic() + _DRAIN_TIMEOUT
            try:
                while self._out_waiting() and time.monotonic() < deadline:
                    time.sleep(0.005)
            except Exception:
                pass  # unplugged: nothing more can go out
            finally:
                if self._ser is not None:
                    self._ser.close()
                else:
                    _release_tty(self._fd)

    def _out_waiting(self) -> int:
        if self._ser is not None:
            return self._ser.out_waiting
        import fcntl
        import termios

        return int.from_bytes(fcntl.ioctl(self._fd, termios.TIOCOUTQ, bytes(4)), sys.byteorder)


def _release_tty(fd: int) -> None:
    """Clear TIOCEXCL (it outlives the fd while another end, e.g. a pty master, holds the tty), then close."""
    import fcntl
    import termios

    try:
        fcntl.ioctl(fd, termios.TIOCNXCL)
    except OSError:
        pass  # unplugged
    finally:
        os.close(fd)


def _open_tty(port: str, baud: int) -> int:
    import termios
    import tty

    speed = getattr(termios, f"B{baud}", None)
    if speed is None:
        raise OSError(f"baud {baud} is not supported by termios")
    import fcntl

    try:
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno == errno.EBUSY:  # TIOCEXCL set by the owner
            raise OSError(exc.errno, f"{port} is in use by another program") from exc
        if exc.errno == errno.EACCES:  # tty is root:dialout 660 without the udev rule
            raise PermissionError(
                exc.errno,
                f"{port}: permission denied. Run once from the HMI folder: bash install-linux.sh (installs the "
                "udev rule; or sudo cp 99-dexmart-soulde.rules /etc/udev/rules.d/ && sudo udevadm control --reload "
                "&& sudo udevadm trigger), or add the "
                "user to dialout (sudo usermod -aG dialout $USER, then log in again)",
            ) from exc
        raise
    try:
        # One owner: a second reader would split the byte stream (lost replies, broken framing) and its
        # tcflush would drop ours. TIOCEXCL stops other opens (not root's); flock also catches a second
        # instance of this transport run as root.
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.ioctl(fd, termios.TIOCEXCL)
        except OSError as exc:
            raise OSError(f"{port} is in use by another program: {exc}") from exc
        tty.setraw(fd)  # no CR/LF translation, no echo: the stream is binary
        attrs = termios.tcgetattr(fd)
        attrs[2] |= termios.CLOCAL | termios.CREAD
        attrs[4] = attrs[5] = speed
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIFLUSH)  # drop bytes left from before this session
    except termios.error as exc:  # not a serial port, or unplugged; callers expect OSError
        os.close(fd)
        raise OSError(f"{port} is not a usable serial port: {exc}") from exc
    except Exception:
        os.close(fd)
        raise
    return fd
