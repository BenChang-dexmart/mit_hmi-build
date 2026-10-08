"""DaMiao USB2CAN (V2.0) transport: the adapter is a USB serial port (/dev/ttyACM*, COMx) that wraps each CAN
frame in its own byte format. It is not SocketCAN or gs_usb, so candump and the CAN guard do not see this path.

Frame layout from motorbridge `motor_core/src/dm_serial.rs` (MIT licence, commit e8b3ac66f73a), not from a
DaMiao document:
  TX 30 bytes: 55 AA 1E 03 | sendTimes u32 LE = 1 | interval u32 LE = 10 | IDType 0 | id u32 LE | frameType 0
               | dlc | idAcc 0 | dataAcc 0 | data[8] | crc 0          (03 = forward without feedback)
  RX 16 bytes: AA 11 | flags (dlc & 0x3F, 0x40 extended, 0x80 RTR) | id u32 LE | data[8] | 55
UNKNOWN (docs/ACCEPTANCE.md): which of the two CAN ports it drives, the CAN bitrate (not settable here), whether
03 ever echoes, whether the crc byte is checked, other RX type bytes, whether DTR on open resets the board.

Linux uses only the standard library (termios); Windows needs pyserial, imported only there.
"""

import errno
import os
import select
import sys
import threading
import time

from ..frame import Frame

BAUD = 921600
TX_LEN = 30
RX_LEN = 16
_WRITE_TIMEOUT = 0.1  # same budget as the python-can transport
_READ_SLICE = 0.02  # Windows: pyserial read timeout, looped up to the recv timeout
_DRAIN_TIMEOUT = 0.5


def encode(frame: Frame) -> bytes:
    out = bytearray(TX_LEN)
    out[0:4] = b"\x55\xaa\x1e\x03"
    out[4:8] = (1).to_bytes(4, "little")  # sendTimes
    out[8:12] = (10).to_bytes(4, "little")  # timeInterval
    out[13:17] = frame.can_id.to_bytes(4, "little")  # [12] IDType 0 = standard
    out[18] = len(frame.data)  # [17] frameType 0 = data
    out[21 : 21 + len(frame.data)] = frame.data
    return bytes(out)


class Deframer:
    """Byte stream -> classic 11-bit data frames. Extended, RTR and over-long frames are consumed and dropped.

    Out of sync (after open, or once a byte had to be dropped) a candidate is accepted only when the next header
    (AA 11) follows it or the bytes read so far end with it: 0xAA/0x55 inside data then cannot assemble a false
    frame from the tail of one frame and the head of the next. A bad header or trailer drops one byte."""

    def __init__(self):
        self.buf = bytearray()
        self.synced = False

    def feed(self, data: bytes) -> None:
        self.buf += data

    def take(self) -> Frame | None:
        buf = self.buf
        while True:
            start = buf.find(0xAA)
            if start < 0:
                self.synced = self.synced and not buf
                buf.clear()
                return None
            if start:
                del buf[:start]
                self.synced = False
            if len(buf) < RX_LEN:
                return None
            if buf[1] != 0x11 or buf[RX_LEN - 1] != 0x55:
                del buf[:1]
                self.synced = False
                continue
            if not self.synced and len(buf) > RX_LEN:
                if len(buf) < RX_LEN + 2:
                    return None  # wait for the next header
                if buf[RX_LEN] != 0xAA or buf[RX_LEN + 1] != 0x11:
                    del buf[:1]
                    continue
            raw = bytes(buf[:RX_LEN])
            del buf[:RX_LEN]
            self.synced = True
            flags = raw[2]
            dlc = flags & 0x3F
            can_id = int.from_bytes(raw[3:7], "little")
            if flags & 0xC0 or dlc > 8 or can_id > 0x7FF:
                continue  # the SDK speaks classic 11-bit data frames only
            return Frame(can_id, raw[7 : 7 + dlc])


class DmSerialTransport:
    def __init__(self, port: str, baud: int = BAUD):
        self.port = port
        self._rx = Deframer()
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
        data = encode(frame)
        with self._send_lock:
            if self._closed:
                raise OSError("dm_serial transport is closed")
            if self._ser is not None:
                try:
                    if self._ser.write(data) != len(data):
                        raise OSError("short write")
                except Exception as exc:
                    raise OSError(f"{self.port} write failed: {exc}") from exc
                return
            deadline = time.monotonic() + _WRITE_TIMEOUT
            view = memoryview(data)
            while view:
                try:
                    view = view[os.write(self._fd, view) :]
                except BlockingIOError:
                    left = deadline - time.monotonic()
                    if left <= 0 or not select.select([], [self._fd], [], left)[1]:
                        raise OSError(f"{self.port} write timed out") from None

    def recv(self, timeout: float) -> Frame | None:
        deadline = time.monotonic() + timeout
        while True:
            frame = self._rx.take()
            if frame is not None:
                return frame
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            chunk = self._read(left)
            if chunk is None:
                return None
            self._rx.feed(chunk)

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
