"""Auto search: the order of attempts, where a channel stops, and the notes. No Tk, no adapter."""

import pytest

from dexmart_hmi import search
from dexmart_hmi.detect import Channel
from dexmart_hmi.search import Attempt

ONE_M, K500, K250, K125, K100 = 1_000_000, 500_000, 250_000, 125_000, 100_000


def listing(**by_backend):
    return lambda backend: by_backend.get(backend, [])


def rates_of(plan):
    return [a.rate for a in plan.attempts]


def test_gs_usb_tries_the_saved_bitrate_first_then_every_rate_once():
    p = search.plan(
        ["gs_usb"],
        {"backend": "gs_usb", "channel": "0", "bitrate": K250},
        channels=listing(gs_usb=[Channel("0", "0  a")]),
    )
    assert rates_of(p) == [K250, ONE_M, K500, K125, K100]
    assert {a.protocol for a in p.attempts} == {"can"}


def test_the_saved_channel_comes_first_and_the_rest_keep_their_order():
    p = search.plan(
        ["gs_usb"],
        {"backend": "gs_usb", "channel": "1", "bitrate": ONE_M},
        channels=listing(gs_usb=[Channel("0", "0  a"), Channel("1", "1  b"), Channel("2", "2  c")]),
    )
    assert list(dict.fromkeys(a.channel for a in p.attempts)) == ["1", "0", "2"]
    assert p.attempts[0] == Attempt("gs_usb", "1", "1  b", ONE_M, "can")


def test_socketcan_is_one_attempt_at_the_bitrate_the_system_set():
    p = search.plan(
        ["socketcan"],
        {"backend": "socketcan", "channel": "can0", "bitrate": ONE_M},
        channels=listing(socketcan=[Channel("can0", "can0  (UP)"), Channel("can1", "can1  (UP)")]),
        bitrate_of={"can0": K500, "can1": None}.get,
    )
    assert [(a.channel, a.rate) for a in p.attempts] == [("can0", K500), ("can1", 0)]  # 0: unreadable
    unknown = p.attempts[1]
    assert search.rate_text(unknown) == "？"  # not the saved 1M passed off as the system's
    assert "bitrate" not in search.form_values(search.Found(unknown, (6,)))


def test_a_down_socketcan_interface_gets_a_note_and_no_attempt():
    p = search.plan(
        ["socketcan"],
        {},
        channels=listing(socketcan=[Channel("can0", "can0  (DOWN)", False)]),
        bitrate_of=lambda c: K250,
    )
    assert p.attempts == () and len(p.skipped) == 1
    assert p.skipped[0].label == "can0  (DOWN)" and "bitrate 250000" in p.skipped[0].note


UART = listing(uart=[Channel("/dev/ttyUSB0", "x")])
SAVED_UART = {
    "backend": "uart",
    "channel": "/dev/ttyUSB0",
    "baud": 57600,
    "protocol": "ascii",
    "bytesize": 8,
    "parity": "N",
    "stopbits": 1,
}


def stage(plan, n):
    return [a for a in plan.attempts if a.stage == n]


def test_uart_stage_1_saved_first_then_rtu_high_to_low_then_ascii_at_the_hmi_ids():
    p = search.plan(["uart"], SAVED_UART, channels=UART)
    first = stage(p, 1)
    got = [(a.protocol, a.rate) for a in first]
    assert got[0] == ("ascii", 57600)
    assert got[1:7] == [("rtu", b) for b in (230400, 115200, 57600, 38400, 19200, 9600)]
    assert got[7:] == [("ascii", b) for b in (230400, 115200, 38400, 19200, 9600)]
    assert len(got) == len(set(got)) == 12
    assert {(a.line, a.slaves) for a in first} == {("8N1", (255, 17, 1))}


def test_uart_saved_slave_and_framing_are_asked_first():
    p = search.plan(["uart"], {**SAVED_UART, "slave": 9, "parity": "E", "protocol": "rtu"}, channels=UART)
    first = p.attempts[0]
    assert (first.protocol, first.rate, first.line, first.slaves) == ("rtu", 57600, "8E1", (9, 255, 17, 1))
    assert len(stage(p, 1)) == 13  # the saved 8E1 setting and the twelve 8N1 ones
    assert all(9 not in a.slaves for a in stage(p, 2))


