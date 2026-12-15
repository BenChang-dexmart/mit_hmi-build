"""Owns the transport and the only RX thread; routes SDO replies and MIT feedback by CAN id."""

import contextlib
import functools
import logging
import math
import queue
import threading
import time
from collections.abc import Callable
from typing import Protocol, cast

from .control import NodeGate
from .errors import (
    AmbiguousDownloadError,
    ClosedBeforeSendError,
    ConfigError,
    SafetyError,
    SdoProtocolError,
    SdoTimeoutError,
    SendTimeoutError,
    SessionClosedError,
    TransportError,
)
from .frame import Frame
from .sdo import RX_BASE, TX_BASE, Download, SdoClient, abort_request, answers
from .transport import WriteTimeoutError

log = logging.getLogger(__name__)
_RX_FAILED = object()
_CLOSED = object()
_STOP_POLL_SECONDS = 0.001
SECONDS_A_TRANSFER_WAITS_FOR_STOPS = 0.1
SDO_TIMEOUTS_A_STOP_KEEPS_OTHERS_WAITING = 2


class _StopUnderWay:
    __slots__ = ("since", "thread", "node")

    def __init__(self, node=None) -> None:
        self.node = node
        self.thread = threading.current_thread()
        self.since = time.monotonic()


class _NativeRLock(Protocol):
    def _is_owned(self) -> bool: ...


class SdoChannel:
    """The native lock covers a whole transfer. A stop advertises only while taking it.
    Even an interrupted wait leaves no locked ticket behind to block other transfers."""

    def __init__(self, session, node: int):
        self.session = session
        self.node = node
        self.gate = NodeGate(node)
        self.lock = threading.RLock()
        self.owned = cast(_NativeRLock, self.lock)._is_owned
        self._waiting: set = set()
        self.uncertain_downloads: set[bytes] = set()
        self.mux: bytes | None = None

    def run(self, action, *args):
        # An existing owner must finish its transfer before a waiting stop can proceed.
        # CPython's native RLock exposes the same ownership check used by Condition.
        if self.owned():
            return action(*args)
        if self.session.is_stopping(self.node):
            ticket = threading.Lock()
            with ticket:
                try:
                    self._waiting.add(ticket)
                    with self.lock:
                        return action(*args)
                finally:
                    self._waiting.discard(ticket)
        self.session.let_stops_go(self.node)
        while True:
            with self.lock:
                waiting = next((t for t in self._waiting.copy() if t.locked()), None)
                if waiting is None:
                    return action(*args)
            # A stop joined while we waited. Yield without holding the transfer lock.
            with waiting:
                pass


class _Pending:
    def __init__(self, request, mux):
        self.request, self.mux = request, mux
        self.replies: queue.Queue = queue.Queue()
        self.foreign = False
        self.received: tuple[float, bytes] | None = None

    def remember_download(self, data: bytes) -> None:
        # Capture only a complete matching response, bound to this request before
        # the monitor runs. Never carry it into a later exchange.
        if (
            self.request[0] >> 5 == 1
            and len(data) == 8
            and data[0] in (0x60, 0x80)
            and data[1:4] == self.request[1:4]
            and self.received is None
        ):
            self.received = time.monotonic(), data

    def wait(self, node: int, timeout: float):
        deadline = time.monotonic() + timeout
        try:
            reply = self.replies.get(timeout=timeout)
        except queue.Empty:
            # RX already had this reply while the monitor was still running.
            if self.received is None:
                if self.foreign:
                    raise SdoProtocolError(f"node {node}: only unrelated SDO replies") from None
                raise SdoTimeoutError(f"node {node}: no SDO reply in {timeout}s") from None
            reply = self.received[1]
        # A delayed waiter can also get an item queued just past its deadline.
        if self.received is not None and reply is self.received[1] and self.received[0] > deadline:
            raise SdoTimeoutError(f"node {node}: no SDO reply in {timeout}s")
        return reply


