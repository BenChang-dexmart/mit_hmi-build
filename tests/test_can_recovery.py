from types import SimpleNamespace

import pytest

from dexmart_hmi import can_recovery as recovery


def test_passive_recovery(monkeypatch):
    calls = []

    def run(args, **kwargs):
        calls.append(kwargs.get("input"))
        return SimpleNamespace(stdout="link/can can state ERROR-PASSIVE", returncode=0, stderr="")

    monkeypatch.setattr(recovery.subprocess, "run", run)
    app = SimpleNamespace(ask=lambda *a, **kw: True)
    monkeypatch.setattr(recovery.detect, "can_state", lambda c: "ERROR-ACTIVE")
    recovery.recover(recovery.offer(app, {"backend": "socketcan", "channel": "1"}))
    assert calls == [None, None, "link set dev can1 down\nlink set dev can1 up\n"]
    monkeypatch.setattr(recovery.detect, "can_state", lambda c: "ERROR-PASSIVE")
    with pytest.raises(OSError, match="ERROR-PASSIVE"):
        recovery.recover("can1")


def test_skip_listen_only_and_untrusted_names(monkeypatch):
    def run(args, **kwargs):
        assert args[-1] == "can0"
        return SimpleNamespace(stdout="link/can can <LISTEN-ONLY> state ERROR-PASSIVE")

    monkeypatch.setattr(recovery.subprocess, "run", run)
    for channel in ["can0", "eth0", "can1\nlink set dev can0 down"]:
        assert recovery.offer(None, {"backend": "socketcan", "channel": channel}) == ""


def test_no_means_connect_without_repair(monkeypatch):
    def run(args, **kwargs):
        assert "pkexec" not in args[0]
        return SimpleNamespace(stdout="link/can can state ERROR-PASSIVE")

    monkeypatch.setattr(recovery.subprocess, "run", run)
    channel = recovery.offer(
        SimpleNamespace(ask=lambda *a, **kw: False), {"backend": "socketcan", "channel": "can0"}
    )
    assert channel == ""
    recovery.recover(channel)


def test_passive_after_readback(monkeypatch):
    from dexmart_hmi import drive_reset

    notes = []
    motor = SimpleNamespace(boot_count=0, node=6)
    client = SimpleNamespace(read_u8=lambda *args: 0)
    controller = SimpleNamespace(
        session=SimpleNamespace(client=lambda *a, **kw: client),
        nmt_reset_node=lambda *a, **kw: setattr(motor, "boot_count", 1),
    )
    jobs = []
    worker = SimpleNamespace(reset_pending=False, check_open=lambda: None, submit=lambda *a: jobs.append(a))
    app = SimpleNamespace(
        worker=worker,
        controller=controller,
        connected_with={"backend": "socketcan", "channel": "1"},
        mit=SimpleNamespace(stop_stream=lambda: None),
        note=lambda text, *args: notes.append(text),
    )
    monkeypatch.setattr(recovery.detect, "can_state", lambda c: "ERROR-PASSIVE")
    drive_reset.start(app, controller, motor)
    reset, done, _ = jobs[0]
    done(reset())
    assert "ERROR-PASSIVE" in notes[-1]