def every(plan):
    return {(a.protocol, a.rate, a.line, n) for a in plan.attempts for n in a.slaves}


def test_uart_stages_cover_every_setting_a_drive_can_have_once():
    p = search.plan(["uart"], {}, channels=UART)
    deep = search.plan(["uart"], {}, channels=UART, deep=True)
    asked = [(a.protocol, a.rate, a.line, n) for a in (*p.attempts, *deep.attempts) for n in a.slaves]
    assert len(asked) == len(set(asked))
    lines = {
        "rtu": 6,
        "ascii": 12,
    }  # RTU: 8 data bits, parity N/E/O, 1 or 2 stop bits; ASCII also 7 data bits
    assert len(set(asked)) == 6 * (lines["rtu"] + lines["ascii"]) * 255
    assert {a.stage for a in p.attempts} == {1, 2, 3, 4} and {a.stage for a in deep.attempts} == {5}
    assert {n for *_, n in every(p)} == {*range(1, 33), 255}
    assert {n for *_, n in every(deep)} == set(range(33, 255))
    assert {a.line for a in stage(p, 2)} == {"8N1"} and "8N1" not in {a.line for a in stage(p, 3)}
    assert {a.line for a in p.attempts if a.protocol == "rtu"} == {"8N1", "8E1", "8O1", "8N2", "8E2", "8O2"}
    assert max(len(a.slaves) for a in (*p.attempts, *deep.attempts)) == 16


def test_a_deep_plan_has_nothing_for_can():
    p = search.plan(
        ["gs_usb", "socketcan"],
        {},
        channels=listing(gs_usb=[Channel("0", "0  a")], socketcan=[Channel("can0", "can0  (UP)")]),
        bitrate_of=lambda c: ONE_M,
        deep=True,
    )
    assert p.attempts == () and p.skipped == ()


def test_the_time_a_plan_takes_counts_one_wait_per_slave_id():
    p = search.plan(["uart"], {}, channels=UART)
    deep = search.plan(["uart"], {}, channels=UART, deep=True)
    assert 2 < search.seconds(stage(p, 1)) < 4
    assert 180 < search.seconds(p.attempts) < 300
    assert 20 * 60 < search.seconds(deep.attempts) < 35 * 60


def test_every_backend_is_planned_in_the_order_given():
    p = search.plan(
        ["socketcan", "uart"],
        {},
        channels=listing(socketcan=[Channel("can0", "can0  (UP)")], uart=[Channel("/dev/ttyUSB0", "u")]),
        bitrate_of=lambda c: ONE_M,
    )
    assert [a.backend for a in p.attempts][:2] == ["socketcan", "uart"]
    assert [a.stage for a in p.attempts] == sorted(a.stage for a in p.attempts)


def two_ports(**kw):
    return search.plan(
        ["uart"],
        {},
        channels=listing(uart=[Channel("/dev/ttyS4", "s4"), Channel("/dev/ttyUSB0", "usb")]),
        **kw,
    )


def test_every_channel_gets_a_stage_before_any_channel_gets_the_next():
    """A port with nothing on it must not hold up the port with the drive for minutes."""
    order = [(a.stage, a.channel) for a in two_ports().attempts]
    assert order == sorted(order, key=lambda x: x[0])
    assert {c for s, c in order if s == 1} == {"/dev/ttyS4", "/dev/ttyUSB0"}


def test_a_find_in_a_stage_ends_the_search_after_that_stage():
    asked = []

    def probe(a):
        asked.append((a.stage, a.channel))
        if a.channel == "/dev/ttyUSB0" and a.stage == 2 and 9 in a.slaves and a.rate == 19200:
            return search.Found(a, (9,), 9)
        return None

    out, _ = run(two_ports(), probe)
    assert {s for s, _ in asked} == {1, 2}  # stage 2 is finished for the other port, stage 3 never starts
    assert ("/dev/ttyS4", 2) in {(c, s) for s, c in asked}
    assert [o.label for o in out] == ["usb"] and out[0].found.slave == 9


