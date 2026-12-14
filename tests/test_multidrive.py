import pytest

from dexmart import multidrive as md
from dexmart import pdo
from dexmart.errors import ClosedBeforeSendError, ConfigError, SafetyError


def test_command_codes():
    # CANopen v8 §15.1 (Multi-Drive, NoEcho = Echo + 100) and §15.2 (Lite)
    assert md.code("JG") == 10 and md.code("JG", echo=False) == 110
    assert md.code("NULL") == 99 and md.code("CMA") == 16 and md.code("SO") == 30
    assert md.code("JG", lite=True) == 1 and md.code("NET_IO", lite=True) == 0x14
    with pytest.raises(ConfigError):
        md.code("JG", echo=False, lite=True)  # §15.2 lists no NoEcho codes
    for name in ("SO", "NULL"):  # 130 and 199 do not fit the 8-bit signed CMD mapping
        with pytest.raises(ConfigError, match="8-bit"):
            md.code(name, echo=False)
    with pytest.raises(ConfigError):
        md.code("CMA", lite=True)


def test_split32():
    assert md.split32(0x12345678) == (0x1234, 0x5678)
    assert md.split32(-1) == (-1, -1)
    assert md.split32(-2) == (-1, -2)
    assert md.split32(0x0000FFFF) == (0, -1)
    for bad in (1 << 31, -(1 << 31) - 1, 1.5, True):
        with pytest.raises(ConfigError):
            md.split32(bad)


@pytest.fixture
def md_rig(rig):
    controller, motor, drive = rig
    drive.ram[(1, 11)] = 2  # position mode: MultiCMD mapping applies (§16)
    controller.nmt_start(6, confirm=True)
    return controller, motor, drive


def test_prepare_refuses_in_mit_mode(rig):
    controller, motor, drive = rig
    with pytest.raises(SafetyError, match="01-11"):
        motor.multidrive().prepare()


def test_prepare_finds_default_rpdos(md_rig):
    controller, motor, drive = md_rig
    assert motor.multidrive().prepare() == 1
    assert motor.multidrive_lite().prepare() == 4


def test_prepare_refuses_unknown_mapping(md_rig):
    controller, motor, drive = md_rig
    controller.nmt_pre_operational(6, confirm=True)
    motor.set_pdo_mapping("rpdo", 1, [pdo.MapEntry(0x3014, 0, 16)], confirm=True)
    with pytest.raises(SafetyError, match="Multi-Drive mapping"):
        motor.multidrive().prepare()


