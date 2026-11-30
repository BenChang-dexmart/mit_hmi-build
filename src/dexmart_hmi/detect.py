"""Find the CAN channels the connect dialog can offer, so nobody has to know that SocketCAN names an interface
(can0) while gs_usb numbers the adapters in USB scan order (0, 1, ...). Nothing here sends on the bus."""

import re
import subprocess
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


@dataclass(frozen=True)
class GsUsbAdapter:
    name: str  # product string and pyusb repr, "" when unreadable
    serial: str  # USB serial number, "" when absent or unreadable
    port: str  # USB bus and port path, "1-4.2"


def _usb_port(dev) -> str:
    if dev.port_numbers:
        return f"{dev.bus}-{'.'.join(map(str, dev.port_numbers))}"
    return f"{dev.bus} addr {dev.address}"  # some libusb backends report no port path


def _gs_usb_devices() -> list[GsUsbAdapter]:
    """The adapters in the order python-can numbers them (gs_usb GsUsb.scan)."""
    import usb.util
    from gs_usb.gs_usb import GsUsb

    found = []
    for dev in GsUsb.scan():
        try:
            name = str(dev)  # reads the product string, which opens a libusb handle
            try:
                serial = dev.serial_number or ""
            except Exception:  # no langid, or WinUSB refuses the string descriptor: the port tells them apart
                serial = ""
            found.append(GsUsbAdapter(name, serial, _usb_port(dev.gs_usb)))
        finally:
            # pyusb never closes a handle on its own, and WinUSB allows one: a leftover handle makes the
            # next can.Bus fail with "[Errno 13] Access denied"
            usb.util.dispose_resources(dev.gs_usb)
    return found


def _gs_usb_label(index: int, adapter: GsUsbAdapter, serials: list[str]) -> str:
    """Two adapters of one product differ only here, so it comes right after the index: the combobox cuts the end."""
    mark = (
        f"SN {adapter.serial}"
        if adapter.serial and serials.count(adapter.serial) == 1
        else f"USB {adapter.port}"
    )
    return f"{index}  {mark}  {adapter.name or 'gs_usb'}"


def _no_uart_hardware(device: str, sys_tty: str | Path) -> bool:
    """Linux lists every 8250 slot as /dev/ttyS*; a slot with no chip has type 0 (PORT_UNKNOWN) in sysfs and
    fails to open (32 such on the bench PC, 2026-11-18). Other names and unreadable files count as hardware."""
    name = Path(device).name
    if not name.startswith("ttyS"):
        return False
    try:
        return (Path(sys_tty) / name / "type").read_text().strip() == "0"
    except OSError:
        return False


def channels(
    backend: str,
    sys_net: str | Path = "/sys/class/net",
    by_id_dir: str | Path = "/dev/serial/by-id",
    sys_tty: str | Path = "/sys/class/tty",
) -> list[Channel]:
    global _last_error
    _last_error = ""
    if backend == "mock":
        return [Channel("0", "mock")]
    if backend == "mock-uart":
        return [Channel("mock", "mock")]
    if backend == "uart":
        try:
            from serial.tools import list_ports
        except ImportError:
            _last_error = "pyserial is not installed"
            return []
        # Linux renames a replugged adapter (ttyACM0 -> ttyACM1 while the old one is still open; bench
        # 2026-11-16): offer the /dev/serial/by-id name, which stays the same, so the saved setting still works.
        by_id = {str(link.resolve()): str(link) for link in sorted(Path(by_id_dir).glob("*"))}
        return [
            Channel(
                by_id.get(p.device, p.device),
                f"{by_id.get(p.device, p.device)}  ({p.device}  {p.description})",
            )
            for p in sorted(list_ports.comports())
            if not _no_uart_hardware(p.device, sys_tty)
        ]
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
    # Linux: opening a gs_usb adapter through python-can detaches its kernel driver, so can0/can1 would vanish
    if sys.platform != "win32":
        _last_error = "gs_usb detection runs on Windows only; on Linux use socketcan (can0, can1, ...)"
        return []
    try:
        adapters = _gs_usb_devices()
    except Exception as exc:  # no gs_usb / pyusb / libusb, or no permission: say why, offer nothing
        _last_error = f"{type(exc).__name__}: {exc}"
        return []
    serials = [a.serial for a in adapters]
    return [Channel(str(i), _gs_usb_label(i, a, serials)) for i, a in enumerate(adapters)]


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


def can_state(channel: str, run=subprocess.run) -> str:
    """The SocketCAN controller state of an interface as `ip -details link show` prints it (ERROR-ACTIVE,
    ERROR-WARNING, ERROR-PASSIVE, BUS-OFF, STOPPED), "" when it cannot be read. Reading needs no root."""
    try:
        out = run(
            ["ip", "-details", "link", "show", channel], capture_output=True, text=True, timeout=1
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"\bcan (?:<[^>]*> )?state (\S+)", out)
    return m.group(1) if m else ""


def can_bitrate(channel: str, run=subprocess.run) -> int | None:
    """The bitrate SocketCAN set on an interface (`ip -details link show`), None when it cannot be read."""
    try:
        out = run(
            ["ip", "-details", "link", "show", channel], capture_output=True, text=True, timeout=1
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"\bbitrate (\d+)", out)
    return int(m.group(1)) if m else None


def restart_hint(channel: str) -> str:
    return f"sudo ip link set {channel} down && sudo ip link set {channel} up"
