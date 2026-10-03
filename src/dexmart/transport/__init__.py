"""Transport extension point. A transport moves classic CAN frames; only Session calls it."""

from typing import Protocol

from ..frame import Frame


class Transport(Protocol):
    def send(self, frame: Frame) -> None:
        """Queue one frame for transmission. Raises OSError when the link fails."""

    def recv(self, timeout: float) -> Frame | None:
        """Next received frame, or None after `timeout` seconds. Raises OSError when the link fails."""

    def close(self) -> None:
        """Release the link. Must be safe to call twice."""
