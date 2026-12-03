from dataclasses import replace

import pytest

from dexmart.errors import ConfigError, SafetyError, SdoAbortError, SdoTimeoutError
from dexmart.models import get_model, load_params
from dexmart.motor import Motor


def test_alarm_reset_and_history_clears(bench):
    motor, drive, *_ = bench
    drive.error_code = 0xA
    motor.alarm_reset(confirm=True)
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


def test_maintenance_without_driver_file_is_refused(bench):
    # 2026-10-16: maintenance and Net IO writes are gated by the DRIVERLIST file, not verified_firmware
    _, drive, _, session = bench
    drive.strings[0x100A] = "ZZZ9MD1V999"  # no file for this firmware
    motor = Motor(session, 6, replace(get_model("PJI106"), verified_firmware=()), load_params())
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.alarm_reset(confirm=True)
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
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


def test_hw_info_reads_the_rows_of_the_page_ram_09_17_shows(bench):
    motor, drive, *_ = bench
    drive.ram[(9, 17)] = 1
    drive.hw_pages[1] = list(range(200, 232))
    info = motor.read_hw_info()
    assert info.page == 1 and drive.ram[(9, 17)] == 1  # read only: the page is never selected
    hw03 = next(r for r in info.readings if r.key == "HW03")
    assert (hw03.name, hw03.raw, hw03.description) == ("MosOT過溫值", 202, "單位：ADC")
    assert "HW01" not in [
        r.key for r in info.readings
    ]  # "-": not on this page, not read (as monitor.read_items)


def test_hw_info_of_a_page_the_file_does_not_describe_keeps_raw_values(bench):
    motor, drive, *_ = bench
    drive.ram[(9, 17)] = 12  # the OMS2 file describes pages 0..10
    drive.hw_pages[12] = [7] * 32
    info = motor.read_hw_info()
    assert info.page == 12 and len(info.readings) == 32
    assert {(r.name, r.raw) for r in info.readings} == {("", 7)}


def test_hw_info_without_the_object_is_an_abort(bench):
    motor, drive, *_ = bench
    drive.hw_pages = None
    with pytest.raises(SdoAbortError) as err:
        motor.read_hw_info()
    assert (err.value.index, err.value.code) == (0x3081, 0x06020000)


def test_select_hw_page_writes_ram_09_17_then_reads_that_page(bench):
    motor, drive, *_ = bench
    drive.hw_pages[2] = list(range(300, 332))
    info = motor.select_hw_page(2)
    assert drive.ram[(9, 17)] == 2 and info.page == 2
    assert next(r.raw for r in info.readings if r.key == "HW03") == 302
    assert motor.config_pending  # A_HMI asks for Configure after a page change


def test_select_hw_page_above_the_file_max_is_refused_not_clipped(bench):
    motor, drive, *_ = bench
    assert max(motor.driver.hw_info) == 10 and motor.param_info("09-17").raw_max == 3
    with pytest.raises(ConfigError, match="09-17: raw 4 outside 0..3"):
        motor.select_hw_page(4)
    assert drive.ram[(9, 17)] == 0 and not motor.config_pending


def test_select_hw_page_is_refused_by_a_stop_and_where_the_watch_page_is_not_09_17(bench):
    motor, drive, *_ = bench
    with pytest.raises(SafetyError, match="stopped"):
        motor.select_hw_page(1, stop=lambda: True)
    motor._driver = replace(motor.driver, watch_page=0x4508)
    with pytest.raises(ConfigError, match="4508h"):
        motor.select_hw_page(1)
    assert drive.ram[(9, 17)] == 0 and not motor.config_pending


def test_a_stop_after_the_page_write_reads_no_hweep(bench, monkeypatch):
    motor, drive, *_ = bench
    checks = iter([False, True])
    read = []
    monkeypatch.setattr(motor, "read_hw_info", lambda: read.append(1))
    with pytest.raises(SafetyError, match="stopped"):
        motor.select_hw_page(1, stop=lambda: next(checks))
    assert drive.ram[(9, 17)] == 1 and not read


def test_a_dynamic_read_without_a_page_reads_the_page_select_hw_page_selected(bench):
    motor, drive, *_ = bench
    with pytest.raises(ConfigError, match="no dynamic page"):
        motor.read_dynamic()
    motor.dynamic_page = 0
    motor.select_hw_page(2)
    motor.read_dynamic()
    assert drive.ram[(9, 17)] == 2


