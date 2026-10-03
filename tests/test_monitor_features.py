import pytest

from dexmart.errors import ConfigError, SafetyError, SdoAbortError, SdoTimeoutError
from dexmart.models import get_model, load_params
from dexmart.motor import Motor


def test_alarm_reset_and_history_clears(bench):
    motor, drive, *_ = bench
    drive.error_code = 0xA
    motor.alarm_reset()
    assert drive.maintenance == [0x0000] and drive.error_code == 0
    for call in (motor.clear_alarm_history, motor.clear_com_error_history, motor.configure):
        with pytest.raises(SafetyError, match="confirm"):
            call()
    motor.clear_alarm_history(confirm=True)
    motor.clear_com_error_history(confirm=True)
    assert drive.maintenance == [0x0000, 0x0022, 0x0026]


def test_configure_clears_prepare(bench):
    motor, drive, *_ = bench
    motor.prepare()
    motor.configure(confirm=True)
    assert drive.maintenance == [0x0027] and motor.limits is None


def test_maintenance_needs_verified_firmware(bench):
    _, drive, transport, session = bench
    motor = Motor(session, 6, get_model("PJI106"), load_params())
    with pytest.raises(SafetyError, match="verified_firmware"):
        motor.alarm_reset()
    with pytest.raises(SafetyError, match="verified_firmware"):
        motor.write_net_io(1, confirm=True)
    assert drive.maintenance == [] and drive.od[(0x3014, 0)] == 0


def test_net_io(bench):
    motor, drive, *_ = bench
    drive.od[(0x301E, 0)] = 5
    assert motor.read_net_io() == (0, 5)
    with pytest.raises(SafetyError, match="confirm"):
        motor.write_net_io(3)
    with pytest.raises(ConfigError):
        motor.write_net_io(0x10000, confirm=True)
    motor.write_net_io(3, confirm=True)
    assert drive.od[(0x3014, 0)] == 3


def test_monitor_user_and_engineer(bench):
    motor, drive, *_ = bench
    drive.od[(0x3046, 5)] = 0xFFF6  # Data05 M1 current speed, Signed in the OMS2 file
    drive.od[(0x3046, 1)] = 2
    monitor = motor.read_monitor()
    assert len(monitor) == 32
    assert (monitor["Data05"].name, monitor["Data05"].raw, monitor["Data05"].value) == (
        "M1: 當前轉速",
        0xFFF6,
        -10,
    )
    assert monitor["Data01"].value == 2
    drive.od[(0x3049, 1)] = 7
    assert motor.read_monitor_engineer()["Data01"].value == 7


def test_histories(bench):
    motor, drive, *_ = bench
    drive.od[(0x3033, 1)] = 4
    drive.od[(0x3048, 2)] = 0x85
    drive.od[(0x3047, 3)] = 9
    assert motor.read_alarm_history()["Data01"].value == 4
    assert motor.read_com_error_history()["Data02"].value == 0x85
    assert motor.read_warning_history_raw()[2] == 9


def test_dynamic_page_select_keeps_mit_prepared(bench):
    motor, drive, *_ = bench
    motor.prepare()
    drive.dynamic_pages[2] = list(range(100, 132))
    page = motor.read_dynamic(2)
    assert drive.ram[(9, 17)] == 2
    assert all(r.raw == 100 + int(k[4:]) - 1 for k, r in page.items())
    assert motor.limits is not None  # page select does not clear prepare()
    motor.send_mit(0, 0, 0, 0, 0)


def test_dynamic_page_limits(bench):
    motor, *_ = bench
    with pytest.raises(ConfigError, match="outside 0..3"):
        motor.read_dynamic(4)  # file allows 09-17 = 0..3
    with pytest.raises(ConfigError, match="page"):
        motor.read_dynamic(11)


def test_diagnosis_reads_mapped_registers(bench):
    motor, drive, *_ = bench
    drive.od[(0x3046, 5)] = 0xFFF6
    drive.ram[(6, 1)] = 3
    diag = {d.key: d for d in motor.read_diagnosis()}
    assert diag["Diag05"].value == -10  # 4604h, Signed
    assert diag["Diag07"].raw == drive.ram[(1, 11)]  # 3D0Ah = RAM 01-11
    assert diag["Diag16"].raw == 3  # 4200h = RAM 06-01, the STO1 function setting


def test_diagnosis_item_without_mapping():
    from dexmart.driverlist import DiagItem
    from dexmart.monitor import read_diagnosis

    item = DiagItem("DiagX", "HW", "HW", "Unsigned", 0x8100, "", "")
    (reading,) = read_diagnosis(None, [item])  # no SDO call is made for it
    assert reading.raw is None and reading.value is None


def test_maintenance_and_net_io_follow_the_unknown_result_block(bench):
    motor, drive, *_ = bench
    motor.identity
    drive.inject = "sdo_timeout"
    with pytest.raises(SdoTimeoutError):
        motor.write_net_io(1, confirm=True)
    for call in (
        motor.alarm_reset,
        lambda: motor.configure(confirm=True),
        lambda: motor.write_net_io(0, confirm=True),
    ):
        with pytest.raises(SafetyError, match="result unknown"):
            call()
    assert drive.maintenance == []


def test_parameter_timeout_blocks_configure(bench):
    motor, drive, *_ = bench
    motor.identity
    drive.inject = "sdo_timeout"
    with pytest.raises(SdoTimeoutError):
        motor.write_param("07-23", 3.3, "ram")
    with pytest.raises(SafetyError, match="result unknown"):
        motor.configure(confirm=True)


def test_maintenance_abort_does_not_block(bench):
    motor, drive, *_ = bench
    motor.identity
    drive.inject = "sdo_abort"
    with pytest.raises(SdoAbortError):
        motor.alarm_reset()
    motor.alarm_reset()
    assert drive.maintenance == [0x0000]


def test_net_io_write_marks_motor_for_disable_on_close(bench):
    motor, *_ = bench
    motor.write_net_io(1, confirm=True)
    assert motor.enable_attempted


def test_dynamic_select_and_read_are_atomic(bench, monkeypatch):
    import threading
    import time

    from dexmart import monitor as monitor_module

    motor, drive, *_ = bench
    drive.dynamic_pages[0] = [0] * 32
    drive.dynamic_pages[1] = [1] * 32
    original = monitor_module.read_items

    def slow_read(sdo, items):
        time.sleep(0.05)  # widen the window between page select and the reads
        return original(sdo, items)

    monkeypatch.setattr(monitor_module, "read_items", slow_read)
    results = {}
    threads = [
        threading.Thread(target=lambda p=p: results.__setitem__(p, motor.read_dynamic(p))) for p in (0, 1)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert {r.raw for r in results[0].values()} == {0}
    assert {r.raw for r in results[1].values()} == {1}
