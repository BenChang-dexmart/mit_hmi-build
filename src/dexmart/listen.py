"""Record a bus without taking part in it.

    capture = Capture(ListenSpec("socketcan", "can0", 1_000_000), directory)
    capture = Capture(ListenSpec("uart", "/dev/ttyUSB0", 115_200), directory)  # a Modbus RTU line
    capture.open()     # blocks; raises ListenRefused / OSError, and then nothing was started
    capture.drain()    # the frames since the last drain (for a screen), totals, whether it ended
    capture.close()    # any thread, any number of times

Nothing here can send. This module and the sources it opens (`transport/listen_*.py`) import neither Session,
Controller, Motor nor a normal transport, and a source has `read`, `held` and `close` and nothing that
writes to its link; tests/test_architecture.py (`listener_findings`) fails when that changes. A Capture is
never used beside a Session on the same adapter.

The file has one line per record: a candump line for a CAN frame (busrecord.py), `(time) port RTU|RAW bytes`
for a serial line (serialrecord.py).

One thread per Capture, `dexmart-listen`, started by open(). It alone opens, reads and closes the source and
the file.
"""

import collections
import errno
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

from .busrecord import BusRecord
from .serialrecord import SerialRecord

Record = BusRecord | SerialRecord
log = logging.getLogger(__name__)

SCREEN_MAX = 2000  # records kept for drain(); the file has every one
# s; bounds how long close() waits for the thread. A serial line silent this long ends an unfinished frame.
READ_TIMEOUT = 0.05
FLUSH_EVERY = 0.05  # s between flushes of the file while frames arrive
MIN_FREE = 64 * 1024 * 1024  # bytes free in the directory below which open() refuses
OPEN_TIMEOUT = 10.0  # s open() waits for the adapter


class Refusal(Enum):
    BACKEND = "this link type cannot listen"
    PLATFORM = "gs_usb through libusb is Windows only; on Linux use socketcan"
    NO_ADAPTER = "the adapter was not found"
    NO_LISTEN_ONLY = "the adapter does not offer listen-only"
    LINK_NOT_LISTEN_ONLY = "the CAN interface is not in listen-only mode"
    LINK_UNREADABLE = "the mode of the CAN interface cannot be read"
    LINK_FD = "the CAN interface has CAN FD on; only classical CAN is recorded"
    BITRATE = "the adapter cannot run this bitrate"
    DISK = "the capture file cannot be written"
    CLOSED = "closed before it opened"


class ListenRefused(Exception):
    """Listening did not start; nothing was started on the adapter."""

    def __init__(self, reason: Refusal, detail: str = ""):
        super().__init__(f"{reason.value}{': ' + detail if detail else ''}")
        self.reason, self.detail = reason, detail


class ListenViolation(Exception):
    """The adapter reported a frame it transmitted itself. The capture ends at once."""


class CaptureFileError(OSError):
    pass


class Ended(Enum):
    CLOSED = "closed"
    LINK_DOWN = "link down"
    READ_ERROR = "read error"
    WRITE_ERROR = "write error"


def ended_by(failure: BaseException | None) -> Ended:
    if failure is None:
        return Ended.CLOSED
    if isinstance(failure, CaptureFileError):
        return Ended.WRITE_ERROR
    if isinstance(failure, OSError) and failure.errno == errno.ENETDOWN:
        return Ended.LINK_DOWN
    return Ended.READ_ERROR


@dataclass(frozen=True)
class ListenSpec:
    backend: str  # "gs_usb" | "socketcan" | "uart" | "mock" | "mock-uart"
    channel: str  # gs_usb: index in USB-position order ("0"); socketcan: "can0"; uart: "COM3", "/dev/ttyUSB0"
    bitrate: int  # gs_usb: set on the adapter. socketcan: not applied (the interface has its own). uart: baud
    line: tuple[int, str, int] = (8, "N", 1)  # uart: data bits, parity (N, E, O), stop bits


class ListenSource(Protocol):
    """An adapter opened so that it cannot transmit; a serial port, which has no such mode, opened by code
    that never writes to it. Used by the capture thread only."""

    bitrate: int  # what the adapter runs at
    listen_only_proof: str

    def read(self, timeout: float) -> Sequence[Record]:
        """Records that arrived, oldest first; empty after `timeout`. OSError when the adapter is gone or the
        link went down; ListenViolation when the adapter shows it transmitted."""
        ...

    def held(self) -> Sequence[Record]:
        """What it read and has not given out: a serial source's bytes of an unfinished frame. Asked once,
        after the last read(), also when that read raised."""
        ...

    def close(self) -> None:
        """Release the adapter. Raises an error the source still holds (one that came after the frames of the
        last read): no read will give it any more."""
        ...


def _open_source(spec: ListenSpec) -> ListenSource:
    if spec.backend == "gs_usb":
        from .transport import listen_gsusb

        if not spec.channel.isdigit():
            raise ListenRefused(Refusal.NO_ADAPTER, spec.channel)
        return listen_gsusb.open_listener(int(spec.channel), spec.bitrate)
    if spec.backend == "socketcan":
        from .transport import listen_socketcan

        return listen_socketcan.open_listener(spec.channel, spec.bitrate)
    if spec.backend == "uart":
        from .transport import listen_uart

        return listen_uart.open_listener(spec.channel, spec.bitrate, spec.line)
    if spec.backend == "mock":
        from .transport import listen_mock

        return listen_mock.open_listener(spec.bitrate)
    if spec.backend == "mock-uart":
        from .transport import listen_mock

        return listen_mock.open_line(spec.bitrate)
    raise ListenRefused(Refusal.BACKEND, spec.backend)


