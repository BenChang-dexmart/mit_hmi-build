import errno
import socket
import struct
import subprocess
from types import SimpleNamespace

import pytest

from dexmart.busrecord import EFF_FLAG, ERR_FLAG, RTR_FLAG, FrameKind
from dexmart.listen import ListenRefused, Refusal
from dexmart.transport.listen_socketcan import CAN_RAW_ERR_FILTER, link_ctrlmodes, open_listener

pytestmark = pytest.mark.skipif(not hasattr(socket, "AF_CAN"), reason="SocketCAN is Linux only")

LINK = (
    "3: can0: <NOARP,UP,LOWER_UP,ECHO> mtu 16 qdisc pfifo_fast state UP mode DEFAULT group default qlen 10\n"
    "    link/can  promiscuity 0 minmtu 0 maxmtu 0\n"
    "    can {}state ERROR-ACTIVE (berr-counter tx 0 rx 0) restart-ms 0\n"
    "          bitrate 500000 sample-point 0.875\n"
)
VCAN = (
    "5: vcan0: <NOARP,UP,LOWER_UP> mtu 72 qdisc noqueue state UNKNOWN mode DEFAULT group default qlen 1000\n"
    "    link/can  promiscuity 0 minmtu 0 maxmtu 0\n"
    "    vcan addrgenmode eui64 numtxqueues 1 numrxqueues 1\n"
)


def test_link_ctrlmodes_reads_the_modes_and_gives_none_for_what_it_cannot_read():
    assert link_ctrlmodes(LINK.format("<LISTEN-ONLY> ")) == {"LISTEN-ONLY"}
    assert link_ctrlmodes(LINK.format("<LOOPBACK,LISTEN-ONLY,ONE-SHOT> ")) == {
        "LOOPBACK",
        "LISTEN-ONLY",
        "ONE-SHOT",
    }
    assert link_ctrlmodes(LINK.format("")) == frozenset()
    assert link_ctrlmodes(LINK.format("<LOOPBACK> ")) == {"LOOPBACK"}
    for unreadable in (VCAN, "Device does not exist", ""):
        assert link_ctrlmodes(unreadable) is None


class FakeSocket:
    def __init__(self, events):
        self.events = events
        self.rx: list = []
        self.timeouts: list = []

    def setsockopt(self, level, option, value):
        self.events.append(("setsockopt", level, option, value))

    def bind(self, address):
        self.events.append(("bind", address))

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def recvmsg(self, size):
        assert size == 16
        if not self.rx:
            raise TimeoutError if self.timeouts[-1] else BlockingIOError
        item = self.rx.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item[0], [], item[1], ("can0",)

    def close(self):
        self.events.append("close")

    def __getattr__(self, name):
        raise AssertionError(f"the listener used socket.{name}")


def _ip(text, events):
    def run(argv, **kwargs):
        events.append(("ip", argv))
        return SimpleNamespace(stdout=text)

    return run


def _open(mode="<LISTEN-ONLY> "):
    events: list = []
    sock = FakeSocket(events)
    return open_listener("can0", 1_000_000, run=_ip(LINK.format(mode), events), sock=sock), sock, events


def test_open_asks_for_error_frames_binds_and_only_then_reads_the_mode():
    listener, _sock, events = _open()
    assert events == [
        ("setsockopt", socket.SOL_CAN_RAW, CAN_RAW_ERR_FILTER, socket.CAN_ERR_MASK),
        ("bind", ("can0",)),
        ("ip", ["ip", "-details", "link", "show", "dev", "can0"]),
    ]
    assert listener.bitrate == 500_000 and "LISTEN-ONLY" in listener.listen_only_proof


def _link(index, name, mode, bitrate=500_000):
    return LINK.format(mode).replace("3: can0:", f"{index}: {name}:").replace("500000", str(bitrate))


def test_the_mode_and_the_bitrate_come_from_the_bound_interface_and_no_other():
    other = _link(3, "can0", "<LISTEN-ONLY> ")

    def open_up(text):
        events: list = []
        return open_listener("up", 1_000_000, run=_ip(text, events), sock=FakeSocket(events)), events

    with pytest.raises(ListenRefused) as refused:
        open_up(other + _link(4, "up", "", 250_000))
    assert refused.value.reason is Refusal.LINK_NOT_LISTEN_ONLY
    with pytest.raises(ListenRefused) as refused:
        open_up(other)
    assert refused.value.reason is Refusal.LINK_UNREADABLE
    listener, events = open_up(other + _link(4, "up", "<LISTEN-ONLY> ", 250_000))
    assert listener.bitrate == 250_000
    assert events[-1] == ("ip", ["ip", "-details", "link", "show", "dev", "up"])


@pytest.mark.parametrize("mode", ["", "<LOOPBACK> "])
def test_an_interface_that_is_not_listen_only_is_refused_with_the_commands_that_make_it_so(mode):
    events: list = []
    sock = FakeSocket(events)
    with pytest.raises(ListenRefused) as refused:
        open_listener("can1", 250_000, run=_ip(_link(4, "can1", mode), events), sock=sock)
    assert refused.value.reason is Refusal.LINK_NOT_LISTEN_ONLY
    assert refused.value.detail.splitlines() == [
        "sudo ip link set can1 down",
        "sudo ip link set can1 type can bitrate 250000 listen-only on",
        "sudo ip link set can1 up",
    ]
    assert events[-1] == "close"


