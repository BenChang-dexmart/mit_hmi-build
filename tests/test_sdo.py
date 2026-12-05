import queue
import threading
import time

import pytest

from dexmart import sdo
from dexmart.errors import ConfigError, SdoAbortError, SdoProtocolError, SdoTimeoutError
from dexmart.frame import Frame
from dexmart.session import Session


class Script:
    """Fake exchange: asserts each request and returns the scripted reply."""

    def __init__(self, *pairs):
        self.pairs = [(bytes.fromhex(a), bytes.fromhex(b)) for a, b in pairs]

    def __call__(self, node, request):
        assert node == 6
        want, reply = self.pairs.pop(0)
        assert request == want
        return reply


# Real captures: ../robot_dog/docs/evidence/2026-09-29_preflight_id6.jsonl (node 6, 2026-09-29)
def test_read_device_name_segmented_real_capture():
    ex = Script(
        ("40 08 10 00 00 00 00 00", "41 08 10 00 1C 00 00 00"),
        ("60 00 00 00 00 00 00 00", "00 30 31 2D 4F 4D 53 32"),
        ("70 00 00 00 00 00 00 00", "10 43 2D 4E 30 31 35 52"),
        ("60 00 00 00 00 00 00 00", "00 45 20 20 20 20 20 20"),
        ("70 00 00 00 00 00 00 00", "11 20 20 20 20 20 20 20"),
    )
    assert sdo.SdoClient(ex, 6).read_string(0x1008, 0) == "01-OMS2C-N015RE"
    assert not ex.pairs


def test_read_firmware_segmented_real_capture():
    ex = Script(
        ("40 0A 10 00 00 00 00 00", "41 0A 10 00 1C 00 00 00"),
        ("60 00 00 00 00 00 00 00", "00 4F 4D 53 32 4D 44 31"),
        ("70 00 00 00 00 00 00 00", "10 56 31 30 30 62 20 32"),
        ("60 00 00 00 00 00 00 00", "00 30 32 36 30 37 30 32"),
        ("70 00 00 00 00 00 00 00", "11 31 30 54 31 31 20 00"),
    )
    assert sdo.SdoClient(ex, 6).read_string(0x100A, 0) == "OMS2MD1V100b 2026070210T11"


def test_read_hardware_version_expedited_real_capture():
    ex = Script(("40 09 10 00 00 00 00 00", "4B 09 10 00 30 32 00 00"))
    assert sdo.SdoClient(ex, 6).read_string(0x1009, 0) == "02"


def test_read_u16_real_capture():
    ex = Script(("40 09 30 13 00 00 00 00", "4B 09 30 13 06 00 00 00"))  # EEP 09-19 = node id 6
    assert sdo.SdoClient(ex, 6).read_u16(0x3009, 0x13) == 6


def test_read_u16_accepts_four_byte_payload_with_zero_high_word():
    ex = Script(("40 43 30 17 00 00 00 00", "43 43 30 17 21 00 00 00"))
    assert sdo.SdoClient(ex, 6).read_u16(0x3043, 0x17) == 33


def test_read_u16_rejects_other_lengths():
    ex = Script(("40 43 30 17 00 00 00 00", "4F 43 30 17 21 00 00 00"))  # 1 byte
    with pytest.raises(SdoProtocolError, match="expected u16"):
        sdo.SdoClient(ex, 6).read_u16(0x3043, 0x17)


def test_write_u16_request_and_ack():
    # PMax RAM (07-23 -> 3043h:17h) = raw 33, derived from v8 §4.2 and §14.3
    ex = Script(("2B 43 30 17 21 00 00 00", "60 43 30 17 00 00 00 00"))
    sdo.SdoClient(ex, 6).write_u16(0x3043, 0x17, 33)
    assert not ex.pairs


def test_write_u16_rejects_out_of_range_before_sending():
    with pytest.raises(ConfigError):
        sdo.SdoClient(Script(), 6).write_u16(0x3043, 0x17, 0x10000)


def test_abort_for_another_object_is_a_protocol_error():
    # v8 §4.4 example (3000h:21h answered as 3200h:21h); real aborts echo the request mux. A foreign or
    # late abort must not pass for "refused": SdoProtocolError blocks further writes.
    ex = Script(("2B 00 30 21 01 00 00 00", "80 00 32 21 00 00 02 06"))
    with pytest.raises(SdoProtocolError, match="another object"):
        sdo.SdoClient(ex, 6).write_u16(0x3000, 0x21, 1)


