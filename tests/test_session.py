import contextlib
import sys
import threading
import time

import pytest

from dexmart.errors import SdoTimeoutError, SendTimeoutError, SessionClosedError, TransportError
from dexmart.frame import Frame
from dexmart.session import Session
from dexmart.transport import WriteTimeoutError
from dexmart.transport.mock import MockDrive, MockTransport

READ_PMAX = bytes.fromhex("40 43 30 17 00 00 00 00")


def wait_until(cond, timeout=1.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.005)


@pytest.fixture
def setup():
    drive = MockDrive(6)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=0.2)
    yield session, transport, drive
    session.close()


def test_sdo_exchange_returns_reply(setup):
    session, _, _ = setup
    assert session.sdo_exchange(6, READ_PMAX)[:4] == bytes.fromhex("4B 43 30 17")


def test_sdo_timeout(setup):
    session, _, drive = setup
    drive.inject = "sdo_timeout"
    start = time.monotonic()
    with pytest.raises(SdoTimeoutError):
        session.sdo_exchange(6, READ_PMAX)
    assert time.monotonic() - start < 0.5


def test_unrequested_sdo_reply_is_dropped_not_used_later(setup):
    session, transport, _ = setup
    transport.inject_rx(Frame(0x586, bytes.fromhex("4B 43 30 17 63 00 00 00")))  # stale value 99
    wait_until(lambda: session.dropped == 1)
    assert session.sdo_exchange(6, READ_PMAX)[4] == 0  # real RAM value


def test_feedback_goes_to_subscriber(setup):
    session, transport, _ = setup
    got = []
    session.subscribe(0x16, got.append)
    transport.inject_rx(Frame(0x16, bytes(8)))
    wait_until(lambda: got)


def test_handler_exception_does_not_kill_rx(setup):
    session, transport, _ = setup
    session.subscribe(0x16, lambda frame: 1 / 0)
    transport.inject_rx(Frame(0x16, bytes(8)))
    time.sleep(0.05)
    assert session.sdo_exchange(6, READ_PMAX)[0] == 0x4B


def test_rx_failure_blocks_new_work_but_allows_best_effort(setup):
    session, transport, _ = setup
    transport.rx_broken = True
    wait_until(lambda: session.failure is not None)
    with pytest.raises(TransportError):
        session.sdo_exchange(6, READ_PMAX)
    with pytest.raises(TransportError):
        session.send(Frame(6, bytes(8)))
    session.send_best_effort(Frame(6, bytes.fromhex("FFFFFFFFFFFFFFFD")))
    assert transport.sent[-1].data[-1] == 0xFD


def test_rx_failure_wakes_pending_sdo_call():
    drive = MockDrive(6)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=5.0)
    drive.inject = "sdo_timeout"
    threading.Timer(0.1, lambda: setattr(transport, "rx_broken", True)).start()
    start = time.monotonic()
    with pytest.raises(TransportError):
        session.sdo_exchange(6, READ_PMAX)
    assert time.monotonic() - start < 1.0
    session.close()


def test_close_wakes_pending_sdo_call_and_is_idempotent():
    drive = MockDrive(6)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=5.0)
    drive.inject = "sdo_timeout"
    threading.Timer(0.1, session.close).start()
    with pytest.raises(SessionClosedError):
        session.sdo_exchange(6, READ_PMAX)
    session.close()
    assert transport.closed
    with pytest.raises(SessionClosedError):
        session.send_best_effort(Frame(6, bytes(8)))


def test_send_failure_becomes_transport_error(setup):
    session, transport, _ = setup
    transport.fail_send = True
    with pytest.raises(TransportError, match="send failed") as raised:
        session.send(Frame(6, bytes(8)))
    assert not isinstance(raised.value, SendTimeoutError)


def test_a_write_timeout_stays_a_timeout_through_the_session(setup):
    """The scan tells an adapter that waited out its write timeout from one that refused at once."""
    session, transport, _ = setup

    def timed_out(frame):
        raise WriteTimeoutError("The message could not be sent")

    transport.send = timed_out
    with pytest.raises(SendTimeoutError, match="CAN send failed: The message could not be sent"):
        session.send_best_effort(Frame(6, bytes(8)))


