import threading
import time

import pytest

from dexmart.errors import SdoTimeoutError, SessionClosedError, TransportError
from dexmart.frame import Frame
from dexmart.session import Session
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
    with pytest.raises(TransportError, match="send failed"):
        session.send(Frame(6, bytes(8)))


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


def test_tap_sees_every_frame_before_routing(setup):
    session, transport, _ = setup
    seen = []
    session.tap = seen.append
    session.subscribe(0x16, lambda frame: None)
    transport.inject_rx(Frame(0x16, bytes(8)))  # has a handler
    transport.inject_rx(Frame(0x99, bytes(8)))  # has none: dropped
    wait_until(lambda: session.dropped == 1)
    assert seen == [Frame(0x16, bytes(8)), Frame(0x99, bytes(8))]


def test_failing_tap_does_not_kill_rx(setup):
    session, transport, _ = setup
    session.tap = lambda frame: 1 / 0
    transport.inject_rx(Frame(0x16, bytes(8)))
    time.sleep(0.05)
    assert session.sdo_exchange(6, READ_PMAX)[0] == 0x4B
