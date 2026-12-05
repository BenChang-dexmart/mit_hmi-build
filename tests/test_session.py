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


QUICK_STOP = bytes.fromhex("2B 40 60 00 02 00 00 00")
DISABLE_VOLTAGE = bytes.fromhex("2B 40 60 00 00 00 00 00")
SHUTDOWN = bytes.fromhex("2B 40 60 00 06 00 00 00")
ENABLE_OPERATION = bytes.fromhex("2B 40 60 00 0F 00 00 00")
STOP_ACK = bytes.fromhex("60 40 60 00 00 00 00 00")
PMAX_REPLY = bytes.fromhex("4B 43 30 17")


class _HeldReplies(MockTransport):
    def __init__(self, *drives):
        super().__init__(list(drives))
        self.holding = True
        self.unanswered: list[tuple[bytes, Frame]] = []

    def send(self, frame):
        if not self.holding:
            return super().send(frame)
        if self.fail_send:
            raise OSError("mock transport cannot send")
        self.sent.append(frame)
        for drive in self.drives.values():
            self.unanswered.extend((bytes(frame.data), reply) for reply in drive.handle(frame))

    def wait_for(self, *requests: bytes) -> None:
        wait_until(lambda: [request for request, _reply in self.unanswered] == list(requests))

    def lose(self, request: bytes) -> Frame:
        held = next(pair for pair in self.unanswered if pair[0] == request)
        self.unanswered.remove(held)
        return held[1]

    def answer(self, request: bytes) -> None:
        self.inject_rx(self.lose(request))

    def asked(self, request: bytes) -> bool:
        return any(asked == request for asked, _reply in self.unanswered)

    def until_ended(self, *threads, lose: bytes = b"", answer: bytes = b"", timeout: float = 5.0) -> None:
        deadline = time.monotonic() + timeout
        while any(thread.is_alive() for thread in threads):
            assert time.monotonic() < deadline, "the threads did not end"
            if self.asked(lose):
                self.lose(lose)
            if self.asked(answer):
                self.answer(answer)
            time.sleep(0.005)


@pytest.fixture
def held():
    drive = MockDrive(6)
    transport = _HeldReplies(drive)
    session = Session(transport, sdo_timeout=2.0)
    yield session, transport, drive
    session.close()


def _in_thread(fn, *args):
    out = []

    def run():
        try:
            out.append(fn(*args))
        except Exception as exc:
            out.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, out


def test_a_stop_on_a_free_channel_is_one_confirmed_frame(setup):
    session, transport, drive = setup
    assert session.sdo_stop(6, QUICK_STOP) == STOP_ACK
    assert [f.data for f in transport.sent] == [QUICK_STOP] and drive.controlwords == [0x02]


def test_a_stop_reaches_the_drive_while_another_exchange_waits_for_a_lost_reply(setup):
    session, transport, drive = setup
    session.sdo_timeout = 1.0
    drive.inject = "sdo_timeout"
    reader, read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    wait_until(lambda: len(transport.sent) == 1)
    stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
    wait_until(lambda: drive.controlwords == [0x02], timeout=0.5)
    assert reader.is_alive()
    reader.join(5)
    stopper.join(5)
    assert isinstance(read[0], SdoTimeoutError)
    assert stopped == [STOP_ACK] and drive.controlwords == [0x02, 0x02]
    assert session.sdo_exchange(6, READ_PMAX)[:4] == PMAX_REPLY and session.dropped == 0


def test_a_stop_reaches_the_drive_while_a_transfer_to_its_node_is_open(setup):
    session, transport, drive = setup
    opened, finish = threading.Event(), threading.Event()

    def transfer():
        with session.node_lock(6):
            opened.set()
            finish.wait(5)

    owner = threading.Thread(target=transfer)
    owner.start()
    assert opened.wait(2)
    stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
    try:
        wait_until(lambda: drive.controlwords == [0x02], timeout=0.5)
    finally:
        finish.set()
    owner.join(5)
    stopper.join(5)
    assert stopped == [STOP_ACK] and drive.controlwords == [0x02, 0x02]


