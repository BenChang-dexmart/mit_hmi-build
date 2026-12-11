import queue
import time
from dataclasses import dataclass, field

from ..busrecord import BusRecord
from ..listen import ListenRefused, Refusal
from .listen_uart import UartListener

BATCH = 256


@dataclass
class MockBus:
    offers_listen_only: bool = True
    unplugged: bool = False
    opened: int = 0
    closed: int = 0
    _rx: queue.Queue = field(default_factory=queue.Queue)

    def inject(
        self, raw_id: int, data: bytes = b"", *, dlc: int | None = None, t: float | None = None
    ) -> None:
        dlc = len(data) if dlc is None else dlc
        t = time.time() if t is None else t
        self._rx.put(BusRecord.from_wire(raw_id, dlc, data, t))

    def unplug(self) -> None:
        self.unplugged = True


BUS = MockBus()


class MockListener:
    def __init__(self, bus: MockBus, bitrate: int):
        self.bitrate = bitrate
        self.listen_only_proof = "mock bus"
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

    def held(self) -> tuple[()]:
        return ()

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._bus.closed += 1


def open_listener(bitrate: int) -> MockListener:
    if not BUS.offers_listen_only:
        raise ListenRefused(Refusal.NO_LISTEN_ONLY, "mock")
    BUS.opened += 1
    return MockListener(BUS, bitrate)


@dataclass
class MockLine:
    """A serial line for the UART listener. One inject() is one read of the port: the port gives it whole,
    whatever size was asked, so a test decides where the reads cut the bytes."""

    unplugged: bool = False
    opened: int = 0
    closed: int = 0
    _rx: queue.Queue = field(default_factory=queue.Queue)

    def inject(self, data: bytes) -> None:
        self._rx.put(bytes(data))

    def unplug(self) -> None:
        self.unplugged = True


LINE = MockLine()


class MockPort:
    in_waiting = 0
    timeout = 0.0

    def __init__(self, line: MockLine):
        self._line = line
        self._closed = False

    def read(self, _size: int) -> bytes:
        if self._line.unplugged:
            raise OSError("mock adapter unplugged")
        try:
            return self._line._rx.get(timeout=self.timeout)
        except queue.Empty:
            return b""

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._line.closed += 1


def open_line(baud: int) -> UartListener:
    LINE.opened += 1
    return UartListener(MockPort(LINE), baud, "mock line")