def test_command_flow_and_echo(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(100)
    m.null()
    echo = m.wait_echo(1.0)
    assert echo.values[(0x3046, 1)] == 6  # servo off until SVON
    with pytest.raises(SafetyError, match="confirm"):
        m.svon()
    m.svon(confirm=True)
    m.jog(60, confirm=True)
    echo = m.wait_echo(1.0, after_seq=echo.seq + 1)  # the echo shows the state before JG (bench round 3)
    assert echo.values[(0x3046, 5)] == 0 and echo.values[(0x3046, 1)] == 7  # servo on (SVON took effect)
    m.istop()
    echo = m.wait_echo(1.0, after_seq=echo.seq)
    assert echo.values[(0x3046, 5)] == 60 and echo.values[(0x3046, 1)] == 2  # JG took effect
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 0 and drive.od[(0x3046, 5)] == 0


def test_position_commands_split_32_bits(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.move_absolute(0x12345678, confirm=True)
    assert drive.rpdo_log[-1][1] == {(0x3051, 1): 16, (0x3051, 2): 0x1234, (0x3051, 3): 0x5678}
    m.move_relative(-2, confirm=True, echo=False)
    assert drive.rpdo_log[-1][1] == {(0x3051, 1): 115, (0x3051, 2): 0xFFFF, (0x3051, 3): 0xFFFE}


def test_lite(md_rig):
    controller, motor, drive = md_rig
    lite = motor.multidrive_lite()
    lite.prepare()
    lite.set_speed_limit(100)
    lite.jog(-100, confirm=True)
    assert drive.rpdo_log[-1] == (4, {(0x305B, 1): 1, (0x305B, 2): 0xFF9C})
    with pytest.raises(ConfigError):
        lite.move_absolute(10, confirm=True)


def test_stops_work_when_writes_are_blocked(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(100)
    m.svon(confirm=True)
    motor._write_blocked = True  # e.g. after a timed-out parameter write
    with pytest.raises(SafetyError, match="result unknown"):
        m.jog(60, confirm=True)
    m.free()  # a stop is never gated
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 5


def test_close_sends_free_after_motion(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(100)
    m.jog(60, confirm=True)
    controller.close()
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 5


@pytest.mark.parametrize("same", [True, False])
def test_any_write_to_the_rpdo_takes_its_stop_until_prepare(md_rig, same):
    """Codex 8798c91: guessing which writes change the RPDO sent a stale FREE. Every accepted write drops it."""
    controller, motor, drive = md_rig
    m = motor.multidrive()
    n = m.prepare()
    m.set_speed_limit(100)
    entries = list(md.MULTI_DRIVE_MAPPING.entries)
    controller.nmt_pre_operational(6, confirm=True)
    motor.set_pdo_mapping("rpdo", n, entries if same else entries[::-1], confirm=True)
    controller.nmt_start(6, confirm=True)
    with pytest.raises(SafetyError, match="prepare"):
        m.jog(60, confirm=True)
    start = len(controller.transport.sent)
    controller.run_stops([motor])
    assert pdo.default_cob_id("rpdo", n, 6) not in [f.can_id for f in controller.transport.sent[start:]]
    if same:
        assert m.prepare() == n
        m.jog(60, confirm=True)
        assert controller.run_stops([motor]) == {}
        assert drive.rpdo_log[-1][1][(0x3051, 1)] == 5


def test_a_write_closed_before_send_keeps_the_rpdo(md_rig):
    """Codex 2cec0f2: close() can refuse the download before it is sent; its FREE must still go out."""
    controller, motor, drive = md_rig
    m = motor.multidrive()
    n = m.prepare()
    with pytest.raises(ClosedBeforeSendError), md.rpdo_object_download(motor, 0x1600 + n - 1):
        raise ClosedBeforeSendError("closing")
    assert (m.rpdo, m.prepared) == (n, True)


def test_commands_need_prepare(md_rig):
    controller, motor, drive = md_rig
    with pytest.raises(SafetyError, match="prepare"):
        motor.multidrive().free()


def test_data_words_are_signed_16(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(0x8000)
    with pytest.raises(ConfigError):
        m.jog(40000, confirm=True)  # would go out as -25536 r/min (§9.4: signed16)
    m.jog(-0x8000, confirm=True)
    assert drive.rpdo_log[-1][1][(0x3051, 3)] == 0x8000  # the mock logs the raw word


def test_net_io_bitmask_is_sent_as_its_signed_word(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.net_io(0x8001, confirm=True)
    assert drive.rpdo_log[-1][1][(0x3051, 3)] == 0x8001  # same wire bits, signed on the API side
    with pytest.raises(ConfigError):
        m.net_io(0x10000, confirm=True)


def _md_net_io_frames(drive, lite):
    key = (0x305B, 1) if lite else (0x3051, 1)
    return [v for _, v in drive.rpdo_log if v.get(key) == 0x14]


def _sdo_x_writes(controller, since=0):
    return [
        int.from_bytes(f.data[4:6], "little")
        for f in controller.transport.sent[since:]
        if f.can_id == 0x606 and f.data[0] >> 5 == 1 and f.data[1:3] == (0x3014).to_bytes(2, "little")
    ]


@pytest.mark.parametrize("lite", [False, True])
def test_a_multidrive_net_io_waiting_for_a_stop_whose_x_0_got_no_reply_is_refused(md_rig, monkeypatch, lite):
    import threading
    import time

    from dexmart.errors import SdoTimeoutError

    controller, motor, drive = md_rig
    m = motor.multidrive_lite() if lite else motor.multidrive()
    m.prepare()
    motor.write_net_io(1, confirm=True)
    in_stop = threading.Event()

    def lost(index, sub, value, **kwargs):
        in_stop.set()
        time.sleep(0.3)
        raise SdoTimeoutError("no reply")

    monkeypatch.setattr(motor._sdo, "write_u16", lost)
    stopper = threading.Thread(target=lambda: controller.run_stops([motor]))
    stopper.start()
    in_stop.wait(2.0)
    errors: list = []

    def sender():
        try:
            m.net_io(1, confirm=True)
        except SafetyError as exc:
            errors.append(exc)

    thread = threading.Thread(target=sender)
    thread.start()
    stopper.join(5)
    thread.join(5)
    assert errors and "result unknown" in str(errors[0]) and _md_net_io_frames(drive, lite) == []


@pytest.mark.parametrize("lite", [False, True])
def test_the_stops_clear_x_a_multidrive_net_io_switched_on(md_rig, lite):
    controller, motor, drive = md_rig
    m = motor.multidrive_lite() if lite else motor.multidrive()
    m.prepare()
    m.net_io(1, confirm=True)
    sent = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {} and _sdo_x_writes(controller, sent) == [0]


def test_a_refused_multidrive_net_io_x_0_where_09_16_is_another_parameter_leaves_the_stops_quiet(
    md_rig, monkeypatch
):
    from dataclasses import replace

    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    row = motor.driver.params["09-16"]
    monkeypatch.setitem(motor.driver.params, "09-16", replace(row, category="Common"))
    drive.ram[(9, 16)] = 5
    with pytest.raises(SafetyError, match="Net IO ON logic"):
        m.net_io(0, confirm=True)
    assert controller.run_stops([motor]) == {}


def test_a_multidrive_net_io_x_0_before_prepare_reads_nothing(md_rig):
    controller, motor, drive = md_rig
    sent = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="prepare"):
        motor.multidrive().net_io(0, confirm=True)
    assert controller.transport.sent[sent:] == []


@pytest.mark.parametrize("lite", [False, True])
def test_a_multidrive_net_io_x_0_is_refused_under_inverted_09_16_logic(md_rig, lite):
    controller, motor, drive = md_rig
    m = motor.multidrive_lite() if lite else motor.multidrive()
    m.prepare()
    drive.ram[(9, 16)] = 1
    with pytest.raises(SafetyError, match="09-16"):
        m.net_io(0, confirm=True)
    assert _md_net_io_frames(drive, lite) == []


@pytest.mark.parametrize("lite", [False, True])
def test_a_multidrive_net_io_x_0_leaves_the_stop_clearing_x_by_sdo(md_rig, lite):
    controller, motor, drive = md_rig
    m = motor.multidrive_lite() if lite else motor.multidrive()
    m.prepare()
    motor.write_net_io(1, confirm=True)
    m.net_io(0, confirm=True)
    sent = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {} and _sdo_x_writes(controller, sent) == [0]


def test_a_multidrive_net_io_the_transport_failed_blocks_writes(md_rig, monkeypatch):
    from dexmart.errors import TransportError

    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    motor.write_net_io(1, confirm=True)

    def failed(frame, **kwargs):
        raise TransportError("ENOBUFS")

    monkeypatch.setattr(motor._session, "send", failed)
    with pytest.raises(TransportError):
        m.net_io(0, confirm=True)
    monkeypatch.undo()
    with pytest.raises(SafetyError, match="result unknown"):
        m.net_io(1, confirm=True)
    assert _md_net_io_frames(drive, False) == []


def test_a_multidrive_stop_during_the_net_io_09_16_read_refuses_it(md_rig, monkeypatch):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    read = motor._net_io_logic

    def stopped_meanwhile():
        m.free()
        return read()

    monkeypatch.setattr(motor, "_net_io_logic", stopped_meanwhile)
    with pytest.raises(SafetyError, match="stop was sent"):
        m.net_io(1, confirm=True)
    monkeypatch.undo()
    assert _md_net_io_frames(drive, False) == []
    assert controller.run_stops([motor]) == {} and _sdo_x_writes(controller) == []


def test_a_multidrive_net_io_refused_by_a_closing_session_leaves_no_x_for_the_stop(md_rig, monkeypatch):
    from dexmart.errors import SessionClosedError

    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    read = motor._net_io_logic

    def closing_meanwhile():
        motor._session._control_stopped.set()
        return read()

    monkeypatch.setattr(motor, "_net_io_logic", closing_meanwhile)
    with pytest.raises(SessionClosedError):
        m.net_io(1, confirm=True)
    monkeypatch.undo()
    motor._session._control_stopped.clear()
    assert _md_net_io_frames(drive, False) == []
    assert controller.run_stops([motor]) == {} and _sdo_x_writes(controller) == []


def test_a_multidrive_net_io_that_failed_after_its_frame_went_out_leaves_x_for_the_stop(md_rig, monkeypatch):
    from dexmart.errors import SessionClosedError

    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    send = motor._session.send

    def stopped_after_the_send(frame, **kwargs):
        send(frame, **kwargs)
        m.free()

        def closed(frame):
            raise SessionClosedError("session is closed")

        monkeypatch.setattr(motor._session, "send_best_effort", closed)

    monkeypatch.setattr(motor._session, "send", stopped_after_the_send)
    with pytest.raises(SessionClosedError):
        m.net_io(1, confirm=True)
    monkeypatch.undo()
    assert _md_net_io_frames(drive, False) != []
    sent = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {} and _sdo_x_writes(controller, sent) == [0]


@pytest.mark.parametrize("bits", [0, 1])
def test_a_lite_net_io_refused_before_sending_leaves_no_x_for_the_stop(md_rig, bits):
    controller, motor, drive = md_rig
    m = motor.multidrive_lite()
    m.prepare()
    with pytest.raises(ConfigError, match="NoEcho"):
        m.net_io(bits, confirm=True, echo=False)
    assert controller.run_stops([motor]) == {} and _sdo_x_writes(controller) == []


def test_a_multidrive_net_io_after_its_stop_began_is_not_sent(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    with pytest.raises(SafetyError, match="stopped"):
        m.net_io(1, confirm=True, stop=lambda: True)
    assert _md_net_io_frames(drive, False) == []
    assert controller.run_stops([motor]) == {} and _sdo_x_writes(controller) == []


@pytest.mark.parametrize(
    "lite, call",
    [
        (False, lambda m, s: m.svon(confirm=True, stop=s)),
        (False, lambda m, s: m.alarm_reset(confirm=True, stop=s)),
        (False, lambda m, s: m.jog(60, confirm=True, stop=s)),
        (False, lambda m, s: m.move_absolute(100, confirm=True, stop=s)),
        (False, lambda m, s: m.move_relative(100, confirm=True, stop=s)),
        (False, lambda m, s: m.interrupt_move(100, confirm=True, stop=s)),
        (False, lambda m, s: m.set_position(100, confirm=True, stop=s)),
        (False, lambda m, s: m.set_origin(100, confirm=True, stop=s)),
        (True, lambda m, s: m.svon(confirm=True, stop=s)),
        (True, lambda m, s: m.alarm_reset(confirm=True, stop=s)),
        (True, lambda m, s: m.jog(60, confirm=True, stop=s)),
    ],
)
def test_a_multidrive_motion_command_is_not_sent_once_stop_says_so(md_rig, lite, call):
    controller, motor, drive = md_rig
    m = motor.multidrive_lite() if lite else motor.multidrive()
    m.prepare()
    m.set_speed_limit(100)
    with pytest.raises(SafetyError, match="stopped before"):
        call(m, lambda: True)
    assert drive.rpdo_log == [] and not m.motion_sent
    call(m, lambda: False)
    assert len(drive.rpdo_log) == 1


def test_motion_refused_when_the_rpdo_mapping_changed_after_prepare(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(100)
    motor._pdo_maps[("rpdo", 1)] = (pdo.PdoMapping((pdo.MapEntry(0x3051, 1, 8),)), frozenset())
    with pytest.raises(SafetyError, match="mapping"):
        m.jog(60, confirm=True)


def test_prepare_refuses_a_disabled_or_moved_rpdo(md_rig):
    controller, motor, drive = md_rig
    drive.od[(0x1400, 1)] = 0x80000206  # valid bit set: RPDO1 disabled
    with pytest.raises(SafetyError, match="disabled or not the default"):
        motor.multidrive().prepare()
    drive.od[(0x1400, 1)] = 0x306  # moved to another COB-ID
    with pytest.raises(SafetyError, match="disabled or not the default"):
        motor.multidrive().prepare()


def test_01_11_write_and_reset_clear_prepared_but_stops_still_work(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(100)
    m.svon(confirm=True)
    motor.write_raw("01-11", 2, "ram")  # same value, still a mode write
    with pytest.raises(SafetyError, match="prepare"):
        m.jog(10, confirm=True)
    m.free()  # stops keep the RPDO found by prepare()
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 5
    with pytest.raises(SafetyError, match="not applied"):
        m.prepare()  # RAM 01-11 written but not applied yet (C2)
    motor.configure(confirm=True)
    m.prepare()
    controller.nmt_reset_node(6, confirm=True)
    assert not m.prepared


def test_alarm_reset_counts_as_motion_for_close(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    with pytest.raises(SafetyError, match="confirm"):
        m.alarm_reset()  # whether the drive resumes after ALM-RST is UNKNOWN (g18)
    m.alarm_reset(confirm=True)
    assert m.motion_sent
    controller.close()
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 5  # FREE on close


def test_jog_needs_a_caller_speed_limit(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    with pytest.raises(SafetyError, match="set_speed_limit"):
        m.jog(60, confirm=True)
    for bad in (0, -5, 1.5, True):
        with pytest.raises(ConfigError):
            m.set_speed_limit(bad)
    m.set_speed_limit(60)
    with pytest.raises(SafetyError, match="exceeds"):
        m.jog(-61, confirm=True)
    m.jog(-60, confirm=True)
    assert drive.rpdo_log[-1][1][(0x3051, 3)] == 0xFFC4


def test_lite_duty_mode_caps_jog_at_100_percent(md_rig):
    controller, motor, drive = md_rig
    drive.ram[(1, 11)] = 1  # Duty mode (§16): Lite JG DATA is 0.1 % (§15.2)
    lite = motor.multidrive_lite()
    lite.prepare()
    lite.set_speed_limit(2000)
    with pytest.raises(SafetyError, match="duty"):
        lite.jog(1001, confirm=True)
    lite.jog(1000, confirm=True)


def test_lite_speed_mode_counts_small_jogs_as_60_rpm(md_rig):
    controller, motor, drive = md_rig
    drive.ram[(1, 11)] = 0  # Speed mode: any |DATA| < 60 runs at 60 r/min (§15.2)
    lite = motor.multidrive_lite()
    lite.prepare()
    lite.set_speed_limit(30)
    with pytest.raises(SafetyError, match="exceeds"):
        lite.jog(10, confirm=True)
    lite.jog(0, confirm=True)  # stop is always allowed


def test_jog_rechecks_prepared_under_the_op_lock(md_rig):
    import threading

    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(100)
    sent = len(drive.rpdo_log)
    errors, waiting, real = [], threading.Event(), motor._op_lock

    class Probe:  # signals when jog() reaches the lock, past its early checks
        def __enter__(self):
            waiting.set()
            return real.__enter__()

        def __exit__(self, *exc):
            return real.__exit__(*exc)

    def jog():
        try:
            m.jog(60, confirm=True)
        except SafetyError as exc:
            errors.append(exc)

    with real:  # a configure() holds the lock while it changes the mode (N4)
        motor._op_lock = Probe()
        t = threading.Thread(target=jog)
        t.start()
        assert waiting.wait(2)
        m.prepared = False  # what _invalidate_modes() does to this object
    t.join(2)
    motor._op_lock = real
    assert errors and "prepare" in str(errors[0]) and len(drive.rpdo_log) == sent


@pytest.mark.parametrize("lite", [False, True])
def test_failed_stop_keeps_motion_active_until_a_stop_is_sent(md_rig, monkeypatch, lite):
    controller, motor, _drive = md_rig
    commands = motor.multidrive_lite() if lite else motor.multidrive()
    commands.prepare()
    commands.svon(confirm=True)

    def offline(frame):
        assert commands.running
        raise OSError("adapter offline")

    with monkeypatch.context() as patch:
        patch.setattr(controller.transport, "send", offline)
        errors = controller.run_stops([motor])
        assert "adapter offline" in errors[motor.node][0]
        assert commands.running
    assert controller.run_stops([motor]) == {}
    assert not commands.running


def test_a_new_run_during_stop_delivery_stays_active(md_rig, monkeypatch):
    _controller, motor, _drive = md_rig
    commands = motor.multidrive()
    commands.prepare()
    commands.svon(confirm=True)
    send = motor._session.send_best_effort

    def send_then_restart(frame):
        send(frame)
        commands.svon(confirm=True)

    monkeypatch.setattr(motor._session, "send_best_effort", send_then_restart)
    commands.free()
    assert commands.running


def test_free_landing_during_a_jog_is_resent(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(100)
    real = motor._send_rpdo  # the Multi-Drive object's private path (the public one keeps the gate)

    def send_rpdo(*a, **k):  # another thread's FREE lands after jog's checks, before its RPDO
        if not getattr(send_rpdo, "done", False):
            send_rpdo.done = True
            m.free()
        return real(*a, **k)

    motor._send_rpdo = send_rpdo
    with pytest.raises(SafetyError, match="stop"):
        m.jog(60, confirm=True)
    assert [v[(0x3051, 1)] for _, v in drive.rpdo_log] == [5, 5]  # no stale JG


def test_send_rpdo_refuses_multidrive_commands_but_allows_null(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(60)
    with pytest.raises(SafetyError, match="multidrive"):
        motor.send_rpdo(1, [10, 0, 3000], confirm=True)  # JG past the limit, no FREE at close
    with pytest.raises(SafetyError, match="multidrive"):
        motor.send_rpdo(1, [99, 0, 5], confirm=True)
    assert [v for _, v in drive.rpdo_log] == []
    motor.send_rpdo(1, [99, 0, 0], confirm=True)  # NULL: no action, asks for the echo
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 99


def test_a_stop_sent_while_a_jog_waits_for_the_lock_keeps_it_from_going_out(md_rig):
    """Review 2026-11-13: the stop count was read under _op_lock, so a FREE sent while the JG waited for the
    lock (a parameter write held it) was not seen: FREE, then JG, and nothing after it."""
    import threading
    import time

    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.set_speed_limit(100)
    errors = []

    def jog():
        try:
            m.jog(50, confirm=True)
        except SafetyError as exc:
            errors.append(exc)

    sent = len(drive.rpdo_log)
    with motor._op_lock:  # stands in for a parameter write or read_pdo
        thread = threading.Thread(target=jog)
        thread.start()
        time.sleep(0.1)  # the JG waits for the lock
        m.free()
    thread.join()
    assert errors and "stop" in str(errors[0])
    assert [v[(0x3051, 1)] for _, v in drive.rpdo_log[sent:]] == [5]  # the FREE only


@pytest.mark.parametrize("method, command", [("jog", "JG"), ("net_io", "NET_IO")])
def test_zero_survives_axis_revocation(md_rig, monkeypatch, method, command):
    _, motor, drive = md_rig
    multi = motor.multidrive()
    multi.prepare()
    multi.set_speed_limit(100)
    send = motor._send_rpdo
    epoch = motor.stop_count

    def revoke_before_send(*args, **kwargs):
        motor.cancel_motion()
        return send(*args, **kwargs)

    monkeypatch.setattr(motor, "_send_rpdo", revoke_before_send)
    getattr(multi, method)(0, confirm=True)
    assert drive.rpdo_log[-1][1] == {(0x3051, 1): md.code(command), (0x3051, 2): 0, (0x3051, 3): 0}
    assert motor.stop_count > epoch + 1  # the zero frame itself revoked pending motion
