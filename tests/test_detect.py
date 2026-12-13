"""Channel detection for the connect dialog (no Tk, no hardware)."""

import sys
import types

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


def test_gs_usb_numbers_the_adapters_it_lists(monkeypatch):
    monkeypatch.setattr(detect.sys, "platform", "win32")
    monkeypatch.setattr(
        detect,
        "_gs_usb_devices",
        lambda: [detect.GsUsbAdapter("candleLight", "A1", "1-3"), detect.GsUsbAdapter("", "B2", "1-4")],
    )
    found = detect.channels("gs_usb")
    assert [c.channel for c in found] == ["0", "1"]
    assert "candleLight" in found[0].label and found[1].label.startswith("1")


def test_two_gs_usb_adapters_are_told_apart_at_the_start_of_the_label(monkeypatch):
    from dexmart_hmi.app import channel_from_text

    monkeypatch.setattr(detect.sys, "platform", "win32")
    name = "USB2CAN V3.3 (<DEVICE ID 1d50:606f on Bus 001 Address 005>)"
    monkeypatch.setattr(
        detect,
        "_gs_usb_devices",
        lambda: [detect.GsUsbAdapter(name, "0035001A", "1-3"), detect.GsUsbAdapter(name, "00420017", "1-4")],
    )
    labels = [c.label for c in detect.channels("gs_usb")]
    assert labels == [f"0  SN 0035001A  {name}", f"1  SN 00420017  {name}"]
    assert [channel_from_text("gs_usb", t) for t in labels] == ["0", "1"]


def test_a_missing_or_shared_serial_falls_back_to_the_usb_port(monkeypatch):
    monkeypatch.setattr(detect.sys, "platform", "win32")
    monkeypatch.setattr(
        detect,
        "_gs_usb_devices",
        lambda: [
            detect.GsUsbAdapter("a", "SAME", "1-3"),
            detect.GsUsbAdapter("b", "SAME", "1-4.2"),
            detect.GsUsbAdapter("c", "", "2-1"),
            detect.GsUsbAdapter("d", "OWN", "2-2"),
        ],
    )
    labels = [c.label for c in detect.channels("gs_usb")]
    assert labels == ["0  USB 1-3  a", "1  USB 1-4.2  b", "2  USB 2-1  c", "3  SN OWN  d"]


def _fake_pyusb(monkeypatch, devices):
    disposed = []
    util = types.ModuleType("usb.util")
    util.dispose_resources = disposed.append
    usb = types.ModuleType("usb")
    usb.util = util
    gs_mod = types.ModuleType("gs_usb.gs_usb")
    gs_mod.GsUsb = types.SimpleNamespace(
        scan=lambda: list(devices),
        find=lambda bus, address: next(
            (d for d in devices if (d.gs_usb.bus, d.gs_usb.address) == (bus, address)), None
        ),
    )
    monkeypatch.setitem(sys.modules, "usb", usb)
    monkeypatch.setitem(sys.modules, "usb.util", util)
    monkeypatch.setitem(sys.modules, "gs_usb", types.ModuleType("gs_usb"))
    monkeypatch.setitem(sys.modules, "gs_usb.gs_usb", gs_mod)
    return disposed


class _FakeGsUsb:
    def __init__(self, name, serial, bus, ports, address=5):
        self.name, self._serial = name, serial
        self.gs_usb = types.SimpleNamespace(bus=bus, port_numbers=ports, address=address)
        self.calls = []

    def __str__(self):
        return self.name

    def set_bitrate(self, bitrate):
        self.calls.append(("set_bitrate", bitrate))

    def start(self):
        self.calls.append(("start",))

    def stop(self):
        self.calls.append(("stop",))

    @property
    def serial_number(self):
        if isinstance(self._serial, Exception):
            raise self._serial
        return self._serial


def test_gs_usb_scan_reads_serial_and_port_and_releases_every_handle(monkeypatch):
    devices = [
        _FakeGsUsb("USB2CAN V3.3", "0035001A", 1, (3,)),
        _FakeGsUsb("USB2CAN V3.3", ValueError("The device has no langid"), 1, (4, 2)),
        _FakeGsUsb("candleLight", None, 2, None, address=7),
    ]
    disposed = _fake_pyusb(monkeypatch, devices)
    assert detect._gs_usb_devices() == [
        detect.GsUsbAdapter("USB2CAN V3.3", "0035001A", "1-3"),
        detect.GsUsbAdapter("USB2CAN V3.3", "", "1-4.2"),
        detect.GsUsbAdapter("candleLight", "", "2 addr 7"),
    ]
    assert disposed == [d.gs_usb for d in devices]


def _two_halves_listed_upper_first():
    """A dual adapter whose halves libusb lists in reverse port order; bus 0 is a valid USB bus number."""
    return [
        _FakeGsUsb("upper", "B", 0, (4, 2), address=3),
        _FakeGsUsb("lower", "A", 0, (4, 1), address=9),
    ]


