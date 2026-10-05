import pytest

from dexmart import multidrive as md
from dexmart import pdo
from dexmart.errors import ConfigError, SafetyError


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
    m.null()
    echo = m.wait_echo(1.0)
    assert echo.values[(0x3046, 1)] == 6  # servo off until SVON
    with pytest.raises(SafetyError, match="confirm"):
        m.svon()
    m.svon(confirm=True)
    m.jog(60, confirm=True)
    echo = m.wait_echo(1.0, after_seq=echo.seq + 1)
    assert echo.values[(0x3046, 5)] == 60 and echo.values[(0x3046, 1)] == 2
    m.istop()
    assert m.wait_echo(1.0, after_seq=echo.seq).values[(0x3046, 5)] == 0
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 0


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
    lite.jog(-100, confirm=True)
    assert drive.rpdo_log[-1] == (4, {(0x305B, 1): 1, (0x305B, 2): 0xFF9C})
    with pytest.raises(ConfigError):
        lite.move_absolute(10, confirm=True)


def test_stops_work_when_writes_are_blocked(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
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
    m.jog(60, confirm=True)
    controller.close()
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 5


def test_commands_need_prepare(md_rig):
    controller, motor, drive = md_rig
    with pytest.raises(SafetyError, match="prepare"):
        motor.multidrive().free()


def test_data_words_are_signed_16(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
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


def test_motion_refused_when_the_rpdo_mapping_changed_after_prepare(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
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
    m.svon(confirm=True)
    motor.write_raw("01-11", 2, "ram")  # same value, still a mode write
    with pytest.raises(SafetyError, match="prepare"):
        m.jog(10, confirm=True)
    m.free()  # stops keep the RPDO found by prepare()
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 5
    m.prepare()
    controller.nmt_reset_node(6, confirm=True)
    assert not m.prepared


def test_alarm_reset_counts_as_motion_for_close(md_rig):
    controller, motor, drive = md_rig
    m = motor.multidrive()
    m.prepare()
    m.alarm_reset()
    assert m.motion_sent
    controller.close()
    assert drive.rpdo_log[-1][1][(0x3051, 1)] == 5  # FREE on close
