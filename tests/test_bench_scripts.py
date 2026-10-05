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


def test_reset_node_records_boot_up(tmp_path):
    assert _load("bench_operator").main(["--mock", "--yes", "--out", str(tmp_path), "reset-node"]) == 0
    (log,) = tmp_path.iterdir()
    report = json.loads(log.read_text(encoding="utf-8"))
    assert report["boot_up_seen"] is True and report["heartbeats_after_reset"][-1][0] == 0
