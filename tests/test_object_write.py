"""Motor.write_object: the OD tab's write of any object at access level 3 (user 2026-11-30). Each object takes
the path that already owns its rules and stops (dexmart.motor.object_route). Mock only."""

import threading
import time

import pytest

from dexmart import eds
from dexmart.errors import ConfigError, ReadbackMismatchError, SafetyError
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

    def racing(index, sub, value, what, size=2):
        real(index, sub, value, what, size)
        cia.quick_stop()  # an emergency stop on its own thread, just after the write went out

    motor._download = racing
    with pytest.raises(SafetyError, match="stop was sent again"):
        motor.write_object(_entry(0x6040), 0x0F, confirm=True)
    assert drive.controlwords == [0x0F, 0x02, 0x02]  # the quick stop, then once more after the write


def test_the_net_io_object_goes_through_write_net_io_and_its_stop(od):
    controller, motor, drive = od
    motor.write_object(_entry(0x3014), 0b1, confirm=True)
    assert drive.od[(0x3014, 0)] == 1
    assert controller.run_stops([motor]) == {} and drive.od[(0x3014, 0)] == 0


def test_a_net_io_object_write_of_0_still_makes_the_stop_clear_x(od):
    """ACCEPTANCE step 54(e): after any X write the stop sends X = 0 again."""
    controller, motor, _ = od
    motor.write_object(_entry(0x3014), 0, confirm=True)
    start = len(controller.transport.sent)
    assert controller.run_stops([motor]) == {}
    assert (0x3014, 0, b"\x00\x00") in _downloads(controller, start)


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
    for index, sub in ((0x1600 + md.rpdo - 1, 0), (0x1400 + md.rpdo - 1, 1)):
        with pytest.raises(SafetyError, match="Multi-Drive"):
            motor.write_object(_entry(index, sub), 0, confirm=True)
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