def test_a_port_that_never_opens_is_left_out_of_the_later_stages():
    calls = []

    def probe(a):
        calls.append(a.channel)
        if a.channel == "/dev/ttyS4":
            raise OSError("cannot open serial port /dev/ttyS4: busy")
        return None

    out, _ = run(two_ports(), probe)
    assert calls.count("/dev/ttyS4") == 12  # its stage 1 only
    notes = {o.label: o.note for o in out}
    assert "busy" in notes["s4"] and notes["usb"].startswith("已試：RTU／ASCII，鮑率 230400")
    assert "格式 8N1 等 12 種，站號 1-32, 255" in notes["usb"]


def plan_two_channels(**saved):
    return search.plan(
        ["gs_usb"],
        saved,
        channels=listing(gs_usb=[Channel("0", "0  a"), Channel("1", "1  b")]),
    )


def run(plan, probe, cancelled=lambda: False):
    seen = []
    return search.run(plan, probe, cancelled, seen.append), seen


def test_a_channel_stops_at_its_first_find_and_the_others_still_run():
    asked = []

    def probe(a):
        asked.append((a.channel, a.rate))
        return [6] if (a.channel, a.rate) in {("0", K500), ("1", K125)} else []

    out, seen = run(plan_two_channels(), probe)
    assert [o.found.attempt.rate for o in out] == [K500, K125]
    assert out[0].found.ids == (6,)
    assert asked == [("0", ONE_M), ("0", K500), ("1", ONE_M), ("1", K500), ("1", K250), ("1", K125)]
    assert [(a.channel, a.rate) for a in seen] == asked


def test_an_error_on_one_channel_is_recorded_and_the_next_channel_goes_on():
    def probe(a):
        if a.channel == "0":
            raise OSError("cannot open gs_usb channel 0: busy")
        return [6]

    out, _ = run(plan_two_channels(), probe)
    assert [(o.found.attempt.channel, o.found.attempt.rate) for o in out] == [("1", ONE_M)]


def test_an_error_at_one_rate_does_not_skip_the_other_rates():
    """gs_usb at a wrong bitrate may raise on send (no ACK); the right rate must still be tried."""

    def probe(a):
        if a.rate == ONE_M:
            raise OSError("Transmit buffer full")
        return [6] if a.channel == "0" else []

    out, _ = run(plan_two_channels(), probe)
    assert out[0].found is not None and out[0].found.attempt.rate != ONE_M


def test_cancel_stops_before_the_next_attempt():
    calls = []

    def probe(a):
        calls.append(a)
        return []

    out, seen = run(plan_two_channels(), probe, cancelled=lambda: len(calls) == 3)
    assert len(calls) == 3 and len(seen) == 3
    assert out == []


def test_cancel_keeps_the_finds_made_before_it():
    calls = []

    def probe(a):
        calls.append(a)
        return [6] if a.channel == "0" else []

    out, _ = run(plan_two_channels(), probe, cancelled=lambda: len(calls) == 1)
    assert [o.found.attempt.channel for o in out] == ["0"]


def test_nothing_found_says_which_rates_were_tried():
    out, _ = run(plan_two_channels(), lambda a: [])
    assert [o.found for o in out] == [None, None]
    assert out[0].note == "已試：1M, 500K, 250K, 125K, 100K" and out[0].label == "0  a"


def test_socketcan_nothing_found_says_the_system_sets_the_bitrate():
    p = search.plan(
        ["socketcan"],
        {},
        channels=listing(socketcan=[Channel("can0", "can0  (UP)")]),
        bitrate_of=lambda c: K500,
    )
    out, seen = run(p, lambda a: [])
    assert len(seen) == 1 and len(out) == 1
    assert "系統設定（500K）" in out[0].note and "sudo ip link set can0 down" in out[0].note
    assert "bitrate 1000000" in out[0].note and "bitrate 500000" not in out[0].note


@pytest.mark.parametrize(
    "attempt, ids, values",
    [
        (
            Attempt("gs_usb", "0", "0  a", K250, "can"),
            (3, 6),
            {"backend": "gs_usb", "channel": "0  a", "bitrate": str(K250), "nodes": "3,6"},
        ),
        (
            Attempt("uart", "/dev/ttyUSB0", "u", 57600, "ascii"),
            (6,),
            {
                "backend": "uart",
                "channel": "u",
                "baud": "57600",
                "protocol": "ascii",
                "bytesize": "8",
                "parity": "N",
                "stopbits": "1",
                "slave": "255",
            },
        ),
    ],
)
def test_form_values_fill_every_field_of_the_find(attempt, ids, values):
    assert search.form_values(search.Found(attempt, ids, 255 if attempt.uart else 0)) == values


