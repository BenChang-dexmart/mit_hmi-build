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


@pytest.mark.parametrize(
    "step",
    [
        "prepare",
        "enable-zero",
        "hold",
        "ram-write",
        "configure",
        "alarm-reset",
        "nmt-cycle",
        "reset-node",
        "timeout-chain",
        "timeout-poll",
        "preop-mit",
        "mode-set",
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
        "--mode",
        "0",
        "--out",
        str(tmp_path),
        step,
    ]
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


def test_multidrive_jog_rehearses_in_position_mode(tmp_path, monkeypatch):
    from dexmart.transport import mock

    original_init = mock.MockDrive.__init__

    def position_mode(self, *a, **k):
        original_init(self, *a, **k)
        self.ram[(1, 11)] = self.eep[(1, 11)] = 2

    monkeypatch.setattr(mock.MockDrive, "__init__", position_mode)
    assert _load("bench_operator").main(["--mock", "--yes", "--out", str(tmp_path), "multidrive-jog"]) == 0
    (log,) = tmp_path.iterdir()
    echoes = json.loads(log.read_text(encoding="utf-8"))["echoes"]
    assert [e[0] for e in echoes] == ["null", "svon", "jog+60", "jog-60", "istop"]
    assert all(isinstance(e[1], dict) for e in echoes)


def test_pdo_echo_rehearses_in_position_mode(tmp_path, monkeypatch):
    from dexmart.transport import mock

    original_init = mock.MockDrive.__init__

    def position_mode(self, *a, **k):
        original_init(self, *a, **k)
        self.ram[(1, 11)] = self.eep[(1, 11)] = 2

    monkeypatch.setattr(mock.MockDrive, "__init__", position_mode)
    assert _load("bench_operator").main(["--mock", "--yes", "--out", str(tmp_path), "pdo-echo"]) == 0
    (log,) = tmp_path.iterdir()
    report = json.loads(log.read_text(encoding="utf-8"))
    assert report["echo"]["values"]["3046h:01h"] == 6  # servo off
    assert report["tpdo1_frames_in_0_3s_idle"] == 0 and "note" not in report  # mock TPDO only answers RPDO


def test_cia402_velocity_needs_explicit_velocity(tmp_path):
    assert _load("bench_operator").main(["--mock", "--yes", "--out", str(tmp_path), "cia402-velocity"]) == 1


def test_cia402_velocity_rehearses_in_cia402_mode(tmp_path, monkeypatch):
    from dexmart.transport import mock

    original_init = mock.MockDrive.__init__

    def cia_mode(self, *a, **k):
        original_init(self, *a, **k)
        self.ram[(1, 11)] = self.eep[(1, 11)] = 5

    monkeypatch.setattr(mock.MockDrive, "__init__", cia_mode)
    args = ["--mock", "--yes", "--velocity", "100", "--out", str(tmp_path), "cia402-velocity"]
    assert _load("bench_operator").main(args) == 0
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
    code, report = _run(tmp_path, monkeypatch, setup, "--velocity", "100", "cia402-velocity")
    assert code == 1 and "ENOBUFS" in report["disable_voltage"]
    assert [s["v"] for s in report["samples"]] == [100, -100, 0]
    assert "Cut power" in capsys.readouterr().out


def test_reset_node_records_boot_up(tmp_path):
    assert _load("bench_operator").main(["--mock", "--yes", "--out", str(tmp_path), "reset-node"]) == 0
    (log,) = tmp_path.iterdir()
    report = json.loads(log.read_text(encoding="utf-8"))
    assert report["boot_up_seen"] is True and report["heartbeats_after_reset"][-1][0] == 0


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
        drive.ram[(1, 11)] = 2
        drive.on_rpdo = lambda n, values: None  # the drive echoes but never leaves Servo Off

    code, report = _run(tmp_path, monkeypatch, setup, "multidrive-jog")
    assert code == 1 and "SVON did not take effect" in report["result"]
    assert [e[0] for e in report["echoes"]] == ["null", "svon"]  # no JG went out


def test_jog_fails_loudly_when_free_does_not_stop(tmp_path, monkeypatch, capsys):
    def setup(drive):
        drive.ram[(1, 11)] = 2

        def stuck(n, values):
            drive.od[(0x3046, 1)] = 2  # Running, whatever the command

        drive.on_rpdo = stuck

    code, report = _run(tmp_path, monkeypatch, setup, "multidrive-jog")
    assert code == 1 and report["not_servo_off"] is True
    assert len(report["stops"]) == 4  # three FREE/SVOFF rounds and the final check
    assert "Cut power" in capsys.readouterr().out