def test_the_reply_to_a_stop_sent_ahead_is_not_given_to_the_exchange_in_flight(held):
    session, transport, drive = held
    reader, read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    transport.wait_for(READ_PMAX)
    stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
    transport.wait_for(READ_PMAX, QUICK_STOP)
    transport.answer(QUICK_STOP)
    time.sleep(0.1)
    assert reader.is_alive()
    transport.answer(READ_PMAX)
    reader.join(5)
    assert read[0][:4] == PMAX_REPLY
    transport.wait_for(QUICK_STOP)
    transport.answer(QUICK_STOP)
    stopper.join(5)
    assert stopped == [STOP_ACK] and session.dropped == 0


def test_a_stop_is_confirmed_when_the_drive_never_answered_the_one_sent_ahead(held):
    """What a drive does with a request that arrives before it answered another is UNKNOWN (docs/ACCEPTANCE.md
    step 73): where it ignores it, the stop in its turn is the one the drive runs, and its answer is the
    confirmation."""
    session, transport, drive = held
    reader, _read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    transport.wait_for(READ_PMAX)
    stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
    transport.wait_for(READ_PMAX, QUICK_STOP)
    transport.lose(QUICK_STOP)
    transport.answer(READ_PMAX)
    reader.join(5)
    transport.wait_for(QUICK_STOP)
    transport.answer(QUICK_STOP)
    stopper.join(5)
    assert stopped == [STOP_ACK]


def test_a_late_answer_to_a_stop_sent_ahead_is_not_given_to_the_next_exchange(held):
    session, transport, drive = held
    reader, _read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    transport.wait_for(READ_PMAX)
    stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
    transport.wait_for(READ_PMAX, QUICK_STOP)
    transport.answer(READ_PMAX)
    reader.join(5)
    transport.wait_for(QUICK_STOP, QUICK_STOP)
    transport.answer(QUICK_STOP)
    stopper.join(5)
    assert stopped == [STOP_ACK]
    reader, read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    transport.wait_for(QUICK_STOP, READ_PMAX)
    transport.answer(QUICK_STOP)
    time.sleep(0.1)
    assert reader.is_alive()
    transport.answer(READ_PMAX)
    reader.join(5)
    assert read[0][:4] == PMAX_REPLY and session.dropped == 0


def test_a_stop_that_cannot_be_sent_ahead_still_goes_out_in_its_turn(held):
    session, transport, drive = held
    reader, _read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    transport.wait_for(READ_PMAX)
    transport.fail_send = True
    stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
    time.sleep(0.3)
    transport.fail_send = False
    transport.answer(READ_PMAX)
    reader.join(5)
    transport.wait_for(QUICK_STOP)
    transport.answer(QUICK_STOP)
    stopper.join(5)
    assert stopped == [STOP_ACK] and drive.controlwords == [0x02]
    nothing_asked = Frame(0x586, STOP_ACK)
    transport.inject_rx(nothing_asked)
    wait_until(lambda: session.dropped == 1)


def test_a_reply_that_answers_no_request_is_left_to_the_exchange_in_flight_to_report(held):
    session, transport, drive = held
    reader, read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    transport.wait_for(READ_PMAX)
    transport.inject_rx(Frame(0x586, STOP_ACK))
    reader.join(5)
    assert read == [STOP_ACK]


def test_an_answer_owed_to_a_stop_sent_ahead_is_forgotten_after_the_sdo_timeout(setup):
    session, transport, drive = setup
    busy, finish = threading.Event(), threading.Event()

    def transfer():
        with session.node_lock(6):
            busy.set()
            finish.wait(5)

    owner = threading.Thread(target=transfer)
    owner.start()
    assert busy.wait(2)
    drive.inject = "sdo_timeout"
    stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
    wait_until(lambda: len(transport.sent) == 1)
    finish.set()
    owner.join(5)
    stopper.join(5)
    assert stopped == [STOP_ACK]
    time.sleep(session.sdo_timeout + 0.05)
    transport.inject_rx(Frame(0x586, STOP_ACK))
    wait_until(lambda: session.dropped == 1)


