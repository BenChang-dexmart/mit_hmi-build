"""Linux SocketCAN transport using only the standard library (socket.AF_CAN)."""

import socket
import struct

from ..frame import Frame

_FORMAT = "=IB3x8s"  # struct can_frame
_SIZE = struct.calcsize(_FORMAT)
_IGNORED = socket.CAN_EFF_FLAG | socket.CAN_RTR_FLAG | socket.CAN_ERR_FLAG


class SocketCanTransport:
    """Raw CAN socket bound to `channel`. The interface must already be up; bitrate is never changed."""

    def __init__(self, channel: str = "can0"):
        self._sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        try:
            self._sock.bind((channel,))
        except OSError:
            self._sock.close()
            raise

    def send(self, frame: Frame) -> None:
        self._sock.send(struct.pack(_FORMAT, frame.can_id, len(frame.data), frame.data))

    def recv(self, timeout: float) -> Frame | None:
        self._sock.settimeout(timeout)
        try:
            raw = self._sock.recv(_SIZE)
        except TimeoutError:
            return None
        can_id, dlc, data = struct.unpack(_FORMAT, raw)
        if can_id & _IGNORED or dlc > 8:
            return None  # this SDK uses classic 11-bit data frames only
        return Frame(can_id, data[:dlc])

    def close(self) -> None:
        self._sock.close()
