"""The gs_usb listener against a fake GsUsb object (always), and the real gs_usb 0.3.1 and python-can code
against a fake pyusb device (when those packages are installed). No USB device is opened."""

import platform
import struct
import sys
import types
from types import SimpleNamespace

import pytest

from dexmart.busrecord import EFF_FLAG, ERR_FLAG, RTR_FLAG, FrameKind
from dexmart.listen import ListenRefused, ListenViolation, Refusal
from dexmart.transport import listen_gsusb
from dexmart.transport.listen_gsusb import GS_CAN_MODE_HW_TIMESTAMP as HW_TIMESTAMP
from dexmart.transport.listen_gsusb import GS_CAN_MODE_LISTEN_ONLY as LISTEN_ONLY
from dexmart.transport.listen_gsusb import open_listener

ECHO_NONE = 0xFFFFFFFF


class FakeGsUsb:
    """Stands in for gs_usb.GsUsb and records every call in order."""

    def __init__(self, feature: int, fclk: int = 48_000_000):
        self.calls: list = []
        self.frames: list[dict] = []
        self.gs_usb = object()
        self.device_flags = None
        self._capability = SimpleNamespace(feature=feature, fclk_can=fclk)

    @property
    def device_capability(self):
        self.calls.append("capability")
        return self._capability

    def set_timing(self, **timing):
        self.calls.append(("set_timing", timing))

    def start(self, flags):
        self.calls.append(("start", flags))
        self.device_flags = flags & self._capability.feature

    def stop(self):
        self.calls.append("stop")

    def read(self, frame, timeout_ms):
        assert timeout_ms >= 1  # 0 blocks forever in gs_usb
        if not self.frames:
            return False
        for name, value in self.frames.pop(0).items():
            setattr(frame, name, value)
        return True

    def starts(self):
        return [call for call in self.calls if isinstance(call, tuple) and call[0] == "start"]