def test_abort_with_matching_mux_and_pdo_codes():
    ex = Script(("40 00 16 01 00 00 00 00", "80 00 16 01 41 00 04 06"))
    with pytest.raises(SdoAbortError, match="cannot be mapped") as info:
        sdo.SdoClient(ex, 6).upload(0x1600, 1)
    assert info.value.code == 0x06040041


def test_reply_for_another_object_is_rejected():
    ex = Script(("40 43 30 17 00 00 00 00", "4B 43 30 18 21 00 00 00"))
    with pytest.raises(SdoProtocolError, match="another object"):
        sdo.SdoClient(ex, 6).read_u16(0x3043, 0x17)


def test_wrong_command_byte_is_rejected():
    ex = Script(("2B 43 30 17 21 00 00 00", "4B 43 30 17 00 00 00 00"))  # upload reply to a download
    with pytest.raises(SdoProtocolError, match="command byte"):
        sdo.SdoClient(ex, 6).write_u16(0x3043, 0x17, 33)


def test_segment_toggle_error():
    ex = Script(
        ("40 0A 10 00 00 00 00 00", "41 0A 10 00 0E 00 00 00"),
        ("60 00 00 00 00 00 00 00", "10 4F 4D 53 32 4D 44 31"),  # toggle 1, expected 0
    )
    with pytest.raises(SdoProtocolError, match="toggle"):
        sdo.SdoClient(ex, 6).upload(0x100A, 0)


def test_segment_size_mismatch():
    ex = Script(
        ("40 0A 10 00 00 00 00 00", "41 0A 10 00 0E 00 00 00"),  # announces 14 bytes
        ("60 00 00 00 00 00 00 00", "01 4F 4D 53 32 4D 44 31"),  # last segment after 7
    )
    with pytest.raises(SdoProtocolError, match="size"):
        sdo.SdoClient(ex, 6).upload(0x100A, 0)


def test_upload_size_cap():
    ex = Script(("40 0A 10 00 00 00 00 00", "41 0A 10 00 01 01 00 00"))  # 257 bytes
    with pytest.raises(SdoProtocolError, match="257"):
        sdo.SdoClient(ex, 6).upload(0x100A, 0)


def test_short_reply_is_rejected():
    ex = Script(("40 43 30 17 00 00 00 00", "4B 43 30"))
    with pytest.raises(SdoProtocolError, match="length"):
        sdo.SdoClient(ex, 6).upload(0x3043, 0x17)


def test_client_abort_sent_when_a_segmented_upload_fails():
    sent = []

    def exchange(node, request):
        if request[0] == 0x40:
            return bytes.fromhex("41 08 10 00 1C 00 00 00")
        raise SdoTimeoutError("no reply")

    client = sdo.SdoClient(exchange, 6, send=lambda node, data: sent.append((node, data.hex(" "))))
    with pytest.raises(SdoTimeoutError):
        client.read_string(0x1008, 0)
    assert sent == [(6, "80 08 10 00 00 00 04 05")] * 3  # 05040000h, one per attempt (upload_retries = 2)


def test_client_abort_on_toggle_error_and_none_for_server_abort():
    sent = []
    ex = Script(
        ("40 08 10 00 00 00 00 00", "41 08 10 00 1C 00 00 00"),
        ("60 00 00 00 00 00 00 00", "10 30 31 2D 4F 4D 53 32"),  # toggle 1 where 0 was due
    )
    client = sdo.SdoClient(ex, 6, send=lambda node, data: sent.append(data.hex(" ")))
    with pytest.raises(SdoProtocolError, match="toggle"):
        client.read_string(0x1008, 0)
    assert sent == ["80 08 10 00 00 00 03 05"]
    ex = Script(("40 08 10 00 00 00 00 00", "80 08 10 00 00 00 02 06"))
    with pytest.raises(SdoAbortError):
        sdo.SdoClient(ex, 6, send=lambda node, data: sent.append(data)).read_string(0x1008, 0)
    assert len(sent) == 1  # the drive aborted: nothing to tell it