class Session:
    """One CAN link, one RX thread and one independent SDO transfer per node."""

    def __init__(self, transport, *, sdo_timeout: float = 1.0, poll: float = 0.05):
        if not (isinstance(sdo_timeout, (int, float)) and math.isfinite(sdo_timeout) and sdo_timeout > 0):
            raise ConfigError(f"sdo_timeout must be a finite number of seconds > 0, not {sdo_timeout!r}")
        self.transport = transport
        self.sdo_timeout = sdo_timeout
        self.failure: BaseException | None = None
        self.dropped = 0
        # tap("rx" | "tx", frame): every received frame (RX thread, before routing) and every sent frame (sending
        # thread, after the send). For a bus monitor; it must be quick and it cannot change the routing.
        self.tap: Callable[[str, Frame], None] | None = None
        self._poll = poll
        self._routing = threading.Lock()
        self._pending: dict[int, _Pending] = {}
        self._stops_under_way: set[_StopUnderWay] = set()
        self._channels: dict[int, SdoChannel] = {}
        self._handlers: dict[int, Callable[[Frame], None]] = {}
        self._close_lock = threading.Lock()
        self._closed = threading.Event()
        self._control_stopped = threading.Event()
        self._control_lock = threading.Lock()  # makes the stop check and the send one step
        self._thread = threading.Thread(target=self._rx_loop, name="dexmart-rx", daemon=True)
        self._thread.start()

    def channel(self, node: int) -> SdoChannel:
        with self._routing:
            if node not in self._channels:
                self._channels[node] = SdoChannel(self, node)
            return self._channels[node]

    def node_lock(self, node: int) -> threading.RLock:
        return self.channel(node).lock

    def client(self, node: int, *, gated=False, upload_retries=2) -> SdoClient:
        channel = self.channel(node)
        return SdoClient(
            functools.partial(self._exchange, gated=gated),
            node,
            channel.lock,
            send=self.sdo_send,
            upload_retries=upload_retries,
            transfer=channel.run,
        )

    def is_stopping(self, node: int) -> bool:
        me = threading.current_thread()
        return any(s.thread is me and s.node in (None, node) for s in self._stops_under_way.copy())

    @contextlib.contextmanager
    def stops_first(self, node=None):
        stop = _StopUnderWay(node)
        try:
            self._stops_under_way.add(stop)
            yield
        finally:
            self._stops_under_way.discard(stop)

    def let_stops_go(self, node=None) -> None:
        if not self._stops_under_way:
            return
        me = threading.current_thread()
        waits_until = time.monotonic() + SECONDS_A_TRANSFER_WAITS_FOR_STOPS
        while (now := time.monotonic()) < waits_until:
            stops = [s for s in self._stops_under_way.copy() if s.node in (None, node)]
            still_counts_since = now - SDO_TIMEOUTS_A_STOP_KEEPS_OTHERS_WAITING * self.sdo_timeout
            if any(stop.thread == me for stop in stops):
                return
            if not any(stop.since > still_counts_since for stop in stops):
                return
            time.sleep(_STOP_POLL_SECONDS)

    def subscribe(self, can_id: int, handler: Callable[[Frame], None]) -> None:
        """Call `handler(frame)` on the RX thread for every frame with `can_id`."""
        self._handlers[can_id] = handler

    def unsubscribe(self, can_id: int) -> None:
        self._handlers.pop(can_id, None)

    def _rx_loop(self) -> None:
        while not self._closed.is_set():
            try:
                frame = self.transport.recv(self._poll)
            except Exception as exc:  # any receive failure ends the session
                if not self._closed.is_set():
                    self.failure = exc
                    log.error("CAN receive failed: %s", exc)
                    self._wake_all(_RX_FAILED)
                return
            if frame is None:
                continue
            # Bind at reception. A monitor callback can outlive the exchange that saw this frame.
            recipient = None
            if RX_BASE < frame.can_id <= RX_BASE + 127:
                with self._routing:
                    recipient = self._pending.get(frame.can_id)
                    if recipient is not None:
                        recipient.remember_download(frame.data)
            self._tap("rx", frame)
            if recipient is not None and self._route(frame, recipient):
                continue
            if (handler := self._handlers.get(frame.can_id)) is not None:
                try:
                    handler(frame)
                except Exception:
                    log.exception("handler for CAN id 0x%X failed", frame.can_id)
            else:
                self.dropped += 1

    def _wake_all(self, reason):
        with self._routing:
            for pending in self._pending.values():
                pending.replies.put(reason)

    def _route(self, frame: Frame, pending: _Pending) -> bool:
        with self._routing:
            if self._pending.get(frame.can_id) is not pending:
                # The waiter may already have consumed this response during tap().
                return pending.received is not None
            if answers(pending.request, frame.data, pending.mux):
                pending.replies.put(frame.data)
            else:
                self.dropped += 1
                pending.foreign = True
            return True

    def _check_open(self) -> None:
        if self._closed.is_set():
            raise SessionClosedError("session is closed")
        if self.failure is not None:
            raise TransportError(f"CAN receive failed: {self.failure}")

    def _tap(self, direction: str, frame: Frame) -> None:
        if (tap := self.tap) is not None:
            try:  # a failing tap must not end the RX thread or fail a send that went out
                tap(direction, frame)
            except Exception:
                log.exception("frame tap failed on CAN id 0x%X", frame.can_id)

    def _send(self, frame: Frame) -> None:
        try:
            self.transport.send(frame)
        except OSError as exc:
            error = SendTimeoutError if isinstance(exc, WriteTimeoutError) else TransportError
            raise error(f"CAN send failed: {exc}") from exc
        self._tap("tx", frame)

    @property
    def control_stopped(self) -> bool:
        """True once stop_control() ran: control frames and gated SDO downloads are refused."""
        return self._control_stopped.is_set()

    def stop_control(self) -> None:
        """Refuse further send() calls and gated SDO downloads; send_best_effort (disable) still works until
        close().

        Returns only after any send() or gated download request already in flight has gone out.
        """
        with self._control_lock:
            self._control_stopped.set()

    def send(self, frame: Frame, *, motion: tuple[int, int | None] | None = None, group=None) -> None:
        with self._control_lock:
            self._check_open()
            if self._control_stopped.is_set():
                raise SessionClosedError("session is closing; control frames are refused")
            if motion is not None:
                node, epoch = motion
                self.channel(node).gate.submit(epoch, self._send, frame)
            elif group:
                with contextlib.ExitStack() as stack:
                    gates = [(self.channel(n).gate, group[n]) for n in sorted(group)]
                    for gate, _ in gates:
                        stack.enter_context(gate.wire)
                    for gate, expected in gates:
                        gate.check(expected)
                    self._send(frame)
            else:
                self._send(frame)

    def send_stop(self, node: int, frame: Frame) -> None:
        channel = self.channel(node)
        if frame.can_id == TX_BASE + node and frame.data and frame.data[0] >> 5 == 1:
            # sdo_send holds the transfer lock. This fallback has no waiter to
            # consume its ACK, even when the previous exchange got an abort.
            channel.uncertain_downloads.add(frame.data[1:4])
        channel.gate.submit(None, self.send_best_effort, frame)

    def send_best_effort(self, frame: Frame) -> None:
        """Send even after an RX failure (used for disable). Refused once closed."""
        if self._closed.is_set():
            raise SessionClosedError("session is closed")
        self._send(frame)

    def run_sdo_stops(self, motors):
        """Join all CAN stops. Keep reentrant callbacks on the thread that holds their locks."""
        workers, inline, results = [], [], {}

        def stop(motor):
            results[motor.node] = motor.run_stop_actions(sdo=True)

        for motor in motors:
            if (
                len(motors) < 2
                or not getattr(self.transport, "can_frames", True)
                or motor._net_io_owner == threading.get_ident()
                or self.channel(motor.node).owned()
            ):
                inline.append(motor)
                continue
            worker = threading.Thread(target=stop, args=(motor,), name=f"sdo-stop-{motor.node}")
            try:
                worker.start()
            except RuntimeError:  # no thread available: still try the stop
                inline.append(motor)
            else:
                workers.append(worker)
        for motor in inline:
            stop(motor)
        for worker in workers:
            worker.join()
        return results

    def sdo_send(self, node: int, request: bytes) -> None:
        """Abort inside the current transfer, or send an unconfirmed stop in its own slot."""
        frame = Frame(TX_BASE + node, request)
        if request[0] == 0x80:
            self.send_best_effort(frame)
        else:
            self.channel(node).run(self.send_stop, node, frame)

    def unconfirmed_downloads(self, node: int) -> tuple[tuple[int, int], ...]:
        """Snapshot the ambiguous (index, subindex) pairs after the current transfer."""
        channel = self.channel(node)
        keys = channel.run(channel.uncertain_downloads.copy)
        return tuple(sorted((int.from_bytes(key[:2], "little"), key[2]) for key in keys if len(key) == 3))

    def sdo_read_once(self, node: int, request: bytes) -> bytes:
        """Mini-Master asks for the first frame only. End any segmented upload before releasing the node."""

        def read():
            reply = self._exchange(node, request)
            if len(reply) == 8 and reply[0] & 0xE0 == 0x40 and not reply[0] & 0x02:
                index = int.from_bytes(request[1:3], "little")
                self.sdo_send(node, abort_request(index, request[3], 0x08000000))
            return reply

        return self.channel(node).run(read)

    def sdo_exchange(self, node: int, request: bytes, *, gated: bool = False) -> bytes:
        return self.channel(node).run(self._exchange, node, request, gated)

    def _exchange(self, node: int, request: bytes | Download, gated: bool = False) -> bytes:
        epoch = None
        if isinstance(request, Download):
            epoch = request.epoch
            request = request.encode()
        channel = self.channel(node)
        if request and request[0] == 0x40:
            channel.mux = request[1:4]
        if request[0] >> 5 != 1:
            return self._await_reply(node, request, gated, epoch, channel)
        # A download ACK echoes only the object, never the value or a sequence number.
        # Still transmit stops. After an unresolved send, even a valid ACK is ambiguous.
        mux = request[1:4]
        ambiguous = mux in channel.uncertain_downloads
        if ambiguous and gated and not self.is_stopping(node):
            raise SafetyError(f"node {node}: previous SDO download result unknown for {mux.hex()}; not sent")
        reply = self._await_reply(node, request, gated, epoch, channel)
        if ambiguous:
            raise AmbiguousDownloadError(
                f"node {node}: ambiguous SDO download reply for {mux.hex()}, result unknown"
            )
        if len(reply) == 8 and reply[0] in (0x60, 0x80) and reply[1:4] == mux:
            channel.uncertain_downloads.discard(mux)
        return reply

    def _await_reply(self, node, request, gated, epoch, channel):
        pending = _Pending(request, channel.mux)
        key = RX_BASE + node
        try:
            self._send_request(Frame(TX_BASE + node, request), key, pending, gated, epoch)
            reply = pending.wait(node, self.sdo_timeout)
        finally:
            with self._routing:
                if self._pending.get(key) is pending:
                    del self._pending[key]
                    if request[0] >> 5 == 1:  # installed only after the gate accepted submission
                        channel.uncertain_downloads.add(request[1:4])
        if reply is _RX_FAILED:
            raise TransportError(f"CAN receive failed: {self.failure}")
        if reply is _CLOSED:
            raise SessionClosedError("session closed while waiting for an SDO reply")
        return reply

    def _send_request(self, frame: Frame, key: int, pending: _Pending, gated: bool, epoch: int | None):
        def submit(outgoing: Frame) -> None:
            # Publish only after all submission locks and epoch checks. Never hold
            # the routing lock over transport I/O (the RX thread needs it).
            with self._routing:
                self._check_open()
                if key in self._pending:
                    raise SdoProtocolError("nested SDO exchange on the same node")
                self._pending[key] = pending
            self._send(outgoing)

        with self._control_lock if gated else contextlib.nullcontext():
            if gated and self._control_stopped.is_set():
                raise ClosedBeforeSendError("session is closing; SDO writes are refused")
            node = key - RX_BASE
            if epoch is not None or (frame.data[0] >> 5 == 1 and self.is_stopping(node)):
                self.channel(node).gate.submit(epoch, submit, frame)
            else:
                submit(frame)

    def close(self) -> None:
        """Idempotent. A second caller waits until the first has closed the transport."""
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self._wake_all(_CLOSED)
            self._thread.join(timeout=1.0)
            try:
                self.transport.close()
            except Exception:  # never mask the caller's own exception in a with-block or finally
                log.exception("closing the CAN transport failed")
