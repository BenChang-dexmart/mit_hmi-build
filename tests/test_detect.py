"""Channel detection for the connect dialog (no Tk, no hardware)."""

import pytest

from dexmart_hmi import detect


def _net(tmp_path, name, kind, state):
    d = tmp_path / name
    d.mkdir()
    (d / "type").write_text(f"{kind}\n")
    (d / "operstate").write_text(f"{state}\n")


def test_socketcan_lists_can_interfaces_with_their_state(tmp_path):
    _net(tmp_path, "can1", 280, "down")
    _net(tmp_path, "can0", 280, "up")
    _net(tmp_path, "eth0", 1, "up")  # not CAN
    _net(tmp_path, "vcan0", 280, "unknown")  # vcan reports "unknown" when up
    found = detect.channels("socketcan", sys_net=tmp_path)
    assert [(c.channel, c.up) for c in found] == [("can0", True), ("can1", False), ("vcan0", True)]
    assert "DOWN" in found[1].label and "can1" in found[1].label


def test_socketcan_without_sysfs_finds_nothing(tmp_path):
    assert detect.channels("socketcan", sys_net=tmp_path / "missing") == []


def test_gs_usb_lists_adapters_in_scan_order(monkeypatch):
    monkeypatch.setattr(detect.sys, "platform", "win32")
    monkeypatch.setattr(detect, "_gs_usb_devices", lambda: ["candleLight (serial 1)", ""])
    found = detect.channels("gs_usb")
    assert [c.channel for c in found] == ["0", "1"]
    assert "candleLight" in found[0].label and found[1].label.startswith("1")


def test_gs_usb_error_is_reported_not_raised(monkeypatch):
    monkeypatch.setattr(detect.sys, "platform", "win32")

    def boom():
        raise RuntimeError("No backend available")

    monkeypatch.setattr(detect, "_gs_usb_devices", boom)
    assert detect.channels("gs_usb") == []
    assert "No backend available" in detect.last_error()


def test_mock_has_one_channel():
    assert [c.channel for c in detect.channels("mock")] == ["0"]


@pytest.mark.parametrize(
    "backend, text, expected",
    [
        ("gs_usb", "can0", "0"),
        ("gs_usb", "CAN 1", "1"),
        ("gs_usb", " 2 ", "2"),
        ("socketcan", "0", "can0"),
        ("socketcan", "can1", "can1"),
        ("socketcan", "vcan0", "vcan0"),
        ("mock", "can0", "can0"),
    ],
)
def test_channel_is_accepted_in_either_spelling(backend, text, expected):
    assert detect.normalize_channel(backend, text) == expected


def test_down_hint_names_the_command():
    hint = detect.down_hint("can1", 1_000_000)
    assert "sudo ip link set can1 type can bitrate 1000000" in hint and "up" in hint


def _fake(monkeypatch, found):
    monkeypatch.setattr(detect, "channels", lambda backend, sys_net="/sys/class/net": found)


def test_choices_keep_a_detected_current_channel(monkeypatch):
    from dexmart_hmi.app import channel_choices

    _fake(monkeypatch, [detect.Channel("can0", "can0  (UP)"), detect.Channel("can1", "can1  (UP)")])
    values, selected, _note = channel_choices("socketcan", "can1")
    assert values == ["can0  (UP)", "can1  (UP)"] and selected == "can1  (UP)"


def test_choices_pick_the_first_up_channel_when_the_current_one_is_gone(monkeypatch):
    from dexmart_hmi.app import channel_choices

    _fake(monkeypatch, [detect.Channel("can0", "can0  (DOWN)", False), detect.Channel("can1", "can1  (UP)")])
    assert channel_choices("socketcan", "can7")[1] == "can1  (UP)"
    _fake(monkeypatch, [detect.Channel("0", "0  candleLight")])
    assert channel_choices("gs_usb", "can0")[1] == "0  candleLight"  # Linux spelling on Windows


def test_choices_explain_an_empty_result(monkeypatch):
    from dexmart_hmi.app import channel_choices

    _fake(monkeypatch, [])
    monkeypatch.setattr("sys.platform", "win32")
    values, selected, note = channel_choices("gs_usb", "0")
    assert values == [] and selected == "0" and "Zadig" in note
    monkeypatch.setattr("sys.platform", "linux")
    assert "Zadig" not in channel_choices("gs_usb", "0")[2]
    assert channel_choices("socketcan", "can0")[2]


def test_choices_show_how_to_bring_a_down_interface_up(monkeypatch):
    from dexmart_hmi.app import channel_choices

    _fake(monkeypatch, [detect.Channel("can0", "can0  (DOWN)", False)])
    assert "sudo ip link set can0" in channel_choices("socketcan", "can0")[2]


