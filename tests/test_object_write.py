"""Motor.write_object: the OD tab's write of any object at access level 3 (user 2026-11-30). Each object takes
the path that already owns its rules and stops (dexmart.motor.object_route). Mock only."""

import dataclasses
import threading
import time

import pytest

from dexmart import eds, pdo
from dexmart.cia402 import CSP, CST, CSV, PROFILE_POSITION, PROFILE_TORQUE, PROFILE_VELOCITY
from dexmart.errors import (
    AmbiguousDownloadError,
    ConfigError,
    DexmartError,
    ReadbackMismatchError,
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SdoTimeoutError,
    StopNotSentError,
    TransportError,
)
from dexmart.motor import ObjectRefusal, object_route

FW = "OMS2MD1V100b 2026070210T11"
DICTIONARY = eds.dictionary_for(FW)


def _entry(index: int, sub: int = 0) -> eds.OdEntry:
    return next(e for e in DICTIONARY.objects[index].entries if e.sub == sub)


def _downloads(controller, since: int = 0) -> list[tuple[int, int, bytes]]:
    """(index, sub, data bytes) of every SDO download request to node 6 since frame `since`."""
    out = []
    for f in controller.transport.sent[since:]:
        if f.can_id == 0x606 and f.data[0] >> 5 == 1:
            size = 4 - (f.data[0] >> 2 & 3)
            out.append((f.data[1] | f.data[2] << 8, f.data[3], bytes(f.data[4 : 4 + size])))
    return out


def _uploads(controller, since: int = 0) -> list[int]:
    return [
        f.data[1] | f.data[2] << 8
        for f in controller.transport.sent[since:]
        if f.can_id == 0x606 and f.data[0] >> 5 == 2
    ]


@pytest.fixture
def od(rig):
    controller, motor, drive = rig
    controller.access_level = 3
    return controller, motor, drive


def test_every_object_write_needs_confirm_and_access_level_3(rig):
    controller, motor, drive = rig
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="confirm"):
        motor.write_object(_entry(0x1017), 100)
    for level in (0, 1, 2):
        controller.access_level = level
        with pytest.raises(SafetyError, match="access level 3"):
            motor.write_object(_entry(0x1017), 100, confirm=True)
    assert _downloads(controller, start) == []
    controller.access_level = 3
    assert motor.write_object(_entry(0x1017), 100, confirm=True) == 100
    assert drive.od[(0x1017, 0)] == 100


