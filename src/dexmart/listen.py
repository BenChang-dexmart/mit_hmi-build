"""Record a bus without taking part in it.

    capture = Capture(ListenSpec("socketcan", "can0", 1_000_000), directory)
    capture.open()     # blocks; raises ListenRefused / OSError, and then nothing was started
    capture.drain()    # the frames since the last drain (for a screen), totals, whether it ended
    capture.close()    # any thread, any number of times

Nothing here can send. This module and the sources it opens (`transport/listen_*.py`) import neither Session,
Controller, Motor nor a normal transport, and a source has `read` and `close` only;
tests/test_architecture.py (`listener_findings`) fails when that changes. A Capture is never used beside a
Session on the same adapter.

One thread per Capture, `dexmart-listen`, started by open(). It alone opens, reads and closes the source and
the files.

`<file>.meta.json` appears once the file is on the disk and the adapter is closed, and its `stop_reason` is
"closed" or the first error. A file with no meta file beside it is still being recorded or was cut short.
"""

import collections
import contextlib
import json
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

SCREEN_MAX = 2000  # records kept for drain(); the file has every one
READ_TIMEOUT = 0.05  # s; bounds how long close() waits for the thread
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


@dataclass(frozen=True)
class ListenSpec:
    backend: str  # "gs_usb" | "socketcan" | "mock"
    channel: str  # gs_usb: index in USB-position order ("0"); socketcan: "can0"
    bitrate: int  # gs_usb: set on the adapter. socketcan: not applied (the interface has its own)


class ListenSource(Protocol):
    """An adapter opened so that it cannot transmit. Used by the capture thread only."""

    bitrate: int  # what the adapter runs at
    proof: str  # how listen-only was established, for the capture's meta file

    def read(self, timeout: float) -> Sequence[BusRecord]:
        """Records that arrived, oldest first; empty after `timeout`. OSError when the adapter is gone or the
        link went down; ListenViolation when the adapter shows it transmitted."""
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
    if spec.backend == "mock":
        from .transport import listen_mock

        return listen_mock.open_listener(spec.bitrate)
    raise ListenRefused(Refusal.BACKEND, spec.backend)


@dataclass(frozen=True)
class Drained:
    records: Sequence[BusRecord]  # at most SCREEN_MAX, oldest first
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
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", self.log_channel)
        self.file = directory / f"listen-{time.strftime('%Y%m%d-%H%M%S')}-{safe}.log"
        self.total = self.size = self.lost = 0
        self.bitrate = spec.bitrate  # what the adapter runs at, once open() has returned
        self.failure: BaseException | None = None  # why it ended on its own, once open() had returned
        self._refused: BaseException | None = None
        self._ring: collections.deque[tuple[int, BusRecord]] = collections.deque(maxlen=SCREEN_MAX)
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
            if self._ready.is_set():
                self.failure = self.failure or exc
            else:
                self._refused = exc
        finally:
            self._ready.set()
            self._ended.set()

    def _session(self) -> None:
        if self._stop.is_set():
            raise ListenRefused(Refusal.CLOSED)
        file = self._create()
        source = None
        try:
            source = _open_source(self.spec)
            if self._stop.is_set():
                raise ListenRefused(Refusal.CLOSED)
            started = time.time()
            self.bitrate = source.bitrate
        except BaseException:
            try:
                _release(source, file)
            finally:
                self.file.unlink(missing_ok=True)
            raise
        self._ready.set()
        try:
            self._record(source, file)
        except BaseException as exc:
            self.failure = exc
        stopped = time.time()
        # The file before the adapter: its close can outlast the wait of a quit. The first failure is the
        # stop reason, and the steps after it still run.
        for finish in (lambda: _save(file), source.close):
            try:
                finish()
            except BaseException as exc:
                self.failure = self.failure or exc
        self._write_sidecar(source, started, stopped)

    def _create(self):
        directory = self.file.parent
        try:
            directory.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(directory).free
            if free < MIN_FREE:
                raise ListenRefused(Refusal.DISK, f"{free // (1024 * 1024)} MiB free in {directory}")
            stem = self.file.stem
            for n in range(1, 100):
                self.file = directory / (f"{stem}.log" if n == 1 else f"{stem}-{n}.log")
                if self.file.with_suffix(".meta.json").exists():
                    continue  # a sidecar without its file: it must not come to stand for this recording
                try:
                    return open(self.file, "x", encoding="ascii", newline="\n")
                except FileExistsError:
                    continue
            raise FileExistsError(str(self.file))
        except OSError as exc:
            raise ListenRefused(Refusal.DISK, str(exc)) from exc

    def _record(self, source: ListenSource, file) -> None:
        flushed = time.monotonic()
        dirty = False
        while not self._stop.is_set():
            records = source.read(READ_TIMEOUT)
            if records:
                text = "".join(record.log_line(self.log_channel) + "\n" for record in records)
                file.write(text)
                dirty = True
                self._ring.extend(enumerate(records, self.total))
                self.lost += sum(record.lost for record in records)
                self.size += len(text)
                self.total += len(records)
            if dirty and time.monotonic() - flushed >= FLUSH_EVERY:
                file.flush()
                flushed, dirty = time.monotonic(), False

    def _write_sidecar(self, source: ListenSource, started: float, stopped: float) -> None:
        """How the recording ended, and the only statement that it did: written last, whole or not at all."""
        failure = self.failure
        meta = {
            "file": self.file.name,
            "backend": self.spec.backend,
            "channel": self.spec.channel,
            "bitrate": source.bitrate,
            "listen_only_proof": source.proof,
            "started": started,
            "stopped": stopped,
            "stop_reason": "closed" if failure is None else f"{type(failure).__name__}: {failure}",
            "frames": self.total,
            "lost": self.lost,
            "bytes": self.size,
        }
        sidecar = self.file.with_suffix(".meta.json")
        unfinished = sidecar.with_name(sidecar.name + ".tmp")
        try:
            with open(unfinished, "w", encoding="utf-8") as file:
                file.write(json.dumps(meta, indent=1) + "\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(unfinished, sidecar)
        except BaseException:
            with contextlib.suppress(OSError):
                unfinished.unlink()
            raise


def _save(file) -> None:
    try:
        file.flush()
        os.fsync(file.fileno())
    finally:
        file.close()


def _release(source: ListenSource | None, file) -> None:
    """After an open that failed: nothing was written to the file, and the caller deletes it."""
    try:
        if source is not None:
            source.close()
    finally:
        file.close()
