"""Entry point: one Session (transport + RX thread) and the motors on it."""

import collections
import contextlib
import logging
import threading
import time

from .errors import (
    ConfigError,
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SdoTimeoutError,
    SessionClosedError,
    StaleStateError,
)
from .frame import Frame
from .models import ModelSpec, get_model, load_params
from .motor import WATCHDOG_DEFAULT, Motor, MotorState
from .nmt import NMT_ID, NmtCommand
from .pdo import SYNC_ID
from .sdo import SdoClient
from .session import Session

log = logging.getLogger(__name__)

# ponytail: assumes 1 Mbit/s (the SDK never reads or sets the bitrate); pass the real one if other rates are used
BUS_BITRATE = 1_000_000
_NO_FD = "node {node} is not a MIT id: FD cannot stop its Net IO or RPDO command; cut power if it moves"
FRAME_BITS = 125  # 8-byte classic frame with worst-case stuffing, theoretical (not measured)
# SOULDE auto Pre-operational (Controller.soulde_serial). Node 0 addresses every node.
_PRE_OPERATIONAL = Frame(NMT_ID, bytes([NmtCommand.PRE_OPERATIONAL, 0x00]))
_PREOP_GAP = 1.0  # s: at least this long between two Pre-operational frames on one channel
_monotonic = time.monotonic  # a module name, so tests can move this clock without touching time.monotonic


def _is_tpdo_cob(can_id: int) -> bool:
    """TPDO1-4 default COB-IDs of nodes 1..127 (0x181-0x1FF, 0x281-0x2FF, 0x381-0x3FF, 0x481-0x4FF; pdo.py)."""
    return (can_id & 0x780) in (0x180, 0x280, 0x380, 0x480) and (can_id & 0x7F) != 0


