"""gs_usb adapter in hardware listen-only (Windows, WinUSB + libusb), through the gs_usb package's GsUsb.

python-can's GsUsbBus cannot be used: it starts the adapter in normal mode when it opens and has no other
mode, and PyCanTransport starts it once more when it closes. Here the only start carries
GS_CAN_MODE_LISTEN_ONLY, and only after the adapter's feature bits say it offers that mode: GsUsb.start()
drops a flag the adapter does not advertise without saying so. close() stops and never starts.

On Linux GsUsb.start() detaches the kernel driver (can0 would vanish), so off Windows this is refused; use
transport/listen_socketcan.py there.

Known limit: GsUsb.read() reports every USB error as "no frame", so a pulled adapter reads as a silent bus.

Not known until the bench (docs/ACCEPTANCE.md): whether the InnoMaker / candleLight firmware advertises
listen-only, honours it (no ACK, no error flag), delivers error frames in it, and whether the next open
works after a close without the start/stop cycle PyCanTransport does.
"""

import contextlib
import importlib
import sys
import time

from ..busrecord import BusRecord, rx_overflow
from ..listen import ListenRefused, ListenViolation, Refusal
from .pycan import gs_usb_scan

GS_CAN_MODE_LISTEN_ONLY = 1 << 0  # gs_usb mode and feature bits (gs_usb/constants.py)
GS_CAN_MODE_HW_TIMESTAMP = 1 << 4  # kept when offered, as python-can does: it sets the host frame size
ECHO_NONE = 0xFFFFFFFF  # echo_id of a received frame; anything else is the echo of a frame this adapter sent
FLAG_OVERFLOW = 0x01  # gs_host_frame.flags: the adapter lost frames before this one
SAMPLE_POINT = 87.5  # as python-can's gs_usb bus, so the listener samples like the normal connection


class GsUsbListener:
    def __init__(self, dev, bitrate: int, proof: str):
        self.bitrate, self.proof = bitrate, proof
        self._dev = dev
        self._frame_type = importlib.import_module("gs_usb.gs_usb_frame").GsUsbFrame
        self._closed = False

    def read(self, timeout: float) -> list[BusRecord]:
        frame = self._frame_type()
        if not self._dev.read(frame, max(1, round(timeout * 1000))):  # 0 would block forever
            return []
        if frame.echo_id != ECHO_NONE:
            raise ListenViolation(f"the adapter echoed a frame it sent (id {frame.can_id:X})")
        t = time.time()
        record = BusRecord.from_wire(frame.can_id, frame.can_dlc, bytes(frame.data), t)
        return [rx_overflow(t), record] if frame.flags & FLAG_OVERFLOW else [record]

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            _stop_and_release(self._dev)


def open_listener(index: int, bitrate: int, *, scan=None) -> GsUsbListener:
    """The adapter at `index` in USB-position order (the order 連線設定 shows), started in listen-only, or
    ListenRefused / OSError with the adapter stopped. `scan` is for tests."""
    if scan is None:
        if sys.platform != "win32":
            raise ListenRefused(Refusal.PLATFORM)
        scan = gs_usb_scan
    try:
        found = scan()
    except Exception as exc:  # no gs_usb / pyusb / libusb
        raise ListenRefused(Refusal.NO_ADAPTER, f"{type(exc).__name__}: {exc}") from exc
    if not 0 <= index < len(found):
        raise ListenRefused(Refusal.NO_ADAPTER, f"{len(found)} gs_usb adapter(s) found")
    dev = found[index]
    try:
        capability = dev.device_capability
        if not capability.feature & GS_CAN_MODE_LISTEN_ONLY:
            raise ListenRefused(Refusal.NO_LISTEN_ONLY, f"feature bits {capability.feature:#x}")
        _set_timing(dev, capability.fclk_can, bitrate)
        dev.start(GS_CAN_MODE_LISTEN_ONLY | (capability.feature & GS_CAN_MODE_HW_TIMESTAMP))
        if not dev.device_flags & GS_CAN_MODE_LISTEN_ONLY:
            raise ListenRefused(Refusal.NO_LISTEN_ONLY, f"started with mode flags {dev.device_flags:#x}")
        proof = f"gs_usb feature bits {capability.feature:#x}, started with mode flags {dev.device_flags:#x}"
        return GsUsbListener(dev, bitrate, proof)
    except BaseException:
        _stop_and_release(dev)
        raise


def _set_timing(dev, clock: int, bitrate: int) -> None:
    try:
        BitTiming = importlib.import_module("can.bit_timing").BitTiming
    except ImportError as exc:
        raise OSError("python-can is not installed: pip install -r requirements-windows.txt") from exc
    try:
        timing = BitTiming.from_sample_point(f_clock=clock, bitrate=bitrate, sample_point=SAMPLE_POINT)
    except ValueError as exc:
        raise ListenRefused(Refusal.BITRATE, f"{bitrate} bit/s at a {clock} Hz clock: {exc}") from exc
    prop_seg = 1
    dev.set_timing(
        prop_seg=prop_seg,
        phase_seg1=timing.tseg1 - prop_seg,
        phase_seg2=timing.tseg2,
        sjw=timing.sjw,
        brp=timing.brp,
    )


def _stop_and_release(dev) -> None:
    """Channel off, then the libusb handle closed: WinUSB allows one handle per adapter."""
    try:
        dev.stop()
    finally:
        with contextlib.suppress(Exception):  # best effort, as PyCanTransport
            importlib.import_module("usb.util").dispose_resources(dev.gs_usb)