def test_concurrent_segmented_uploads_on_one_node_do_not_interleave():
    from dexmart.sdo import SdoClient

    drive = MockDrive(6)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=0.5)
    client = SdoClient(session.sdo_exchange, 6)
    errors, names = [], []

    def read():
        try:
            for _ in range(20):
                names.append(client.read_string(0x100A, 0))
        except Exception as exc:  # collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=read) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    session.close()
    assert not errors
    assert set(names) == {"OMS2MD1V100b 2026070210T11"} and len(names) == 60


def test_transport_close_error_does_not_escape():
    drive = MockDrive(6)
    transport = MockTransport([drive])

    def broken_close():
        raise OSError("adapter gone")

    transport.close = broken_close
    session = Session(transport)
    session.close()  # logged, not raised: it would mask the caller's own exception
    with pytest.raises(SessionClosedError):
        session.send(Frame(6, bytes(8)))


def test_gated_exchange_is_refused_after_stop_control(setup):
    session, transport, _ = setup
    assert not session.control_stopped
    session.stop_control()
    assert session.control_stopped
    n = len(transport.sent)
    with pytest.raises(SessionClosedError, match="closing"):
        session.sdo_exchange(6, READ_PMAX, gated=True)
    assert len(transport.sent) == n
    assert session.sdo_exchange(6, READ_PMAX)[:4] == bytes.fromhex("4B 43 30 17")  # reads still work


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0, 0])
def test_session_refuses_a_timeout_that_would_block_or_crash(bad):
    """nan or inf made the first SDO wait forever (the HMI worker, and with it disconnect, hung)."""
    from dexmart import Controller
    from dexmart.errors import ConfigError

    with pytest.raises(ConfigError, match="sdo_timeout"):
        Session(MockTransport(), sdo_timeout=bad)
    transport = MockTransport()
    with pytest.raises(ConfigError):
        Controller(transport, sdo_timeout=bad)
    assert transport.closed  # no RX thread left running on the adapter


def test_the_sdo_channel_is_guarded_by_the_interpreters_own_locks(setup):
    session, _, _ = setup
    assert type(session._sdo_lock) is type(threading.Lock())
    assert type(session.node_lock(6)) is type(threading.RLock())


