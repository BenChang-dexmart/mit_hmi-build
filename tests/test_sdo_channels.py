"""Deterministic SDO routing and contention tests on the in-process transport."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from dexmart import Controller, MockDrive, sdo
from dexmart.errors import SdoProtocolError, SessionClosedError, TransportError
from dexmart.frame import Frame

READ = sdo.upload_request(0x6041, 0)
STOP = sdo.download_u16_request(0x6040, 0, 2)


@pytest.fixture
def bus():
    with Controller.mock(MockDrive(6), MockDrive(7), sdo_timeout=1.5) as controller:
        yield controller


def test_another_nodes_silence_cannot_delay_a_stop(bus):
    motor = bus.add_motor(6)
    sent = threading.Event()
    original = bus.transport.send

    def hold(frame):
        if frame.can_id == 0x607:
            sent.set()
        else:
            original(frame)

    bus.transport.send = hold
    with ThreadPoolExecutor(2) as pool:
        read = pool.submit(bus.session.sdo_exchange, 7, READ)
        assert sent.wait(1)
        stop = pool.submit(motor.cia402().quick_stop)
        try:
            stop.result(timeout=0.5)
            assert Frame(0x606, STOP) in bus.transport.sent
        finally:
            original(Frame(0x607, READ))
            read.result(timeout=2)


def test_registered_sdo_stops_do_not_wait_for_another_nodes_reply(bus):
    motors = [bus.add_motor(n) for n in (6, 7)]
    for m in motors:
        m.cia402().enabled = True
    sent = threading.Event()
    original = bus.transport.send
    held = []

    def hold(frame):
        if frame.can_id == 0x606 and not held:
            held.append(frame)
        else:
            original(frame)
            if frame.can_id == 0x607:
                sent.set()

    bus.transport.send = hold
    with ThreadPoolExecutor(1) as pool:
        stops = pool.submit(bus.run_stops, motors)
        try:
            assert sent.wait(0.5)
        finally:
            if held:
                original(held[0])
        assert stops.result(timeout=2) == {}


def test_stop_precedes_reads_already_queued_on_the_same_node(bus):
    motor = bus.add_motor(6)
    ready = threading.Barrier(5)

    def read():
        ready.wait(timeout=2)
        bus.session.sdo_exchange(6, READ)

    with ThreadPoolExecutor(5) as pool:
        with bus.session.node_lock(6):
            reads = [pool.submit(read) for _ in range(4)]
            ready.wait(timeout=2)
            time.sleep(0.03)
            stop = pool.submit(motor.cia402().quick_stop)
            deadline = time.monotonic() + 1
            while not motor.stop_count:
                assert time.monotonic() < deadline
                time.sleep(0.001)
        stop.result(timeout=2)
        for job in reads:
            job.result(timeout=2)
    assert bus.transport.sent[0] == Frame(0x606, STOP)


@pytest.mark.parametrize("stale", ["4b426000", "4b416001", "60416000", "80426000", "00000000"])
def test_wrong_mux_class_or_segment_does_not_steal_an_upload(bus, stale):
    send = bus.transport.send

    def inject(frame):
        bus.transport.inject_rx(Frame(0x586, bytes.fromhex(stale + "12345678")))
        send(frame)

    bus.transport.send = inject
    reply = bus.session.sdo_exchange(6, READ)
    assert reply[:4] == bytes.fromhex("4b416000")
    assert bus.session.dropped == 1 and len(bus.transport.sent) == 1


def test_a_late_read_cannot_acknowledge_a_download(bus):
    def send(frame):
        for data in ("4b406000ff000000", "6040600000000000"):
            bus.transport.inject_rx(Frame(0x586, bytes.fromhex(data)))

    bus.transport.send = send
    assert bus.session.sdo_exchange(6, STOP)[0] == 0x60


def test_only_foreign_replies_remain_a_protocol_error_without_extra_retries(bus):
    motor = bus.add_motor(6)
    sent = []
    bus.session.sdo_timeout = 0.05

    def send(frame):
        sent.append(frame)
        bus.transport.inject_rx(Frame(0x586, bytes.fromhex("4b42600000000000")))

    bus.transport.send = send
    with pytest.raises(SdoProtocolError):
        motor.read_object(0x6041, 0)
    assert len(sent) == 1


@pytest.mark.parametrize("close", [True, False])
def test_all_inflight_waiters_wake_on_close_or_receive_failure(bus, close):
    barrier = threading.Barrier(3)
    bus.transport.send = lambda frame: barrier.wait(timeout=1)
    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(bus.session.sdo_exchange, n, READ) for n in (6, 7)]
        barrier.wait(timeout=1)
        if close:
            bus.session.close()
        else:
            bus.transport.rx_broken = True
        for job in jobs:
            with pytest.raises(SessionClosedError if close else TransportError):
                job.result(timeout=0.5)


def test_a_reply_before_the_gated_send_is_not_an_ack(bus):
    session = bus.session
    session.sdo_timeout = 0.25
    reached = threading.Event()
    old = session._control_lock

    class Gate:
        def __enter__(self):
            reached.set()
            return old.__enter__()

        def __exit__(self, *args):
            return old.__exit__(*args)

    session._control_lock = Gate()
    bus.transport.send = lambda frame: None
    with ThreadPoolExecutor(1) as pool:
        with old:
            job = pool.submit(session.sdo_exchange, 6, STOP, gated=True)
            assert reached.wait(1)
            bus.transport.inject_rx(Frame(0x586, bytes.fromhex("6040600000000000")))
            deadline = time.monotonic() + 0.2
            while not session.dropped and time.monotonic() < deadline:
                time.sleep(0.001)
        with pytest.raises(sdo.SdoTimeoutError):
            job.result(timeout=1)


def test_existing_node_owner_can_finish_while_stop_waits(bus):
    session = bus.session
    motor = bus.add_motor(6)
    got = threading.Event()

    def owner():
        with session.node_lock(6):
            got.set()
            deadline = time.monotonic() + 1
            while not session.channel(6)._waiting:
                assert time.monotonic() < deadline
                time.sleep(0.001)
            motor.read_object(0x6041, 0)

    thread = threading.Thread(target=owner, daemon=True)
    thread.start()
    assert got.wait(1)

    def request_stop():
        with session.stops_first(6):
            session.sdo_exchange(6, STOP)

    stop = threading.Thread(target=request_stop, daemon=True)
    stop.start()
    thread.join(1)
    stop.join(1)
    assert not thread.is_alive() and not stop.is_alive()


def test_batch_stop_preserves_the_callers_net_io_reentry_check(bus):
    first, other = [bus.add_motor(n) for n in (6, 7)]
    first._register_stop(first._net_io_off)
    first._net_io_owner = threading.get_ident()
    try:
        errors = bus.run_stops([first, other])
    finally:
        first._net_io_owner = None
    assert "stop= check" in errors[6][0]


@pytest.mark.parametrize("stop", [False, True])
def test_matching_ack_during_node_gate_wait_cannot_confirm_a_later_write(bus, monkeypatch, stop):
    session = bus.session
    session.sdo_timeout = 0.15
    gate = session.channel(6).gate
    submit = gate.submit
    ack = Frame(0x586, bytes.fromhex("6040600000000000"))
    observed = threading.Event()
    session.subscribe(0x586, lambda frame: observed.set())
    sent = []

    def at_gate(epoch, send, frame):
        bus.transport.inject_rx(ack)
        observed.wait(0.25)
        submit(epoch, send, frame)

    monkeypatch.setattr(gate, "submit", at_gate)
    bus.transport.send = sent.append
    client = session.client(6, gated=not stop)
    with pytest.raises(sdo.SdoTimeoutError):
        if stop:
            with session.stops_first(6):
                client.write_u16(0x6040, 0, 2)
        else:
            client.write_u16(0x6040, 0, 7, epoch=gate.epoch)
    assert observed.is_set() and len(sent) == 1


def test_rx_tap_cannot_move_an_old_ack_to_a_new_exchange(bus):
    session = bus.session
    session.sdo_timeout = 0.2
    received, sent = threading.Event(), threading.Event()

    def tap(direction, frame):
        if direction == "rx":
            received.set()
            sent.wait(1)

    session.tap = tap
    bus.transport.send = lambda frame: sent.set()
    bus.transport.inject_rx(Frame(0x586, bytes.fromhex("6040600000000000")))
    assert received.wait(1)
    with pytest.raises(sdo.SdoTimeoutError):
        session.sdo_exchange(6, STOP)
    assert sent.is_set()


def test_rx_tap_outliving_the_first_download_cannot_confirm_the_second(bus):
    session = bus.session
    session.sdo_timeout = 0.3
    received, second = threading.Event(), threading.Event()
    sent = []

    def tap(direction, frame):
        if direction == "rx":
            received.set()
            second.wait(2)

    def send(frame):
        sent.append(frame)
        if len(sent) == 1:
            bus.transport.inject_rx(Frame(0x586, bytes.fromhex("6040600000000000")))
            assert received.wait(1)
        else:
            second.set()

    session.tap = tap
    bus.transport.send = send
    try:
        # The first reply reached RX before the deadline. A blocked monitor must
        # neither lose that ACK nor carry it over to the next request.
        assert session.sdo_exchange(6, STOP) == bytes.fromhex("6040600000000000")
        assert not session.unconfirmed_downloads(6)
        with pytest.raises(sdo.SdoTimeoutError):
            session.sdo_exchange(6, STOP)
        assert session.unconfirmed_downloads(6) == ((0x6040, 0),)
        assert len(sent) == 2
    finally:
        second.set()


def test_late_download_ack_cannot_confirm_a_stop(bus, monkeypatch):
    from dexmart.errors import SdoTimeoutError

    bus.session.sdo_timeout = 0.1
    sent = []
    enable = sdo.download_u16_request(0x6040, 0, 15)

    def send(frame):
        sent.append(frame)
        if len(sent) > 1:
            # On the first stop only the old enable ACK arrives.
            bus.transport.inject_rx(Frame(frame.can_id - 0x80, b"\x60" + frame.data[1:4] + bytes(4)))

    monkeypatch.setattr(bus.transport, "send", send)
    with pytest.raises(SdoTimeoutError):
        bus.session.sdo_exchange(6, enable)
    for _ in range(2):
        with pytest.raises(SdoProtocolError, match="result unknown"):
            bus.session.client(6).write_u16(0x6040, 0, 2)
    assert sent == [Frame(0x606, enable), Frame(0x606, STOP), Frame(0x606, STOP)]
    bus.session.client(7).write_u16(0x6040, 0, 2)
    bus.session.client(6).write_u16(0x6040, 1, 2)


def test_unconfirmed_fallback_cannot_ack_a_later_stop(bus, monkeypatch):
    from dexmart.errors import AmbiguousDownloadError, SafetyError

    session = bus.session
    motor = bus.add_motor(6)
    cia = motor.cia402()
    cia.enabled = True
    sent = []
    old = Frame(0x586, bytes.fromhex("6040600000000000"))

    def send(frame):
        sent.append(frame.data)
        if len(sent) == 1:
            bus.transport.inject_rx(Frame(0x586, bytes.fromhex("8040600000000008")))
        elif len(sent) == 3:
            bus.transport.inject_rx(old)  # only the unconfirmed fallback replied

    monkeypatch.setattr(bus.transport, "send", send)
    cia.quick_stop()
    assert sent == [STOP, STOP]
    with pytest.raises(SafetyError, match="not sent"):
        session.client(6, gated=True).write_u16(0x6040, 0, 15)
    with pytest.raises(AmbiguousDownloadError):
        cia.disable_voltage()
    assert sent == [STOP, STOP, sdo.download_u16_request(0x6040, 0, 0)]
    assert cia.enabled  # close must still attempt disable
    monkeypatch.undo()


def test_unconfirmed_disable_is_in_close_errors(bus):
    motor = bus.add_motor(6)
    motor.cia402().enabled = True
    bus.transport.drives[6].inject = "sdo_abort"
    bus.close()
    assert "not acknowledged" in bus.close_errors[6][0]
    assert bus.transport.drives[6].controlwords == [0]


def test_read_barrier_cannot_prove_which_download_was_acknowledged(bus, monkeypatch):
    """The same trace fits either an old ACK after the read, or a fresh stop ACK."""
    session = bus.session
    session.sdo_timeout = 0.1
    sent = []
    start = sdo.download_u16_request(0x3014, 0, 1)
    clear = sdo.download_u16_request(0x3014, 0, 0)
    status = bytes.fromhex("4b41600040020000")

    def send(frame):
        sent.append(frame.data)
        if frame.data == READ:
            bus.transport.inject_rx(Frame(0x586, status))
        elif frame.data == clear:
            bus.transport.inject_rx(Frame(0x586, bytes.fromhex("6014300000000000")))

    monkeypatch.setattr(bus.transport, "send", send)
    with pytest.raises(sdo.SdoTimeoutError):
        session.sdo_exchange(6, start, gated=True)
    for _ in range(3):
        assert session.sdo_exchange(6, READ) == status
    with pytest.raises(SdoProtocolError, match="result unknown"):
        session.sdo_exchange(6, clear)
    assert sent == [start, READ, READ, READ, clear]
    assert session.unconfirmed_downloads(6) == ((0x3014, 0),)


@pytest.mark.parametrize("abort", [False, True])
def test_slow_monitor_keeps_confirmed_writes_usable_without_retry(bus, abort):
    from dexmart.errors import SdoAbortError

    motor = bus.add_motor(6)
    _ = motor.identity  # cache it before blocking the monitor
    session = bus.session
    session.sdo_timeout = 0.1
    release = threading.Event()
    entered = threading.Event()
    start = len(bus.transport.sent)

    def tap(direction, frame):
        if direction == "rx" and frame.data[1:4] == bytes.fromhex("64307b"):
            entered.set()
            release.wait(2)

    session.tap = tap
    if abort:
        bus.transport.drives[6].inject = "sdo_abort"
    try:
        if abort:
            with pytest.raises(SdoAbortError):
                motor.write_access_level(0)
        else:
            motor.write_access_level(0)
        assert entered.is_set() and not session.unconfirmed_downloads(6)
        assert not motor._write_blocked
    finally:
        release.set()
    motor.write_access_level(0)
    assert len(bus.transport.sent[start:]) == 2


def test_slow_monitor_never_removes_a_previous_timeout(bus, monkeypatch):
    from dexmart.errors import AmbiguousDownloadError

    session = bus.session
    session.sdo_timeout = 0.1
    release = threading.Event()
    received = threading.Event()
    ack = Frame(0x586, bytes.fromhex("6040600000000000"))

    def tap(direction, frame):
        if direction == "rx":
            received.set()
            release.wait(2)

    def old_reply(frame):
        bus.transport.inject_rx(ack)
        assert received.wait(1)

    monkeypatch.setattr(bus.transport, "send", lambda frame: None)
    with pytest.raises(sdo.SdoTimeoutError):
        session.sdo_exchange(6, STOP)
    session.tap = tap
    monkeypatch.setattr(bus.transport, "send", old_reply)
    try:
        with pytest.raises(AmbiguousDownloadError):
            session.sdo_exchange(6, STOP)
        assert session.unconfirmed_downloads(6) == ((0x6040, 0),)
    finally:
        release.set()


@pytest.mark.parametrize("queued", [False, True])
def test_a_reply_past_deadline_cannot_rescue_a_delayed_waiter(monkeypatch, queued):
    import queue
    from types import SimpleNamespace

    from dexmart import session

    pending = session._Pending(STOP, None)
    clock = iter([10.0, 10.51])
    monkeypatch.setattr(session, "time", SimpleNamespace(monotonic=lambda: next(clock)))

    def delayed_get(timeout):
        ack = bytes.fromhex("6040600000000000")
        pending.remember_download(ack)
        if queued:
            return ack
        raise queue.Empty

    monkeypatch.setattr(pending.replies, "get", delayed_get)
    with pytest.raises(sdo.SdoTimeoutError):
        pending.wait(6, 0.5)