def _fake_can(monkeypatch):
    """A stand-in `can` module so these tests also run where python-can is not installed (CI)."""
    can = types.ModuleType("can")

    class CanOperationError(Exception):
        pass

    class Message:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class Bus:
        pass

    can.CanOperationError, can.Message, can.Bus = CanOperationError, Message, Bus
    monkeypatch.setitem(sys.modules, "can", can)
    return can


def _capture_can_bus(monkeypatch):
    can = _fake_can(monkeypatch)
    opened = []

    class Bus:
        def __init__(self, **kwargs):
            opened.append(kwargs)

        def shutdown(self):
            pass

    monkeypatch.setattr(can, "Bus", Bus)
    return opened


def test_gs_usb_channels_count_adapters_by_usb_port_not_scan_order(monkeypatch):
    monkeypatch.setattr(detect.sys, "platform", "win32")
    _fake_pyusb(monkeypatch, _two_halves_listed_upper_first())
    found = detect.channels("gs_usb")
    assert [(c.channel, c.label) for c in found] == [("0", "0  SN A  lower"), ("1", "1  SN B  upper")]


def test_the_log_records_each_gs_usb_adapter_with_serial_and_usb_port(monkeypatch, caplog):
    caplog.set_level("INFO", logger="dexmart_hmi")
    monkeypatch.setattr(detect.sys, "platform", "win32")
    _fake_pyusb(monkeypatch, _two_halves_listed_upper_first())
    detect.channels("gs_usb")
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("gs_usb adapters")]
    assert lines == ["gs_usb adapters found=['0 serial=A port=0-4.1 lower', '1 serial=B port=0-4.2 upper']"]


def test_a_gs_usb_channel_opens_the_adapter_its_label_names(monkeypatch):
    from dexmart.transport.pycan import PyCanTransport

    monkeypatch.setattr(detect.sys, "platform", "win32")
    _fake_pyusb(monkeypatch, _two_halves_listed_upper_first())
    opened = _capture_can_bus(monkeypatch)
    labels = {c.channel: c.label for c in detect.channels("gs_usb")}
    PyCanTransport("gs_usb", "0", 1_000_000)
    PyCanTransport("gs_usb", "1", 500_000)
    assert "lower" in labels["0"] and "upper" in labels["1"]
    assert [(o["bus"], o["address"], o["bitrate"]) for o in opened] == [(0, 9, 1_000_000), (0, 3, 500_000)]
    assert all("index" not in o for o in opened)


@pytest.mark.parametrize("channel", ["2", "-1"])
def test_a_gs_usb_channel_past_the_adapters_found_is_refused(monkeypatch, channel):
    from dexmart.transport.pycan import PyCanTransport

    _fake_pyusb(monkeypatch, _two_halves_listed_upper_first())
    opened = _capture_can_bus(monkeypatch)
    with pytest.raises(OSError, match=f"channel {channel}.*2 gs_usb adapter"):
        PyCanTransport("gs_usb", channel)
    assert opened == []


def test_closing_a_gs_usb_channel_restarts_and_releases_that_same_adapter(monkeypatch):
    """python-can starts and stops the adapter again after shutdown so the next open works, but only when it
    opened by index; the transport opens by bus and address, so it does that step itself, on that adapter."""
    from dexmart.transport.pycan import PyCanTransport

    devices = _two_halves_listed_upper_first()
    disposed = _fake_pyusb(monkeypatch, devices)
    _capture_can_bus(monkeypatch)
    t = PyCanTransport("gs_usb", "0", 250_000)
    t.close()
    upper, lower = devices
    assert lower.calls == [("set_bitrate", 250_000), ("start",), ("stop",)] and upper.calls == []
    assert disposed == [lower.gs_usb]


def test_closing_a_gs_usb_channel_releases_the_open_handle_before_the_restart(monkeypatch):
    """WinUSB allows one handle per adapter: while the original is open, the restart's device is refused
    access and the swallowed error leaves the adapter unrestarted."""
    from dexmart.transport.pycan import PyCanTransport

    devices = _two_halves_listed_upper_first()
    disposed = _fake_pyusb(monkeypatch, devices)
    can = _fake_can(monkeypatch)

    class Bus:
        gs_usb = types.SimpleNamespace(gs_usb="original-handle")

        def __init__(self, **kwargs):
            pass

        def shutdown(self):
            pass

    can.Bus = Bus
    lower = devices[1]
    released_at_restart = []
    lower.set_bitrate = lambda bitrate: released_at_restart.append(list(disposed))
    PyCanTransport("gs_usb", "0", 250_000).close()
    assert released_at_restart == [["original-handle"]]
    assert disposed == ["original-handle", lower.gs_usb]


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
    assert values == [] and selected == "0" and "安裝程式" in note
    monkeypatch.setattr("sys.platform", "linux")
    assert "安裝程式" not in channel_choices("gs_usb", "0")[2]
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


