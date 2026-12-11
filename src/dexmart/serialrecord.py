"""Bytes heard on a serial line as the listener records them, and their cut into Modbus RTU frames. Pure: no
I/O, no port, no thread.

A USB adapter hands bytes over in bursts, so the 3.5-character silence between two RTU frames is gone by the
time a program reads them. RtuSplitter goes by what the bytes say: the function code gives the lengths a frame
can have (frame_lengths), and a length counts only when the CRC at its end is right. Every byte comes out
once and in order, in a frame or as bytes that formed none.

Limits:
- A frame whose function code frame_lengths does not know is recorded as bytes, not as a frame. That includes
  the drive's reply to a Multi-Drive broadcast, whose layout is UNKNOWN.
- A 16-bit check is right by chance once in 65536 tries, so bytes that are no frame can be cut as one.
- Request and reply are not told apart, and Modbus ASCII is not cut at all.
"""

from dataclasses import dataclass

from .modbus import LITE_FC, MULTI_DRIVE_FC, MULTI_DRIVE_MAX, crc16

MAX_FRAME = 256  # the longest RTU frame; also the most bytes on one line of unframed bytes
MIN_FRAME = 5  # the shortest frame frame_lengths knows: an exception reply
READS, WRITES_OF_ONE, WRITES_OF_MANY = (1, 2, 3, 4), (5, 6), (15, 16)
MULTI_DRIVE = (MULTI_DRIVE_FC, LITE_FC)
KNOWN_FUNCTIONS = (*READS, *WRITES_OF_ONE, *WRITES_OF_MANY, *MULTI_DRIVE)
NO_FRAME, UNDECIDED = 0, -1  # RtuSplitter._frame_at answers one of these or a frame's length


@dataclass(frozen=True, slots=True)
class SerialRecord:
    """t: host time, epoch seconds, at which the read that held the first byte returned.
    framed: one whole Modbus RTU frame with a right CRC; otherwise bytes that formed none."""

    t: float
    framed: bool
    data: bytes

    @property
    def lost(self) -> bool:
        """Always False: pyserial reports no receive overrun, so bytes lost before a record leave no mark."""
        return False

    def log_line(self, channel: str) -> str:
        """`(time) port RTU|RAW bytes`: the time as in a candump log, the bytes in hex with spaces."""
        channel = channel.encode("ascii", "backslashreplace").decode("ascii")  # the capture file is ASCII
        return f"({self.t:.6f}) {channel} {'RTU' if self.framed else 'RAW'} {self.data.hex(' ').upper()}"


def _quantity_fits(function: int, quantity: int) -> bool:
    """Modbus limits: 1..2000 bits for FC1/FC2, 1..125 registers for FC3/FC4."""
    return 1 <= quantity <= (2000 if function in (1, 2) else 125)


def frame_lengths(head: bytes) -> list[int]:
    """The whole lengths a frame can have that starts with `head` (MIN_FRAME bytes or more), shortest first."""
    function = head[1]
    if function & 0x80:
        lengths = {5} if function & 0x7F in KNOWN_FUNCTIONS else set()
    elif function in READS:
        lengths = {5 + head[2]}  # reply with its byte count
        if len(head) < 6 or _quantity_fits(
            function, int.from_bytes(head[4:6], "big")
        ):  # quantity not yet seen
            lengths.add(8)  # request
    elif function in WRITES_OF_ONE:
        lengths = {8}  # the reply repeats the request
    elif function in WRITES_OF_MANY:
        lengths = {8} | ({9 + head[6]} if len(head) > 6 else set())  # reply; request with its byte count
    elif function in MULTI_DRIVE and 1 <= head[2] <= MULTI_DRIVE_MAX:
        lengths = {5 + 6 * head[2]}  # modbus.multidrive_body with its CRC
    else:
        lengths = set()
    return sorted(length for length in lengths if length <= MAX_FRAME)


class RtuSplitter:
    def __init__(self):
        self._buf = bytearray()
        self._times: list[float] = []  # one per byte of _buf

    def feed(self, data: bytes, t: float) -> list[SerialRecord]:
        """The records that `data`, read at `t`, completes. Bytes that may still become a frame, and unframed
        bytes of the same read, stay inside until a later feed or flush()."""
        self._buf += data
        self._times += [t] * len(data)
        return self._split(final=False)

    def flush(self) -> list[SerialRecord]:
        """Everything still inside: no more bytes belong to it (the line fell silent, or the capture ends)."""
        return self._split(final=True)

    def _split(self, final: bool) -> list[SerialRecord]:
        buf, times = self._buf, self._times
        records: list[SerialRecord] = []
        at = unframed_from = 0
        while at < len(buf):
            length = self._frame_at(at, final)
            if length == UNDECIDED:
                break
            if length == NO_FRAME:
                at += 1
                continue
            records += self._unframed(unframed_from, at)
            records.append(SerialRecord(times[at], True, bytes(buf[at : at + length])))
            at += length
            unframed_from = at
        done = at
        if at < len(buf):
            while done > unframed_from and times[done - 1] == times[at]:
                done -= 1  # unframed bytes of one read stay one line: more of them may follow
        records += self._unframed(unframed_from, done)
        del buf[:done], times[:done]
        return records

    def _frame_at(self, at: int, final: bool) -> int:
        buf = self._buf
        have = len(buf) - at
        if have < MIN_FRAME:
            return NO_FRAME if final else UNDECIDED
        found = NO_FRAME
        for length in frame_lengths(bytes(buf[at : at + 7])):
            if length > have:
                if final or found != NO_FRAME:
                    break
                return UNDECIDED
            crc_at = at + length - 2
            if crc16(bytes(buf[at:crc_at])) == int.from_bytes(buf[crc_at : at + length], "little"):
                if found == NO_FRAME or length == 5 + buf[at + 2]:
                    found = (
                        length  # a read reply that passes beats the 8-byte request that its head also forms
                    )
        return found

    def _unframed(self, start: int, end: int) -> list[SerialRecord]:
        records = []
        while start < end:
            stop = start + 1
            while stop < end and stop - start < MAX_FRAME and self._times[stop] == self._times[start]:
                stop += 1
            records.append(SerialRecord(self._times[start], False, bytes(self._buf[start:stop])))
            start = stop
        return records