def test_one_sdo_request_is_out_at_a_time_while_stops_and_reads_compete():
    from dexmart import Controller

    drives = [MockDrive(6), MockDrive(7)]
    controller = Controller.mock(*drives, sdo_timeout=1.0)
    try:
        motors = [controller.add_motor(d.node, watchdog=None) for d in drives]
        log, bus_send = [], controller.transport.send

        def send_slowly(frame):
            if 0x600 < frame.can_id < 0x680:
                log.append("request")
                time.sleep(0.001)
            bus_send(frame)

        def replies_seen(direction, frame):
            if direction == "rx" and 0x580 < frame.can_id < 0x600:
                log.append("reply")

        controller.transport.send = send_slowly
        controller.session.tap = replies_seen

        def reads(motor):
            for _ in range(100):
                motor.read_object(0x6041, 0)

        def stops(motor):
            for _ in range(20):
                motor.cia402().quick_stop()
                motor.cia402().halt()

        threads = [threading.Thread(target=fn, args=(m,)) for m in motors for fn in (reads, reads, stops)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
            assert not thread.is_alive()
        requests = replies = 0
        for event in log:
            if event == "request":
                assert replies == requests, (
                    f"request {requests + 1} left before request {requests} was answered"
                )
                requests += 1
            else:
                replies += 1
        assert requests == replies == 2 * (2 * 100) + 2 * 20 * 3
    finally:
        controller.session.tap = None
        controller.close()


class _InterruptAt:
    """sys.settrace function: KeyboardInterrupt at the nth bytecode run in frames of `codes`. A signal is
    handled between two bytecodes, so counting n up covers every place a Ctrl-C can land there, and more."""

    def __init__(self, nth, codes):
        self.nth, self.codes, self.seen, self.raised = nth, codes, 0, False

    def __call__(self, frame, event, arg):
        if frame.f_code not in self.codes:
            return None
        frame.f_trace_opcodes = True
        if event == "opcode":
            self.seen += 1
            if self.seen == self.nth:
                self.raised = True
                raise KeyboardInterrupt
        return self

    def during(self, call) -> BaseException | None:
        tracing = sys.gettrace()
        # Python 3.12 delivers opcode events only from the settrace() after a frame first asked for them
        sys._getframe().f_trace_opcodes = True
        sys.settrace(self)
        try:
            call()
        except KeyboardInterrupt as interrupt:
            return interrupt
        finally:
            sys.settrace(tracing)
        return None


def _stop_bookkeeping_code() -> set:
    manager = contextlib._GeneratorContextManager
    return {
        Session.stops_first.__code__,
        Session.stops_first.__wrapped__.__code__,
        Session.let_stops_go.__code__,
        contextlib._GeneratorContextManagerBase.__init__.__code__,
        manager.__enter__.__code__,
        manager.__exit__.__code__,
    }


def _seconds_on_another_thread(call) -> float:
    took = []

    def timed():
        start = time.monotonic()
        call()
        took.append(time.monotonic() - start)

    thread = threading.Thread(target=timed, daemon=True)
    thread.start()
    thread.join(5)
    return took[0] if took else float("inf")


def _a_motor_on_the_mock(sdo_timeout):
    from dexmart import Controller

    drive = MockDrive(6)
    controller = Controller.mock(drive, sdo_timeout=sdo_timeout)
    motor = controller.add_motor(6)
    return controller, motor, drive, motor.cia402()


def test_a_keyboard_interrupt_at_any_bytecode_of_a_stops_bookkeeping_blocks_no_stop_and_no_close():
    codes = _stop_bookkeeping_code()
    controller, motor, drive, c = _a_motor_on_the_mock(sdo_timeout=0.05)
    session = controller.session
    one_wait_for_a_stop = 2 * session.sdo_timeout

    def bookkeeping_of_a_stop():
        with session.stops_first():
            pass

    try:
        interrupted_at = []
        for nth in range(1, 1000):
            traceback_still_held_as_in_a_scripts_finally = _InterruptAt(nth, codes).during(
                bookkeeping_of_a_stop
            )
            if traceback_still_held_as_in_a_scripts_finally is None:
                break
            interrupted_at.append(nth)
            read = _seconds_on_another_thread(lambda: motor.read_object(0x6041, 0))
            read_again = _seconds_on_another_thread(lambda: motor.read_object(0x6041, 0))
            assert read_again < one_wait_for_a_stop, f"bytecode {nth}: a second read waited {read_again} s"
            stop = _seconds_on_another_thread(c.quick_stop)
            asked = time.monotonic()
            controller.run_stops([motor])
            here = time.monotonic() - asked
            assert drive.controlwords[-2:] == [0x02, 0x00], f"bytecode {nth}: {drive.controlwords[-2:]}"
            assert max(read, stop, here) < 1.0, f"bytecode {nth}: read {read}, stop {stop}, stops here {here}"
        assert len(interrupted_at) > 20 and interrupted_at[-1] < 999
        c.quick_stop()
        asked = time.monotonic()
        controller.close()
        assert drive.controlwords[-1] == 0x00 and time.monotonic() - asked < 1.0
    finally:
        controller.close()


def test_a_keyboard_interrupt_at_any_bytecode_of_a_waiting_read_blocks_no_stop():
    codes = _stop_bookkeeping_code()
    controller, motor, drive, c = _a_motor_on_the_mock(sdo_timeout=0.2)
    session = controller.session
    try:
        interrupted_at = []
        for nth in range(1, 5000):
            inside = threading.Event()

            def a_short_stop(inside=inside):
                with session.stops_first():
                    inside.set()
                    time.sleep(0.003)

            other = threading.Thread(target=a_short_stop)
            other.start()
            assert inside.wait(2)
            interrupt = _InterruptAt(nth, codes).during(session.let_stops_go)
            other.join(5)
            asked = time.monotonic()
            c.quick_stop()
            stop = time.monotonic() - asked
            assert drive.controlwords[-1] == 0x02 and stop < 1.0, f"bytecode {nth}: stop {stop}"
            if interrupt is None:
                break
            interrupted_at.append(nth)
        assert len(interrupted_at) > 20 and interrupted_at[-1] < 4999
    finally:
        controller.close()