@dataclass(frozen=True)
class Drained:
    records: Sequence[Record]  # at most SCREEN_MAX, oldest first
    skipped: int  # recorded since the last drain but not in `records` (they are in the file)
    total: int  # records written to the file so far
    size: int  # bytes written to the file so far
    ended: bool  # the thread is done: the adapter and the file are released
    failure: BaseException | None  # why it ended on its own (adapter unplugged, link down, disk full)


class Capture:
    """One listening session: one source, one file, one thread. One-shot: a new session is a new Capture."""

    def __init__(self, spec: ListenSpec, directory: Path):
        self.spec = spec
        self.log_channel = f"can{spec.channel}" if spec.channel.isdigit() else spec.channel
        self.file: Path | None = None
        self.total = self.size = self.lost = 0
        self.bitrate = spec.bitrate  # what the adapter runs at, once open() has returned
        self.failure: BaseException | None = None  # why it ended on its own, once open() had returned
        self._directory = directory
        self._refused: BaseException | None = None
        self._ring: collections.deque[tuple[int, Record]] = collections.deque(maxlen=SCREEN_MAX)
        self._drained = 0
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._ended = threading.Event()
        self._thread = threading.Thread(target=self._run, name="dexmart-listen", daemon=True)

    def open(self) -> None:
        """Start the thread and wait until the file exists and the source is open in listen-only. Called once,
        from any thread but the capture thread. When it raises, nothing is recorded; after a TimeoutError the
        thread may still be inside the adapter's open and releases it when that returns (`drain().ended`)."""
        if self._stop.is_set():
            raise ListenRefused(Refusal.CLOSED)
        self._thread.start()
        if not self._ready.wait(OPEN_TIMEOUT):
            self._stop.set()
            raise TimeoutError(f"the adapter did not open within {OPEN_TIMEOUT:g} s")
        if self._refused is not None:
            raise self._refused

    def drain(self) -> Drained:
        """For the screen, from one consumer thread."""
        ended = self._ended.is_set()
        taken = [self._ring.popleft() for _ in range(len(self._ring))]
        skipped = 0
        if taken:
            after = taken[-1][0] + 1
            skipped, self._drained = after - self._drained - len(taken), after
        return Drained(
            tuple(r for _n, r in taken),
            skipped,
            self.total,
            self.size,
            ended,
            self.failure if ended else None,
        )

    def close(self, timeout: float = 2.0) -> bool:
        """Ask the thread to stop and wait for it. True when the adapter and the file are released (also when
        open() never ran); False when the thread is still in a read or an open: poll drain().ended."""
        self._stop.set()
        if self._thread.ident is None:
            self._ended.set()
            return True
        if self._thread is not threading.current_thread():
            self._thread.join(timeout)
        return not self._thread.is_alive()

    def _run(self) -> None:
        try:
            self._session()
        except BaseException as exc:
            self._refused = exc
        finally:
            self._ready.set()
            self._ended.set()

    def _session(self) -> None:
        if self._stop.is_set():
            raise ListenRefused(Refusal.CLOSED)
        path, file = self._create()
        source = None
        try:
            source = _open_source(self.spec)
            if self._stop.is_set():
                raise ListenRefused(Refusal.CLOSED)
        except BaseException:
            try:
                _release(source, file)
            finally:
                path.unlink(missing_ok=True)
            raise
        log.info("listen-only on %s: %s", self.log_channel, source.listen_only_proof)
        self.bitrate, self.file = source.bitrate, path
        self._ready.set()
        try:
            self._record(source, file)
        except BaseException as exc:
            self.failure = exc

        def held_records() -> None:
            try:
                self._put(source.held(), file)
            except OSError as exc:
                raise CaptureFileError(*exc.args) from exc

        held_then_log_then_adapter = (held_records, lambda: _save(file), source.close)
        for finish in held_then_log_then_adapter:
            try:
                finish()
            except BaseException as exc:
                self.failure = self.failure or exc

    def _create(self):
        directory = self._directory
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", self.log_channel)
        stem = f"listen-{time.strftime('%Y%m%d-%H%M%S')}-{safe}"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(directory).free
            if free < MIN_FREE:
                raise ListenRefused(Refusal.DISK, f"{free // (1024 * 1024)} MiB free in {directory}")
            for n in range(1, 100):
                path = directory / (f"{stem}.log" if n == 1 else f"{stem}-{n}.log")
                try:
                    return path, open(path, "x", encoding="ascii", newline="\n")
                except FileExistsError:
                    continue
            raise FileExistsError(str(directory / f"{stem}.log"))
        except OSError as exc:
            raise ListenRefused(Refusal.DISK, str(exc)) from exc

    def _record(self, source: ListenSource, file) -> None:
        flushed = time.monotonic()
        dirty = False
        while not self._stop.is_set():
            records = source.read(READ_TIMEOUT)
            try:
                if records:
                    self._put(records, file)
                    dirty = True
                if dirty and time.monotonic() - flushed >= FLUSH_EVERY:
                    file.flush()
                    flushed, dirty = time.monotonic(), False
            except OSError as exc:
                raise CaptureFileError(*exc.args) from exc

    def _put(self, records: Sequence[Record], file) -> None:
        text = "".join(record.log_line(self.log_channel) + "\n" for record in records)
        file.write(text)
        self._ring.extend(enumerate(records, self.total))
        self.lost += sum(record.lost for record in records)
        self.size += len(text)
        self.total += len(records)


def _save(file) -> None:
    try:
        try:
            file.flush()
            os.fsync(file.fileno())
        finally:
            file.close()
    except OSError as exc:
        raise CaptureFileError(*exc.args) from exc


def _release(source: ListenSource | None, file) -> None:
    """After an open that failed: nothing was written to the file, and the caller deletes it."""
    try:
        if source is not None:
            source.close()
    finally:
        file.close()
