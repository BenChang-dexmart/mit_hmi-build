import collections
import time
from collections.abc import Callable
from pathlib import Path

from dexmart.frame import Frame

CAPTURE_MAX = 200_000  # frames kept for saving (a 1 Mbit/s bus fills it in a few minutes)
SHOWN_MAX = 2000  # lines kept in the window


def candump_line(t: float, frame: Frame, channel: str = "can0") -> str:
    return f"({t:.6f}) {channel} {frame.can_id:03X}#{frame.data.hex().upper()}"


class CaptureLog:
    def __init__(self, text, channel: Callable[[], str]):
        self._text, self._channel = text, channel
        self.capture: collections.deque = collections.deque(maxlen=CAPTURE_MAX)
        self._new: collections.deque = collections.deque()  # frames not shown yet (filled on other threads)
        self.recording: Path | None = None  # the listen-only capture file the last lines shown came from

    def on_frame(self, direction: str, frame: Frame) -> None:  # RX thread or a sending thread
        item = (time.time(), direction, frame)
        self.capture.append(item)
        self._new.append(item)

    def drain_tap(self) -> None:
        lines = []
        while self._new:
            t, direction, frame = self._new.popleft()
            stamp = time.strftime("%H:%M:%S", time.localtime(t)) + f".{int(t % 1 * 1000):03d}"
            lines.append(f"{stamp}  {direction.upper()}  {frame.can_id:03X}#{frame.data.hex(' ').upper()}")
        if lines:
            self.show(lines)

    def show(self, lines: list[str], recording: Path | None = None) -> None:
        self.recording = recording
        self._text.configure(state="normal")
        self._text.insert("end", "\n".join(lines) + "\n")
        extra = int(self._text.index("end-1c").split(".")[0]) - SHOWN_MAX
        if extra > 0:
            self._text.delete("1.0", f"{extra + 1}.0")
        self._text.see("end")
        self._text.configure(state="disabled")

    def clear(self) -> None:
        self.capture.clear()
        self._new.clear()
        self.recording = None
        self._text.configure(state="normal")
        self._text.delete("1.0", "end")
        self._text.configure(state="disabled")

    def candump_text(self) -> str:
        channel = self._channel()
        return "".join(candump_line(t, f, channel) + "\n" for t, _d, f in list(self.capture))