def test_no_client_abort_for_a_server_abort_during_segments_but_one_for_oversize():
    sent = []
    ex = Script(
        ("40 08 10 00 00 00 00 00", "41 08 10 00 1C 00 00 00"),
        ("60 00 00 00 00 00 00 00", "80 08 10 00 00 00 04 05"),  # server aborts mid-transfer
    )
    with pytest.raises(SdoAbortError):
        sdo.SdoClient(ex, 6, send=lambda node, data: sent.append(data)).read_string(0x1008, 0)
    assert sent == []
    ex = Script(("40 08 10 00 00 00 00 00", "41 08 10 00 FF FF 00 00"))  # 65535 bytes announced
    with pytest.raises(SdoProtocolError, match="exceeds"):
        sdo.SdoClient(ex, 6, send=lambda node, data: sent.append(data.hex(" "))).read_string(0x1008, 0)
    assert sent == ["80 08 10 00 00 00 00 08"]


def test_endless_empty_segments_are_rejected_and_aborted():
    """A device answering every segment request with n=7 (no data) and c=0 must not loop forever."""
    sent, calls = [], []

    def exchange(node, request):
        calls.append(request)
        if request[0] == 0x40:
            return bytes.fromhex("41 08 10 00 00 00 00 00")  # segmented, unsized
        toggle = (request[0] >> 4) & 1
        return bytes([toggle << 4 | 0x0E]) + bytes(7)  # n=7: 0 bytes, c=0: more to come

    client = sdo.SdoClient(exchange, 6, send=lambda node, data: sent.append(data.hex(" ")))
    with pytest.raises(SdoProtocolError, match="segment"):
        client.read_string(0x1008, 0)
    assert len(calls) < 100 and sent == ["80 08 10 00 00 00 00 08"]