def test_the_reply_to_a_stop_nobody_waits_for_is_not_given_to_the_next_exchange(held):
    session, transport, drive = held
    session.sdo_stop_unawaited(6, QUICK_STOP)
    reader, read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    transport.wait_for(QUICK_STOP, READ_PMAX)
    transport.answer(QUICK_STOP)
    time.sleep(0.1)
    assert reader.is_alive()
    transport.answer(READ_PMAX)
    reader.join(5)
    assert read[0][:4] == PMAX_REPLY and drive.controlwords == [0x02] and session.dropped == 0


def test_a_stop_nobody_waits_for_reports_that_it_could_not_be_sent(held):
    session, transport, drive = held
    transport.fail_send = True
    with pytest.raises(TransportError):
        session.sdo_stop_unawaited(6, QUICK_STOP)
    transport.fail_send = False
    transport.inject_rx(Frame(0x586, STOP_ACK))
    wait_until(lambda: session.dropped == 1)


def test_the_reply_to_a_stop_word_sent_again_unconfirmed_is_not_given_to_the_next_read():
    from dexmart import Controller

    read_statusword = bytes.fromhex("40 41 60 00 00 00 00 00")
    transport = _HeldReplies(MockDrive(6))
    transport.holding = False
    controller = Controller(transport, sdo_timeout=0.3)
    try:
        cia = controller.add_motor(6).cia402()
        transport.holding = True
        stopper, _stopped = _in_thread(cia.quick_stop)
        transport.wait_for(QUICK_STOP)
        transport.lose(QUICK_STOP)
        stopper.join(5)
        transport.wait_for(QUICK_STOP)
        reader, read = _in_thread(cia.statusword)
        transport.wait_for(QUICK_STOP, read_statusword)
        transport.answer(QUICK_STOP)
        time.sleep(0.1)
        assert reader.is_alive()
        transport.answer(read_statusword)
        reader.join(5)
        assert isinstance(read[0], int)
    finally:
        transport.holding = False
        controller.close()


def test_a_stop_whose_turn_comes_at_once_is_one_frame(held):
    session, transport, drive = held
    reader, _read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    transport.wait_for(READ_PMAX)
    stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
    time.sleep(0.01)
    transport.answer(READ_PMAX)
    reader.join(5)
    transport.wait_for(QUICK_STOP)
    transport.answer(QUICK_STOP)
    stopper.join(5)
    assert stopped == [STOP_ACK] and drive.controlwords == [0x02]


def _quick_stop_confirmed_by_the_first_of_two_answers(session, transport, quick_stop, *, answers=1) -> None:
    reader, _read = _in_thread(session.sdo_exchange, 6, READ_PMAX)
    transport.wait_for(READ_PMAX)
    stopper, _stopped = _in_thread(quick_stop)
    transport.wait_for(READ_PMAX, QUICK_STOP)
    transport.answer(READ_PMAX)
    reader.join(5)
    transport.wait_for(QUICK_STOP, QUICK_STOP)
    for _ in range(answers):
        transport.answer(QUICK_STOP)
    stopper.join(5)
    assert not stopper.is_alive()


def test_a_stop_word_is_not_confirmed_by_the_answer_still_owed_to_another_stop_word(held):
    """A download response names the object, not the value (CANopen v8 4.2): the quick stop's second answer
    must not pass for the disable voltage the drive never got."""
    session, transport, drive = held
    session.sdo_timeout = 0.4
    _quick_stop_confirmed_by_the_first_of_two_answers(
        session, transport, lambda: session.sdo_stop(6, QUICK_STOP)
    )
    disabler, disabled = _in_thread(session.sdo_stop, 6, DISABLE_VOLTAGE)
    wait_until(lambda: transport.asked(DISABLE_VOLTAGE))
    transport.lose(DISABLE_VOLTAGE)
    transport.answer(QUICK_STOP)
    transport.until_ended(disabler, lose=DISABLE_VOLTAGE)
    assert isinstance(disabled[0], SdoTimeoutError)


def test_a_stop_word_goes_out_without_waiting_for_the_answer_still_owed_to_another(held):
    session, transport, drive = held
    _quick_stop_confirmed_by_the_first_of_two_answers(
        session, transport, lambda: session.sdo_stop(6, QUICK_STOP)
    )
    disabler, disabled = _in_thread(session.sdo_stop, 6, DISABLE_VOLTAGE)
    wait_until(lambda: drive.controlwords[-1:] == [0x00], timeout=0.5)
    transport.answer(QUICK_STOP)
    transport.until_ended(disabler, answer=DISABLE_VOLTAGE)
    assert disabled == [STOP_ACK]


