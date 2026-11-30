"""python-can transport, for USB-CAN adapters on Windows (gs_usb, the backend the company CAN tool uses).

python-can is optional: only this module imports it. On Windows the gs_usb backend also needs the `gs_usb`
and `pyusb` packages, libusb-1.0.dll and the WinUSB driver bound to the adapter (Zadig). Opening the bus
sets the bitrate; nothing is sent until Session sends.
"""

import importlib
import threading

from ..frame import Frame
from . import WriteTimeoutError


class PyCanTransport:
    def __init__(self, interface: str = "gs_usb", channel: str | int = 0, bitrate: int = 1_000_000, bus=None):
        if bus is None:
            try:
                import can
            except ImportError as exc:
                raise OSError("python-can is not installed: pip install -r requirements-windows.txt") from exc
            kwargs = {"interface": interface, "channel": channel, "bitrate": bitrate}
            if interface == "gs_usb":
                kwargs["channel"] = int(channel)
            try:
                bus = can.Bus(receive_own_messages=False, **kwargs)
            except Exception as exc:  # python-can raises its own types; Session expects OSError
                raise OSError(f"cannot open {interface} channel {channel}: {exc}") from exc
        self._bus = bus
        self._closed = False
        self._send_lock = threading.Lock()  # python-can buses are not guaranteed thread-safe

    def send(self, frame: Frame) -> None:
        import can

        msg = can.Message(arbitration_id=frame.can_id, data=bytes(frame.data), is_extended_id=False)
        try:
            with self._send_lock:
                self._bus.send(msg, timeout=0.1)
        except Exception as exc:
            error = WriteTimeoutError if _usb_timed_out(exc) else OSError
            raise error(f"CAN send failed: {exc}") from exc

    def recv(self, timeout: float) -> Frame | None:
        try:
            msg = self._bus.recv(timeout)
        except Exception as exc:
            raise OSError(f"CAN receive failed: {exc}") from exc
        if msg is None:
            return None
        if (
            msg.is_extended_id
            or msg.is_remote_frame
            or msg.is_error_frame
            or getattr(msg, "is_rx", True) is False
            or len(msg.data) > 8
        ):
            return None  # the SDK speaks classic 11-bit data frames only; drop own echoes and CAN FD too
        return Frame(msg.arbitration_id, bytes(msg.data))

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            try:
                self._bus.shutdown()
            finally:
                _release_usb(self._bus)


def _usb_timed_out(exc: BaseException) -> bool:
    """python-can's gs_usb raises CanOperationError from pyusb's USBError; pyusb's backends raise its subclass
    USBTimeoutError when the write timed out (libusb1: LIBUSB_ERROR_TIMEOUT with nothing transferred)."""
    try:  # pyusb is optional, like python-can
        USBTimeoutError = importlib.import_module("usb.core").USBTimeoutError
    except ImportError:
        return False
    cause: BaseException | None = exc
    for _ in range(5):  # bounded: a chain may loop
        if isinstance(cause, USBTimeoutError):
            return True
        if cause is None:
            return False
        cause = cause.__cause__ or cause.__context__
    return False


def _release_usb(bus) -> None:
    """Close the libusb handle of a gs_usb bus. pyusb keeps it open until disposed, and WinUSB allows one
    handle per adapter, so without this the next open of the same adapter fails with "Access denied"."""
    dev = getattr(getattr(bus, "gs_usb", None), "gs_usb", None)
    if dev is None:
        return
    try:
        import usb.util

        usb.util.dispose_resources(dev)
    except Exception:  # best effort: the bus is already shut down
        pass