def test_size_and_sign_come_from_the_eds_type_and_values_outside_it_are_refused(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    start = len(controller.transport.sent)
    motor.write_object(_entry(0x6060), -1, confirm=True)  # INTEGER8: one byte, two's complement
    assert _downloads(controller, start) == [(0x6060, 0, b"\xff")]
    sent = len(controller.transport.sent)
    for value in (-129, 128, 1.0, True, "1"):
        with pytest.raises(ConfigError):
            motor.write_object(_entry(0x6060), value, confirm=True)
    with pytest.raises(ConfigError):
        motor.write_object(_entry(0x1017), -1, confirm=True)  # UNSIGNED16
    with pytest.raises(ConfigError):
        motor.write_object(_entry(0x1017), 0x10000, confirm=True)
    assert len(controller.transport.sent) == sent  # refused, never clipped: nothing went out


def test_read_only_and_non_integer_objects_are_refused(od):
    controller, motor, _ = od
    start = len(controller.transport.sent)
    with pytest.raises(ConfigError, match="not writable"):
        motor.write_object(_entry(0x6041), 0, confirm=True)  # statusword: ro
    name = _entry(0x1008)  # VISIBLE_STRING
    with pytest.raises(ConfigError, match="integer"):
        motor.write_object(eds.OdEntry(name.index, 0, name.name, name.data_type, "rw"), 0, confirm=True)
    assert len(controller.transport.sent) == start


def test_a_cia402_object_makes_close_send_disable_voltage(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    assert drive.controlwords == [0x06]
    controller.close()
    assert drive.controlwords[-1] == 0x00  # disable voltage from close()


def test_a_stop_that_lands_during_a_cia402_object_write_is_sent_again(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    cia = motor.cia402()
    real = motor._download

    def racing(index, sub, value, what, size=2, **kwargs):
        real(index, sub, value, what, size, **kwargs)
        cia.quick_stop()  # an emergency stop on its own thread, just after the write went out

    motor._download = racing
    with pytest.raises(SafetyError, match="stop was sent after it"):
        motor.write_object(_entry(0x6040), 0x0F, confirm=True)
    assert drive.controlwords == [0x0F, 0x02, 0x02]  # the quick stop, then once more after the write


def _flag_a_stop_after_the_download(motor, then=lambda: None) -> list[bool]:
    """The returned flag turns true just after the next download went out: a stop that runs no stop action and
    sends no CiA 402 word (MIT Disable for this axis moves the HMI's stop count for it, which the OD tab
    passes as stop=)."""
    flagged: list[bool] = []
    real = motor._download

    def racing(index, sub, value, what, size=2, **kwargs):
        real(index, sub, value, what, size, **kwargs)
        then()
        flagged.append(True)

    motor._download = racing
    return flagged


def test_a_stop_that_sent_no_cia402_word_during_a_cia402_object_write_gets_disable_voltage(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    flagged = _flag_a_stop_after_the_download(motor)
    with pytest.raises(SafetyError, match="stop was sent after it"):
        motor.write_object(_entry(0x6040), 0x0F, confirm=True, stop=lambda: bool(flagged))
    assert drive.controlwords == [0x0F, 0x00]
    assert motor.object_write_refusal(_entry(0x1017)) is None  # acknowledged: CiA 402 is off again


def test_a_stop_that_cannot_follow_a_cia402_object_write_is_not_reported_as_sent(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    transport = controller.transport
    flagged = _flag_a_stop_after_the_download(motor, lambda: setattr(transport, "fail_send", True))
    try:
        with pytest.raises(StopNotSentError):
            motor.write_object(_entry(0x6040), 0x0F, confirm=True, stop=lambda: bool(flagged))
    finally:
        transport.fail_send = False
    assert drive.controlwords == [0x0F]
    assert "CiA 402" in motor.object_write_refusal(_entry(0x1017))  # still on: the next stop tries again
    assert "AmbiguousDownloadError" in controller.run_stops([motor])[motor.node][0]
    assert drive.controlwords == [0x0F, 0x00]


def test_an_x_of_0_that_cannot_follow_a_raced_net_io_write_is_not_reported_as_sent(od):
    controller, motor, drive = od
    transport = controller.transport
    flagged = _flag_a_stop_after_the_download(motor, lambda: setattr(transport, "fail_send", True))
    try:
        with pytest.raises(StopNotSentError):
            motor.write_object(_entry(0x3014), 1, confirm=True, stop=lambda: bool(flagged))
    finally:
        transport.fail_send = False
    assert drive.od[(0x3014, 0)] == 1
    assert "Net IO" in motor.object_write_refusal(_entry(0x1017))  # still on: the next stop clears X
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0


def test_cia402_stays_on_when_the_stop_was_acknowledged_and_the_one_after_the_write_failed(od):
    """The stop's own disable voltage was acknowledged and took CiA 402 off, but which of the two frames the
    drive took last is not known: the next stop must send it again."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    transport = controller.transport

    def stop_then_lose_the_bus():
        controller.run_stops([motor])
        transport.fail_send = True

    _flag_a_stop_after_the_download(motor, stop_then_lose_the_bus)
    try:
        with pytest.raises(StopNotSentError):
            motor.write_object(_entry(0x6040), 0x0F, confirm=True)
    finally:
        transport.fail_send = False
    assert "CiA 402" in (motor.object_write_refusal(_entry(0x1017)) or "")
    start = len(transport.sent)
    assert "AmbiguousDownloadError" in controller.run_stops([motor])[motor.node][0]
    assert _downloads(controller, start) == [(0x6040, 0, b"\x00\x00")]


def test_a_net_io_stop_acknowledged_after_an_object_x_is_the_last_x(od):
    """The Net IO lock puts a stop's X = 0 after an X that passed its check, so the drive took X = 0 last:
    acknowledged, it leaves nothing to clear, and the write reports the stop that followed it."""
    controller, motor, drive = od
    transport = controller.transport

    def stop_then_lose_the_bus(m):
        assert controller.run_stops([m]) == {}
        transport.fail_send = True

    fired = _stop_once_after(motor, "write_net_io", stop_then_lose_the_bus)
    try:
        with pytest.raises(SafetyError, match="X = 0 was sent after it"):
            motor.write_object(_entry(0x3014), 1, confirm=True)
    finally:
        transport.fail_send = False
    assert fired and drive.od[(0x3014, 0)] == 0
    assert motor.object_write_refusal(_entry(0x1017)) is None


def _enable_on_the_cia402_page(motor, drive, velocity: int = 0) -> None:
    """The axis as the CiA 402 page leaves it in profile velocity: operation enabled, 60FFh = velocity."""
    drive.ram[(1, 11)] = 5
    cia = motor.cia402()
    cia.prepare()
    cia.set_mode(PROFILE_VELOCITY, confirm=True)
    cia.set_velocity_limit(1000)
    cia.enable_operation(confirm=True)
    if velocity:
        cia.set_velocity(velocity, confirm=True)
    assert cia.state() == "operation_enabled"


@pytest.mark.parametrize("index, value", [(0x60FF, 300), (0x607A, 100), (0x6040, 0x06)])
def test_a_stop_during_a_cia402_write_that_cannot_enable_operation_is_not_followed_by_a_stop(
    od, index, value
):
    """Only a controlword that can enable operation can undo a stop. After any other CiA 402 command the axis
    keeps what its own stop left it: MIT Disable sends no CiA 402 word, and a halt holds its torque."""
    controller, motor, drive = od
    _enable_on_the_cia402_page(motor, drive, velocity=500)
    words = list(drive.controlwords)
    flagged = _flag_a_stop_after_the_download(motor)
    assert motor.write_object(_entry(index), value, confirm=True, stop=lambda: bool(flagged)) == value
    assert flagged and drive.controlwords == words + ([value] if index == 0x6040 else [])


@pytest.mark.parametrize("index, value", [(0x60FF, 300), (0x6040, 0x0F)])
def test_a_write_refused_for_a_stop_sends_nothing_to_an_axis_that_was_on_already(od, index, value):
    """Nothing of the refused write went out, so there is nothing to take back: disable voltage here would drop
    the torque of an axis the CiA 402 page runs."""
    controller, motor, drive = od
    _enable_on_the_cia402_page(motor, drive)
    words, start = list(drive.controlwords), len(controller.transport.sent)
    flagged: list[bool] = []
    real = motor._require_control

    def stop_after_the_first_checks():
        real()
        flagged.append(True)

    motor._require_control = stop_after_the_first_checks
    with pytest.raises(SafetyError):
        motor.write_object(_entry(index), value, confirm=True, stop=lambda: bool(flagged))
    assert flagged and _downloads(controller, start) == [] and drive.controlwords == words
    assert motor.cia402().state() == "operation_enabled"


def _time_out_the_download_under_a_stop(motor, drive, transport, *, bus_gone: bool) -> list[bool]:
    """The next download gets no answer and a stop for this axis lands while it waits (the returned flag);
    bus_gone: nothing can be sent from then on."""
    flagged: list[bool] = []
    real = motor._download

    def racing(index, sub, value, what, size=2, **kwargs):
        drive.inject = "sdo_timeout"
        try:
            real(index, sub, value, what, size, **kwargs)
        finally:
            flagged.append(True)
            transport.fail_send = bus_gone

    motor._download = racing
    return flagged


@pytest.mark.parametrize("index, value, control", [(0x6040, 0x0F, "CiA 402"), (0x3014, 1, "Net IO")])
def test_a_stop_that_cannot_follow_a_write_with_an_unknown_result_reports_both(od, index, value, control):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    transport = controller.transport
    flagged = _time_out_the_download_under_a_stop(motor, drive, transport, bus_gone=True)
    try:
        with pytest.raises(DexmartError) as caught:
            motor.write_object(_entry(index), value, confirm=True, stop=lambda: bool(flagged))
    finally:
        transport.fail_send = False
    error = caught.value
    assert isinstance(error, StopNotSentError), repr(error)
    assert isinstance(error.__cause__, SdoTimeoutError) and str(error.__cause__) in str(error)
    assert control in motor.object_write_refusal(_entry(0x1017))  # still on: the next stop tries again
    start = len(transport.sent)
    assert "AmbiguousDownloadError" in controller.run_stops([motor])[motor.node][0]
    assert _downloads(controller, start) == [(index, 0, b"\x00\x00")]


def test_a_stop_still_follows_a_cia402_write_whose_result_is_unknown(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    flagged = _time_out_the_download_under_a_stop(motor, drive, controller.transport, bus_gone=False)
    with pytest.raises(SdoTimeoutError):
        motor.write_object(_entry(0x6040), 0x0F, confirm=True, stop=lambda: bool(flagged))
    assert drive.controlwords == [0x00]
    assert "CiA 402" in motor.object_write_refusal(_entry(0x1017))  # sent but not confirmed


_RACED = {"cia402": (0x6040, 0x0F), "net_io": (0x3014, 1)}


def _stop_left_the_drive_stopped(controller, motor, drive, route: str, start: int) -> bool:
    """A stop that ran during the write either kept the download off the bus or was sent after it."""
    if route == "cia402":
        words = drive.controlwords
        if 0x0F not in words:
            return True
        last = len(words) - 1 - words[::-1].index(0x0F)
        return any(w in (0x00, 0x02) for w in words[last + 1 :])
    x_words = [data for index, _, data in _downloads(controller, start) if index == 0x3014]
    return drive.od[(0x3014, 0)] == 0 and x_words[-1:] in ([], [b"\x00\x00"])


@pytest.mark.parametrize("route", sorted(_RACED))
@pytest.mark.parametrize(
    "hook", ["object_write_refusal", "_check_writable", "_require_control", "send", "sent"]
)
@pytest.mark.parametrize("with_callable", [True, False])
def test_a_stop_at_any_point_of_an_object_write_keeps_the_drive_stopped(od, route, hook, with_callable):
    """The emergency stop runs on another thread; here it lands at each step between the call and the frame
    (the first refusal check, and the Esc after the last stop check that used to find CiA 402 not yet enabled
    and send nothing)."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    fired: list[bool] = []

    def stop_once() -> None:
        if not fired:
            fired.append(True)
            controller.run_stops([motor])

    name = "_download" if hook in ("send", "sent") else hook
    real = getattr(motor, name)

    def hooked(*args, **kwargs):
        if hook == "send":
            stop_once()
        result = real(*args, **kwargs)
        if hook != "send":
            stop_once()
        return result

    setattr(motor, name, hooked)
    index, value = _RACED[route]
    start = len(controller.transport.sent)
    stop = (lambda: bool(fired)) if with_callable else None
    with pytest.raises(SafetyError):
        motor.write_object(_entry(index), value, confirm=True, stop=stop)
    assert fired
    assert _stop_left_the_drive_stopped(controller, motor, drive, route, start)
    # the drive took disable voltage: one ■ is enough, CiA 402 does not stay "on" to block the other objects
    assert motor.object_write_refusal(_entry(0x1017)) is None


@pytest.mark.parametrize("route", sorted(_RACED))
def test_a_stop_while_an_object_write_waits_for_the_lock_refuses_it_without_a_stop_callable(od, route):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    errors: list[BaseException] = []
    index, value = _RACED[route]

    def writer():
        try:
            motor.write_object(_entry(index), value, confirm=True)
        except SafetyError as exc:
            errors.append(exc)

    start = len(controller.transport.sent)
    with motor._op_lock:
        thread = threading.Thread(target=writer)
        thread.start()
        time.sleep(0.2)  # the writer now waits for the lock
        controller.run_stops([motor])
    thread.join(5)
    assert errors
    sent = [data for i, _, data in _downloads(controller, start) if i == index]
    assert all(int.from_bytes(data, "little") != value for data in sent)


@pytest.mark.parametrize(
    "mode, setup, message",
    [
        (CSV, {(0x60FF, 0): 100}, "60FFh"),  # an old target velocity acts at once
        (CST, {(0x6071, 0): 50}, "6071h"),
        (CSP, {(0x607A, 0): 1000}, "607Ah"),  # 607Ah differs from 6064h = 0, a step to it
        (0xFF, {(0x60B2, 0): 5}, "60B2h"),  # 0xFF is Basic Joint: every term of the torque sum
        (0xFF, {"07-22": 300}, "07-22"),  # Basic Joint gain: Ks 300 oscillated (bench 2026-11-12)
    ],
)
def test_an_enable_operation_controlword_is_refused_where_the_cia402_page_would_clear_first(
    od, mode, setup, message
):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = mode
    for key, value in setup.items():
        if isinstance(key, str):
            group, number = key.split("-")
            drive.ram[(int(group), int(number))] = value
        else:
            drive.od[key] = value
    start = len(controller.transport.sent)
    for word in (0x0F, 0x1F, 0x10F):
        with pytest.raises(SafetyError, match=message):
            motor.write_object(_entry(0x6040), word, confirm=True)
    assert drive.controlwords == [] and all(i != 0x6040 for i, _, _ in _downloads(controller, start))
    motor.write_object(_entry(0x6040), 0x06, confirm=True)  # shutdown does not enable operation
    assert drive.controlwords == [0x06]


def test_an_enable_operation_controlword_goes_out_once_the_targets_are_cleared(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = CSP
    drive.od[(0x6064, 0)] = drive.od[(0x607A, 0)] = 1234
    motor.write_object(_entry(0x6040), 0x0F, confirm=True)
    assert drive.controlwords == [0x0F]


def _enable_by_od(motor, drive, mode: int) -> None:
    drive.ram[(1, 11)] = 5
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = mode
    for word in (0x06, 0x07, 0x0F):
        motor.write_object(_entry(0x6040), word, confirm=True)
    assert motor.cia402().state() == "operation_enabled"


def _written(controller, start: int, index: int) -> list[int]:
    return [
        int.from_bytes(d, "little", signed=True) for i, _, d in _downloads(controller, start) if i == index
    ]


def test_modes_of_operation_is_refused_while_operation_is_enabled_as_on_the_cia402_page(od):
    controller, motor, drive = od
    _enable_by_od(motor, drive, PROFILE_POSITION)
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="operation is enabled"):
        motor.write_object(_entry(0x6060), 3, confirm=True)
    assert _written(controller, start, 0x6060) == []
    motor.write_object(_entry(0x6040), 0x07, confirm=True)  # disable operation
    motor.write_object(_entry(0x6060), 3, confirm=True)
    assert _written(controller, start, 0x6060) == [3]


@pytest.mark.parametrize("mode", [PROFILE_VELOCITY, CSV, 0xFF])  # 0xFF is Basic Joint
def test_a_target_velocity_is_held_to_the_cia402_page_cap(od, mode):
    controller, motor, drive = od
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = mode
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="set_velocity_limit"):
        motor.write_object(_entry(0x60FF), 100, confirm=True)
    motor.write_object(_entry(0x60FF), 0, confirm=True)  # 0 needs no cap: the enable check asks for it
    motor.cia402().set_velocity_limit(1000)
    with pytest.raises(SafetyError, match="exceeds the limit 1000"):
        motor.write_object(_entry(0x60FF), -1001, confirm=True)
    motor.write_object(_entry(0x60FF), -1000, confirm=True)
    assert _written(controller, start, 0x60FF) == [0, -1000]


@pytest.mark.parametrize("mode", [PROFILE_TORQUE, CST, 0xFF])
def test_a_target_torque_is_held_to_the_cia402_page_cap(od, mode):
    controller, motor, drive = od
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = mode
    drive.od[(0x6072, 0)] = limit = 900
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match=f"6072h = {limit}"):
        motor.write_object(_entry(0x6071), limit + 1, confirm=True)
    motor.write_object(_entry(0x6071), -limit, confirm=True)
    assert _written(controller, start, 0x6071) == [-limit]


def test_an_od_write_that_lowers_6072h_cannot_land_between_the_torque_check_and_the_target(od):
    """The drive was enabled by another master, so CiA 402 is not on here and the OD write of 6072h is
    admitted; set_torque starts while its download goes out and must read the lowered 6072h."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x6072, 0)] = 800
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = PROFILE_TORQUE
    drive.od[(0x6041, 0)] = 0x0227
    c = motor.cia402()
    c.prepare()
    errors: list[BaseException] = []

    def torque():
        try:
            c.set_torque(700, confirm=True)
        except SafetyError as exc:
            errors.append(exc)

    racer = threading.Thread(target=torque)
    real = motor._download

    def download(index, *args, **kwargs):
        if index == 0x6072:
            racer.start()
            racer.join(0.5)
        return real(index, *args, **kwargs)

    motor._download = download
    start = len(controller.transport.sent)
    motor.write_object(_entry(0x6072), 300, confirm=True)
    racer.join(5)
    assert [i for i, _, _ in _downloads(controller, start) if i in (0x6071, 0x6072)] == [0x6072]
    assert errors and "6072h) changed" in str(errors[0])


def _quick_stop_then_enable(c):
    c.quick_stop()
    c.enable_operation(confirm=True)


@pytest.mark.parametrize(
    ("interrupt", "targets"),
    [
        (lambda c: c.quick_stop(), []),
        (lambda c: c.disable_voltage(), []),
        (_quick_stop_then_enable, [0]),
    ],
    ids=["quick_stop", "disable_voltage", "quick_stop_then_enable"],
)
def test_a_torque_target_whose_cap_was_read_before_a_stop_is_never_sent(od, interrupt, targets):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = PROFILE_TORQUE
    drive.od[(0x6041, 0)] = 0x0227
    c = motor.cia402()
    c.prepare()
    stalled, release = threading.Event(), threading.Event()
    real = c.read_object

    def read_object(index, sub=0):
        if index == 0x6072 and not stalled.is_set():
            stalled.set()
            release.wait(5)
        return real(index, sub)

    c.read_object = read_object
    errors: list[Exception] = []

    def torque():
        try:
            c.set_torque(100, confirm=True)
        except Exception as exc:
            errors.append(exc)

    racer = threading.Thread(target=torque)
    racer.start()
    assert stalled.wait(5)
    start = len(controller.transport.sent)
    interrupt(c)
    release.set()
    racer.join(5)
    assert not racer.is_alive()
    assert _written(controller, start, 0x6071) == targets
    assert errors and isinstance(errors[0], SafetyError)


def test_a_stalled_6072h_read_of_set_torque_does_not_hold_up_zero_torque(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = PROFILE_TORQUE
    drive.od[(0x6041, 0)] = 0x0227
    c = motor.cia402()
    c.prepare()
    stalled, release = threading.Event(), threading.Event()
    real = c.read_object

    def read_object(index, sub=0):
        if index == 0x6072:
            stalled.set()
            release.wait(5)
        return real(index, sub)

    c.read_object = read_object
    refused: list[BaseException] = []

    def set_torque():
        try:
            c.set_torque(100, confirm=True)
        except SafetyError as exc:
            refused.append(exc)

    torque = threading.Thread(target=set_torque)
    torque.start()
    assert stalled.wait(5)
    start = len(controller.transport.sent)
    zero = threading.Thread(target=c.zero_torque)
    zero.start()
    zero.join(1)
    finished = not zero.is_alive()
    release.set()
    torque.join(5)
    zero.join(5)
    assert finished, "zero_torque waited for set_torque's 6072h read"
    assert _written(controller, start, 0x6071) == [0]
    assert len(refused) == 1


def test_a_zero_torque_during_set_torques_mode_check_is_not_overwritten(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = PROFILE_TORQUE
    drive.od[(0x6041, 0)] = 0x0227
    c = motor.cia402()
    c.prepare()
    stalled, release = threading.Event(), threading.Event()
    real = c.read_object

    def read_object(index, sub=0):
        if index == 0x6061 and not stalled.is_set():
            stalled.set()
            release.wait(5)
        return real(index, sub)

    c.read_object = read_object
    refused: list[BaseException] = []

    def set_torque():
        try:
            c.set_torque(100, confirm=True)
        except SafetyError as exc:
            refused.append(exc)

    torque = threading.Thread(target=set_torque)
    torque.start()
    assert stalled.wait(5)
    start = len(controller.transport.sent)
    c.zero_torque()
    release.set()
    torque.join(5)
    assert not torque.is_alive()
    assert _written(controller, start, 0x6071) == [0]
    assert len(refused) == 1


def test_an_rpdo_that_writes_6072h_during_the_torque_check_refuses_the_target(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = PROFILE_TORQUE
    drive.od[(0x6041, 0)] = 0x0227
    c = motor.cia402()
    c.prepare()
    motor.set_pdo_mapping("rpdo", 2, [pdo.MapEntry(0x6072, 0, 16)], confirm=True)
    real = c.read_object

    def read_object(index, sub=0):
        value = real(index, sub)
        if index == 0x6072:
            motor.send_rpdo(2, [300], confirm=True)
        return value

    c.read_object = read_object
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match=r"6072h\) changed"):
        c.set_torque(700, confirm=True)
    assert _written(controller, start, 0x6071) == []


def test_a_target_torque_without_a_known_cap_is_refused_unless_0(od):
    controller, motor, drive = od
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = 0xFF  # Basic Joint
    drive.od[(0x6072, 0)] = 0
    assert motor.cia402().torque_limit() is None
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="no torque cap"):
        motor.write_object(_entry(0x6071), 1, confirm=True)
    motor.write_object(_entry(0x6071), 0, confirm=True)
    assert _written(controller, start, 0x6071) == [0]


def test_a_csp_target_is_held_to_the_cia402_page_step_and_moves_the_page_reference(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    cia = motor.cia402()
    cia.prepare()
    cia.set_velocity_limit(1000)
    cia.set_mode(8, confirm=True)
    cia.enable_operation(confirm=True)
    last = cia.csp_target
    assert last is not None
    time.sleep(0.02)  # the step is capped at 10 ms of the velocity cap: 10 inc
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="more than 10 inc"):
        motor.write_object(_entry(0x607A), last + 11, confirm=True)
    motor.write_object(_entry(0x607A), last + 10, confirm=True)
    assert _written(controller, start, 0x607A) == [last + 10] and cia.csp_target == last + 10


def test_a_csp_target_of_0_is_a_position_and_meets_the_step_too(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x6064, 0)] = 50000
    cia = motor.cia402()
    cia.prepare()
    cia.set_velocity_limit(1000)
    cia.set_mode(8, confirm=True)
    cia.enable_operation(confirm=True)
    assert cia.csp_target == 50000
    time.sleep(0.02)
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="more than 10 inc"):
        motor.write_object(_entry(0x607A), 0, confirm=True)
    assert _written(controller, start, 0x607A) == [] and cia.csp_target == 50000


def test_a_csp_target_after_an_od_enable_is_refused_like_set_position_without_a_target(od):
    controller, motor, drive = od
    motor.cia402().set_velocity_limit(1000)
    _enable_by_od(motor, drive, CSP)  # 607Ah = 6064h = 0
    start = len(controller.transport.sent)
    for target in (0, 1):
        with pytest.raises(SafetyError, match="no CSP target yet"):
            motor.write_object(_entry(0x607A), target, confirm=True)
    assert _written(controller, start, 0x607A) == []


def test_a_velocity_or_torque_target_of_0_needs_no_cap(od):
    controller, motor, drive = od
    _enable_by_od(motor, drive, CSV)  # no set_velocity_limit()
    start = len(controller.transport.sent)
    motor.write_object(_entry(0x60FF), 0, confirm=True)
    motor.write_object(_entry(0x6071), 0, confirm=True)
    assert _written(controller, start, 0x60FF) == [0] and _written(controller, start, 0x6071) == [0]


def test_a_mode_change_after_an_od_enable_word_is_refused_before_the_statusword_shows_it(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = PROFILE_POSITION
    for word in (0x06, 0x07):
        motor.write_object(_entry(0x6040), word, confirm=True)
    drive.cia_frozen = True  # 6041h lags: still switched_on after 0x0F
    motor.write_object(_entry(0x6040), 0x0F, confirm=True)
    cia = motor.cia402()
    assert cia.state() == "switched_on"
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="enable operation"):
        motor.write_object(_entry(0x6060), 3, confirm=True)
    cia.prepare()
    with pytest.raises(SafetyError, match="enable operation"):
        cia.set_mode(3, confirm=True)
    assert _written(controller, start, 0x6060) == []
    cia.disable_operation()
    motor.write_object(_entry(0x6060), 3, confirm=True)
    assert _written(controller, start, 0x6060) == [3]


def test_a_csp_target_while_operation_is_disabled_is_not_a_step(od):
    controller, motor, drive = od
    drive.od[(0x6060, 0)] = drive.od[(0x6061, 0)] = 8
    motor.write_object(_entry(0x607A), 5000, confirm=True)  # enabling asks for 607Ah = 6064h anyway
    assert drive.od[(0x607A, 0)] == 5000


def test_a_pp_start_by_controlword_is_capped_at_the_drives_607fh_without_a_page_cap(od):
    """Chaim 2026-12-03: 0x06, 0x07, 0x0F, 0x1F from the OD tab in PP, the CiA 402 window never enabled."""
    controller, motor, drive = od
    drive.od[(0x6081, 0)] = 1000
    _enable_by_od(motor, drive, PROFILE_POSITION)
    for limit in (0, 999):
        drive.od[(0x607F, 0)] = limit
        with pytest.raises(SafetyError, match="607Fh"):
            motor.write_object(_entry(0x6040), 0x1F, confirm=True)
    del drive.od[(0x607F, 0)]
    with pytest.raises(SafetyError, match="no velocity cap"):
        motor.write_object(_entry(0x6040), 0x1F, confirm=True)
    assert drive.controlwords[-1] == 0x0F
    drive.od[(0x607F, 0)] = 1000
    motor.write_object(_entry(0x6040), 0x1F, confirm=True)
    assert drive.controlwords[-1] == 0x1F


def test_the_documented_od_order_writes_6081h_first_and_a_cap_breach_is_refused(od):
    """ACCEPTANCE step 71 (c)(d): 6081h, then 6060h, 607Ah and 6040h; after one command object 6081h stays refused."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.od[(0x607F, 0)] = 1000
    motor.write_object(_entry(0x6081), 500, confirm=True)
    motor.write_object(_entry(0x6060), PROFILE_POSITION, confirm=True)
    drive.od[(0x6061, 0)] = PROFILE_POSITION
    motor.write_object(_entry(0x607A), 2000, confirm=True)
    for word in (0x06, 0x07, 0x0F, 0x1F):
        motor.write_object(_entry(0x6040), word, confirm=True)
    assert drive.od[(0x6081, 0)] == 500
    assert drive.controlwords[-1] == 0x1F
    with pytest.raises(SafetyError, match="stop it first"):
        motor.write_object(_entry(0x6081), 2000, confirm=True)
    motor.write_object(_entry(0x6040), 0x07, confirm=True)
    motor.cia402().disable_voltage()
    motor.write_object(_entry(0x6081), 2000, confirm=True)
    with pytest.raises(SafetyError, match="607Fh"):
        motor.write_object(_entry(0x6040), 0x1F, confirm=True)
    assert drive.controlwords[-1] != 0x1F


def test_a_caller_cap_set_during_the_6081h_read_waits_for_that_pp_start(od):
    controller, motor, drive = od
    _enable_by_od(motor, drive, PROFILE_POSITION)
    drive.od[(0x607F, 0)] = 1000
    drive.od[(0x6081, 0)] = 500
    c = motor.cia402()
    stalled, release = threading.Event(), threading.Event()
    real = c.read_object

    def read_object(index, sub=0):
        if index == 0x6081 and not stalled.is_set():
            stalled.set()
            release.wait(5)
        return real(index, sub)

    c.read_object = read_object
    start = threading.Thread(target=lambda: motor.write_object(_entry(0x6040), 0x1F, confirm=True))
    start.start()
    assert stalled.wait(5)
    cap = threading.Thread(target=c.set_velocity_limit, args=(100,))
    cap.start()
    cap.join(0.2)
    set_early = not cap.is_alive()
    release.set()
    start.join(5)
    cap.join(5)
    assert not set_early, "set_velocity_limit returned while a PP start checked the old cap"
    assert c.max_velocity == 100
    with pytest.raises(SafetyError, match="6081h:00h = 500 exceeds"):
        motor.write_object(_entry(0x6040), 0x1F, confirm=True)


def test_a_profile_position_set_point_needs_the_profile_velocity_within_the_page_cap(od):
    controller, motor, drive = od
    _enable_by_od(motor, drive, PROFILE_POSITION)
    drive.od[(0x6081, 0)] = 2000
    with pytest.raises(SafetyError, match="set_velocity_limit"):
        motor.write_object(_entry(0x6040), 0x1F, confirm=True)
    motor.cia402().set_velocity_limit(1000)
    with pytest.raises(SafetyError, match="6081h:00h = 2000 exceeds"):
        motor.write_object(_entry(0x6040), 0x1F, confirm=True)
    drive.od[(0x6081, 0)] = 1000
    motor.write_object(_entry(0x6040), 0x1F, confirm=True)
    assert drive.controlwords[-1] == 0x1F


def test_homing_is_started_only_from_the_cia402_page(od):
    """Its timeout and travel guard watches only runs the window started."""
    controller, motor, drive = od
    _enable_by_od(motor, drive, 6)
    with pytest.raises(SafetyError, match="CiA 402 page"):
        motor.write_object(_entry(0x6040), 0x1F, confirm=True)
    assert drive.controlwords[-1] == 0x0F


@pytest.mark.parametrize("comm", [0x1400, 0x1803])
@pytest.mark.parametrize("cob_id", [0x207, 0x187, 0x285, 0x57F])
def test_a_pdo_cob_id_of_another_nodes_pdo_is_refused(od, comm, cob_id):
    """An RPDO there follows another axis's frames, a TPDO there drives that axis or overwrites its
    feedback; no stop of this axis covers either."""
    controller, motor, _ = od
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="node 7|node 5|node 127"):
        motor.write_object(_entry(comm, 1), cob_id, confirm=True)
    assert _downloads(controller, start) == []


@pytest.mark.parametrize("comm", [0x1400, 0x1803])
@pytest.mark.parametrize("cob_id", [0x206, 0x80000207, 0x600, 0x7F])
def test_a_pdo_cob_id_of_its_own_or_no_pdo_is_sent(od, comm, cob_id):
    controller, motor, _ = od
    start = len(controller.transport.sent)
    with pytest.raises(SdoAbortError):  # the mock answers as OMSX: COB-IDs read only (v8 §14.2.1)
        motor.write_object(_entry(comm, 1), cob_id, confirm=True)
    assert _downloads(controller, start) == [(comm, 1, cob_id.to_bytes(4, "little"))]


def test_the_net_io_object_goes_through_write_net_io_and_its_stop(od):
    controller, motor, drive = od
    motor.write_object(_entry(0x3014), 0b1, confirm=True)
    assert drive.od[(0x3014, 0)] == 1
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0


def test_an_acknowledged_net_io_object_write_of_0_leaves_the_stop_nothing_to_clear(od):
    """ACCEPTANCE step 56(e): X = 0 acknowledged under 09-16 = 0 is the last X; the stop does not send it again."""
    controller, motor, drive = od
    motor.write_object(_entry(0x3014), 1, confirm=True)
    motor.write_object(_entry(0x3014), 0, confirm=True)
    start = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {}
    assert [d for d in _downloads(controller, start) if d[0] == 0x3014] == []
    assert drive.od[(0x3014, 0)] == 0


@pytest.mark.parametrize("x", [1, 0])
def test_the_net_io_object_is_refused_while_09_16_inverts_inputs(od, x):
    """The stop (X = 0) leaves X alone under inverted logic, where 0 switches inputs on: no stop would cover
    what this write sets, so it meets the stop's own rule."""
    controller, motor, drive = od
    drive.ram[(9, 16)] = 0x0001
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="09-16"):
        motor.write_object(_entry(0x3014), x, confirm=True)
    assert _downloads(controller, start) == []
    assert controller.run_stops([motor]) == {}  # nothing was set: no stop is left refusing
    assert motor.object_write_refusal(_entry(0x1017)) is None


def test_an_alarm_reset_object_write_waits_for_the_controls_of_this_session_to_stop(od):
    """300Ah = 0000h may resume a run (UNKNOWN on hardware): none that this session started is on then."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    with pytest.raises(SafetyError, match="CiA 402"):
        motor.write_object(_entry(0x300A), 0, confirm=True)
    motor.cia402().disable_voltage()
    motor.write_object(_entry(0x3014), 1, confirm=True)
    with pytest.raises(SafetyError, match="Net IO"):
        motor.write_object(_entry(0x300A), 0, confirm=True)
    assert drive.maintenance == []
    assert controller.run_stops([motor]) == {}
    motor.write_object(_entry(0x300A), 0, confirm=True)
    assert drive.maintenance == [0]


@pytest.mark.parametrize(
    "index, sub, value",
    [(0x1600, 0, 9), (0x1600, 0, 255), (0x1A00, 0, 9), (0x1005, 0, 0), (0x1400, 1, 0), (0x1800, 1, 0)],
)
def test_a_value_outside_the_eds_limits_is_refused(od, index, sub, value):
    """The bundled file gives 1600h:00 HighLimit 8, and 1005h and the PDO COB-IDs LowLimit 1."""
    controller, motor, _ = od
    start = len(controller.transport.sent)
    with pytest.raises(ConfigError, match="outside"):
        motor.write_object(_entry(index, sub), value, confirm=True)
    assert len(controller.transport.sent) == start


def test_a_value_at_the_eds_limit_is_sent(od):
    controller, motor, _ = od
    start = len(controller.transport.sent)
    motor.write_object(_entry(0x1600), 8, confirm=True)
    assert (0x1600, 0, b"\x08") in _downloads(controller, start)


def test_a_pdo_object_write_drops_the_cached_mapping(od):
    controller, motor, drive = od
    motor.read_pdo("rpdo", 2)
    motor.write_object(_entry(0x1601, 0), 0, confirm=True)
    with pytest.raises(SafetyError, match="mapping unknown"):
        motor.send_rpdo(2, [], confirm=True)


def test_the_rpdo_a_multidrive_object_sends_its_stops_on_is_not_remapped(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 2  # position mode: the Multi-Drive mapping applies (CANopen v8 §16)
    controller.nmt_start(6, confirm=True)
    md = motor.multidrive()
    md.prepare()
    start = len(controller.transport.sent)
    # 0x80000000: this RPDO switched off, a COB-ID inside the file's limits
    for index, sub, value in ((0x1600 + md.rpdo - 1, 0, 0), (0x1400 + md.rpdo - 1, 1, 0x80000000)):
        with pytest.raises(SafetyError, match="Multi-Drive"):
            motor.write_object(_entry(index, sub), value, confirm=True)
    assert _downloads(controller, start) == []


def test_maintenance_values_go_through_their_own_commands_and_others_are_refused(od):
    controller, motor, drive = od
    assert motor.write_object(_entry(0x300A), 0x0027, confirm=True) is None  # write only: no read-back
    assert drive.maintenance == [0x0027]
    start = len(controller.transport.sent)
    with pytest.raises(ConfigError, match="maintenance"):
        motor.write_object(_entry(0x300A), 0x1234, confirm=True)
    assert _downloads(controller, start) == []


def test_a_parameter_object_goes_through_write_raw(od):
    controller, motor, drive = od
    assert motor.write_object(_entry(0x3045, 0x11), 2, confirm=True) == 2  # RAM 09-17
    assert drive.ram[(9, 17)] == 2
    start = len(controller.transport.sent)
    with pytest.raises(ConfigError):
        motor.write_object(_entry(0x3045, 0x11), motor.catalog["09-17"].raw_max + 1, confirm=True)
    assert _downloads(controller, start) == []
    drive.inject = "readback_mismatch"
    with pytest.raises(ReadbackMismatchError):
        motor.write_object(_entry(0x1017), 7, confirm=True)


def test_a_reserved_parameter_is_written_through_write_raw_at_level_3(od):
    controller, motor, drive = od
    entry = _entry(0x3042, 0x1B)  # RAM 06-27: reserved in the OMS2MD1 V0100 parameter file
    assert motor.catalog["06-27"].unnamed
    drive.ram[(6, 27)] = 50
    assert motor.write_object(entry, 50, confirm=True) == 50
    drive.max[(6, 27)] = 60  # the drive's own range is checked, as by write_raw
    start = len(controller.transport.sent)
    with pytest.raises(ConfigError, match="own range"):
        motor.write_object(entry, 61, confirm=True)
    assert _downloads(controller, start) == []


@pytest.mark.parametrize(
    "entry",
    [
        eds.OdEntry(0x6840, 0, "Controlword (axis 2)", 0x0006, "rww"),
        eds.OdEntry(0x68FF, 0, "Target Velocity (axis 2)", 0x0004, "rww"),
        _entry(0x3051, 1),
        _entry(0x305B, 1),
    ],
)
def test_objects_no_stop_path_covers_are_refused(od, entry):
    controller, motor, _ = od
    start = len(controller.transport.sent)
    assert isinstance(object_route(entry.index), ObjectRefusal)
    with pytest.raises(SafetyError, match="no stop"):
        motor.write_object(entry, 0, confirm=True)
    assert _downloads(controller, start) == []


def test_refused_while_mit_is_on(od):
    controller, motor, drive = od
    motor.prepare()
    motor.enable()
    start = len(controller.transport.sent)
    try:
        with pytest.raises(SafetyError, match="MIT"):
            motor.write_object(_entry(0x1017), 5, confirm=True)
        assert _downloads(controller, start) == []
    finally:
        motor.disable()


def test_refused_while_another_control_runs_but_its_own_objects_stay_writable(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)  # CiA 402 is now enabled
    with pytest.raises(SafetyError, match="CiA 402"):
        motor.write_object(_entry(0x1017), 5, confirm=True)
    with pytest.raises(SafetyError, match="CiA 402"):
        motor.write_object(_entry(0x3014), 1, confirm=True)
    motor.write_object(_entry(0x6040), 0x00, confirm=True)  # its own controlword: still writable
    motor.cia402().disable_voltage()
    motor.write_object(_entry(0x3014), 1, confirm=True)  # Net IO now on
    with pytest.raises(SafetyError, match="Net IO"):
        motor.write_object(_entry(0x1017), 5, confirm=True)
    motor.write_object(_entry(0x3014), 0, confirm=True)  # X = 0 from the tab itself
    assert motor.write_object(_entry(0x1017), 5, confirm=True) == 5


def test_refused_while_a_multidrive_run_is_on(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 2  # position mode: the Multi-Drive mapping applies (CANopen v8 §16)
    controller.nmt_start(6, confirm=True)
    md = motor.multidrive()
    md.prepare()
    md.svon(confirm=True)
    with pytest.raises(SafetyError, match="Multi-Drive"):
        motor.write_object(_entry(0x1017), 5, confirm=True)
    md.free()
    assert motor.write_object(_entry(0x1017), 5, confirm=True) == 5


@pytest.mark.parametrize("index, sub", [(0x1017, 0), (0x3045, 0x11)])
def test_the_level_and_the_stop_are_checked_at_the_download(od, index, sub):
    """Lowered while the write waited for the operation lock: refused, nothing sent."""
    controller, motor, drive = od
    stopped: list[bool] = []

    def refused_after(change) -> bool:
        errors = []

        def writer():
            try:
                motor.write_object(_entry(index, sub), 3, confirm=True, stop=lambda: bool(stopped))
            except SafetyError as exc:
                errors.append(exc)

        start = len(controller.transport.sent)
        with motor._op_lock:
            thread = threading.Thread(target=writer)
            thread.start()
            time.sleep(0.2)  # the writer now waits for the lock
            change()
        thread.join(5)
        return bool(errors) and _downloads(controller, start) == []

    assert refused_after(lambda: setattr(motor, "access_level", 0))
    motor.access_level = 3
    assert refused_after(lambda: stopped.append(True))


@pytest.mark.parametrize("earlier", ["disable_voltage", "quick_stop"])
def test_halt_after_an_od_enable_goes_out_whatever_stop_came_before(od, earlier):
    controller, motor, drive = od
    cia = motor.cia402()
    cia.set_velocity_limit(1000)
    getattr(cia, earlier)()
    _enable_by_od(motor, drive, PROFILE_VELOCITY)
    motor.write_object(_entry(0x60FF), 500, confirm=True)
    words = len(drive.controlwords)
    cia.halt()
    assert drive.controlwords[words:] == [0x10F]


def test_a_halt_during_an_od_enable_after_an_earlier_stop_is_followed_by_a_stop(od):
    controller, motor, drive = od
    cia = motor.cia402()
    cia.disable_voltage()
    drive.ram[(1, 11)] = 5
    for word in (0x06, 0x07):
        motor.write_object(_entry(0x6040), word, confirm=True)
    _flag_a_stop_after_the_download(motor, cia.halt)
    with pytest.raises(SafetyError, match="stop was sent after it"):
        motor.write_object(_entry(0x6040), 0x0F, confirm=True)
    assert drive.controlwords[-3:] == [0x0F, 0x10F, 0x02]


def test_an_od_enable_is_the_enable_the_cia402_set_points_wait_for_after_a_stop(od):
    controller, motor, drive = od
    _enable_on_the_cia402_page(motor, drive)
    cia = motor.cia402()
    cia.disable_voltage()
    assert cia.stopped
    _enable_by_od(motor, drive, PROFILE_VELOCITY)
    assert not cia.stopped
    cia.set_velocity(300, confirm=True)
    assert drive.od[(0x606C, 0)] == 300


def test_an_od_enable_forgets_the_csp_target_of_an_earlier_enable(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    cia = motor.cia402()
    cia.prepare()
    cia.set_velocity_limit(1000)
    cia.set_mode(CSP, confirm=True)
    cia.enable_operation(confirm=True)
    assert cia.csp_target == 0
    cia.disable_voltage()
    drive.od[(0x6064, 0)] = drive.od[(0x607A, 0)] = 50000
    for word in (0x06, 0x07, 0x0F):
        motor.write_object(_entry(0x6040), word, confirm=True)
    time.sleep(0.02)
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="no CSP target yet"):
        motor.write_object(_entry(0x607A), 5, confirm=True)
    assert _written(controller, start, 0x607A) == [] and drive.od[(0x6064, 0)] == 50000


_SDK_STOPS = {
    "FD": lambda motor: motor.disable(),
    "ISTOP": lambda motor: motor.multidrive().istop(),
    "FREE": lambda motor: motor.multidrive().free(),
    "SVOFF": lambda motor: motor.multidrive().svoff(),
    "BRAKE": lambda motor: motor.multidrive().brake(),
}


@pytest.mark.parametrize("route", sorted(_RACED))
@pytest.mark.parametrize("stop", sorted(_SDK_STOPS))
@pytest.mark.parametrize("hook", ["_require_control", "sent"])
def test_every_stop_frame_for_the_motor_counts_for_an_object_write_it_overlaps(od, route, stop, hook):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 2
    controller.nmt_start(6, confirm=True)
    motor.multidrive().prepare()
    fired: list[bool] = []
    name = "_download" if hook == "sent" else hook
    real = getattr(motor, name)

    def hooked(*args, **kwargs):
        result = real(*args, **kwargs)
        if not fired:
            fired.append(True)
            _SDK_STOPS[stop](motor)
        return result

    setattr(motor, name, hooked)
    index, value = _RACED[route]
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError):
        motor.write_object(_entry(index), value, confirm=True)
    assert fired and _stop_left_the_drive_stopped(controller, motor, drive, route, start)


@pytest.mark.parametrize("route", sorted(_RACED))
def test_a_stop_frame_for_another_motor_leaves_this_motors_object_write_alone(route):
    from dexmart import Controller, MockDrive

    drives = [MockDrive(n, firmware_version=FW) for n in (6, 7)]
    controller = Controller.mock(*drives, sdo_timeout=0.2)
    try:
        motor, other = (controller.add_motor(n) for n in (6, 7))
        controller.access_level = 3
        drives[1].ram[(1, 11)] = 2
        controller.nmt_start(7, confirm=True)
        other.multidrive().prepare()

        def stops_elsewhere():
            other.disable()
            other.multidrive().istop()
            other.cia402().quick_stop()
            other.run_stop_actions()

        flagged = _flag_a_stop_after_the_download(motor, stops_elsewhere)
        index, value = _RACED[route]
        assert motor.write_object(_entry(index), value, confirm=True) == value
        assert flagged and drives[0].od[(0x3014, 0)] == (route == "net_io")
        assert drives[0].controlwords == ([0x0F] if route == "cia402" else [])
    finally:
        controller.close()


_STOP_WRITES = {"X = 0": (0x3014, 0), "disable voltage": (0x6040, 0x00), "quick stop": (0x6040, 0x02)}
_ALL_SDK_STOPS = {
    **_SDK_STOPS,
    "CiA 402 quick stop": lambda motor: motor.cia402().quick_stop(),
    "stop actions": lambda motor: motor.run_stop_actions(),
}


def _stop_once_after(motor, name: str, stop, owner=None) -> list[bool]:
    fired: list[bool] = []
    owner = motor if owner is None else owner
    real = getattr(owner, name)

    def hooked(*args, **kwargs):
        result = real(*args, **kwargs)
        if not fired:
            fired.append(True)
            stop(motor)
        return result

    setattr(owner, name, hooked)
    return fired


def _multidrive_axis(controller, motor, drive) -> None:
    drive.ram[(1, 11)] = 2
    controller.nmt_start(6, confirm=True)
    motor.multidrive().prepare()


_BEFORE_THE_STOP_WORD = "_mark_enabled"
_STOP_WRITE_HOOKS = [
    *(
        ("X = 0", hook)
        for hook in ("_check_object_write", "net_io_stop_refusal", "_require_control", "_download")
    ),
    *(
        (word, hook)
        for word in ("disable voltage", "quick stop")
        for hook in ("_check_object_write", _BEFORE_THE_STOP_WORD)
    ),
]


@pytest.mark.parametrize("write, hook", _STOP_WRITE_HOOKS)
@pytest.mark.parametrize("stop", sorted(_ALL_SDK_STOPS))
def test_a_write_that_is_itself_a_stop_goes_out_whatever_stop_overlaps_it(od, write, stop, hook):
    """X = 0 stops a Net IO run that FD leaves turning (bench 2026-11-16); disable voltage and quick stop are
    the words the CiA 402 stops send. Refusing one because another stop moved the count would leave the run on."""
    controller, motor, drive = od
    index, value = _STOP_WRITES[write]
    _multidrive_axis(controller, motor, drive)
    if index == 0x3014:
        motor.write_net_io(1, confirm=True)
    owner = motor.cia402() if hook == _BEFORE_THE_STOP_WORD else None
    fired = _stop_once_after(motor, hook, _ALL_SDK_STOPS[stop], owner)
    start = len(controller.transport.sent)
    seen = motor.stop_count
    try:
        assert (
            motor.write_object(_entry(index), value, confirm=True, stop=lambda: motor.stop_count != seen)
            == value
        )
    except ReadbackMismatchError:
        assert hook == "_download"
    assert fired
    assert (index, 0, value.to_bytes(2, "little")) in _downloads(controller, start)
    if index == 0x3014:
        assert drive.od[(0x3014, 0)] == 0


@pytest.mark.parametrize("hook", ["_require_control", "_download"])
def test_net_io_x_0_goes_out_whatever_stop_overlaps_it(od, hook):
    controller, motor, drive = od
    motor.write_net_io(1, confirm=True)
    fired = _stop_once_after(motor, hook, lambda m: m.disable())
    start = len(controller.transport.sent)
    motor.write_net_io(0, confirm=True)
    assert fired and (0x3014, 0, b"\x00\x00") in _downloads(controller, start)
    assert drive.od[(0x3014, 0)] == 0
    assert motor.object_write_refusal(_entry(0x1017)) is None


def test_x_0_after_an_overlapping_stop_is_refused_while_09_16_inverts_inputs(od):
    """There X = 0 switches inputs on: it is no stop, and the stop that overlapped it stands."""
    controller, motor, drive = od
    motor.write_net_io(1, confirm=True)
    drive.ram[(9, 16)] = 0x0001
    fired = _stop_once_after(motor, "_require_control", lambda m: m.disable())
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="09-16"):
        motor.write_net_io(0, confirm=True)
    assert fired and [d for d in _downloads(controller, start) if d[0] == 0x3014] == []


@pytest.mark.parametrize(
    "index, value",
    [(0x3014, 1), (0x6040, 0x0F), (0x6040, 0x10F), (0x6040, 0x06), (0x6040, 0x07)],
    ids=["X = 1", "enable operation", "halt", "shutdown", "switch on"],
)
@pytest.mark.parametrize("hook", ["_check_object_write", "_require_control"])
def test_a_write_that_can_start_or_advance_the_drive_is_still_refused_for_an_overlapping_stop(
    od, index, value, hook
):
    controller, motor, drive = od
    fired = _stop_once_after(motor, hook, lambda m: m.disable())
    start = len(controller.transport.sent)
    with pytest.raises(SafetyError):
        motor.write_object(_entry(index), value, confirm=True)
    assert fired and (index, 0, value.to_bytes(2, "little")) not in _downloads(controller, start)


def _another_call_holding_the_motion_lock(motor):
    """What a move_to, an MIT enable() or a parameter write holds across its SDO exchanges."""
    return motor._op_lock


def _in_thread(fn, *args, **kwargs) -> tuple[threading.Thread, list]:
    out: list = []

    def run():
        try:
            out.append(fn(*args, **kwargs))
        except Exception as exc:
            out.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, out


def _until(condition, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > end:
            return False
        time.sleep(0.005)
    return True


@pytest.mark.parametrize("word", [0x00, 0x02], ids=["disable voltage", "quick stop"])
def test_a_stop_word_written_as_an_object_waits_for_a_motion_call_in_progress_then_goes_out(od, word):
    """Known limit (manual 8.1, ACCEPTANCE 74): the typed stop is an OD write, in order with the others."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    with _another_call_holding_the_motion_lock(motor):
        writer, written = _in_thread(motor.write_object, _entry(0x6040), word, confirm=True)
        assert not _until(lambda: drive.controlwords, 0.3), "the typed stop overtook a motion call"
    writer.join(5)
    assert written == [word] and drive.controlwords == [word]


def test_a_stop_word_written_as_an_object_is_a_stop_for_the_cia402_set_points(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.prepare()
    c.set_velocity_limit(1000)
    c.set_mode(PROFILE_VELOCITY, confirm=True)
    c.enable_operation(confirm=True)
    drive.cia_frozen = True
    epoch = motor._torque_epoch
    assert motor.write_object(_entry(0x6040), 0x02, confirm=True) == 0x02
    assert c.stopped and motor._torque_epoch != epoch
    with pytest.raises(SafetyError, match="a stop was sent"):
        c.set_velocity(10, confirm=True)
    controller.access_level = 0
    sent = len(controller.transport.sent)
    with pytest.raises(SafetyError, match="access level 3"):
        motor.write_object(_entry(0x6040), 0x00, confirm=True)
    assert len(controller.transport.sent) == sent


def test_disable_voltage_written_as_an_object_ends_the_cia402_hold_like_the_stop_it_is(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    with pytest.raises(SafetyError, match="CiA 402 control is on"):
        motor.write_object(_entry(0x6081), 500, confirm=True)
    assert motor.write_object(_entry(0x6040), 0x00, confirm=True) == 0x00
    assert not motor.cia402().enabled
    motor.write_object(_entry(0x6081), 500, confirm=True)
    assert drive.od[(0x6081, 0)] == 500


def test_a_stop_word_written_as_an_object_goes_out_while_writes_are_blocked(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    drive.inject = "sdo_timeout"
    with pytest.raises(SdoTimeoutError):
        motor.write_object(_entry(0x6040), 0x07, confirm=True)
    with pytest.raises(SafetyError, match="result unknown"):
        motor.write_object(_entry(0x6040), 0x06, confirm=True)
    sent = len(controller.transport.sent)
    with pytest.raises(AmbiguousDownloadError):
        motor.write_object(_entry(0x6040), 0x00, confirm=True)
    assert _downloads(controller, sent) == [(0x6040, 0, bytes([0x00, 0]))]
    assert motor.cia402().enabled
    assert drive.controlwords[-1] == 0x00


def test_a_typed_stop_word_that_fails_before_it_is_sent_still_goes_out_once(od):
    """RX broken, TX working: the exchange refuses before its send, so the word goes out unanswered once
    (Codex b73a8fa)."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    controller.transport.rx_broken = True
    deadline = time.monotonic() + 1.0
    while controller.session.failure is None and time.monotonic() < deadline:
        time.sleep(0.01)
    sent = len(controller.transport.sent)
    with pytest.raises(TransportError):
        motor.write_object(_entry(0x6040), 0x02, confirm=True)
    assert _downloads(controller, sent) == [(0x6040, 0, (0x02).to_bytes(2, "little"))]
    assert motor.cia402().enabled


def test_a_typed_stop_word_answered_with_a_bad_reply_is_not_resent(od, monkeypatch):
    """RX alive: a resend's late ack could confirm the next stop word (Codex ea3707c)."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)

    def bad_reply(*_):
        raise SdoProtocolError("unexpected SDO reply")

    monkeypatch.setattr(motor._sdo, "write_u16", bad_reply)
    sent = len(controller.transport.sent)
    with pytest.raises(SdoProtocolError):
        motor.write_object(_entry(0x6040), 0x02, confirm=True)
    assert _downloads(controller, sent) == []
    assert motor.cia402().enabled


def test_close_sends_disable_voltage_again_after_one_written_as_an_object_got_no_answer(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    drive.inject = "sdo_timeout"
    with pytest.raises(SdoTimeoutError):
        motor.write_object(_entry(0x6040), 0x00, confirm=True)
    assert (
        drive.controlwords == [] and motor.enable_attempted
    )  # no resend: its late ack could confirm a later stop
    controller.close()
    assert drive.controlwords == [0x00]


@pytest.mark.parametrize("word", [0x00, 0x02], ids=["disable voltage", "quick stop"])
@pytest.mark.parametrize(
    "fault, error, frames",
    [("sdo_timeout", SdoTimeoutError, 1), ("sdo_abort", SdoAbortError, 1)],
    ids=["lost", "refused"],
)
def test_a_stop_word_written_as_an_object_that_the_drive_did_not_confirm_is_an_error(
    od, word, fault, error, frames
):
    """No second frame, lost or refused: its late reply could be taken by a later 6040h exchange as its own
    (Codex e575502 finding 1, ba2f782). enabled stays True, so the stops and close() send it again."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    drive.inject = fault
    sent = len(controller.transport.sent)
    with pytest.raises(error):
        motor.write_object(_entry(0x6040), word, confirm=True)
    assert _downloads(controller, sent) == [(0x6040, 0, word.to_bytes(2, "little"))] * frames
    assert not _uploads(controller, sent)
    assert motor.cia402().enabled and motor.cia402().stopped


def test_a_typed_stop_word_whose_result_is_unknown_blocks_later_writes_but_not_stops(od):
    """As any OD write whose result is unknown (Codex e575502, finding 2)."""
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    motor.write_object(_entry(0x6040), 0x06, confirm=True)
    drive.inject = "sdo_timeout"
    with pytest.raises(SdoTimeoutError):
        motor.write_object(_entry(0x6040), 0x00, confirm=True)
    with pytest.raises(SafetyError, match="result unknown"):
        motor.write_object(_entry(0x6040), 0x06, confirm=True)
    sent = len(controller.transport.sent)
    with pytest.raises(AmbiguousDownloadError):
        motor.write_object(_entry(0x6040), 0x02, confirm=True)
    assert _downloads(controller, sent) == [(0x6040, 0, bytes([0x02, 0]))]
    assert motor.cia402().enabled


def test_a_typed_x_0_does_not_make_way_for_another_stop_under_way(od):
    """The 09-16 read before a typed X = 0 is part of that stop (ACCEPTANCE 75), like the X = 0 itself."""
    controller, motor, drive = od
    motor.write_net_io(1, confirm=True)
    under_way, done = threading.Event(), threading.Event()

    def another_stop_waiting_for_its_node():
        with controller.session.stops_first():
            under_way.set()
            done.wait(2)

    other = threading.Thread(target=another_stop_waiting_for_its_node)
    other.start()
    assert under_way.wait(2)
    try:
        started = time.monotonic()
        writer, _ = _in_thread(motor.write_object, _entry(0x3014), 0, confirm=True)
        assert _until(lambda: drive.od[(0x3014, 0)] == 0, 1.0)
        took = time.monotonic() - started
    finally:
        done.set()
        other.join(2)
    writer.join(2)
    assert took < 0.05, f"the typed X = 0 made way for another stop for {took:.3f} s before its frame"


_NOT_THE_CONTROLWORD = {
    "sub-index 1": ({"sub": 1}, 2),
    "write-only sub-index 1": ({"sub": 1, "access": "wo"}, 2),
    "UNSIGNED32 in the file": ({"data_type": 0x0007}, 4),
}


@pytest.mark.parametrize("word", [0x00, 0x02], ids=["disable voltage", "quick stop"])
@pytest.mark.parametrize("entry", sorted(_NOT_THE_CONTROLWORD))
def test_a_stop_value_for_an_entry_that_is_not_the_controlword_is_written_to_that_entry_or_not_at_all(
    od, word, entry
):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    changes, size = _NOT_THE_CONTROLWORD[entry]
    other = dataclasses.replace(_entry(0x6040), **changes)
    start = len(controller.transport.sent)
    with pytest.raises(SdoAbortError):
        motor.write_object(other, word, confirm=True)
    assert _downloads(controller, start) == [(0x6040, other.sub, word.to_bytes(size, "little"))]
    assert drive.controlwords == [] and not motor.cia402().stopped


def test_a_quick_stop_goes_out_while_an_enable_whose_stop_callable_reads_the_drive_meets_a_6040h_write(od):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.prepare()
    the_write_holds_the_motion_lock = threading.Event()
    writes: list[threading.Thread] = []

    def the_writes_stop() -> bool:
        the_write_holds_the_motion_lock.set()
        return False

    def the_enables_stop() -> bool:
        if not writes:
            write, _ = _in_thread(
                motor.write_object, _entry(0x6040), 0x06, confirm=True, stop=the_writes_stop
            )
            writes.append(write)
            the_write_holds_the_motion_lock.wait(2)
            motor.read_pdo("rpdo", 1)
        return False

    start = len(controller.transport.sent)
    enable, _ = _in_thread(c.enable_operation, confirm=True, stop=the_enables_stop)
    assert the_write_holds_the_motion_lock.wait(2)
    stop, _ = _in_thread(c.quick_stop)
    assert _until(lambda: 0x02 in drive.controlwords, 2.0), "the quick stop waited behind the Enable"
    for thread in (enable, *writes, stop):
        thread.join(5)
        assert not thread.is_alive()
    assert _stop_left_the_drive_stopped(controller, motor, drive, "cia402", start)


_ENABLES_WITH_A_STOP_CALLABLE = {
    "enable_operation": lambda motor, stop: motor.cia402().enable_operation(confirm=True, stop=stop),
    "0x0F written as an object": lambda motor, stop: motor.write_object(
        _entry(0x6040), 0x0F, confirm=True, stop=stop
    ),
}


@pytest.mark.parametrize("enable", sorted(_ENABLES_WITH_A_STOP_CALLABLE))
def test_an_enable_never_asks_its_callers_stop_while_it_holds_the_lock_the_stop_words_wait_for(od, enable):
    controller, motor, drive = od
    drive.ram[(1, 11)] = 5
    c = motor.cia402()
    c.prepare()
    a_stop_word_would_wait: list[bool] = []

    def stop() -> bool:
        a_stop_word_would_wait.append(c._stop_lock.locked())
        return False

    _ENABLES_WITH_A_STOP_CALLABLE[enable](motor, stop)
    assert 0x0F in drive.controlwords
    assert a_stop_word_would_wait and not any(a_stop_word_would_wait)