class Controller:
    """Use as a context manager. close() sends one disable to every motor that was sent enable or MIT."""

    def __init__(self, transport, *, sdo_timeout: float = 1.0):
        try:  # a JSON error or a bad sdo_timeout must not leave the adapter open
            self._params = load_params()
            self._session = Session(transport, sdo_timeout=sdo_timeout)
        except BaseException:
            transport.close()
            raise
        self._motors: dict[int, Motor] = {}
        self._closed = False
        self.last_mit_errors: dict[int, Exception] = {}
        self._mit_calls: collections.deque = collections.deque()
        self._load_warned = False
        self._auto_preop = False  # SOULDE only: set by _start_auto_preop, cleared by nmt_start and close
        self._preop_lock = threading.Lock()  # the tap and nmt()/close() check and set _auto_preop under it
        self._preop_sent_at: dict[int, float] = {}  # channel -> _monotonic() of its last Pre-operational
        self._session.subscribe(NMT_ID, self._on_nmt)

    def _on_nmt(self, frame: Frame) -> None:  # RX thread: NMT sent by another master (A_HMI, a ROS driver)
        """A reset communication may leave RAM 01-11 unapplied (UNKNOWN), so the boot-up that follows must
        not clear a pending 01-11 write, as after nmt_reset_communication(). A forged boot-up on 700h+node
        still clears it: the bus has no authentication."""
        if len(frame.data) != 2 or frame.data[0] != NmtCommand.RESET_COMMUNICATION:
            return
        for motor in list(self._motors.values()):
            if frame.data[1] in (0, motor.node):
                with motor._cond:
                    motor._comm_reset = True

    @classmethod
    def socketcan(cls, channel: str = "can0", **kwargs) -> "Controller":
        """Open a SocketCAN interface that is already up. The SDK never changes the bitrate."""
        from .transport.socketcan import SocketCanTransport

        return cls(SocketCanTransport(channel), **kwargs)

    @classmethod
    def pycan(cls, interface: str = "gs_usb", channel: str | int = 0, bitrate: int = 1_000_000, **kwargs):
        """Open a USB-CAN adapter through python-can (optional dependency; the Windows path)."""
        from .transport.pycan import PyCanTransport

        return cls(PyCanTransport(interface, channel, bitrate), **kwargs)

    @classmethod
    def soulde_serial(cls, port: str, channel: int, *, auto_preop: bool = True, **kwargs) -> "Controller":
        """Open a SOULDE USB2CAN adapter: CAN channel 1 or 2 alone, or BOTH (0) to run motors on both channels from
        this one Controller (see transport/soulde_serial.py: BOTH routes by the node's SDO reply; node ids must be
        unique across the two buses). The CAN bitrate is fixed at 1 Mbit/s.

        auto_preop (default True): the adapter drops one of two frames that arrive close together, and a drive that
        is Operational streams TPDOs, which made SDO replies go missing. So NMT Enter Pre-operational (node 0) is
        sent on a channel when a TPDO is seen there, at most once a second per channel. Nothing is sent at open:
        drives in MIT mode (01-11 = 6) send no TPDO, so they are not sent NMT (design decision 2026-10-15; whether
        NMT affects MIT, FC or FD is UNKNOWN). nmt_start() turns the re-send off for this Controller;
        auto_preop=False turns the feature off."""
        from .transport.soulde_serial import SouldeSerialTransport

        transport = SouldeSerialTransport(port, channel)
        controller = cls(transport, **kwargs)
        if auto_preop:
            try:
                controller._start_auto_preop(transport)
            except BaseException:  # a failed open must not leave the port or the RX thread behind
                controller.close()
                raise
        return controller

    def _start_auto_preop(self, transport) -> None:
        """SOULDE only. Nothing is sent at open: the tap sends Pre-operational when a TPDO is seen on a channel."""
        with self._preop_lock:
            self._auto_preop = True
        self._session.tap = lambda frame: self._preop_on_tpdo(transport, frame)

    def _preop_on_tpdo(self, transport, frame: Frame) -> None:  # RX thread: every received frame
        if not self._auto_preop or not _is_tpdo_cob(frame.can_id):
            return
        channel = transport.last_rx_channel  # the channel recv() returned this frame on
        now = _monotonic()
        last = self._preop_sent_at.get(channel)
        if last is not None and now - last < _PREOP_GAP:
            return
        with self._preop_lock:
            if self._closed or not self._auto_preop:  # close() or nmt_start() ran after the check above
                return
            self._preop_sent_at[channel] = now
            transport.send_on_channel(_PRE_OPERATIONAL, channel)
        log.warning(
            "SOULDE: NMT Pre-operational re-sent on CAN channel %d: TPDO COB-ID 0x%03X arrived",
            channel,
            frame.can_id,
        )

    def _stop_auto_preop(self) -> None:
        with self._preop_lock:  # a re-send in flight finishes first; none starts after this returns
            self._auto_preop = False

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

    def probe_node(self, node: int) -> bool:
        """One SDO read of 1001h, no retry: True if the node answered (an abort or a malformed reply counts),
        False on timeout. No Motor is created and nothing is subscribed."""
        s = self._session
        client = SdoClient(s.sdo_exchange, node, s.node_lock(node), send=s.sdo_send, upload_retries=0)
        try:
            client.read_u8(0x1001, 0)
        except (SdoAbortError, SdoProtocolError):
            pass
        except SdoTimeoutError:
            return False
        return True

    def send_mit_many(self, commands: dict[int, tuple[float, float, float, float, float]]) -> dict[int, bool]:
        """One MIT frame per motor, all sent before any reply is awaited. Each goes through Motor.send_mit
        (every check applies); a refused or busy motor is skipped, the others are still sent. Errors are in
        last_mit_errors. Pair with wait_states() for the replies."""
        self.last_mit_errors = {}
        sent = {}
        for node, command in commands.items():
            try:
                pos, vel, kp, kd, tau = command
                self._motor(node).send_mit(pos, vel, kp, kd, tau, blocking=False)
                sent[node] = True
            except Exception as exc:  # one motor must not stop the batch
                self.last_mit_errors[node] = exc
                sent[node] = False
        self._check_load(len(commands))
        return sent

    def wait_states(self, timeout: float, after: dict[int, int]) -> dict[int, MotorState | None]:
        """Feedback newer than after[node] for every node, or None for a node that did not reply in time."""
        deadline = time.monotonic() + timeout
        out = {}
        for node, seq in after.items():
            try:
                out[node] = self._motor(node).wait_state(max(0.0, deadline - time.monotonic()), seq)
            except StaleStateError:
                out[node] = None
        return out

    def _motor(self, node: int) -> Motor:
        motor = self._motors.get(node)
        if motor is None:
            raise ConfigError(f"node {node} was not added")
        return motor

    def _check_load(self, motors: int) -> None:
        now = time.monotonic()
        self._mit_calls.append(now)
        while self._mit_calls[0] < now - 1.0:
            self._mit_calls.popleft()
        load = len(self._mit_calls) * motors * 2 * FRAME_BITS / BUS_BITRATE
        if load > 0.5 and not self._load_warned:
            self._load_warned = True
            log.warning("MIT bus load estimate %.0f%% (> 50%%); expect late or lost frames", load * 100)

    # NMT (CANopen v8 §7.4). Every command needs confirm=True and an explicit node; node 0 addresses every node.
    def nmt(self, command: int, node: int, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("NMT commands need confirm=True (reset node restarts the drive)")
        if command not in (0x01, 0x02, 0x80, 0x81, 0x82):
            raise ConfigError(f"unknown NMT command 0x{command:02X}")
        if isinstance(node, bool) or not isinstance(node, int) or not 0 <= node <= 127:
            raise ConfigError(f"NMT node {node!r} outside 0..127")
        if command == NmtCommand.START:  # the caller wants Operational (PDOs) on purpose
            self._stop_auto_preop()
        affected = [m for n, m in sorted(self._motors.items()) if node in (0, n)]
        reset = command in (NmtCommand.RESET_NODE, NmtCommand.RESET_COMMUNICATION)
        with contextlib.ExitStack() as stack:
            for motor in affected:  # node order, so two callers never lock in opposite orders
                stack.enter_context(motor._op_lock)
            if command != NmtCommand.START:
                # Multi-Drive has no stop but the RPDO FREE, and RPDOs are not processed outside Operational
                # (mock; hardware UNKNOWN): stop first. A failed stop raises and no NMT is sent. Frames for
                # every motor first, then SDO stops, which can wait sdo_timeout each (as in close()).
                for motor in affected:
                    for md in (motor._multidrive, motor._multidrive_lite):
                        if md is not None and md.motion_sent:
                            md.free()
                for motor in affected:
                    if motor._cia402 is not None and motor._cia402.enabled:
                        motor._cia402.disable_voltage()  # SDO: not processed in Stopped (CiA 301)
            comm = command == NmtCommand.RESET_COMMUNICATION
            if comm:  # before the send: the boot-up may be handled before send() returns
                for motor in affected:
                    with motor._cond:
                        motor._comm_reset = True
            sent = False
            try:
                self._session.send(Frame(NMT_ID, bytes([command, node])))
                sent = True
            finally:  # a failed send may still have reached the bus: forget either way
                for motor in affected:
                    # A reset reloads RAM from EEP and rebuilds PDO mappings; other transitions are UNKNOWN.
                    # Reset communication may leave RAM 01-11 unapplied (UNKNOWN): keep a pending write.
                    motor._forget_drive_state(reset=reset, applied=sent and not comm)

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
        self._stop_auto_preop()  # no Pre-operational re-send between the disables below
        self._session.stop_control()  # no enable/MIT/gated download can slip in after the disables below
        motors = list(self._motors.values())
        try:
            # Single frames for every motor first; then SDO stops, which can wait sdo_timeout per motor.
            for motor in motors:
                if motor.enable_attempted and not motor.mit_capable:
                    log.warning(_NO_FD.format(node=motor.node))
                elif motor.enable_attempted:
                    try:
                        motor.disable()
                    except Exception as exc:  # cleanup must reach every motor
                        log.warning("disable of node %d failed during close: %s", motor.node, exc)
            for node, errs in self.run_stops(motors).items():
                for error in errs:
                    log.warning("stop action of node %d failed during close: %s", node, error)
        finally:
            self._session.close()

    def run_stops(self, motors: list[Motor]) -> dict[int, list[str]]:
        """Registered Multi-Drive / CiA 402 stops: single frames for every motor first, then SDO ones."""
        errors: dict[int, list[str]] = {}
        for sdo in (False, True):
            for motor in motors:
                for error in motor.run_stop_actions(sdo=sdo):
                    errors.setdefault(motor.node, []).append(error)
        return errors

    def disable_all(self, *, stops: bool = True) -> dict[int, list[str]]:
        """FD to every motor (enabled or not; the drive answers FD while disabled, bench 2026-10-05), then
        the registered stops unless stops=False. One failure never skips another motor. The controller stays
        open. Returns the errors per node."""
        motors = list(self._motors.values())
        errors: dict[int, list[str]] = {}
        for motor in motors:
            if not motor.mit_capable:
                if motor.enable_attempted:  # Net IO or an RPDO may have started it; FD would spoof 0x10+id
                    errors.setdefault(motor.node, []).append(_NO_FD.format(node=motor.node))
                continue
            try:
                motor.disable()
            except Exception as exc:
                errors.setdefault(motor.node, []).append(f"{type(exc).__name__}: {exc}")
        if stops:
            for node, errs in self.run_stops(motors).items():
                errors.setdefault(node, []).extend(errs)
        return errors

    def __enter__(self) -> "Controller":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