def test_dialog_text_becomes_the_transport_channel():
    from dexmart_hmi.app import channel_from_text

    assert channel_from_text("gs_usb", "0  candleLight (serial 1)") == "0"
    assert channel_from_text("socketcan", "can1  (UP)") == "can1"
    assert channel_from_text("gs_usb", "can0") == "0"


def test_open_controller_accepts_either_spelling(monkeypatch):
    from dexmart import Controller
    from dexmart_hmi import app as app_mod

    seen = []
    monkeypatch.setattr(Controller, "pycan", classmethod(lambda cls, i, ch, br, **k: seen.append(ch)))
    monkeypatch.setattr(Controller, "socketcan", classmethod(lambda cls, ch, **k: seen.append(ch)))
    app_mod._open_controller({"backend": "gs_usb", "channel": "can0", "bitrate": 1_000_000}, [6], 1.0)
    app_mod._open_controller({"backend": "socketcan", "channel": "1", "bitrate": 1_000_000}, [6], 1.0)
    assert seen == ["0", "can1"]


def test_detect_nodes_scans_every_up_channel(monkeypatch):
    from dexmart_hmi import app as app_mod

    _fake(
        monkeypatch,
        [
            detect.Channel("can0", "can0  (UP)"),
            detect.Channel("can1", "can1  (DOWN)", False),
            detect.Channel("can2", "can2  (UP)"),
        ],
    )
    monkeypatch.setattr(app_mod, "scan_nodes", lambda s: {"can0": [10, 11], "can2": []}[s["channel"]])
    rows = app_mod.detect_nodes(
        {"backend": "socketcan", "channel": "can0", "bitrate": 1_000_000, "model": "PJI106"}
    )
    assert [(c.channel, nodes) for c, nodes in rows] == [("can0", [10, 11]), ("can1", None), ("can2", [])]


def test_gs_usb_detection_only_runs_on_windows(monkeypatch):
    """On Linux, python-can's gs_usb open detaches the kernel driver: can0/can1 of that adapter would vanish."""
    monkeypatch.setattr(detect, "_gs_usb_devices", lambda: ["candleLight"])
    monkeypatch.setattr(detect.sys, "platform", "linux")
    assert detect.channels("gs_usb") == [] and "socketcan" in detect.last_error()
    monkeypatch.setattr(detect.sys, "platform", "win32")
    assert [c.channel for c in detect.channels("gs_usb")] == ["0"]


def test_choices_say_when_the_saved_channel_was_replaced(monkeypatch):
    from dexmart_hmi.app import channel_choices

    _fake(monkeypatch, [detect.Channel("can0", "can0  (UP)")])
    _values, selected, note = channel_choices("socketcan", "can7")
    assert selected == "can0  (UP)" and "can7" in note


def test_down_hint_uses_the_dialog_bitrate(monkeypatch):
    from dexmart_hmi.app import channel_choices

    _fake(monkeypatch, [detect.Channel("can0", "can0  (DOWN)", False)])
    assert "bitrate 500000" in channel_choices("socketcan", "can0", 500_000)[2]


def test_dialog_text_with_a_space_after_can():
    from dexmart_hmi.app import channel_from_text

    assert channel_from_text("gs_usb", "can 1") == "1"


def test_detect_nodes_keeps_going_when_one_channel_fails(monkeypatch):
    from dexmart_hmi import app as app_mod

    _fake(monkeypatch, [detect.Channel("0", "0  a"), detect.Channel("1", "1  b")])

    def scan(s):
        if s["channel"] == "0":
            raise OSError("cannot open gs_usb channel 0: busy")
        return [6]

    monkeypatch.setattr(app_mod, "scan_nodes", scan)
    rows = app_mod.detect_nodes(
        {"backend": "gs_usb", "channel": "0", "bitrate": 1_000_000, "model": "PJI106"}
    )
    assert rows[1][1] == [6] and "busy" in rows[0][1]


def test_pick_prefers_the_selected_channel():
    from dexmart_hmi.app import pick_detected

    a, b = detect.Channel("can0", "can0  (UP)"), detect.Channel("can1", "can1  (UP)")
    assert pick_detected([(a, [6]), (b, [1, 2])], "can1  (UP)", "socketcan") == (b, [1, 2])
    assert pick_detected([(a, [6]), (b, [])], "can1  (UP)", "socketcan") == (a, [6])
    assert pick_detected([(a, "error"), (b, None)], "can1", "socketcan") is None


