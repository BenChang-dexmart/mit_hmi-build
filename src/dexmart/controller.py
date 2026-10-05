"""Entry point: one Session (transport + RX thread) and the motors on it."""

import contextlib
import logging

from .errors import ConfigError, DexmartError, SafetyError, SessionClosedError
from .frame import Frame
from .models import ModelSpec, get_model, load_params
from .motor import WATCHDOG_DEFAULT, Motor
from .nmt import NMT_ID, NmtCommand
from .pdo import SYNC_ID
from .session import Session

log = logging.getLogger(__name__)


class Controller:
    """Use as a context manager. close() sends one disable to every motor that was sent enable or MIT."""

    def __init__(self, transport, *, sdo_timeout: float = 1.0):
        self._params = load_params()  # before the Session: a JSON error must not leak a running RX thread
        self._session = Session(transport, sdo_timeout=sdo_timeout)
        self._motors: dict[int, Motor] = {}
        self._closed = False

    @classmethod
    def socketcan(cls, channel: str = "can0", **kwargs) -> "Controller":
        """Open a SocketCAN interface that is already up. The SDK never changes the bitrate."""
        from .transport.socketcan import SocketCanTransport

        return cls(SocketCanTransport(channel), **kwargs)

    @classmethod
    def mock(cls, *drives, **kwargs) -> "Controller":
        """In-process simulation; default is one MockDrive on node 6."""
        from .transport.mock import MockTransport

        return cls(MockTransport(list(drives) or None), **kwargs)

    @property
    def transport(self):
        return self._session.transport

    @property
    def session(self) -> Session:
        return self._session

    @property
    def motors(self) -> dict[int, Motor]:
        return dict(self._motors)

    def add_motor(
        self, node: int, model: str | ModelSpec, *, watchdog: float | None = WATCHDOG_DEFAULT
    ) -> Motor:
        """watchdog: seconds without send_mit after enable before the SDK sends FD; None turns it off."""
        if self._closed:
            raise SessionClosedError("controller is closed")
        if node in self._motors:
            raise ConfigError(f"node {node} already added")
        spec = model if isinstance(model, ModelSpec) else get_model(model)
        motor = Motor(self._session, node, spec, self._params, watchdog=watchdog)
        self._motors[node] = motor
        return motor

    # NMT (CANopen v8 §7.4). Every command needs confirm=True and an explicit node; node 0 addresses every node.
    def nmt(self, command: int, node: int, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("NMT commands need confirm=True (reset node restarts the drive)")
        if command not in (0x01, 0x02, 0x80, 0x81, 0x82):
            raise ConfigError(f"unknown NMT command 0x{command:02X}")
        if isinstance(node, bool) or not isinstance(node, int) or not 0 <= node <= 127:
            raise ConfigError(f"NMT node {node!r} outside 0..127")
        affected = [m for n, m in sorted(self._motors.items()) if node in (0, n)]
        with contextlib.ExitStack() as stack:
            for motor in affected:  # node order, so two callers never lock in opposite orders
                stack.enter_context(motor._op_lock)
            try:
                self._session.send(Frame(NMT_ID, bytes([command, node])))
            finally:  # a failed send may still have reached the bus: forget either way
                for motor in affected:
                    # A reset reloads RAM from EEP and rebuilds PDO mappings; other transitions are UNKNOWN.
                    motor._forget_drive_state(
                        reset=command in (NmtCommand.RESET_NODE, NmtCommand.RESET_COMMUNICATION)
                    )

    def nmt_start(self, node: int, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.START, node, confirm=confirm)

    def nmt_stop(self, node: int, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.STOP, node, confirm=confirm)

    def nmt_pre_operational(self, node: int, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.PRE_OPERATIONAL, node, confirm=confirm)

    def nmt_reset_node(self, node: int, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.RESET_NODE, node, confirm=confirm)

    def nmt_reset_communication(self, node: int, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.RESET_COMMUNICATION, node, confirm=confirm)

    def send_sync(self, *, confirm: bool = False) -> None:
        """SYNC (080h): synchronous TPDOs answer and synchronous RPDOs take effect. Operator-only on hardware."""
        if not confirm:
            raise SafetyError("send_sync needs confirm=True")
        self._session.send(Frame(SYNC_ID, b""))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._session.stop_control()  # no enable/MIT can slip in after the disables below
        try:
            for motor in self._motors.values():
                if motor.enable_attempted:
                    try:
                        motor.disable()
                    except DexmartError as exc:
                        log.warning("disable of node %d failed during close: %s", motor.node, exc)
                for error in motor.run_stop_actions():
                    log.warning("stop action of node %d failed during close: %s", motor.node, error)
        finally:
            self._session.close()

    def __enter__(self) -> "Controller":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