def test_a_stop_word_is_confirmed_by_its_own_answer_after_both_answers_to_the_one_before_came_together(held):
    session, transport, drive = held
    session.sdo_timeout = 0.4
    _quick_stop_confirmed_by_the_first_of_two_answers(
        session, transport, lambda: session.sdo_stop(6, QUICK_STOP), answers=2
    )
    disabler, disabled = _in_thread(session.sdo_stop, 6, DISABLE_VOLTAGE)
    transport.until_ended(disabler, answer=DISABLE_VOLTAGE)
    assert disabled == [STOP_ACK]


def test_a_write_whose_request_was_lost_is_not_confirmed_by_the_answer_to_a_stop(held):
    session, transport, drive = held
    session.sdo_timeout = 0.4
    writer, written = _in_thread(session.sdo_exchange, 6, ENABLE_OPERATION)
    transport.wait_for(ENABLE_OPERATION)
    transport.lose(ENABLE_OPERATION)
    stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
    transport.until_ended(writer, stopper, answer=QUICK_STOP)
    assert isinstance(written[0], SdoTimeoutError) and stopped == [STOP_ACK]


def _held_by_another_thread(lock) -> bool:
    if lock.acquire(blocking=False):
        lock.release()
        return False
    return True


def test_a_write_waiting_for_its_turn_is_not_confirmed_by_the_answer_to_a_stop_sent_ahead_of_it():
    from dexmart.sdo import SdoClient

    transport = _HeldReplies(MockDrive(6), MockDrive(7))
    session = Session(transport, sdo_timeout=0.4)
    try:
        other, _read = _in_thread(session.sdo_exchange, 7, READ_PMAX)
        transport.wait_for(READ_PMAX)
        client = SdoClient(session.sdo_exchange, 6, session.node_lock(6))
        writer, written = _in_thread(client.write_u16, 0x6040, 0, 0x0F)
        wait_until(lambda: _held_by_another_thread(session.node_lock(6)))
        stopper, stopped = _in_thread(session.sdo_stop, 6, QUICK_STOP)
        transport.wait_for(READ_PMAX, QUICK_STOP)
        transport.answer(READ_PMAX)
        other.join(5)
        time.sleep(0.1)
        transport.answer(QUICK_STOP)
        transport.until_ended(writer, stopper, lose=ENABLE_OPERATION, answer=QUICK_STOP)
        assert isinstance(written[0], SdoTimeoutError) and stopped == [STOP_ACK]
    finally:
        session.close()


@pytest.fixture
def held_axis():
    from dexmart import Controller

    transport = _HeldReplies(MockDrive(6))
    transport.holding = False
    controller = Controller(transport, sdo_timeout=0.4)
    motor = controller.add_motor(6)
    transport.holding = True
    yield controller, transport, motor
    transport.holding = False
    controller.close()


def test_disable_voltage_is_not_taken_as_acknowledged_from_a_quick_stop_answer(held_axis):
    controller, transport, motor = held_axis
    cia = motor.cia402()
    _quick_stop_confirmed_by_the_first_of_two_answers(controller.session, transport, cia.quick_stop)
    disabler, _disabled = _in_thread(cia.disable_voltage)
    wait_until(lambda: transport.asked(DISABLE_VOLTAGE))
    transport.lose(DISABLE_VOLTAGE)
    transport.answer(QUICK_STOP)
    transport.until_ended(disabler, lose=DISABLE_VOLTAGE)
    assert cia.enabled


def test_a_controlword_write_whose_request_was_lost_blocks_writes_though_a_stop_was_acknowledged(held_axis):
    controller, transport, motor = held_axis
    writer, written = _in_thread(motor._download, 0x6040, 0, 0x06, "controlword shutdown")
    transport.wait_for(SHUTDOWN)
    transport.lose(SHUTDOWN)
    stopper, _stopped = _in_thread(motor.cia402().quick_stop)
    transport.until_ended(writer, stopper, answer=QUICK_STOP)
    assert isinstance(written[0], SdoTimeoutError) and motor._write_blocked
