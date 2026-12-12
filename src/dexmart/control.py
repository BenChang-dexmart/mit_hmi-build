"""Per-axis ordering of motion and stop submissions to a transport."""

import threading
from collections.abc import Callable

from .errors import SafetyError
from .frame import Frame


class MotionCancelled(SafetyError):
    """The frame never reached the transport."""


class NodeGate:
    """A request keeps its original epoch through all checks, queues and SDO waits.

    Revocation at button press never waits for I/O. A stop also revokes at commit,
    covering requests begun between the press and the stop reaching the bus.
    """

    def __init__(self, node: int):
        self.node = node
        self.epoch = 0
        self._counter = threading.Lock()
        self.wire = threading.RLock()

    def revoke(self) -> None:
        with self._counter:
            self.epoch += 1

    def check(self, epoch: int) -> None:
        if epoch != self.epoch:
            raise MotionCancelled(f"node {self.node}: stopped before send; command cancelled")

    def submit(self, epoch: int | None, send: Callable[[Frame], None], frame: Frame) -> None:
        with self.wire:
            if epoch is None:
                self.revoke()
            else:
                self.check(epoch)
            send(frame)
