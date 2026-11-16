"""Smoke tests: the Monday bench scripts run end to end against the mock drive."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_readonly_survey_on_mock(tmp_path):
    assert _load("bench_readonly").main(["--mock", "--out", str(tmp_path)]) == 0
    (run,) = tmp_path.iterdir()
    report = json.loads((run / "readonly.json").read_text(encoding="utf-8"))
    assert report["driver_file"] == "OMS2MD1_V0100"
    assert len(report["all_max"]) == 288 and (run / "current.PELB").is_file()


def test_readonly_sends_only_sdo_uploads_and_survives_missing_3049h(tmp_path, monkeypatch):
    from dexmart.transport import mock

    sent = []
    real_send, real_init = mock.MockTransport.send, mock.MockDrive.__init__

    def record(self, frame):
        sent.append(frame)
        real_send(self, frame)

    def bench_like(self, *a, **k):
        real_init(self, *a, **k)
        for sub in range(1, 33):
            del self.od[(0x3049, sub)]  # the bench drive has no 3049h (abort 06020000h)

    monkeypatch.setattr(mock.MockTransport, "send", record)
    monkeypatch.setattr(mock.MockDrive, "__init__", bench_like)
    assert _load("bench_readonly").main(["--mock", "--out", str(tmp_path)]) == 1
    (run,) = tmp_path.iterdir()
    report = json.loads((run / "readonly.json").read_text(encoding="utf-8"))
    errors = [k for k, v in report.items() if isinstance(v, dict) and "error" in v]
    assert errors == ["read_monitor_engineer"] and "3049h" in report["read_monitor_engineer"]["error"]
    assert sent and all(f.can_id == 0x606 and f.data[0] in (0x40, 0x60, 0x70) for f in sent)


@pytest.mark.parametrize(
    "step",
    [
        "prepare",
        "enable-zero",
        "disabled-mit",
        "hold",
        "ram-write",
        "configure",
        "eep-readback",
        "dynamic",
        "alarm-reset",
        "nmt-cycle",
        "reset-node",
        "timeout-chain",
        "timeout-poll",
        "preop-mit",
        "watchdog-trip",
        "mit-move",
        "mit-velocity",
        "mit-torque",
        "mit-rate",
        "nmt-stopped",
        "timeout-disabled",
        "resetcomm-mode",
        "mit-range",
        "mit-fc-only",
        "mit-large",
        "mit-turn",
    ],
)
def test_operator_steps_rehearse_on_mock(tmp_path, step):
    args = [
        "--mock",
        "--yes",
        "--seconds",
        "0.2",
        "--timeout-ms",
        "50",
        "--out",
        str(tmp_path),
        step,
    ]
    if (
        step == "watchdog-trip"
    ):  # 0.1 s is too tight for a loaded test machine (2026-10-07); hardware keeps 0.1
        args[:0] = ["--trip-watchdog", "0.5"]
    assert _load("bench_operator").main(args) == 0


def test_configure_refuses_when_ram_and_eep_differ(tmp_path, monkeypatch):
    module = _load("bench_operator")
    from dexmart.transport import mock

    original_init = mock.MockDrive.__init__

    def drifted_init(self, *a, **k):
        original_init(self, *a, **k)
        self.ram[(1, 4)] = 1234  # RAM-only change, e.g. an unsaved edit

    monkeypatch.setattr(mock.MockDrive, "__init__", drifted_init)
    assert module.main(["--mock", "--yes", "--out", str(tmp_path), "configure"]) == 1
    (log,) = tmp_path.iterdir()
    report = json.loads(log.read_text(encoding="utf-8"))
    assert "differ" in report["result"] and report["ram_eep_differences"][0][0] == "01-04"
    assert "after_configure" not in report


def test_pdo_echo_refuses_in_mit_mode(tmp_path):
    assert _load("bench_operator").main(["--mock", "--yes", "--out", str(tmp_path), "pdo-echo"]) == 1
    (log,) = tmp_path.iterdir()
    assert "modes 0/1/2" in json.loads(log.read_text(encoding="utf-8"))["result"]


def _position_mode(drive, svon_status=7):
    """RAM 01-11 = 2 in effect as on the bench (Data01 7 after Configure); SVON leaves Data01 = svon_status."""
    drive.ram[(1, 11)] = 2
    drive.od[(0x3046, 1)] = 7
    original = drive.on_rpdo

    def on_rpdo(n, values):
        original(n, values)
        if values.get((0x3051, 1), 0) % 100 == 6:  # SVON
            drive.od[(0x3046, 1)] = svon_status

    drive.on_rpdo = on_rpdo


def test_multidrive_jog_rehearses_in_position_mode(tmp_path, monkeypatch):
    code, report = _run(tmp_path, monkeypatch, _position_mode, "multidrive-jog")
    assert code == 0
    echoes = report["echoes"]
    assert [e[0] for e in echoes] == ["null", "free_before_svon", "svon", "jog+60", "jog-60", "istop"]
    assert all(isinstance(e[1], dict) for e in echoes)
    assert report["before_svon"]["status"] == 4 and report["after_svon"]["status"] == 7


def test_pdo_echo_rehearses_in_position_mode(tmp_path, monkeypatch):
    code, report = _run(tmp_path, monkeypatch, _position_mode, "pdo-echo")
    assert code == 0
    assert report["echo"]["values"]["3046h:01h"] == 7
    assert report["tpdo1_frames_in_0_3s_idle"] == 0 and "note" not in report  # mock TPDO only answers RPDO


def test_jog_refused_when_ram_mode_is_not_in_effect(tmp_path, monkeypatch):
    def setup(drive):
        drive.ram[(1, 11)] = 2  # written, but no Configure: still MIT at rest
        drive.od[(0x3046, 1)] = 6

    code, report = _run(tmp_path, monkeypatch, setup, "multidrive-jog")
    assert code == 1 and "needs Configure" in report["result"] and "echoes" not in report


def test_cia402_velocity_needs_explicit_velocity(tmp_path):
    assert _load("bench_operator").main(["--mock", "--yes", "--out", str(tmp_path), "cia402-velocity"]) == 1
    args = ["--mock", "--yes", "--velocity", "100", "--out", str(tmp_path / "b"), "cia402-velocity"]
    assert _load("bench_operator").main(args) == 1  # --max-velocity has no default


def test_cia402_velocity_refuses_above_max_velocity(tmp_path, monkeypatch):
    def setup(drive):
        drive.ram[(1, 11)] = drive.eep[(1, 11)] = 5

    code, report = _run(
        tmp_path, monkeypatch, setup, "--velocity", "-2000", "--max-velocity", "200", "cia402-velocity"
    )
    assert code == 1 and "exceeds --max-velocity" in report["result"] and "state_before" not in report


def test_cia402_velocity_rehearses_in_cia402_mode(tmp_path, monkeypatch):
    from dexmart.transport import mock

    original_init = mock.MockDrive.__init__

    def cia_mode(self, *a, **k):
        original_init(self, *a, **k)
        self.ram[(1, 11)] = self.eep[(1, 11)] = 5

    monkeypatch.setattr(mock.MockDrive, "__init__", cia_mode)
    args = ["--mock", "--yes", "--velocity", "100", "--max-velocity", "100", "--out", str(tmp_path)]
    assert _load("bench_operator").main([*args, "cia402-velocity"]) == 0
    (log,) = tmp_path.iterdir()
    report = json.loads(log.read_text(encoding="utf-8"))
    assert [s["v"] for s in report["samples"]] == [100, -100, 0]
    assert report["mode_display"] == 3 and report["target_velocity_before"] == 0
    assert report["state_after"] == "switch_on_disabled"


def test_cia402_velocity_fails_when_disable_voltage_fails(tmp_path, monkeypatch, capsys):
    from dexmart.cia402 import Cia402

    def setup(drive):
        drive.ram[(1, 11)] = drive.eep[(1, 11)] = 5

    def broken(self):
        raise OSError("ENOBUFS")

    monkeypatch.setattr(Cia402, "disable_voltage", broken)
    code, report = _run(
        tmp_path, monkeypatch, setup, "--velocity", "100", "--max-velocity", "100", "cia402-velocity"
    )
    assert code == 1 and "ENOBUFS" in report["disable_voltage"]
    assert [s["v"] for s in report["samples"]] == [100, -100, 0]
    assert "Cut power" in capsys.readouterr().out


def test_reset_node_records_boot_up(tmp_path):
    assert _load("bench_operator").main(["--mock", "--yes", "--out", str(tmp_path), "reset-node"]) == 0
    (log,) = tmp_path.iterdir()
    report = json.loads(log.read_text(encoding="utf-8"))
    assert report["boot_up_seen"] is True and report["heartbeats_after_reset"][-1][0] == 0


def test_cia402_comm_timeout_rehearses_and_restores_05_23(tmp_path, monkeypatch):
    def setup(drive):
        drive.ram[(1, 11)] = drive.eep[(1, 11)] = 5

    argv = ("--timeout-ms", "50", "--velocity", "100", "--max-velocity", "100", "cia402-comm-timeout")
    code, report = _run(tmp_path, monkeypatch, setup, *argv)
    assert code == 0, report["result"]
    assert report["after_configure_05_23"] == {"ram": 50, "eep": 0}
    assert (
        report["restore"]["readback"] == {"ram": 0, "eep": 0} and report["restore"]["disable_voltage"] == "ok"
    )
    assert report["triggered"] is False  # the mock has no 05-23 model in CiA 402: UNKNOWN on hardware
    code, report = _run(tmp_path / "b", monkeypatch, setup, "--timeout-ms", "50", "cia402-comm-timeout")
    assert code == 1 and "--velocity" in report["result"] and "written" not in report


def test_cia402_comm_timeout_runs_with_ram_mode_5_over_another_eep_mode_only(tmp_path, monkeypatch):
    argv = ("--timeout-ms", "50", "--velocity", "100", "--max-velocity", "100", "cia402-comm-timeout")

    def ram_only(drive):  # the bench state of 2026-11-16: RAM 01-11 = 5 + Configure, EEP still 1
        drive.eep[(1, 11)] = 1
        drive.ram[(1, 11)] = 5
        drive._apply()

    code, report = _run(tmp_path, monkeypatch, ram_only, *argv)
    assert code == 0, report["result"]
    assert report["ram_eep_differences"] == [] and report["restore"]["readback"] == {"ram": 0, "eep": 0}

    def other_difference(drive):
        ram_only(drive)
        drive.ram[(5, 23)] = 7

    code, report = _run(tmp_path / "b", monkeypatch, other_difference, *argv)
    assert code == 1 and "05-23" in report["result"] and "written" not in report


def test_cia402_comm_timeout_end_state_after_a_reset_out_of_cia402_mode():
    clean = _load("bench_operator")._cia_clean
    after_reset = {
        "state": "not_ready_to_switch_on",
        "status": 0,
        "alarm": 0,
    }  # bench 2026-11-16, EEP 01-11 = 1
    assert clean(after_reset, 1) and not clean(after_reset, 5)
    assert clean({"state": "switch_on_disabled", "status": 6, "alarm": 0}, 5)
    assert not clean({"state": "fault", "status": 5, "alarm": 21}, 1) and not clean("SdoTimeout: no reply", 1)


def _run(tmp_path, monkeypatch, setup, *argv):
    """Run one operator step on a mock drive prepared by `setup(drive)`; return (exit code, report)."""
    from dexmart.transport import mock

    original_init = mock.MockDrive.__init__

    def patched(self, *a, **k):
        original_init(self, *a, **k)
        setup(self)

    monkeypatch.setattr(mock.MockDrive, "__init__", patched)
    code = _load("bench_operator").main(["--mock", "--yes", "--out", str(tmp_path), *argv])
    (log,) = tmp_path.iterdir()
    return code, json.loads(log.read_text(encoding="utf-8"))


def test_mode_set_refuses_when_eep_is_not_mit(tmp_path, monkeypatch):
    def setup(drive):
        drive.eep[(1, 11)] = drive.ram[(1, 11)] = 2

    code, report = _run(tmp_path, monkeypatch, setup, "--mode", "0", "mode-set")
    assert code == 1 and report["result"].startswith("Refused: EEP 01-11 = 2")


def test_mode_set_refuses_unless_servo_off(tmp_path, monkeypatch):
    def setup(drive):
        drive.od[(0x3046, 1)] = 2  # Running

    code, report = _run(tmp_path, monkeypatch, setup, "--mode", "0", "mode-set")
    assert code == 1 and "servo-off" in report["result"] and "written" not in report


def test_mode_set_fails_loudly_if_configure_changes_eep(tmp_path, monkeypatch, capsys):
    from dexmart.transport import mock

    real = mock.MockDrive._maintenance

    def copies_ram_to_eep(self, code):
        real(self, code)
        if code == 0x0027:
            self.eep[(1, 11)] = self.ram[(1, 11)]

    monkeypatch.setattr(mock.MockDrive, "_maintenance", copies_ram_to_eep)
    code, report = _run(tmp_path, monkeypatch, lambda drive: None, "--mode", "0", "mode-set")
    assert code == 1 and "EEP 01-11 changed" in report["result"]
    assert "reset-node will NOT restore MIT" in capsys.readouterr().out


def test_jog_refused_when_svon_has_no_effect(tmp_path, monkeypatch):
    def setup(drive):
        _position_mode(drive)
        drive.od[(0x3046, 1)] = 4  # Freeing, after an earlier FREE
        drive.on_rpdo = lambda n, values: None  # the drive echoes but stays Freeing

    code, report = _run(tmp_path, monkeypatch, setup, "multidrive-jog")
    assert code == 1 and "SVON did not take effect" in report["result"]
    assert [e[0] for e in report["echoes"]] == ["null", "free_before_svon", "svon"]  # no JG went out


def test_jog_refused_when_svon_reads_stop(tmp_path, monkeypatch):
    # Data01 0 was accepted before; on the bench it meant mode 0, where JG echoed but never turned.
    code, report = _run(tmp_path, monkeypatch, lambda d: _position_mode(d, svon_status=0), "multidrive-jog")
    assert code == 1 and "SVON did not take effect" in report["result"]
    assert report["before_svon"]["status"] == 4 and report["after_svon"]["status"] == 0
    assert [e[0] for e in report["echoes"]] == ["null", "free_before_svon", "svon"]


def test_jog_refused_when_free_does_not_read_freeing(tmp_path, monkeypatch):
    def setup(drive):
        _position_mode(drive)
        drive.on_rpdo = lambda n, values: None  # stays 7: SVON could not be told apart from it

    code, report = _run(tmp_path, monkeypatch, setup, "multidrive-jog")
    assert code == 1 and "FREE did not read 4" in report["result"]
    assert [e[0] for e in report["echoes"]] == ["null", "free_before_svon"]  # no SVON went out


def test_jog_fails_loudly_when_free_does_not_stop(tmp_path, monkeypatch, capsys):
    def setup(drive):
        _position_mode(drive)

        def stuck(n, values):
            drive.od[(0x3046, 1)] = 7 if values.get((0x3051, 1)) == 6 else 2  # never leaves servo-on

        drive.on_rpdo = stuck

    code, report = _run(tmp_path, monkeypatch, setup, "multidrive-jog")
    assert code == 1 and report["not_servo_off"] is True
    assert len(report["stops"]) == 4  # three FREE/SVOFF rounds and the final check
    assert "Cut power" in capsys.readouterr().out


def _status_after_configure(monkeypatch, status):
    """Data01 after Configure (0027h), set explicitly: bench mode 5 -> 6, mode 0 -> 0, mode 2 -> 7."""
    from dexmart.transport import mock

    real = mock.MockDrive._maintenance

    def maintenance(self, code):
        real(self, code)
        if code == 0x0027:
            self.od[(0x3046, 1)] = status

    monkeypatch.setattr(mock.MockDrive, "_maintenance", maintenance)


def test_mode_set_rehearses_when_drive_ends_servo_off(tmp_path, monkeypatch):
    _status_after_configure(monkeypatch, 6)
    code, report = _run(tmp_path, monkeypatch, lambda drive: None, "--mode", "5", "mode-set")
    assert code == 0 and report["after"] == {"ram": 5, "eep": 6}


def test_mode_set_accepts_the_bench_status_and_flags_it(tmp_path, monkeypatch, capsys):
    _status_after_configure(monkeypatch, 7)  # bench: mode 2 reads 7 right after Configure
    code, report = _run(tmp_path, monkeypatch, lambda drive: None, "--mode", "2", "mode-set")
    assert code == 0 and report["monitor_after"]["status"] == 7
    assert "FREE" in capsys.readouterr().out


def test_mode_set_fails_when_the_mode_is_not_shown_in_effect(tmp_path, monkeypatch, capsys):
    _status_after_configure(monkeypatch, 6)  # mode 2 should read 7: RAM 01-11 did not take effect
    code, report = _run(tmp_path, monkeypatch, lambda drive: None, "--mode", "2", "mode-set")
    assert code == 1 and "not shown in effect" in report["result"]
    assert "reset-node" in capsys.readouterr().out


def test_comm_timeout_is_retired(tmp_path, monkeypatch):
    code, report = _run(tmp_path, monkeypatch, lambda drive: None, "comm-timeout")
    assert code == 1 and "timeout-chain" in report["result"] and "timeout-poll" in report["result"]


def test_enable_zero_fails_when_disable_leaves_servo_on(tmp_path, monkeypatch, capsys):
    from dexmart import mit
    from dexmart.transport import mock

    real = mock.MockDrive._mit

    def stays_on(self, data):
        replies = real(self, data)
        self.od[(0x3046, 1)] = 7  # Moving, even after FD
        return replies

    monkeypatch.setattr(mock.MockDrive, "_mit", stays_on)
    sent = []
    monkeypatch.setattr(mock.MockDrive, "handle", _recording(mock.MockDrive.handle, sent))
    code, report = _run(tmp_path, monkeypatch, lambda drive: None, "enable-zero")
    assert code == 1 and report["status_after_disable"] == 7 and "not servo-off" in report["result"]
    assert mit.EXIT_MOTOR_MODE in [f.data for f in sent if f.can_id == 6]
    assert "Cut power" in capsys.readouterr().out


def _recording(handle, sent):
    def wrapped(self, frame):
        sent.append(frame)
        return handle(self, frame)

    return wrapped


# These two rely on the mock's 05-23 model: Configure applies it, Alarm Reset keeps it, reset node clears it.
def test_timeout_chain_trips_after_configure_and_restores_by_reset_node(tmp_path, monkeypatch):
    code, report = _run(tmp_path, monkeypatch, lambda drive: None, "--timeout-ms", "50", "timeout-chain")
    assert code == 0, report["result"]
    assert not report["ram_only"]["triggered"] and report["after_configure"]["triggered"]
    assert report["after_configure"]["after_alarm_reset"]["error_code"] == 0xD
    assert report["sdo_polling"].startswith("skipped: Alarm Reset")
    restore = report["restore"]
    assert any(state == 0 for state, _ in restore["reset_node_boot_up"])
    assert restore["health_after_reset"] == {"error_code": 0, "status": 6, "alarm": 0}


def test_timeout_chain_fails_when_reset_node_leaves_the_alarm(tmp_path, monkeypatch, capsys):
    from dexmart.transport import mock

    real = mock.MockDrive.power_cycle

    def keeps_alarm(self):
        alarm = self.od.get((0x3046, 2), 0) if hasattr(self, "od") else 0
        real(self)
        if alarm:
            self.error_code, self.od[(0x3046, 2)] = 0xD, alarm

    monkeypatch.setattr(mock.MockDrive, "power_cycle", keeps_alarm)
    code, report = _run(tmp_path, monkeypatch, lambda drive: None, "--timeout-ms", "50", "timeout-chain")
    assert code == 1 and "left in alarm" in report["result"]
    assert "not clean" in capsys.readouterr().out


def test_reset_node_without_boot_up_fails(tmp_path, monkeypatch):
    from dexmart.transport import mock

    real = mock.MockDrive._nmt
    monkeypatch.setattr(mock.MockDrive, "_nmt", lambda self, command: (real(self, command), [])[1])
    code, report = _run(tmp_path, monkeypatch, lambda drive: None, "reset-node")
    assert code == 1 and report["boot_up_seen"] is False and "boot-up" in report["result"]


def test_yes_needs_mock(monkeypatch):
    module = _load("bench_operator")

    def no_hardware(*a, **k):
        raise AssertionError("must not open CAN")

    monkeypatch.setattr(module.Controller, "socketcan", no_hardware)
    with pytest.raises(SystemExit) as info:
        module.main(["--yes", "prepare"])
    assert info.value.code == 2


def test_evidence_written_on_ctrl_c(tmp_path):
    module = _load("bench_operator")

    def interrupted(m, log, args):
        log["partial"] = 1
        raise KeyboardInterrupt

    module.STEPS["prepare"] = (interrupted, "test")
    assert module.main(["--mock", "--yes", "--out", str(tmp_path), "prepare"]) == 1
    (log,) = tmp_path.iterdir()
    report = json.loads(log.read_text(encoding="utf-8"))
    assert report["result"].startswith("KeyboardInterrupt") and report["partial"] == 1


@pytest.mark.parametrize("step", ["md-fd-stop", "md-preop-rpdo"])
def test_multidrive_stop_probes_rehearse_in_position_mode(tmp_path, monkeypatch, step):
    code, report = _run(tmp_path, monkeypatch, _position_mode, step)
    assert code == 0, report["result"]
    assert report["stops"][-1][1]["status"] in (4, 6)


def _cia402_mode(drive):
    drive.ram[(1, 11)] = 5
    drive.od[(0x3046, 1)] = 6


def _duty_mode(drive):
    drive.ram[(1, 11)] = 1
    drive.od[(0x3046, 1)] = 0


@pytest.mark.parametrize(
    ("setup", "step"),
    [
        (_position_mode, "md-position"),
        (lambda d: (_position_mode(d), d.ram.__setitem__((9, 3), 5)), "md-netio"),
        (_duty_mode, "md-lite-duty"),
        (_cia402_mode, "cia402-pp"),
        (_cia402_mode, "cia402-homing"),
        (_cia402_mode, "cia402-pt"),
        (_cia402_mode, "cia402-cyclic"),
        (_cia402_mode, "cia402-torque-probe"),
        (_cia402_mode, "cia402-bjc-damping"),
        (lambda d: None, "pdo-write"),
        (lambda d: d.ram.update({(3, 1): 1000, (3, 2): 1500, (3, 3): 1500, (3, 4): 1500}), "maintenance"),
    ],
)
def test_full_coverage_steps_rehearse(tmp_path, monkeypatch, setup, step):
    code, report = _run(tmp_path, monkeypatch, setup, step)
    assert code == 0, report["result"]


def test_set_zero_refuses_near_zero(tmp_path, monkeypatch):
    # the mock takes the commanded position as its own, so the zero-gain read gives 0: FE is not sent
    code, report = _run(tmp_path, monkeypatch, lambda d: None, "set-zero")
    assert code == 1 and "too close to 0" in report["result"]


def test_multi_mit_move_rehearses_on_mock_and_disables_every_motor(tmp_path):
    bench = _load("bench_operator")
    args = ["--mock", "--yes", "--seconds", "0.2", "--nodes", "5,6", "--out", str(tmp_path), "multi-mit-move"]
    assert bench.main(args) == 0
    (path,) = tmp_path.glob("*.json")
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["result"] == "completed" and report["channel"] == "mock"
    assert report["nodes"] == [5, 6] and report["node"] == 5  # node 5 is the main motor of this run
    assert report["disable_errors"] == {} and report["verify_errors"] == {}
    assert report["status_after_disable"] == {"5": 6, "6": 6}
    for node in ("5", "6"):
        assert set(report["summary"][node]) == {"plus", "back1", "minus", "back2"}
        moved = report["summary"][node]["plus"]["final_pos"] - report["start_pos"][node]
        assert abs(moved - bench.MOVE_RAD) < 0.05
        assert report["missed_feedback"][node] == 0


def test_multi_mit_move_stops_and_disables_when_a_node_goes_silent(tmp_path, monkeypatch):
    def setup(drive):
        if drive.node != 6:
            return
        answer = drive._mit

        def answer_then_silent(
            data,
        ):  # node 6 answers the first 50 frames (enable and the start), then no feedback
            replies = answer(data)
            return replies if len(drive.mit_frames) <= 50 else []

        drive._mit = answer_then_silent

    code, report = _run(tmp_path, monkeypatch, setup, "--nodes", "5,6", "multi-mit-move")
    assert code == 1 and "no MIT feedback" in report["result"]
    assert report["missed_feedback"]["6"] == 1
    assert report["status_after_disable"] == {"5": 6, "6": 6}  # both disabled after the failure


def test_multi_mit_move_needs_two_distinct_nodes(tmp_path):
    bench = _load("bench_operator")
    base = ["--mock", "--yes", "--out", str(tmp_path), "multi-mit-move"]
    for extra in ([], ["--nodes", "5"], ["--nodes", "5,5"], ["--nodes", "5,128"], ["--nodes", "a,6"]):
        with pytest.raises(SystemExit):
            bench.main(extra + base)
    assert not list(tmp_path.iterdir())  # refused before anything was connected or written


def test_disable_all_tries_every_motor_and_records_the_failure():
    from types import SimpleNamespace

    bench = _load("bench_operator")

    class Fake:
        def __init__(self, fail):
            self.fail, self.disabled = fail, 0

        def disable(self):
            self.disabled += 1
            if self.fail:
                raise RuntimeError("bus gone")

        def read_monitor(self):
            return {"Data01": SimpleNamespace(value=6)}

    motors = {5: Fake(fail=True), 6: Fake(fail=False)}
    log: dict = {}
    assert bench._disable_all(motors, log) is True
    assert motors[5].disabled == 1 and motors[6].disabled == 1
    assert "bus gone" in log["disable_errors"][5] and 6 not in log["disable_errors"]
    assert log["status_after_disable"] == {5: 6, 6: 6}


@pytest.mark.parametrize("method", [33, 34])
def test_cia402_homing_z_methods_set_slow_speeds_and_record_supported_methods(tmp_path, monkeypatch, method):
    code, report = _run(tmp_path, monkeypatch, _cia402_mode, "--method", str(method), "cia402-homing")
    assert code == 0, report["result"]
    assert report["method"] == method and method in report["supported_60E3h"]
    assert report["homing_speeds"] == [10000, 10000]
    assert report["state_after"] == "switch_on_disabled"


def test_cia402_homing_travel_guard_ignores_the_new_count_after_the_home(tmp_path, monkeypatch):
    """Bench 2026-11-16: 6064h was 179964 before method 33 and -102 once the home was found; the guard took
    the difference for 180066 inc of travel and sent a quick stop."""

    def setup(drive):
        _cia402_mode(drive)
        drive.od[(0x6064, 0)] = 179964

    code, report = _run(tmp_path, monkeypatch, setup, "--method", "33", "cia402-homing")
    assert code == 0, report["result"]
    assert (
        report["pos_before"] == 179964 and report["homing_status"] == "attained" and report["pos_after"] == 0
    )


def test_cia402_homing_refuses_switch_methods(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="limit or home switches"):
        _run(tmp_path, monkeypatch, _cia402_mode, "--method", "1", "cia402-homing")


def test_set_homing_speeds_is_capped_by_the_velocity_limit(rig):
    from dexmart.errors import SafetyError

    controller, motor, drive = rig
    drive.ram[(1, 11)] = 5
    drive.od[(0x3046, 1)] = 6
    c = motor.cia402()
    c.prepare()
    c.set_velocity_limit(10000)
    with pytest.raises(SafetyError, match="exceeds"):
        c.set_homing_speeds(20000, 5000, confirm=True)
    with pytest.raises(SafetyError, match="confirm"):
        c.set_homing_speeds(5000, 5000)
    c.set_homing_speeds(8000, 4000, confirm=True)
    assert (drive.od[(0x6099, 1)], drive.od[(0x6099, 2)]) == (8000, 4000)


def test_torque_probe_tries_every_variant_restores_the_limits_and_stops_when_torque_appears(
    tmp_path, monkeypatch
):
    code, report = _run(tmp_path, monkeypatch, _cia402_mode, "cia402-torque-probe")
    assert code == 0 and report["found"] is None  # the mock produces no torque, as the PJI106 did in PT
    assert list(report["variants"]) == [
        *("bjc", "bjc_sync", "cst", "cst_sync", "pt", "pt_sync"),
        *("cst_vlimit", "pt_vlimit", "cst_vlimit_sync"),
    ]
    assert report["variants"]["bjc"]["mode_display"] == -1 and report["variants"]["bjc"]["kp_ks_duty"][
        :2
    ] == [0, 0]
    assert all(v["state_after"] == "switch_on_disabled" for v in report["variants"].values())
    assert report["variants"]["pt"]["summary"]["target_readback_6071h"] == [300]
    assert report["restore"] == {
        "60C8h": report["objects_before"]["60C8h"],
        "60C9h": report["objects_before"]["60C9h"],
    }


def test_torque_probe_stops_at_the_first_variant_with_current(tmp_path, monkeypatch):
    def setup(drive):
        _cia402_mode(drive)
        drive.od[(0x6078, 0)] = 290  # the drive reports current: the first attempt already counts

    code, report = _run(tmp_path, monkeypatch, setup, "cia402-torque-probe")
    assert code == 0 and report["found"] == "bjc" and list(report["variants"]) == ["bjc"]


def test_torque_probe_skips_basic_joint_control_when_a_gain_is_set(tmp_path, monkeypatch):
    def setup(drive):
        _cia402_mode(drive)
        drive.ram[(7, 21)] = 5  # Kp: the probe would no longer be torque only

    code, report = _run(tmp_path, monkeypatch, setup, "cia402-torque-probe")
    assert code == 0 and "07-21" in report["variants"]["bjc"]["error"]
    assert "hold" not in report["variants"]["bjc"] and "summary" in report["variants"]["cst"]


def test_bjc_damping_runs_every_gain_then_the_duty_limit_and_writes_the_parameters_back(
    tmp_path, monkeypatch
):
    def setup(drive):
        _cia402_mode(drive)
        drive.ram[(3, 5)] = 1000

    code, report = _run(tmp_path, monkeypatch, setup, "--torque", "100", "cia402-bjc-damping")
    assert code == 0, report["result"]
    assert list(report["runs"]) == ["ks3", "ks10", "ks30", "ks100", "duty50"]  # weakest gain first
    assert report["runs"]["ks30"]["ks_07_22"] == 30 and report["runs"]["duty50"]["duty_03_05"] == 50
    assert report["restore"] == {"07-21": 0, "07-22": 0, "03-05": 1000} == report["ram_before"]


def test_bjc_damping_stops_at_the_first_gain_that_oscillates_before_any_torque(tmp_path, monkeypatch):
    """Bench 2026-11-12: Ks = 1000 and 300 oscillated at about 600 per mille with no torque asked."""

    def setup(drive):
        _cia402_mode(drive)
        drive.od[(0x6078, 0)] = 600  # the current guard ends the idle time of the first gain

    code, report = _run(tmp_path, monkeypatch, setup, "--torque", "100", "cia402-bjc-damping")
    assert code == 0 and report["stopped_at"] == "ks3"
    first = report["runs"]["ks3"]
    assert first["ended_by"] == "current" and "hold" not in first and len(first["idle"]) == 1
    assert [k for k, v in report["runs"].items() if "skipped" in v] == ["ks10", "ks30", "ks100"]
    assert report["runs"]["duty50"]["ended_by"] == "current" and report["restore"]["07-22"] == 0