@pytest.mark.parametrize("mode", ["<LISTEN-ONLY,FD> ", "<FD> ", "<LOOPBACK,LISTEN-ONLY,FD,FD-NON-ISO> "])
def test_an_interface_with_can_fd_on_is_refused_with_the_commands_that_turn_it_off(mode):
    events: list = []
    sock = FakeSocket(events)
    with pytest.raises(ListenRefused) as refused:
        open_listener("can1", 250_000, run=_ip(_link(4, "can1", mode), events), sock=sock)
    assert refused.value.reason is Refusal.LINK_FD
    assert refused.value.detail.splitlines() == [
        "sudo ip link set can1 down",
        "sudo ip link set can1 type can bitrate 250000 fd off listen-only on",
        "sudo ip link set can1 up",
    ]
    assert events[-1] == "close"


def _missing(*_a, **_k):
    raise FileNotFoundError("ip")


def _slow(*_a, **_k):
    raise subprocess.TimeoutExpired("ip", 1)


@pytest.mark.parametrize(
    "run",
    [
        _missing,
        _slow,
        lambda *a, **k: SimpleNamespace(stdout=VCAN),
        lambda *a, **k: SimpleNamespace(stdout=""),
    ],
)
def test_a_mode_that_cannot_be_read_is_refused(run):
    events: list = []
    with pytest.raises(ListenRefused) as refused:
        open_listener("can0", 1_000_000, run=run, sock=FakeSocket(events))
    assert refused.value.reason is Refusal.LINK_UNREADABLE and events[-1] == "close"


def test_an_interface_that_does_not_exist_closes_the_socket():
    events: list = []
    sock = FakeSocket(events)

    def no_device(address):
        raise OSError(errno.ENODEV, "No such device")

    sock.bind = no_device
    with pytest.raises(OSError, match="No such device"):
        open_listener("can9", 1_000_000, run=_ip("", events), sock=sock)
    assert events[-1] == "close" and not [e for e in events if e[0] == "ip"]


def _frame(can_id, data=b"", dlc=None):
    return struct.pack("=IB3x8s", can_id, len(data) if dlc is None else dlc, data)


def test_read_keeps_every_kind_of_frame_and_leaves_out_what_this_pc_wrote():
    listener, sock, _events = _open()
    sock.rx = [
        (_frame(0x186, b"\x01\x02"), 0),
        (_frame(EFF_FLAG | 0x18FF50E5, bytes(range(8))), 0),
        (_frame(0x123, b"\xee"), socket.MSG_DONTROUTE),
        (_frame(RTR_FLAG | 0x606, dlc=8), 0),
        (_frame(ERR_FLAG | 0x040, bytes(8)), 0),
    ]
    records = listener.read(0.05)
    assert [(r.kind, r.can_id, r.extended, r.dlc, r.data) for r in records] == [
        (FrameKind.DATA, 0x186, False, 2, b"\x01\x02"),
        (FrameKind.DATA, 0x18FF50E5, True, 8, bytes(range(8))),
        (FrameKind.REMOTE, 0x606, False, 8, b""),
        (FrameKind.ERROR, 0x040, False, 8, bytes(8)),
    ]
    assert sock.timeouts[0] == 0.05 and listener.read(0.05) == []


def test_a_link_that_goes_down_ends_the_read_with_its_error():
    listener, sock, _events = _open()
    sock.rx = [OSError(errno.ENETDOWN, "Network is down")]
    with pytest.raises(OSError, match="Network is down"):
        listener.read(0.05)


def test_frames_read_before_the_link_went_down_are_kept_and_the_next_read_gives_the_error():
    listener, sock, _events = _open()
    sock.rx = [
        (_frame(0x186, b"\x01"), 0),
        (_frame(0x187, b"\x02"), 0),
        OSError(errno.ENETDOWN, "Network is down"),
    ]
    assert [r.can_id for r in listener.read(0.05)] == [0x186, 0x187]
    for _ in range(2):  # the kernel reports ENETDOWN once; the listener keeps it
        with pytest.raises(OSError, match="Network is down"):
            listener.read(0.05)


def test_close_raises_a_link_down_that_no_read_gave_yet_once_the_socket_is_closed():
    listener, sock, events = _open()
    sock.rx = [(_frame(0x186, b"\x01"), 0), OSError(errno.ENETDOWN, "Network is down")]
    assert [r.can_id for r in listener.read(0.05)] == [0x186]
    with pytest.raises(OSError, match="Network is down"):
        listener.close()
    assert events.count("close") == 1
    listener.close()
    assert events.count("close") == 1


def test_close_closes_the_socket_once():
    listener, _sock, events = _open()
    listener.close()
    listener.close()
    assert events.count("close") == 1