def test_a_dynamic_read_after_a_page_write_whose_read_back_failed_keeps_the_new_page(bench, monkeypatch):
    from dexmart.errors import ReadbackError

    motor, drive, *_ = bench
    motor.dynamic_page = 0
    read = motor._sdo.read_u16
    failed = []

    def read_back_times_out_once(index, sub):
        if drive.ram[(9, 17)] == 2 and not failed:
            failed.append(1)
            raise SdoTimeoutError("no reply")
        return read(index, sub)

    monkeypatch.setattr(motor._sdo, "read_u16", read_back_times_out_once)
    with pytest.raises(ReadbackError):
        motor.select_hw_page(2)
    motor.read_dynamic()
    assert failed and drive.ram[(9, 17)] == 2


def test_a_refused_page_write_keeps_the_old_dynamic_page(bench):
    motor, drive, *_ = bench
    motor.dynamic_page = 1
    with pytest.raises(SafetyError, match="stopped"):
        motor.select_hw_page(2, stop=lambda: True)
    assert motor.dynamic_page == 1 and drive.ram[(9, 17)] == 0


def test_hw_info_is_dropped_when_the_page_changes_during_the_read(bench, monkeypatch):
    from dexmart.errors import PageChangedError

    motor, drive, *_ = bench
    read = motor._sdo.read_u16

    def read_and_switch(index, sub):
        if index == 0x3081:
            drive.ram[(9, 17)] = 2  # another master selects page 2 meanwhile
        return read(index, sub)

    monkeypatch.setattr(motor._sdo, "read_u16", read_and_switch)
    with pytest.raises(PageChangedError, match="page changed from 0 to 2"):
        motor.read_hw_info()


def test_hw_info_keeps_every_row_when_a_file_repeats_an_index_key(bench, monkeypatch):
    from dexmart.driverlist import load_driver_file

    motor, drive, *_ = bench
    driver = load_driver_file("H06", "MDS1", 100)
    rows = driver.hw_info[0]
    assert len({i.key for i in rows}) < len(rows)  # H06MDS1 V0100 numbers HW01 and HW02 twice
    monkeypatch.setattr(motor, "_require_data_file", lambda: driver)
    drive.hw_pages[0] = list(range(100, 132))
    info = motor.read_hw_info()
    shown = [i for i in rows if i.name != "-"]
    assert [(r.key, r.name, r.raw) for r in info.readings] == [
        (i.key, i.name, 100 + (i.modbus & 0xFF)) for i in shown
    ]


def test_diagnosis_reads_mapped_registers(bench):
    motor, drive, *_ = bench
    drive.od[(0x3046, 5)] = 0xFFF6
    drive.ram[(6, 1)] = 3
    diag = {d.key: d for d in motor.read_diagnosis()}
    assert diag["Diag05"].value == -10  # 4604h, Signed
    assert diag["Diag07"].raw == drive.ram[(1, 11)]  # 3D0Ah = RAM 01-11
    assert diag["Diag16"].raw == 3  # 4200h = RAM 06-01, the STO1 function setting


class _Registers:
    """read_u16 over Modbus addresses; every other register reads 0."""

    def __init__(self, values: dict[int, int]):
        from dexmart.driverlist import modbus_to_sdo

        self.values = {modbus_to_sdo(address): value for address, value in values.items()}

    def read_u16(self, index, sub):
        return self.values.get((index, sub), 0)


def test_io_rows_carry_the_state_bit_and_the_function_list():
    """A_HMI FormManage.cpp, IOFunction: arguments are the status row, its bit and the function list; the
    row's own value is the function code. OMS2MD1 V0101: Diag15 (4605h) is the X status, Diag18 (4611h) Y."""
    from dexmart.driverlist import load_driver_file
    from dexmart.monitor import read_diagnosis

    f = load_driver_file("OMS2", "MD1", 101)
    registers = _Registers({0x4605: 0b10, 0x4611: 0b1, 0x4200: 23, 0x4201: 24, 0x4210: 1, 0x4211: 2})
    rows = {r.key: r for r in read_diagnosis(registers, f.diagnosis, f.optables)}
    assert {k for k, r in rows.items() if r.hidden} == {"Diag15", "Diag18"}
    assert (rows["Diag16"].state, rows["Diag16"].value) == (False, 23)  # STO1: X bit 0
    assert (rows["Diag17"].state, rows["Diag17"].value) == (True, 24)  # STO2: X bit 1
    assert (rows["Diag19"].state, rows["Diag20"].state) == (True, False)  # Y0, Y1: Y bits 0 and 1
    assert rows["Diag16"].functions == "23 = STO1, 24 = STO2 "
    assert rows["Diag19"].functions.startswith("0 = NC, 1 = SPD-OUT, 2 = ALM-OUT")
    assert (rows["Diag07"].state, rows["Diag07"].functions) == (None, "")