def test_gs_usb_handles_are_released(monkeypatch):
    """pyusb never closes a handle and WinUSB allows one: listing adapters and closing a bus both dispose it,
    or the next open fails with "[Errno 13] Access denied" (Windows, 2026-11-16)."""
    import sys
    import types

    from dexmart.transport.pycan import PyCanTransport

    disposed = []
    usb = types.ModuleType("usb")
    usb.util = types.ModuleType("usb.util")
    usb.util.dispose_resources = disposed.append

    class GsUsb:
        def __init__(self, d):
            self.gs_usb = d

        def __str__(self):
            return "candleLight"

        @classmethod
        def scan(cls):
            return [cls("pyusb-dev-0")]

    gs = types.ModuleType("gs_usb")
    gs.gs_usb = types.ModuleType("gs_usb.gs_usb")
    gs.gs_usb.GsUsb = GsUsb
    monkeypatch.setitem(sys.modules, "usb", usb)
    monkeypatch.setitem(sys.modules, "usb.util", usb.util)
    monkeypatch.setitem(sys.modules, "gs_usb", gs)
    monkeypatch.setitem(sys.modules, "gs_usb.gs_usb", gs.gs_usb)
    assert detect._gs_usb_devices() == ["candleLight"]
    assert disposed == ["pyusb-dev-0"]

    class Bus:
        gs_usb = GsUsb("pyusb-dev-1")

        def shutdown(self):
            raise RuntimeError("stop failed")  # released even then

    t = PyCanTransport(bus=Bus())
    try:
        t.close()
    except RuntimeError:
        pass
    assert disposed == ["pyusb-dev-0", "pyusb-dev-1"]


def test_uart_ports_use_the_stable_by_id_name(monkeypatch, tmp_path):
    """Linux renamed a replugged adapter ttyACM0 -> ttyACM1 (bench 2026-11-16); the by-id name stays."""
    import sys
    import types

    dev = tmp_path / "ttyACM1"
    dev.touch()
    (tmp_path / "by-id").mkdir()
    link = tmp_path / "by-id" / "usb-1a86_USB_Single_Serial_5ACB042037-if00"
    link.symlink_to(dev)

    class Port(types.SimpleNamespace):
        def __lt__(self, other):  # pyserial's ListPortInfo sorts by device
            return self.device < other.device

    ports = [
        Port(device=str(dev), description="USB Single Serial"),
        Port(device="/dev/ttyS0", description="n/a"),
    ]
    list_ports = types.ModuleType("serial.tools.list_ports")
    list_ports.comports = lambda: ports
    tools = types.ModuleType("serial.tools")
    tools.list_ports = list_ports
    monkeypatch.setitem(sys.modules, "serial", types.ModuleType("serial"))
    monkeypatch.setitem(sys.modules, "serial.tools", tools)
    monkeypatch.setitem(sys.modules, "serial.tools.list_ports", list_ports)
    found = {c.channel: c.label for c in detect.channels("uart", by_id_dir=tmp_path / "by-id")}
    assert str(link) in found and "ttyACM1" in found[str(link)]
    assert "/dev/ttyS0" in found  # a port without a by-id name keeps its device name


def test_can_state_reads_the_controller_state_from_ip():
    """Format of iproute2 `ip -details link show can0`; not captured on this bench (UNKNOWN beyond the format)."""
    import subprocess
    from types import SimpleNamespace

    text = (
        "3: can0: <NOARP,UP,LOWER_UP,ECHO> mtu 16 qdisc pfifo_fast state UP mode DEFAULT group default qlen 10\n"
        "    link/can  promiscuity 0 minmtu 0 maxmtu 0\n"
        "    can state {} (berr-counter tx 128 rx 0) restart-ms 0\n"
        "          bitrate 1000000 sample-point 0.750\n"
    )
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return SimpleNamespace(stdout=text.format("BUS-OFF"))

    assert detect.can_state("can0", run) == "BUS-OFF" and calls == [
        ["ip", "-details", "link", "show", "can0"]
    ]
    listen = text.format("ERROR-PASSIVE").replace("can state", "can <LISTEN-ONLY> state")
    assert detect.can_state("can0", lambda *a, **k: SimpleNamespace(stdout=listen)) == "ERROR-PASSIVE"
    assert detect.can_state("can0", lambda *a, **k: SimpleNamespace(stdout="Device does not exist")) == ""

    def missing(*a, **k):
        raise FileNotFoundError("ip")

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("ip", 1)

    assert detect.can_state("can0", missing) == "" and detect.can_state("can0", slow) == ""