def test_gs_usb_detection_only_runs_on_windows(monkeypatch):
    """On Linux, python-can's gs_usb open detaches the kernel driver: can0/can1 of that adapter would vanish."""
    monkeypatch.setattr(detect, "_gs_usb_devices", lambda: [detect.GsUsbAdapter("candleLight", "", "1-3")])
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


def test_a_closed_gs_usb_bus_releases_its_handle(monkeypatch):
    """pyusb never closes a handle and WinUSB allows one: closing a bus disposes it, or the next open fails
    with "[Errno 13] Access denied" (Windows, 2026-11-16)."""
    from dexmart.transport.pycan import PyCanTransport

    disposed = _fake_pyusb(monkeypatch, [])

    class Bus:
        gs_usb = types.SimpleNamespace(gs_usb="pyusb-dev-1")

        def shutdown(self):
            raise RuntimeError("stop failed")  # released even then

    t = PyCanTransport(bus=Bus())
    try:
        t.close()
    except RuntimeError:
        pass
    assert disposed == ["pyusb-dev-1"]


def test_pycan_accepts_only_classic_data_frames():
    from dexmart.frame import Frame
    from dexmart.transport.pycan import PyCanTransport

    classic = types.SimpleNamespace(
        arbitration_id=0x123, data=bytes(8), is_extended_id=False, is_remote_frame=False, is_error_frame=False
    )
    fd = types.SimpleNamespace(**vars(classic), is_fd=True)
    explicit_classic = types.SimpleNamespace(**vars(classic), is_fd=False)

    messages = iter((fd, explicit_classic, classic))
    transport = PyCanTransport(bus=types.SimpleNamespace(recv=lambda _timeout: next(messages)))

    assert transport.recv(0.1) is None
    assert transport.recv(0.1) == Frame(0x123, bytes(8))
    assert transport.recv(0.1) == Frame(0x123, bytes(8))


def test_a_gs_usb_write_that_timed_out_is_told_apart_from_other_send_failures(monkeypatch):
    """python-can's gs_usb raises CanOperationError("The message could not be sent") from pyusb's USBError; only
    a USBTimeoutError (pyusb's libusb1 backend: LIBUSB_ERROR_TIMEOUT) means the adapter took no frame."""
    can = _fake_can(monkeypatch)

    from dexmart.frame import Frame
    from dexmart.transport import WriteTimeoutError
    from dexmart.transport.pycan import PyCanTransport

    core = types.ModuleType("usb.core")

    class USBError(OSError):
        pass

    class USBTimeoutError(USBError):
        pass

    core.USBError, core.USBTimeoutError = USBError, USBTimeoutError
    usb = types.ModuleType("usb")
    usb.core = core
    monkeypatch.setitem(sys.modules, "usb", usb)
    monkeypatch.setitem(sys.modules, "usb.core", core)

    class Bus:
        cause: Exception = USBTimeoutError("Operation timed out")

        def send(self, msg, timeout=None):
            raise can.CanOperationError("The message could not be sent") from self.cause

    bus = Bus()
    t = PyCanTransport(bus=bus)
    with pytest.raises(WriteTimeoutError, match="The message could not be sent"):
        t.send(Frame(0x601, bytes(8)))
    bus.cause = USBError("Pipe error")
    with pytest.raises(OSError, match="The message could not be sent") as raised:
        t.send(Frame(0x601, bytes(8)))
    assert not isinstance(raised.value, WriteTimeoutError)
    monkeypatch.delitem(sys.modules, "usb")
    monkeypatch.delitem(sys.modules, "usb.core")
    bus.cause = USBTimeoutError("Operation timed out")
    with pytest.raises(OSError) as raised:
        t.send(Frame(0x601, bytes(8)))
    assert not isinstance(raised.value, WriteTimeoutError)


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
    found = {
        c.channel: c.label for c in detect.channels("uart", by_id_dir=tmp_path / "by-id", sys_tty=tmp_path)
    }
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


def test_uart_leaves_out_empty_ttys_slots(tmp_path, monkeypatch):
    import sys
    import types

    class Port(types.SimpleNamespace):
        def __lt__(self, other):
            return self.device < other.device

    ports = [
        Port(device=d, description=desc)
        for d, desc in (("/dev/ttyS0", "n/a"), ("/dev/ttyS4", "n/a"), ("/dev/ttyACM0", "USB Single Serial"))
    ]
    list_ports = types.ModuleType("serial.tools.list_ports")
    list_ports.comports = lambda: ports
    tools = types.ModuleType("serial.tools")
    tools.list_ports = list_ports
    monkeypatch.setitem(sys.modules, "serial", types.ModuleType("serial"))
    monkeypatch.setitem(sys.modules, "serial.tools", tools)
    monkeypatch.setitem(sys.modules, "serial.tools.list_ports", list_ports)
    for name, kind in (("ttyS0", "0"), ("ttyS4", "4")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "type").write_text(kind + "\n")
    found = detect.channels("uart", by_id_dir=tmp_path / "none", sys_tty=tmp_path)
    assert [c.channel for c in found] == ["/dev/ttyACM0", "/dev/ttyS4"]
