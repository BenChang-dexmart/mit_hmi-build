"""Owns the transport and the only RX thread; routes SDO replies and MIT feedback by CAN id."""

import contextlib
import logging
import math
import queue
import threading
import time
from collections.abc import Callable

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
_STOP_POLL = 0.001  # seconds between two looks at the stops under way


class Session:
    """One CAN link. At most one SDO request/reply exchange runs at a time; a multi-frame transfer releases
    the bus between segments and is kept atomic per node by node_lock()."""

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
        self._stops_under_way: dict[object, int] = {}  # claim of each stops_first() block -> its thread
        self._sdo_replies: queue.Queue = queue.Queue()
        self._sdo_expect: int | None = None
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

    @contextlib.contextmanager
    def stops_first(self):
        """For the thread that sends a stop. Until the block ends, the SDO transfers other threads have not
        started stay off the channel (let_stops_go), so the node lock and the SDO lock come to this thread
        when the exchange in flight ends. Advice only: those two locks still decide who sends.
        It takes no lock and waits for nothing, so a KeyboardInterrupt here cannot hold a later stop back.
        Enter it after _op_lock or the Net IO lock when the stop needs one: a transfer that holds that lock
        would wait for the very stop that waits for it. Never around something that energizes."""
        claim = object()
        try:
            self._stops_under_way[claim] = threading.get_ident()
            yield
        finally:
            self._stops_under_way.pop(claim, None)

    def let_stops_go(self) -> None:
        """Before an SDO transfer that is not a stop takes its node lock: wait while a stop of another thread
        is under way. At most 2 * sdo_timeout (the exchange in flight, then the stop's own), then go on
        whatever is under way. Call it holding no node lock: a stop of that node would wait for the caller."""
        if not self._stops_under_way:
            return
        me = threading.get_ident()
        deadline = time.monotonic() + 2 * self.sdo_timeout
        while (stops := self._stops_under_way.copy()) and me not in stops.values():
            if time.monotonic() >= deadline:
                return
            time.sleep(_STOP_POLL)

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
