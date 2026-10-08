"""Find the CAN channels the connect dialog can offer, so nobody has to know that SocketCAN names an interface
(can0) while gs_usb numbers the adapters in USB scan order (0, 1, ...) and a DaMiao USB2CAN is a serial port
(/dev/ttyACM0, COM3). Nothing here sends on the bus."""

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

ARPHRD_CAN = "280"  # /sys/class/net/<if>/type of a CAN interface
_last_error = ""


@dataclass(frozen=True)
class Channel:
    channel: str  # what the transport takes: "can0" or "0"
    label: str  # what the dialog shows
    up: bool = True


def last_error() -> str:
    """Why the last gs_usb scan found nothing (empty when it ran)."""
    return _last_error


def _gs_usb_devices() -> list[str]:
    """Adapter descriptions in the order python-can numbers them (gs_usb GsUsb.scan)."""
    from gs_usb.gs_usb import GsUsb

    return [str(dev) for dev in GsUsb.scan()]


def channels(backend: str, sys_net: str | Path = "/sys/class/net") -> list[Channel]:
    global _last_error
    _last_error = ""
    if backend == "mock":
        return [Channel("0", "mock")]
    if backend == "socketcan":
        found = []
        for path in sorted(Path(sys_net).glob("*")) if Path(sys_net).is_dir() else []:
            try:
                if (path / "type").read_text().strip() != ARPHRD_CAN:
                    continue
                state = (path / "operstate").read_text().strip()
            except OSError:
                continue
            up = state in ("up", "unknown")  # vcan reports "unknown" while up
            found.append(Channel(path.name, f"{path.name}  ({'UP' if up else 'DOWN'})", up))
        return found
    if backend == "dm_serial":
        return _serial_ports()
    # Linux: opening a gs_usb adapter through python-can detaches its kernel driver, so can0/can1 would vanish
    if sys.platform != "win32":
        _last_error = "gs_usb detection runs on Windows only; on Linux use socketcan (can0, can1, ...)"
        return []
    try:
        names = _gs_usb_devices()
    except Exception as exc:  # no gs_usb / pyusb / libusb, or no permission: say why, offer nothing
        _last_error = f"{type(exc).__name__}: {exc}"
        return []
    return [Channel(str(i), f"{i}  {name or 'gs_usb'}") for i, name in enumerate(names)]


def _serial_ports(dev: str | Path = "/dev") -> list[Channel]:
    """USB serial ports (USB2CAN V2.0 VID:PID is UNKNOWN, so every CDC port is offered; none is opened here)."""
    global _last_error
    if sys.platform == "win32":
        try:
            from serial.tools.list_ports import comports
        except ImportError as exc:
            _last_error = f"{type(exc).__name__}: {exc}"
            return []
        return [Channel(p.device, f"{p.device}  {p.description}") for p in sorted(comports())]
    by_id = {}
    for link in sorted(Path(dev, "serial", "by-id").glob("*")):
        try:
            by_id[str(link.resolve())] = link.name
        except OSError:
            continue
    ports = sorted(str(p) for p in Path(dev).glob("ttyACM*"))
    return [Channel(p, f"{p}  {by_id.get(p, '')}".rstrip()) for p in ports]


def is_serial_port(text: str) -> bool:
    return text.startswith("/dev/") or bool(re.fullmatch(r"(?i)com\d+", text))


def same_port(a: str, b: str) -> bool:
    """/dev/serial/by-id/... and the /dev/ttyACM* it points to are one port; COM names ignore case."""
    if a.startswith("/") and b.startswith("/"):
        return os.path.realpath(a) == os.path.realpath(b)
    return a.upper() == b.upper()


def normalize_channel(backend: str, text: str) -> str:
    """Accept either spelling: gs_usb 'can0' -> '0', SocketCAN '0' -> 'can0'."""
    text = text.strip()
    if backend == "gs_usb":
        m = re.fullmatch(r"(?i)can\s*(\d+)", text)
        return m.group(1) if m else text
    if backend == "socketcan" and text.isdigit():
        return f"can{text}"
    return text


def down_hint(channel: str, bitrate: int) -> str:
    return f"sudo ip link set {channel} type can bitrate {bitrate} && sudo ip link set {channel} up"