@pytest.fixture
def disposed(monkeypatch):
    """Stand-ins for the three optional packages the module loads by name, so these tests do not depend on
    what is installed. Returns the pyusb devices handed to usb.util.dispose_resources."""
    disposed = []
    util = types.ModuleType("usb.util")
    util.dispose_resources = disposed.append
    frames = types.ModuleType("gs_usb.gs_usb_frame")
    frames.GsUsbFrame = type("GsUsbFrame", (), {})
    timing = types.ModuleType("can.bit_timing")

    class BitTiming:
        @staticmethod
        def from_sample_point(f_clock, bitrate, sample_point):
            if f_clock % (bitrate * 16):
                raise ValueError("No suitable bit timings found.")
            return SimpleNamespace(tseg1=13, tseg2=2, sjw=2, brp=f_clock // (bitrate * 16))

    timing.BitTiming = BitTiming
    for name, module in {
        "usb": types.ModuleType("usb"),
        "usb.util": util,
        "gs_usb": types.ModuleType("gs_usb"),
        "gs_usb.gs_usb_frame": frames,
        "can": types.ModuleType("can"),
        "can.bit_timing": timing,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    return disposed


def _host_frame(can_id, data=b"", *, dlc=None, echo_id=ECHO_NONE, flags=0):
    return {
        "echo_id": echo_id,
        "can_id": can_id,
        "can_dlc": len(data) if dlc is None else dlc,
        "flags": flags,
        "data": list(data.ljust(8, b"\x00")),
    }


def test_the_feature_bit_is_read_before_the_only_start_and_that_start_is_listen_only(disposed):
    dev = FakeGsUsb(LISTEN_ONLY | HW_TIMESTAMP | 0x02)
    listener = open_listener(0, 1_000_000, scan=lambda: [dev])
    assert dev.calls == [
        "capability",
        ("set_timing", {"prop_seg": 1, "phase_seg1": 12, "phase_seg2": 2, "sjw": 2, "brp": 3}),
        ("start", LISTEN_ONLY | HW_TIMESTAMP),
    ]
    assert listener.bitrate == 1_000_000 and "0x13" in listener.proof and disposed == []


def test_an_adapter_without_hardware_timestamps_is_started_with_listen_only_alone(disposed):
    dev = FakeGsUsb(LISTEN_ONLY)
    open_listener(0, 500_000, scan=lambda: [dev])
    assert dev.starts() == [("start", LISTEN_ONLY)]


def test_an_adapter_without_the_listen_only_feature_is_refused_and_never_started(disposed):
    dev = FakeGsUsb(HW_TIMESTAMP | 0x02)
    with pytest.raises(ListenRefused) as refused:
        open_listener(0, 1_000_000, scan=lambda: [dev])
    assert refused.value.reason is Refusal.NO_LISTEN_ONLY and "0x12" in refused.value.detail
    assert dev.calls == ["capability", "stop"] and disposed == [dev.gs_usb]


def test_a_bitrate_the_clock_cannot_make_is_refused_and_never_started(disposed):
    dev = FakeGsUsb(LISTEN_ONLY)
    with pytest.raises(ListenRefused) as refused:
        open_listener(0, 333_333, scan=lambda: [dev])
    assert refused.value.reason is Refusal.BITRATE
    assert dev.starts() == [] and dev.calls[-1] == "stop" and disposed == [dev.gs_usb]


def test_a_start_that_did_not_keep_listen_only_is_refused_and_stopped(disposed):
    dev = FakeGsUsb(LISTEN_ONLY)
    dev.start = lambda flags: dev.calls.append(("start", flags)) or setattr(dev, "device_flags", 0)
    with pytest.raises(ListenRefused) as refused:
        open_listener(0, 1_000_000, scan=lambda: [dev])
    assert refused.value.reason is Refusal.NO_LISTEN_ONLY
    assert dev.calls[-1] == "stop" and disposed == [dev.gs_usb]


def test_the_adapter_is_picked_by_its_place_in_the_scan_and_a_missing_one_is_refused(disposed):
    first, second = FakeGsUsb(LISTEN_ONLY), FakeGsUsb(LISTEN_ONLY)
    open_listener(1, 1_000_000, scan=lambda: [first, second])
    assert first.calls == [] and second.starts() == [("start", LISTEN_ONLY)]
    for index in (2, -1):
        with pytest.raises(ListenRefused) as refused:
            open_listener(index, 1_000_000, scan=lambda: [first, second])
        assert refused.value.reason is Refusal.NO_ADAPTER
    assert first.calls == []

    def no_libusb():
        raise ImportError("No module named 'usb'")

    with pytest.raises(ListenRefused) as refused:
        open_listener(0, 1_000_000, scan=no_libusb)
    assert refused.value.reason is Refusal.NO_ADAPTER and "usb" in refused.value.detail


def test_off_windows_the_real_scan_is_refused_before_anything_is_touched(monkeypatch):
    monkeypatch.setattr(listen_gsusb.sys, "platform", "linux")
    monkeypatch.setattr(listen_gsusb, "gs_usb_scan", lambda: pytest.fail("scanned"))
    with pytest.raises(ListenRefused) as refused:
        open_listener(0, 1_000_000)
    assert refused.value.reason is Refusal.PLATFORM


def test_close_stops_and_disposes_once_and_never_starts(disposed):
    dev = FakeGsUsb(LISTEN_ONLY)
    listener = open_listener(0, 1_000_000, scan=lambda: [dev])
    listener.close()
    listener.close()
    assert dev.calls[-1] == "stop" and dev.calls.count("stop") == 1
    assert dev.starts() == [("start", LISTEN_ONLY)] and disposed == [dev.gs_usb]


def test_read_keeps_29_bit_remote_and_error_frames_and_marks_lost_frames(disposed):
    dev = FakeGsUsb(LISTEN_ONLY)
    listener = open_listener(0, 1_000_000, scan=lambda: [dev])
    assert listener.read(0.0) == []
    dev.frames = [
        _host_frame(0x186, b"\x01\x02"),
        _host_frame(EFF_FLAG | 0x18FF50E5, bytes(range(8))),
        _host_frame(RTR_FLAG | 0x606, dlc=8),
        _host_frame(ERR_FLAG | 0x040, bytes(8)),
        _host_frame(0x701, b"\x05", flags=0x01),
    ]
    records = [record for _ in range(5) for record in listener.read(0.05)]
    assert [(r.kind, r.can_id, r.extended, r.dlc, r.data) for r in records] == [
        (FrameKind.DATA, 0x186, False, 2, b"\x01\x02"),
        (FrameKind.DATA, 0x18FF50E5, True, 8, bytes(range(8))),
        (FrameKind.REMOTE, 0x606, False, 8, b""),
        (FrameKind.ERROR, 0x040, False, 8, bytes(8)),
        (FrameKind.ERROR, 0x004, False, 8, bytes.fromhex("0001000000000000")),
        (FrameKind.DATA, 0x701, False, 1, b"\x05"),
    ]
    assert [r.lost for r in records] == [False, False, False, False, True, False]


def test_the_echo_of_a_frame_this_adapter_sent_ends_the_read_with_a_violation(disposed):
    dev = FakeGsUsb(LISTEN_ONLY)
    listener = open_listener(0, 1_000_000, scan=lambda: [dev])
    dev.frames = [_host_frame(0x606, b"\x40", echo_id=0)]
    with pytest.raises(ListenViolation):
        listener.read(0.05)


class FakeUsbDevice:
    """pyusb-shaped: records every control transfer, reset and bulk write; bulk reads come from `rx`."""

    bus, address, port_numbers = 1, 2, (1,)

    def __init__(self, feature: int, fclk: int = 48_000_000):
        self.transcript: list = []
        self.rx: list = []
        self._bt_const = struct.pack("<10I", feature, fclk, 1, 16, 1, 8, 4, 1, 1024, 1)
        self._ctx = SimpleNamespace(dispose=lambda _device: self.transcript.append("dispose"))

    def ctrl_transfer(self, request_type, request, value, index, data_or_length):
        if request_type == 0xC1:
            self.transcript.append(("in", request))
            return self._bt_const
        self.transcript.append(("out", request, bytes(data_or_length)))
        return None

    def reset(self):
        self.transcript.append("reset")

    def is_kernel_driver_active(self, interface):
        self.transcript.append("kernel driver asked")
        return False

    def read(self, endpoint, size, timeout):
        assert endpoint == 0x81
        if not self.rx:
            import usb.core

            raise usb.core.USBTimeoutError("timed out")
        item = self.rx.pop(0)
        if isinstance(item, BaseException):
            raise item
        assert len(item) == size
        return item

    def write(self, endpoint, data, timeout=None):
        self.transcript.append(("bulk out", endpoint))


MODE, BITTIMING, BT_CONST = 2, 1, 4  # gs_usb control requests
MODE_RESET, MODE_START = 0, 1


@pytest.fixture
def real_gs_usb(monkeypatch):
    pytest.importorskip("usb.core")
    pytest.importorskip("can")
    gs_usb = pytest.importorskip("gs_usb.gs_usb")
    monkeypatch.setattr(platform, "system", lambda: "Windows")  # where this path runs; no kernel driver there
    return gs_usb


def test_the_usb_transcript_is_python_cans_normal_open_with_only_the_mode_flags_changed(
    real_gs_usb, monkeypatch
):
    import can

    feature = LISTEN_ONLY | HW_TIMESTAMP | 0x02
    normal, listening = FakeUsbDevice(feature), FakeUsbDevice(feature)
    monkeypatch.setattr(real_gs_usb.GsUsb, "find", classmethod(lambda cls, bus, address: cls(normal)))
    bus = can.Bus(interface="gs_usb", channel=0, bus=1, address=2, bitrate=1_000_000)
    opened_normally = list(normal.transcript)
    bus.shutdown()

    listener = open_listener(0, 1_000_000, scan=lambda: [real_gs_usb.GsUsb(listening)])
    assert listening.transcript[:-1] == opened_normally[:-1]
    assert [step if isinstance(step, str) else step[:2] for step in listening.transcript] == [
        ("in", BT_CONST),
        ("out", BITTIMING),
        "reset",
        ("out", MODE),
    ]
    assert struct.unpack("<II", opened_normally[-1][2]) == (MODE_START, HW_TIMESTAMP)
    assert struct.unpack("<II", listening.transcript[-1][2]) == (MODE_START, LISTEN_ONLY | HW_TIMESTAMP)

    listener.close()
    listener.close()
    assert listening.transcript[4:] == [("out", MODE, struct.pack("<II", MODE_RESET, 0)), "dispose"]


def test_real_host_frames_are_parsed_and_nothing_is_ever_written_to_the_bulk_out_endpoint(real_gs_usb):
    import usb.core

    device = FakeUsbDevice(LISTEN_ONLY | HW_TIMESTAMP)
    listener = open_listener(0, 500_000, scan=lambda: [real_gs_usb.GsUsb(device)])

    def host_frame(can_id, data=b"", dlc=None, echo_id=ECHO_NONE, flags=0):
        length = len(data) if dlc is None else dlc
        return struct.pack("<2I4B8sI", echo_id, can_id, length, 0, flags, 0, data.ljust(8, b"\x00"), 123456)

    device.rx = [
        host_frame(0x186, b"\x01\x02"),
        host_frame(EFF_FLAG | 0x18FF50E5, bytes(range(8))),
        host_frame(RTR_FLAG | 0x606, dlc=8),
        host_frame(ERR_FLAG | 0x004, bytes.fromhex("0010000000000000")),
        host_frame(0x701, b"\x05", flags=0x01),
    ]
    records = [record for _ in range(5) for record in listener.read(0.01)]
    assert [r.log_line("can0").split(" ", 1)[1] for r in records] == [
        "can0 186#0102",
        "can0 18FF50E5#0001020304050607",
        "can0 606#R8",
        "can0 20000004#0010000000000000",
        "can0 20000004#0001000000000000",
        "can0 701#05",
    ]
    assert listener.read(0.01) == []
    device.rx = [host_frame(0x606, b"\x40", echo_id=0)]
    with pytest.raises(ListenViolation):
        listener.read(0.01)
    device.rx = [usb.core.USBError("No such device (it may have been disconnected)")]
    assert (
        listener.read(0.01) == []
    )  # gs_usb 0.3.1 reports every USB error as "no frame": a pulled adapter is silence
    listener.close()
    assert not [step for step in device.transcript if step[0] == "bulk out"]
    modes = [struct.unpack("<II", step[2]) for step in device.transcript if step[:2] == ("out", MODE)]
    assert modes == [(MODE_START, LISTEN_ONLY | HW_TIMESTAMP), (MODE_RESET, 0)]


def test_the_mode_bits_are_the_gs_usb_packages():
    constants = pytest.importorskip("gs_usb.constants")
    gs_usb_frame = pytest.importorskip("gs_usb.gs_usb_frame")
    assert LISTEN_ONLY == constants.GS_CAN_MODE_LISTEN_ONLY
    assert HW_TIMESTAMP == constants.GS_CAN_MODE_HW_TIMESTAMP
    assert listen_gsusb.ECHO_NONE == gs_usb_frame.GS_USB_NONE_ECHO_ID