def test_a_uart_find_fills_its_framing_and_the_slave_id_that_answered():
    a = Attempt("uart", "/dev/ttyUSB0", "u", 19200, "ascii", 7, "E", 2, (1, 2, 3), 4)
    found = search.Found(a, (3,), 3)
    values = search.form_values(found)
    assert (values["bytesize"], values["parity"], values["stopbits"], values["slave"]) == ("7", "E", "2", "3")
    assert search.found_line(found) == "ttyUSB0　ASCII　鮑率 19200　7E2　站號 3　ID 3"
    assert (
        search.found_line(search.Found(a, (), 3)) == "ttyUSB0　ASCII　鮑率 19200　7E2　站號 3"
    )  # it refused the 09-19 read


@pytest.mark.parametrize(
    "channel, label, port",
    [
        (
            "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5ACB042037-if00",
            "/dev/serial/by-id/usb-1a86_USB_Single_Serial_5ACB042037-if00  (/dev/ttyACM0  USB Single Serial)",
            "ttyACM0",
        ),
        ("/dev/ttyUSB1", "/dev/ttyUSB1", "ttyUSB1"),
        ("COM3", "COM3  (USB Serial Device)", "COM3"),
    ],
)
def test_a_uart_find_names_the_port_short(channel, label, port):
    found = search.Found(Attempt("uart", channel, label, 115200, "rtu"), (6,), 255)
    assert search.found_line(found) == f"{port}　RTU　鮑率 115200　8N1　站號 255　ID 6"


def test_progress_and_line_texts():
    can = Attempt("socketcan", "can0", "can0  (UP)", K500, "can")
    uart = Attempt("uart", "/dev/ttyUSB0", "u", 9600, "rtu", slaves=(1, 2, 3, 17, 255))
    assert search.progress_text(can) == "搜尋中：can0　500K"
    assert search.progress_text(uart) == "搜尋中：/dev/ttyUSB0　RTU 9600 8N1　站號 1-3, 17, 255"
    assert search.rate_text(uart) == "RTU 9600"
    assert search.found_line(search.Found(can, (3, 6))) == "can0  (UP)　500K　Node 3, 6"


@pytest.fixture
def fast_mock(monkeypatch):
    """Mock drives in place of adapters; a wrong CAN rate waits 0.02 s for the replies instead of 0.3."""
    from dexmart_hmi import app as app_mod

    monkeypatch.setattr(app_mod, "SCAN_WAIT", 0.02)
    monkeypatch.setattr("dexmart.transport.modbus_serial.probe_seconds", lambda baud, ascii: 0.0)
    yield app_mod
    app_mod.close_probes()


BASE = {"nodes": "6", "bitrate": ONE_M, "baud": 115200, "protocol": "rtu"}


def mock_search(app_mod, plan):
    return search.run(plan, lambda a: app_mod.probe_attempt(a, BASE), lambda: False, id)


def test_mock_can_is_found_only_at_the_drives_bitrate(fast_mock, monkeypatch):
    monkeypatch.setattr(fast_mock, "MOCK_LINK", fast_mock.MockLink(bitrate=K250))
    p = search.plan(["mock"], {"backend": "mock", "channel": "0", "bitrate": ONE_M})
    tried = []
    out = search.run(p, lambda a: tried.append(a.rate) or fast_mock.probe_attempt(a, BASE), lambda: False, id)
    assert tried == [ONE_M, K500, K250]
    assert out[0].found.attempt.rate == K250 and out[0].found.ids == (6,)


def test_mock_can_with_no_link_set_answers_at_the_first_rate(fast_mock):
    p = search.plan(["mock"], {"backend": "mock", "channel": "0", "bitrate": K125})
    assert mock_search(fast_mock, p)[0].found.attempt.rate == K125


