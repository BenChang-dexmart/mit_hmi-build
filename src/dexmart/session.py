"""Owns the transport and the only RX thread; routes SDO replies and MIT feedback by CAN id."""

import contextlib
import logging
import math
import queue
import threading
from collections import deque
from collections.abc import Callable, Iterator

from .errors import (
    ClosedBeforeSendError,
    ConfigError,
    SdoTimeoutError,
    SendTimeoutError,
    SessionClosedError,
    TransportError,
)
from .frame import Frame
from .sdo import RX_BASE, TX_BASE
from .transport import WriteTimeoutError

log = logging.getLogger(__name__)
_RX_FAILED = object()
_CLOSED = object()


class _StopMark(threading.local):
    stops_first_blocks_entered = 0


class StopsFirstLock:
    """Reentrant lock of the SDO channel. Waiting threads get it in the order they asked, those inside
    Session.stops_first() ahead of all others; a thread that releases it and asks again waits behind those
    already waiting."""

    def __init__(self, mark: _StopMark):
        self._mark = mark
        self._state_lock = threading.Lock()
        # The condition is kept only as these two calls, so that nothing enters it with `with`:
        # Condition.__enter__ and __exit__ are Python functions (Lib/threading.py), and a KeyboardInterrupt
        # inside one leaves the lock locked for good. `with self._state_lock` calls no Python function: that
        # closes the window on Python 3.12 and narrows it on 3.14, whose `with` has one of its own.
        changed = threading.Condition(self._state_lock)
        self._wait_for, self._notify_all = changed.wait_for, changed.notify_all
        self._owner: int | None = None
        self._entries = 0
        self._stop_turns: deque[object] = deque()
        self._other_turns: deque[object] = deque()

    def acquire(self) -> None:
        me = threading.get_ident()
        with self._state_lock:
            if self._owner == me:
                self._entries += 1
                return
            turn = object()
            turns = self._stop_turns if self._mark.stops_first_blocks_entered else self._other_turns
            try:
                turns.append(turn)
                self._wait_for(lambda: self._owner is None and self._next_turn() is turn)
                self._entries, self._owner = 1, me
            finally:
                if turn in turns:
                    turns.remove(turn)
                if self._owner != me:
                    self._notify_all()

    def _next_turn(self) -> object:
        return (self._stop_turns or self._other_turns)[0]

    def release(self) -> None:
        with self._state_lock:
            if self._owner != threading.get_ident():
                raise RuntimeError("cannot release a lock this thread does not hold")
            self._entries -= 1
            if not self._entries:
                self._owner = None
                self._notify_all()

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *exc_info) -> None:
        self.release()


class Session:
    """One CAN link. At most one SDO request/reply exchange runs at a time; a multi-frame transfer releases
    the bus between segments and is kept atomic per node by node_lock(). A stop (stops_first()) gets both
    ahead of every other waiter."""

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
        self._stop_mark = _StopMark()
        self._sdo_lock = StopsFirstLock(self._stop_mark)
        self._sdo_replies: queue.Queue = queue.Queue()
        self._sdo_expect: int | None = None
        self._handlers: dict[int, Callable[[Frame], None]] = {}
        self._node_locks: dict[int, StopsFirstLock] = {}
        self._node_locks_guard = threading.Lock()
        self._close_lock = threading.Lock()
        self._closed = threading.Event()
        self._control_stopped = threading.Event()
        self._control_lock = threading.Lock()  # makes the stop check and the send one step
        self._thread = threading.Thread(target=self._rx_loop, name="dexmart-rx", daemon=True)
        self._thread.start()

    def node_lock(self, node: int) -> StopsFirstLock:
        """Lock that keeps one multi-frame SDO transfer per node atomic (shared by all clients of the node)."""
        with self._node_locks_guard:
            return self._node_locks.setdefault(node, StopsFirstLock(self._stop_mark))

    @contextlib.contextmanager
    def stops_first(self) -> Iterator[None]:
        """For a stop: inside the block the calling thread gets node_lock() and the SDO exchange ahead of every
        thread that waits for them outside such a block. Only for the requests of one stop (its word, and a
        read the word depends on): reads wait as long as the calling thread keeps sending in here."""
        self._stop_mark.stops_first_blocks_entered += 1
        try:
            yield
        finally:
            self._stop_mark.stops_first_blocks_entered -= 1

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
            if frame.can_id == self._sdo_expect:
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
            self._check_open()
            while not self._sdo_replies.empty():  # drop replies that arrived after an earlier timeout
                self._sdo_replies.get_nowait()
            self._check_open()  # the drain may have discarded an RX-failure or close sentinel
            self._sdo_expect = RX_BASE + node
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
                self._sdo_expect = None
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
