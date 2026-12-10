"""A bus to listen to without hardware: tests and `--backend mock`.

It is a customer's bus, not our drive: frames come from `inject`, never as an answer to something sent (there
is nothing to send to). Kept apart from transport/mock.py, whose MockTransport has `send`.
"""

import queue
import time
from dataclasses import dataclass, field

from ..busrecord import BusRecord
from ..listen import ListenRefused, Refusal

BATCH = 256


@dataclass
class MockBus:
    listen_only: bool = True  # False: the adapter does not offer listen-only
    unplugged: bool = False
    opened: int = 0
    closed: int = 0
    _rx: queue.Queue = field(default_factory=queue.Queue)

    def inject(
        self, raw_id: int, data: bytes = b"", *, dlc: int | None = None, t: float | None = None
    ) -> None:
        """A frame another node sent. raw_id carries the EFF/RTR/ERR bits, as on the wire."""
        self._rx.put(
            BusRecord.from_wire(
                raw_id, len(data) if dlc is None else dlc, data, time.time() if t is None else t
            )
        )

    def unplug(self) -> None:
        self.unplugged = True


BUS = MockBus()


class MockListener:
    def __init__(self, bus: MockBus, bitrate: int):
        self.bitrate = bitrate
        self.proof = "mock bus"
        self._bus = bus
        self._closed = False

    def read(self, timeout: float) -> list[BusRecord]:
        if self._bus.unplugged:
            raise OSError("mock adapter unplugged")
        records: list[BusRecord] = []
        try:
            records.append(self._bus._rx.get(timeout=timeout))
            while len(records) < BATCH:
                records.append(self._bus._rx.get_nowait())
        except queue.Empty:
            pass
        return records

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._bus.closed += 1


def open_listener(bitrate: int) -> MockListener:
    bus = BUS
    if not bus.listen_only:
        raise ListenRefused(Refusal.NO_LISTEN_ONLY, "mock")
    bus.opened += 1
    return MockListener(bus, bitrate)
