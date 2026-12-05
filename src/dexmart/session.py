"""Owns the transport and the only RX thread; routes SDO replies and MIT feedback by CAN id."""

import contextlib
import logging
import math
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

from .errors import (
    ClosedBeforeSendError,
    ConfigError,
    SdoTimeoutError,
    SendTimeoutError,
    SessionClosedError,
    TransportError,
)
from .frame import Frame
from .sdo import RX_BASE, TX_BASE, answers, same_object
from .transport import WriteTimeoutError

log = logging.getLogger(__name__)
_RX_FAILED = object()
_CLOSED = object()

# How long a stop waits for its turn on the SDO channel before it is sent ahead of the exchange in flight.
# Longer than every one of the 1.8 million SDO exchanges in bench_evidence/*candump*.log took (median 0.5 ms,
# EEP writes 21 ms, a 300Ah command 45 ms, the slowest read 74 ms): an exchange still open after this long is
# overdue, so a request sent ahead of it cannot cost a healthy exchange its answer (step 73: UNKNOWN).
STOP_WAITS_ITS_TURN = 0.1


class _Request(NamedTuple):
    reply_id: int
    data: bytes

    def answered_by(self, frame: Frame) -> bool:
        return frame.can_id == self.reply_id and answers(self.data, frame.data)

    def same_object(self, other: "_Request") -> bool:
        return self.reply_id == other.reply_id and same_object(self.data, other.data)


@dataclass(eq=False)
class _Unawaited:
    request: _Request
    forget_at: float


@dataclass(eq=False)
class _Flight:
    request: _Request
    stops_sent_before: tuple[_Unawaited, ...]
    answered: bool = False