def test_a_can_scan_finds_a_node_above_32(fast_mock):
    s = {**BASE, "backend": "mock", "channel": "0", "nodes": "3,100,127"}
    assert fast_mock.scan_nodes(s) == [3, 100, 127]


def test_a_mock_search_does_not_invent_127_nodes(fast_mock):
    assert fast_mock.scan_nodes({**BASE, "backend": "mock", "channel": "0", "nodes": "3,6"}) == [3, 6]


def uart_plan(**saved):
    return search.plan(["mock-uart"], {"backend": "mock-uart", "channel": "mock", **saved})


def test_mock_uart_is_found_at_the_drives_baud_and_protocol(fast_mock, monkeypatch):
    monkeypatch.setattr(fast_mock, "MOCK_LINK", fast_mock.MockLink(baud=57600, protocol="ascii"))
    found = mock_search(fast_mock, uart_plan(baud=115200, protocol="rtu"))[0].found
    assert (found.attempt.protocol, found.attempt.rate, found.ids, found.attempt.stage) == (
        "ascii",
        57600,
        (6,),
        1,
    )
    assert search.form_values(found)["slave"] == "255"


def test_mock_uart_with_a_changed_slave_id_is_found_in_stage_2(fast_mock, monkeypatch):
    monkeypatch.setattr(fast_mock, "MOCK_LINK", fast_mock.MockLink(baud=19200, protocol="rtu", slave=23))
    found = mock_search(fast_mock, uart_plan())[0].found
    assert (found.attempt.stage, found.slave, found.attempt.rate, found.ids) == (2, 23, 19200, (6,))


def test_mock_uart_at_the_rs232_id_is_found_in_stage_1(fast_mock, monkeypatch):
    monkeypatch.setattr(fast_mock, "MOCK_LINK", fast_mock.MockLink(baud=9600, protocol="rtu", slave=17))
    found = mock_search(fast_mock, uart_plan())[0].found
    assert (found.attempt.stage, found.slave) == (1, 17)


def test_mock_uart_with_parity_is_found_in_stage_3(fast_mock, monkeypatch):
    link = fast_mock.MockLink(baud=38400, protocol="rtu", line=(8, "E", 1))
    monkeypatch.setattr(fast_mock, "MOCK_LINK", link)
    found = mock_search(fast_mock, uart_plan())[0].found
    assert (found.attempt.stage, found.attempt.line, found.slave) == (3, "8E1", 255)
    values = search.form_values(found)
    assert (values["baud"], values["parity"], values["bytesize"], values["stopbits"]) == (
        "38400",
        "E",
        "8",
        "1",
    )


def test_mock_uart_7_bit_ascii_with_a_changed_id_is_found_in_stage_4(fast_mock, monkeypatch):
    link = fast_mock.MockLink(baud=9600, protocol="ascii", line=(7, "O", 2), slave=31)
    monkeypatch.setattr(fast_mock, "MOCK_LINK", link)
    found = mock_search(fast_mock, uart_plan())[0].found
    assert (found.attempt.stage, found.attempt.line, found.slave, found.attempt.protocol) == (
        4,
        "7O2",
        31,
        "ascii",
    )


def test_mock_uart_above_id_32_needs_the_deep_search(fast_mock, monkeypatch):
    monkeypatch.setattr(fast_mock, "MOCK_LINK", fast_mock.MockLink(baud=115200, protocol="rtu", slave=200))
    out = mock_search(fast_mock, uart_plan())
    assert out[0].found is None and "站號 1-32, 255" in out[0].note
    deep = search.plan(["mock-uart"], {"backend": "mock-uart", "channel": "mock"}, deep=True)
    found = mock_search(fast_mock, deep)[0].found
    assert (found.attempt.stage, found.slave, found.attempt.rate) == (5, 200, 115200)


def test_mock_uart_nothing_found_lists_what_was_tried(fast_mock, monkeypatch):
    monkeypatch.setattr(fast_mock, "MOCK_LINK", fast_mock.MockLink(baud=4800, protocol="rtu"))
    out = mock_search(fast_mock, uart_plan())
    assert out[0].found is None
    assert out[0].note == (
        "已試：RTU／ASCII，鮑率 230400, 115200, 57600, 38400, 19200, 9600，格式 8N1 等 12 種，站號 1-32, 255"
    )


