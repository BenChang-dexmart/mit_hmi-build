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
        self._usb_device: tuple[int, int] | None = None
        self._bitrate = bitrate
        if bus is None:
            try:
                import can
            except ImportError as exc:
                raise OSError("python-can is not installed: pip install -r requirements-windows.txt") from exc
            kwargs = {"interface": interface, "channel": channel, "bitrate": bitrate}
            try:
                if interface == "gs_usb":
                    # by bus and address: python-can's index counts libusb's order, not gs_usb_scan's
                    self._usb_device = _gs_usb_address(int(channel))
                    kwargs.update(channel=int(channel), bus=self._usb_device[0], address=self._usb_device[1])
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
            or getattr(msg, "is_fd", False)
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
                _release_usb(self._bus)  # first: WinUSB allows one handle, the restart below opens its own
            if self._usb_device is not None:
                _restart_once(*self._usb_device, self._bitrate)


def gs_usb_scan() -> list:
    """The gs_usb adapters (gs_usb GsUsb objects) in the order the channel numbers count them: by USB bus, port
    path, then address. libusb's own order is not stable across machines (Windows listed the two halves of a
    dual adapter the other way round). These come from the device descriptor: no handle is opened."""
    GsUsb = importlib.import_module("gs_usb.gs_usb").GsUsb
    return sorted(GsUsb.scan(), key=lambda d: usb_position(d.gs_usb))


def usb_position(dev) -> tuple[int, tuple[int, ...], int]:
    return (dev.bus or 0, tuple(dev.port_numbers or ()), dev.address or 0)


def _gs_usb_address(index: int) -> tuple[int, int]:
    found = gs_usb_scan()
    if not 0 <= index < len(found):
        raise LookupError(f"{len(found)} gs_usb adapter(s) found")
    return found[index].gs_usb.bus, found[index].gs_usb.address


def _restart_once(usb_bus: int, usb_address: int, bitrate: int) -> None:
    """python-can's shutdown starts and stops the adapter once more so the next open works, but only for a bus
    it opened by index; this does the same for one opened by bus and address."""
    try:
        dev = importlib.import_module("gs_usb.gs_usb").GsUsb.find(bus=usb_bus, address=usb_address)
    except Exception:
        return
    if dev is None:
        return
    try:
        dev.set_bitrate(bitrate)
        dev.start()
        dev.stop()
    except Exception:  # best effort, as in python-can (it ignores USBError)
        pass
    finally:
        _dispose(dev.gs_usb)


def _usb_timed_out(exc: BaseException) -> bool:
    """python-can's gs_usb raises CanOperationError from pyusb's USBError; pyusb's backends raise its subclass
    USBTimeoutError when the write timed out (libusb1: LIBUSB_ERROR_TIMEOUT with nothing transferred)."""
    try:
        USBTimeoutError = importlib.import_module("usb.core").USBTimeoutError
    except ImportError:
        return False
    seen: set[int] = set()
    cause: BaseException | None = exc
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, USBTimeoutError):
            return True
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    return False


def _release_usb(bus) -> None:
    """Close the libusb handle of a gs_usb bus. pyusb keeps it open until disposed, and WinUSB allows one
    handle per adapter, so without this the next open of the same adapter fails with "Access denied"."""
    dev = getattr(getattr(bus, "gs_usb", None), "gs_usb", None)
    if dev is not None:
        _dispose(dev)


def _dispose(dev) -> None:
    try:
        importlib.import_module("usb.util").dispose_resources(dev)
    except Exception:  # best effort: the bus is already shut down
        pass