@pytest.mark.parametrize(
    ("model", "fw", "version", "key"),
    [
        ("K04", "MDS2", 402, "Diag20"),  # names Diag18, an IO row of its own, not a status row
        ("RMS1", "MD1", 101, "Diag22"),  # names 'Dia21'; A_HMI's substr(4, 2) would read Diag01
    ],
)
def test_an_io_row_whose_status_row_is_not_a_hidden_status_row_has_no_state(model, fw, version, key):
    from dexmart.driverlist import load_driver_file
    from dexmart.monitor import read_diagnosis

    f = load_driver_file(model, fw, version)
    rows = {r.key: r for r in read_diagnosis(_Registers({}), f.diagnosis, f.optables)}
    assert rows[key].state is None and rows[key].functions


def test_diagnosis_item_without_mapping():
    from dexmart.driverlist import DiagItem
    from dexmart.monitor import read_diagnosis

    item = DiagItem("DiagX", "HW", "HW", "Unsigned", 0x8100, "", "")
    (reading,) = read_diagnosis(None, [item])  # no SDO call is made for it
    assert reading.raw is None and reading.value is None


def test_maintenance_and_net_io_follow_the_unknown_result_block(bench, monkeypatch):
    motor, drive, *_ = bench
    motor.identity
    logic = motor._net_io_logic

    def then_time_out():
        value = logic()
        drive.inject = "sdo_timeout"
        return value

    monkeypatch.setattr(motor, "_net_io_logic", then_time_out)
    with pytest.raises(SdoTimeoutError):
        motor.write_net_io(1, confirm=True)
    for call in (
        lambda: motor.alarm_reset(confirm=True),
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
        motor.write_param("05-23", 500, "ram")
    with pytest.raises(SafetyError, match="result unknown"):
        motor.configure(confirm=True)


def test_maintenance_abort_does_not_block(bench):
    motor, drive, *_ = bench
    motor.identity
    drive.inject = "sdo_abort"
    with pytest.raises(SdoAbortError):
        motor.alarm_reset(confirm=True)
    motor.alarm_reset(confirm=True)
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


def test_alarm_reset_leaves_comm_timeout_reset_node_clears(rig):
    controller, motor, drive = rig
    drive.error_code = 0xD  # CAN communication timeout
    motor.alarm_reset(confirm=True)
    assert drive.error_code == 0xD
    controller.nmt_reset_node(6, confirm=True)
    assert drive.error_code == 0


def test_drive_range_refuses_before_sending(bench):
    motor, drive, transport, _ = bench
    assert motor.param_info("07-23").check_drive_range  # OMS2 V0100 file marks it reserved
    drive.max[(7, 23)] = 0  # what the bench drive reports (2026-10-05)
    with pytest.raises(ConfigError, match="drive's own range is 0..0"):
        motor.write_param("07-23", 3.3, "ram")
    assert drive.ram[(7, 23)] == 0
    motor.write_param("07-23", 0, "ram")  # refused before sending, so writes are not blocked
    assert not motor.param_info("05-23").check_drive_range


def test_drive_range_read_timeout_does_not_block(bench):
    motor, drive, *_ = bench
    drive.max.update(dict.fromkeys(((7, 23), (7, 24), (7, 25)), 0xFFFF))  # firmware with writable MIT ranges
    motor.identity
    state = drive.nmt_state
    # stopped: no SDO reply, so every attempt of the Min read times out (upload retries)
    drive.nmt_state = 0x04
    with pytest.raises(SdoTimeoutError):
        motor.write_param("07-23", 3.3, "ram")
    drive.nmt_state = state
    assert motor.write_param("07-23", 3.3, "ram") == 33


def test_engineer_monitor_missing_object(bench):
    motor, drive, *_ = bench
    for sub in range(1, 33):
        del drive.od[(0x3049, sub)]  # OMS2 V0100 aborts 3049h (bench 2026-10-05)
    with pytest.raises(ConfigError, match="no engineer monitor object"):
        motor.read_monitor_engineer()


def test_write_many_checks_drive_range_before_any_write(bench):
    motor, drive, transport, _ = bench
    drive.max[(7, 23)] = 0
    with pytest.raises(ConfigError, match="drive's own range"):
        motor.write_many({"05-23": 500, "07-23": 33}, "ram")
    assert not [f for f in transport.sent if f.data[:1] == b"\x2b"]


def test_drive_range_compares_the_whole_word(bench):
    motor, drive, *_ = bench
    drive.max[(5, 30)] = 1  # bench table for 05-30 (mask 0x1)
    drive.ram[(5, 30)] = 0b100  # reserved bit2 set
    with pytest.raises(ConfigError, match="drive's own range is 0..1"):
        motor.write_param("05-30", 0b101, "ram")
    assert drive.ram[(5, 30)] == 0b100


def test_alarm_reset_needs_confirm(bench):
    motor, drive, transport, _ = bench
    motor.driver
    sent = len(transport.sent)
    with pytest.raises(SafetyError, match="confirm"):
        motor.alarm_reset()
    assert len(transport.sent) == sent