class Lossy:
    """Fake exchange for lost replies: each request gets the next step; an exception step is raised instead."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.requests = []

    def __call__(self, node, request):
        assert node == 6
        self.requests.append(request)
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return bytes.fromhex(step)


def test_upload_retries_a_lost_reply_and_returns_the_value():
    ex = Lossy(SdoTimeoutError("no reply"), "4B 43 30 17 21 00 00 00")
    assert sdo.SdoClient(ex, 6).upload(0x3043, 0x17) == bytes.fromhex("21 00")
    assert ex.requests == [bytes.fromhex("40 43 30 17 00 00 00 00")] * 2  # the initiate is sent again


def test_upload_gives_up_after_three_lost_replies():
    ex = Lossy(*[SdoTimeoutError("no reply")] * 3)
    with pytest.raises(SdoTimeoutError):
        sdo.SdoClient(ex, 6).upload(0x3043, 0x17)
    assert len(ex.requests) == 3


def test_upload_retry_count_is_a_knob():
    ex = Lossy(SdoTimeoutError("no reply"), "4B 43 30 17 21 00 00 00")
    with pytest.raises(SdoTimeoutError):
        sdo.SdoClient(ex, 6, upload_retries=0).upload(0x3043, 0x17)
    assert len(ex.requests) == 1
    with pytest.raises(ConfigError):
        sdo.SdoClient(ex, 6, upload_retries=-1)


def test_download_is_never_retried():
    # A lost write reply may mean the write already happened, so a download is sent once.
    ex = Lossy(SdoTimeoutError("no reply"), "60 43 30 17 00 00 00 00")
    with pytest.raises(SdoTimeoutError):
        sdo.SdoClient(ex, 6).write_u16(0x3043, 0x17, 33)
    assert len(ex.requests) == 1


class _SilentNode:
    """Session transport for a node that never answers an upload. A download (ccs 1) is acknowledged."""

    def __init__(self):
        self.sent: list[bytes] = []  # request data, in send order
        self.on_download = None
        self._replies: queue.Queue = queue.Queue()

    def send(self, frame):
        self.sent.append(frame.data)
        if frame.data[0] >> 5 == 1:
            self._replies.put(Frame(0x586, bytes([0x60]) + frame.data[1:4] + bytes(4)))
            if self.on_download is not None:
                self.on_download()

    def recv(self, timeout):
        try:
            return self._replies.get(timeout=timeout)
        except queue.Empty:
            return None

    def close(self):
        pass


class _GatedLock:
    """Wraps the node lock. From the owner thread's second entry on (the second upload attempt), it waits outside
    the lock until a download has been sent. The lock is free between two attempts, so a download queued for it
    gets in there; a retry loop that holds the lock across all attempts never leaves that gap."""

    def __init__(self, lock):
        self._lock = lock
        self.owner = None
        self._entries = 0
        self.download_sent = threading.Event()

    def __enter__(self):
        if threading.current_thread() is self.owner:
            self._entries += 1
            if self._entries > 1:
                self.download_sent.wait(5.0)
        self._lock.__enter__()
        return self

    def __exit__(self, *exc_info):
        return self._lock.__exit__(*exc_info)


def test_download_takes_the_node_lock_between_upload_attempts():
    # Upload retries take 3 x sdo_timeout on a node that never answers. A stop (a download) must not wait for
    # all of them: the node lock is held per attempt (sdo.py upload).
    node = _SilentNode()
    session = Session(node, sdo_timeout=0.2)
    gate = _GatedLock(session.node_lock(6))
    client = sdo.SdoClient(session.sdo_exchange, 6, lock=gate)
    errors = []

    def run(fn, *args):
        try:
            fn(*args)
        except Exception as exc:
            errors.append(exc)

    try:
        up = threading.Thread(target=run, args=(client.upload, 0x3043, 0x17))
        gate.owner = up
        node.on_download = gate.download_sent.set
        up.start()
        deadline = time.monotonic() + 2.0
        while not node.sent and time.monotonic() < deadline:
            time.sleep(0.005)  # the first upload request is out; the download starts during its wait
        down = threading.Thread(target=run, args=(client.write_u16, 0x3043, 0x17, 33))
        down.start()
        up.join(5.0)
        down.join(5.0)
        assert not up.is_alive() and not down.is_alive()
        kinds = ["download" if data[0] >> 5 == 1 else "upload" for data in node.sent]
        # the download went out between two upload attempts
        assert kinds == ["upload", "download", "upload", "upload"]
        # the upload gave up, and the download was acknowledged
        assert len(errors) == 1 and isinstance(errors[0], SdoTimeoutError)
    finally:
        session.close()


@pytest.mark.parametrize(
    "request_, reply, answered",
    [  # CANopen v8 §4.2 (download), §4.3.1 (upload initiate), §4.3.2 (segment), §4.4 (abort)
        pytest.param("2B 40 60 00 02 00 00 00", "60 40 60 00 00 00 00 00", True, id="download acknowledged"),
        pytest.param("2B 40 60 00 02 00 00 00", "80 40 60 00 22 00 00 08", True, id="download aborted"),
        pytest.param("2B 40 60 00 02 00 00 00", "60 41 60 00 00 00 00 00", False, id="another object"),
        pytest.param("2B 40 60 00 02 00 00 00", "60 40 60 01 00 00 00 00", False, id="another sub-index"),
        pytest.param(
            "2B 40 60 00 02 00 00 00", "4B 40 60 00 02 00 00 00", False, id="upload reply to a download"
        ),
        pytest.param("40 40 60 00 00 00 00 00", "4B 40 60 00 02 00 00 00", True, id="upload answered"),
        pytest.param(
            "40 40 60 00 00 00 00 00", "60 40 60 00 00 00 00 00", False, id="download reply to an upload"
        ),
        pytest.param("40 08 10 00 00 00 00 00", "41 08 10 00 0F 00 00 00", True, id="segmented upload opens"),
        pytest.param("60 00 00 00 00 00 00 00", "00 30 31 2D 4F 4D 53 32", True, id="segment"),
        pytest.param("70 00 00 00 00 00 00 00", "1D 45 00 00 00 00 00 00", True, id="last segment"),
        pytest.param(
            "60 00 00 00 00 00 00 00", "60 40 60 00 00 00 00 00", False, id="download reply to a segment"
        ),
        pytest.param(
            "60 00 00 00 00 00 00 00", "80 08 10 00 00 00 04 05", False, id="abort of a segmented upload"
        ),
        pytest.param(
            "80 08 10 00 00 00 04 05", "80 08 10 00 00 00 04 05", False, id="client abort has no reply"
        ),
        pytest.param("2B 40 60 00 02 00 00 00", "60 40 60 00", False, id="short frame"),
    ],
)
def test_a_reply_answers_the_request_it_names(request_, reply, answered):
    assert sdo.answers(bytes.fromhex(request_), bytes.fromhex(reply)) is answered
