"""A serial port (USB to RS-485) opened to hear a Modbus RTU line without driving it.

What keeps the adapter off the line, as far as the PC can:
- Nothing here writes. tests/test_architecture.py fails on a write, a break, RS-485 direction control, or DTR
  or RTS set to anything but off in this module.
- DTR and RTS are set off on the port object before it opens, so pyserial 3.5 clears both in open() (POSIX:
  TIOCMBIC, and a driver that answers EINVAL or ENOTTY to it is opened all the same; Windows:
  DTR_CONTROL_DISABLE and RTS_CONTROL_DISABLE in the first SetCommState).
- No flow control: the driver sends no XOFF and moves neither RTS nor DTR by itself.

Not known until the bench (docs/ACCEPTANCE.md step 77): whether an adapter's driver-enable follows RTS or DTR
and with which polarity; what the lines do between the operating system's own open and pyserial clearing them
(Linux raises both when a serial device is opened: inference from the kernel's behaviour, not measured);
what a pulled adapter reads as on Windows.

Known limit: pyserial reports no receive overrun, so bytes lost in the adapter or the driver leave no mark.

The cut into frames, and what it cannot cut: ../serialrecord.py.
"""

import time

from ..listen import READ_TIMEOUT
from ..serialrecord import RtuSplitter, SerialRecord

READ_MAX = 4096  # bytes taken from the port in one read


class UartListener:
    def __init__(self, port, baud: int, proof: str):
        """port: an open port object with read(size), in_waiting, timeout and close()."""
        self.bitrate, self.listen_only_proof = baud, proof
        self._port = port
        self._splitter = RtuSplitter()
        self._closed = False

    def read(self, timeout: float) -> list[SerialRecord]:
        """A line silent for `timeout` ends whatever was waiting for more bytes: it is given out as it is."""
        port = self._port
        if port.timeout != timeout:
            port.timeout = timeout
        data = port.read(min(port.in_waiting, READ_MAX) or 1)
        if not data:
            return self._splitter.flush()
        return self._splitter.feed(bytes(data), time.time())

    def held(self) -> list[SerialRecord]:
        return self._splitter.flush()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._port.close()


def open_listener(port: str, baud: int, line: tuple[int, str, int] = (8, "N", 1)) -> UartListener:
    """line: data bits, parity (N, E, O), stop bits. Raises OSError when the port does not open."""
    bytesize, parity, stopbits = line
    try:
        import serial
    except ImportError as exc:
        raise OSError("pyserial is not installed: pip install pyserial") from exc
    try:
        link = serial.Serial(
            port=None,  # a name here would open the port at once, with DTR and RTS on
            baudrate=baud,
            bytesize=bytesize,
            parity=parity,
            stopbits=stopbits,
            timeout=READ_TIMEOUT,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
            exclusive=True,  # POSIX flock: a link or another listener on this port is refused
        )
        link.dtr = False
        link.rts = False
        link.port = port
        link.open()
    except Exception as exc:  # pyserial raises SerialException (an OSError) or ValueError
        raise OSError(f"cannot open serial port {port}: {exc}") from exc
    proof = f"{baud} {bytesize}{parity}{stopbits}, DTR and RTS off, no flow control"
    return UartListener(link, baud, proof)