def test_a_search_keeps_one_port_open_and_closes_it_at_the_end(fast_mock, monkeypatch):
    monkeypatch.setattr(fast_mock, "MOCK_LINK", fast_mock.MockLink(baud=9600, protocol="rtu"))
    mock_search(fast_mock, uart_plan())
    (probe,) = fast_mock._LINE_PROBES.values()
    port = probe._port
    fast_mock.close_probes()
    assert port.closed and not fast_mock._LINE_PROBES


def candidate(a, slave=9):
    return search.Found(a, (), slave, candidate=True)


def test_a_candidate_does_not_end_the_search_and_a_later_drive_wins():
    asked = []

    def probe(a):
        asked.append((a.stage, a.channel))
        if a.channel == "/dev/ttyUSB0" and a.stage == 1:
            return candidate(a)
        if a.channel == "/dev/ttyS4" and a.stage == 3:
            return search.Found(a, (6,), 255)
        return None

    out, _ = run(two_ports(), probe)
    assert {s for s, _ in asked} == {1, 2, 3}
    assert [(o.label, o.found.candidate, o.found.ids) for o in out] == [("s4", False, (6,))]


def test_a_search_that_found_only_candidates_returns_them_at_the_end():
    asked = []

    def probe(a):
        asked.append(a.stage)
        return candidate(a, 9) if a.channel == "/dev/ttyUSB0" and a.rate == 9600 else None

    out, _ = run(two_ports(), probe)
    assert set(asked) == {1, 2, 3, 4}
    by_label = {o.label: o for o in out}
    assert by_label["usb"].found.candidate and by_label["usb"].found.slave == 9
    assert by_label["usb"].found.attempt.stage == 1
    assert by_label["s4"].found is None and by_label["s4"].note.startswith("已試：")


def test_a_cancelled_search_returns_the_candidates_seen_so_far():
    calls = []

    def probe(a):
        calls.append(a)
        return candidate(a)

    out, _ = run(two_ports(), probe, cancelled=lambda: len(calls) == 13)  # s4's stage 1, then one on usb
    assert [(o.label, o.found.candidate, o.found.slave) for o in out] == [("s4", True, 9), ("usb", True, 9)]
    assert search.opened_channels(out) == frozenset({("uart", "/dev/ttyS4"), ("uart", "/dev/ttyUSB0")})


def test_a_cancelled_search_that_found_a_drive_drops_the_candidates():
    calls = []

    def probe(a):
        calls.append(a)
        return search.Found(a, (6,), 255) if a.channel == "/dev/ttyUSB0" else candidate(a)

    out, _ = run(two_ports(), probe, cancelled=lambda: len(calls) == 13)  # s4's stage 1, then one on usb
    assert [(o.label, o.found.candidate) for o in out] == [("usb", False)]


def test_a_candidate_channel_still_says_what_was_tried():
    out, _ = run(two_ports(), lambda a: candidate(a) if a.channel == "/dev/ttyUSB0" else None)
    by_label = {o.label: o for o in out}
    assert by_label["usb"].found.candidate and by_label["usb"].note.startswith("已試：RTU／ASCII")


def test_a_normal_find_is_not_a_candidate():
    assert search.Found(Attempt("uart", "u", "u", 9600, "rtu"), (6,), 9).candidate is False


def test_a_channel_that_opened_says_so_and_one_that_never_opened_does_not():
    def probe(a):
        if a.channel == "/dev/ttyS4":
            raise OSError("cannot open serial port /dev/ttyS4: busy")
        return None

    out, _ = run(two_ports(), probe)
    assert {o.label: o.opened for o in out} == {"s4": False, "usb": True}
    assert search.opened_channels(out) == frozenset({("uart", "/dev/ttyUSB0")})


def test_a_deep_plan_can_be_limited_to_some_channels():
    only = frozenset({("uart", "/dev/ttyUSB0")})
    assert {a.channel for a in two_ports(deep=True).attempts} == {"/dev/ttyS4", "/dev/ttyUSB0"}
    assert {a.channel for a in two_ports(deep=True, only=only).attempts} == {"/dev/ttyUSB0"}
    assert two_ports(deep=True, only=frozenset()).attempts == ()
