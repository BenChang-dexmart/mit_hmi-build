"""Find the CAN channels the connect dialog can offer, so nobody has to know that SocketCAN names an interface
(can0) while gs_usb numbers the adapters in USB scan order (0, 1, ...) and a SOULDE USB2CAN is a serial port
(/dev/ttyACM0@2, COM3@1). Nothing here sends on the bus."""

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
    if backend == "soulde_serial":
        return _soulde_ports()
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


def _linux_cdc_ports(dev: str | Path) -> list[tuple[str, str]]:
    """(/dev/ttyACM*, its /dev/serial/by-id name or '')."""
    by_id = {}
    for link in sorted(Path(dev, "serial", "by-id").glob("*")):
        try:
            by_id[str(link.resolve())] = link.name
        except OSError:
            continue
    return [(str(p), by_id.get(str(p), "")) for p in sorted(Path(dev).glob("ttyACM*"))]


SOULDE_VID = 0x1483
# PID 0x1110-0x1113 (DIP switch, vendor usb_can.rules); only 0x1110 was seen on the bench
SOULDE_PIDS = range(0x1110, 0x1114)


def _soulde_channels(port: str, name: str) -> list[Channel]:
    """Three entries per adapter: '<port>@1', '<port>@2' and '<port>@1+2' (both channels, one Controller). The port
    name comes first: channel_from_text takes it."""
    return [
        Channel(f"{port}@{text}", f"{port}@{text}  {label}  {name}".rstrip())
        for text, label in (("1", "CAN1"), ("2", "CAN2"), ("1+2", "CAN1+CAN2"))
    ]


def _soulde_ports(dev: str | Path = "/dev") -> list[Channel]:
    """SOULDE / DingLAB USB2CAN adapters, each listed once per CAN channel. Nothing is opened here."""
    global _last_error
    if sys.platform == "win32":
        try:
            from serial.tools.list_ports import comports
        except ImportError as exc:
            _last_error = f"{type(exc).__name__}: {exc}"
            return []
        found = []
        for p in sorted(comports()):
            if p.vid == SOULDE_VID and p.pid in SOULDE_PIDS:
                found += _soulde_channels(p.device, p.description or "")
        return found
    return [
        ch
        for port, name in _linux_cdc_ports(dev)
        if "SOULDE" in name.upper()  # by-id name: usb-SOULDE_Studio_USB2CAN_<serial>-if00 (bench 2026-10-12)
        for ch in _soulde_channels(port, name)
    ]


def split_channel(text: str) -> tuple[str, int | None]:
    """'/dev/ttyACM0@2' -> ('/dev/ttyACM0', 2); COM3@1 -> ('COM3', 1); '/dev/ttyACM0@1+2' -> ('/dev/ttyACM0', 0),
    where 0 is the transport's BOTH. Only a trailing @1, @2 or @1+2 counts."""
    m = re.fullmatch(r"(.+)@(1\+2|[12])", text.strip())
    if not m:
        return text.strip(), None
    return m.group(1), 0 if m.group(2) == "1+2" else int(m.group(2))


def same_channel(a: str, b: str) -> bool:
    """Same adapter port and the same CAN channel (both texts must carry @1 or @2)."""
    port_a, ch_a = split_channel(a)
    port_b, ch_b = split_channel(b)
    return ch_a is not None and ch_a == ch_b and same_port(port_a, port_b)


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
