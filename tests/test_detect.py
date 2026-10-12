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


def test_same_port_follows_by_id_links(tmp_path):
    (tmp_path / "ttyACM1").touch()
    (tmp_path / "usb-SOULDE-if00").symlink_to(tmp_path / "ttyACM1")
    assert detect.same_port(str(tmp_path / "usb-SOULDE-if00"), str(tmp_path / "ttyACM1"))
    assert not detect.same_port(str(tmp_path / "usb-SOULDE-if00"), str(tmp_path / "ttyACM0"))
    assert detect.same_port("com3", "COM3") and detect.is_serial_port("COM12")
    assert not detect.is_serial_port("can0")


def test_soulde_ports_are_listed_once_per_can_channel(tmp_path):
    (tmp_path / "ttyACM0").touch()
    (tmp_path / "ttyACM1").touch()
    (tmp_path / "serial" / "by-id").mkdir(parents=True)
    (tmp_path / "serial" / "by-id" / "usb-SOULDE_Studio_USB2CAN_397E-if00").symlink_to(tmp_path / "ttyACM0")
    (tmp_path / "serial" / "by-id" / "usb-Other_CDC-if00").symlink_to(tmp_path / "ttyACM1")
    found = detect._soulde_ports(tmp_path)
    port = str(tmp_path / "ttyACM0")
    assert [c.channel for c in found] == [
        f"{port}@1",
        f"{port}@2",
        f"{port}@1+2",
    ]  # non-SOULDE CDC: not offered
    assert found[2].label.startswith(f"{port}@1+2  CAN1+CAN2  ")
    assert found[0].label.startswith(f"{port}@1  CAN1  ") and found[0].label.endswith(
        "usb-SOULDE_Studio_USB2CAN_397E-if00"
    )
    assert found[1].label.startswith(f"{port}@2  CAN2  ")


def test_soulde_windows_ports_match_vid_and_pid(monkeypatch):
    import types

    class Port:
        def __init__(self, device, vid, pid, description):
            self.device, self.vid, self.pid, self.description = device, vid, pid, description

        def __lt__(self, other):  # pyserial's ListPortInfo sorts by device
            return self.device < other.device

    ports = [
        Port("COM3", 0x1483, 0x1110, "USB2CAN"),
        Port("COM4", 0x1483, 0x1114, "outside the PID range"),
        Port("COM5", 0x0483, 0x1110, "other vendor"),
        Port("COM6", 0x1483, 0x1113, "USB2CAN"),
    ]
    list_ports = types.ModuleType("serial.tools.list_ports")
    list_ports.comports = lambda: ports
    for name, mod in (
        ("serial", types.ModuleType("serial")),
        ("serial.tools", types.ModuleType("serial.tools")),
    ):
        monkeypatch.setitem(detect.sys.modules, name, mod)
    monkeypatch.setitem(detect.sys.modules, "serial.tools.list_ports", list_ports)
    monkeypatch.setattr(detect.sys, "platform", "win32")
    assert [c.channel for c in detect._soulde_ports()] == [
        "COM3@1",
        "COM3@2",
        "COM3@1+2",
        "COM6@1",
        "COM6@2",
        "COM6@1+2",
    ]


def test_split_channel_takes_only_a_trailing_at_1_or_2():
    assert detect.split_channel("/dev/ttyACM0@2") == ("/dev/ttyACM0", 2)
    assert detect.split_channel("COM3@1") == ("COM3", 1)
    assert detect.split_channel("/dev/ttyACM0") == ("/dev/ttyACM0", None)
    assert detect.split_channel("/dev/ttyACM0@3") == ("/dev/ttyACM0@3", None)
    assert detect.split_channel("can0") == ("can0", None)


def test_same_channel_needs_the_same_port_and_the_same_channel(tmp_path):
    (tmp_path / "ttyACM0").touch()
    link = tmp_path / "usb-SOULDE-if00"
    link.symlink_to(tmp_path / "ttyACM0")
    assert detect.same_channel(f"{link}@2", f"{tmp_path / 'ttyACM0'}@2")
    assert not detect.same_channel(f"{link}@1", f"{tmp_path / 'ttyACM0'}@2")
    assert not detect.same_channel("/dev/ttyACM0", "/dev/ttyACM0@1")  # no channel is never the same


def test_split_channel_reads_both_channels_as_0():
    assert detect.split_channel("/dev/ttyACM0@1+2") == ("/dev/ttyACM0", 0)  # 0 = BOTH in the transport
    assert detect.split_channel("COM3@1+2") == ("COM3", 0)
    assert detect.split_channel("/dev/ttyACM0@1+3") == ("/dev/ttyACM0@1+3", None)
    assert detect.split_channel("/dev/ttyACM0@+2") == ("/dev/ttyACM0@+2", None)
    assert detect.same_channel("/dev/ttyACM0@1+2", "/dev/ttyACM0@1+2")
    assert not detect.same_channel("/dev/ttyACM0@1+2", "/dev/ttyACM0@1")
