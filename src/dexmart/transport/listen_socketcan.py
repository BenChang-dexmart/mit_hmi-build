"""Linux SocketCAN interface that the operator put in listen-only.

open_listener() binds first, then reads the mode from `ip -details link show`. A CAN interface must be down
to change its mode, and a bound raw socket gets ENETDOWN on its next read when the interface goes down (read
from the kernel source, not run here), so nobody takes the interface out of listen-only without ending the
capture.

Classical CAN only: the socket reads `struct can_frame` and never asks for CAN FD frames, so an interface with
FD on is refused instead of recorded with its FD frames missing.

Known limit: frames the socket's receive queue dropped are not counted (no SO_RXQ_OVFL).
"""

import re
import socket
import struct
import subprocess
import time

from ..busrecord import BusRecord
from ..listen import ListenRefused, Refusal

_FORMAT = "=IB3x8s"  # struct can_frame
_SIZE = struct.calcsize(_FORMAT)
CAN_RAW_ERR_FILTER = 2  # linux/can/raw.h; the type stubs have no socket.CAN_RAW_ERR_FILTER
BATCH = 256


def link_block(text: str, ifname: str) -> str:
    """The lines about `ifname` in `ip -details link show` output; "" when it is not listed. Without `dev`,
    `ip link show up` lists every interface that is up, so a name is never trusted to select the output."""
    for block in re.split(r"(?m)^(?=\d+: )", text):
        if re.match(rf"\d+: {re.escape(ifname)}: ", block):
            return block
    return ""


def link_ctrlmodes(text: str) -> frozenset[str] | None:
    """The controller modes in `ip -details link show` output ("LISTEN-ONLY", "LOOPBACK", ...): the words in
    `can <...> state`. Empty for a CAN interface with no mode set; None when the text has no CAN controller
    details (vcan, not a CAN interface, the command failed)."""
    m = re.search(r"\bcan (?:<([^>]*)> )?state \S+", text)
    if m is None:
        return None
    return frozenset(word for word in (m.group(1) or "").split(",") if word)


class SocketCanListener:
    def __init__(self, sock, bitrate: int, proof: str):
        self.bitrate, self.proof = bitrate, proof
        self._sock = sock
        self._closed = False
        self._down: OSError | None = None  # the socket gave it after frames of the same read()

    def read(self, timeout: float) -> list[BusRecord]:
        if self._down is not None:
            raise self._down
        records = []
        self._sock.settimeout(timeout)
        try:
            for _ in range(BATCH):
                raw, _ancillary, flags, _address = self._sock.recvmsg(_SIZE)
                self._sock.settimeout(0)
                if flags & socket.MSG_DONTROUTE:
                    continue  # written by a program on this PC: a listen-only interface never put it on the bus
                can_id, dlc, data = struct.unpack(_FORMAT, raw)
                records.append(BusRecord.from_wire(can_id, dlc, data, time.time()))
        except (TimeoutError, BlockingIOError):
            pass
        except OSError as exc:
            if not records:
                raise
            self._down = exc  # the frames go to the file first; the socket reports ENETDOWN only once
        return records

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._sock.close()
            if self._down is not None:
                raise self._down


def open_listener(channel: str, bitrate: int, *, run=subprocess.run, sock=None) -> SocketCanListener:
    if sock is None:
        if not hasattr(socket, "AF_CAN"):
            raise ListenRefused(Refusal.BACKEND, "socketcan is Linux only")
        sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
    try:
        sock.setsockopt(socket.SOL_CAN_RAW, CAN_RAW_ERR_FILTER, socket.CAN_ERR_MASK)
        sock.bind((channel,))
        try:
            shown = run(
                ["ip", "-details", "link", "show", "dev", channel], capture_output=True, text=True, timeout=1
            ).stdout
        except (OSError, subprocess.SubprocessError) as exc:
            raise ListenRefused(Refusal.LINK_UNREADABLE, f"{type(exc).__name__}: {exc}") from exc
        text = link_block(shown, channel)
        modes = link_ctrlmodes(text)
        if modes is None:
            raise ListenRefused(Refusal.LINK_UNREADABLE, f"ip -details link show dev {channel}")
        if "FD" in modes:
            raise ListenRefused(Refusal.LINK_FD, _ip_link_commands(channel, bitrate, "fd off listen-only on"))
        if "LISTEN-ONLY" not in modes:
            raise ListenRefused(
                Refusal.LINK_NOT_LISTEN_ONLY, _ip_link_commands(channel, bitrate, "listen-only on")
            )
    except BaseException:
        sock.close()
        raise
    found = re.search(r"\bbitrate (\d+)", text)
    proof = f"ip -details link show dev {channel}: can <{','.join(sorted(modes))}>"
    return SocketCanListener(sock, int(found.group(1)) if found else bitrate, proof)


def _ip_link_commands(channel: str, bitrate: int, modes: str) -> str:
    return (
        f"sudo ip link set {channel} down\n"
        f"sudo ip link set {channel} type can bitrate {bitrate} {modes}\n"
        f"sudo ip link set {channel} up"
    )