class Session:
    """One CAN link. At most one SDO request/reply exchange runs at a time; a multi-frame transfer releases
    the bus between segments and is kept atomic per node by node_lock(). A stop is the one request that does
    not wait for its turn: sdo_stop()."""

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
        self._sdo_lock = threading.Lock()
        self._sdo_replies: queue.Queue = queue.Queue()
        self._sdo_flight: _Flight | None = None
        self._unawaited: list[_Unawaited] = []
        self._outstanding_lock = threading.Lock()
        self._handlers: dict[int, Callable[[Frame], None]] = {}
        self._node_locks: dict[int, threading.RLock] = {}
        self._node_locks_guard = threading.Lock()
        self._close_lock = threading.Lock()
        self._closed = threading.Event()
        self._control_stopped = threading.Event()
        self._control_lock = threading.Lock()  # makes the stop check and the send one step
        self._thread = threading.Thread(target=self._rx_loop, name="dexmart-rx", daemon=True)
        self._thread.start()

    def node_lock(self, node: int) -> threading.RLock:
        """Lock that keeps one multi-frame SDO transfer per node atomic (shared by all clients of the node)."""
        with self._node_locks_guard:
            return self._node_locks.setdefault(node, threading.RLock())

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
                    self._sdo_replies.put(_RX_FAILED)
                return
            if frame is None:
                continue
            self._tap("rx", frame)
            flight = self._sdo_flight
            if flight is not None and flight.request.answered_by(frame):
                if not (flight.stops_sent_before and self._answers_a_stop_sent_before(flight, frame)):
                    flight.answered = True
                    self._sdo_replies.put(frame.data)
            elif self._unawaited and self._answers_an_unawaited_stop(frame):
                pass
            elif flight is not None and frame.can_id == flight.request.reply_id:
                self._sdo_replies.put(frame.data)
            elif (handler := self._handlers.get(frame.can_id)) is not None:
                try:
                    handler(frame)
                except Exception:
                    log.exception("handler for CAN id 0x%X failed", frame.can_id)
            else:
                self.dropped += 1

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

    def send(self, frame: Frame) -> None:
        with self._control_lock:
            self._check_open()
            if self._control_stopped.is_set():
                raise SessionClosedError("session is closing; control frames are refused")
            self._send(frame)

    def send_best_effort(self, frame: Frame) -> None:
        """Send even after an RX failure (used for disable). Refused once closed."""
        if self._closed.is_set():
            raise SessionClosedError("session is closed")
        self._send(frame)

    def sdo_send(self, node: int, request: bytes) -> None:
        """One SDO request without waiting for a reply (client abort). Best effort, like disable."""
        self.send_best_effort(Frame(TX_BASE + node, request))

    def sdo_exchange(self, node: int, request: bytes, *, gated: bool = False) -> bytes:
        """gated: the stop_control() check and the request send are one step (under the control lock), so a
        gated download never goes out after close() has started sending disables. The reply wait is not."""
        with self._sdo_lock:
            return self._exchange_locked(node, request, gated)

    def sdo_stop(self, node: int, request: bytes) -> bytes:
        """sdo_exchange for a stop (an expedited download). The stop waits STOP_WAITS_ITS_TURN for its turn;
        when another exchange still holds the channel then, or a transfer to the node is still open, the
        request goes out ahead of it, best effort like disable: the stop does not wait for a reply that may
        never come. The exchange then runs in its turn, as it always did, so the drive gets the request a
        second time and that one is confirmed. Not ahead of an exchange for the same object: it waits for
        that one. What the drive does with a request that arrives before it answered another is UNKNOWN
        (docs/ACCEPTANCE.md step 73); where it ignores it, the stop arrives in its turn."""
        ahead = False
        turn_by = time.monotonic() + STOP_WAITS_ITS_TURN
        with contextlib.ExitStack() as held:
            for lock in (self.node_lock(node), self._sdo_lock):
                if not lock.acquire(timeout=max(0.0, turn_by - time.monotonic())):
                    ahead = ahead or self._send_ahead(node, request)
                    lock.acquire()
                held.callback(lock.release)
            return self._exchange_locked(node, request, gated=False)

    def _send_ahead(self, node: int, request: bytes) -> bool:
        try:
            return self._send_unawaited(node, request, ahead=True)
        except Exception as exc:
            log.warning(
                "node %d: stop not sent ahead of the SDO exchange in flight (%s); it goes out in its turn",
                node,
                exc,
            )
            return False

    def sdo_stop_unawaited(self, node: int, request: bytes) -> None:
        self._send_unawaited(node, request, ahead=False)

    def _send_unawaited(self, node: int, request: bytes, *, ahead: bool) -> bool:
        """ahead: not while the exchange in flight is for the same object (False then, nothing sent). That
        exchange was sent first, so it would take this request's answer as its own, and a download response
        does not say which value it confirms (§4.2)."""
        unawaited = _Unawaited(_Request(RX_BASE + node, request), time.monotonic() + self.sdo_timeout)
        with self._outstanding_lock:
            flight = self._sdo_flight
            if ahead and flight is not None and flight.request.same_object(unawaited.request):
                return False
            self._unawaited.append(unawaited)
        try:
            self.send_best_effort(Frame(TX_BASE + node, request))
        except BaseException:
            with self._outstanding_lock:
                self._unawaited = [other for other in self._unawaited if other is not unawaited]
            raise
        return True

    def _answers_an_unawaited_stop(self, frame: Frame) -> bool:
        now = time.monotonic()
        with self._outstanding_lock:
            self._unawaited = [unawaited for unawaited in self._unawaited if unawaited.forget_at > now]
            for unawaited in self._unawaited:
                if unawaited.request.answered_by(frame):
                    self._unawaited.remove(unawaited)
                    return True
        return False

    def _answers_a_stop_sent_before(self, flight: _Flight, frame: Frame) -> bool:
        """A reply the exchange in flight could take counts first for the still unanswered stops that were sent
        before it for the same object, oldest first. The exchange gets the reply after theirs: a count the
        drive reaches only by serving each of those requests and this one, so the exchange is never confirmed
        by the answer to another value. A stop the drive never served takes the exchange's own reply and the
        exchange times out: unknown. Which of the replies is whose (an abort among them) is the send order, as
        one SDO server answering in turn gives it; docs/ACCEPTANCE.md step 73 (a) records the drive's order.
        When every one of them is the exchange's own request (the frame sent ahead of this stop), the
        exchange takes the reply: whichever of the two the drive served, it was that value. The other answer
        may still come, until the SDO timeout from now; one that comes while the exchange is still in flight
        is theirs."""
        now = time.monotonic()
        with self._outstanding_lock:
            unanswered = [
                stop
                for stop in flight.stops_sent_before
                if stop in self._unawaited and stop.forget_at > now and stop.request.answered_by(frame)
            ]
            if unanswered and (flight.answered or any(stop.request != flight.request for stop in unanswered)):
                self._unawaited.remove(unanswered[0])
                return True
            for stop in unanswered:
                stop.forget_at = now + self.sdo_timeout
            return False

    def _exchange_locked(self, node: int, request: bytes, gated: bool) -> bytes:
        self._check_open()
        while not self._sdo_replies.empty():  # drop replies that arrived after an earlier timeout
            self._sdo_replies.get_nowait()
        self._check_open()  # the drain may have discarded an RX-failure or close sentinel
        asked = _Request(RX_BASE + node, request)
        with self._outstanding_lock:
            now = time.monotonic()
            self._sdo_flight = _Flight(
                asked,
                tuple(
                    stop
                    for stop in self._unawaited
                    if stop.forget_at > now and stop.request.same_object(asked)
                ),
            )
        try:
            if gated:
                with self._control_lock:
                    if self._control_stopped.is_set():
                        raise ClosedBeforeSendError("session is closing; SDO writes are refused")
                    self._send(Frame(TX_BASE + node, request))
            else:
                self._send(Frame(TX_BASE + node, request))
            try:
                reply = self._sdo_replies.get(timeout=self.sdo_timeout)
            except queue.Empty:
                raise SdoTimeoutError(f"node {node}: no SDO reply in {self.sdo_timeout}s") from None
        finally:
            self._sdo_flight = None
        if reply is _RX_FAILED:
            raise TransportError(f"CAN receive failed: {self.failure}")
        if reply is _CLOSED:
            raise SessionClosedError("session closed while waiting for an SDO reply")
        return reply

    def close(self) -> None:
        """Idempotent. A second caller waits until the first has closed the transport."""
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
            self._sdo_replies.put(_CLOSED)
            self._thread.join(timeout=1.0)
            try:
                self.transport.close()
            except Exception:  # never mask the caller's own exception in a with-block or finally
                log.exception("closing the CAN transport failed")
