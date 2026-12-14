"""Entry point: one Session (transport + RX thread) and the motors on it."""

import collections
import contextlib
import logging
import time

from .errors import (
    ConfigError,
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SdoTimeoutError,
    SendTimeoutError,
    SessionClosedError,
    StaleStateError,
    TransportError,
)
from .frame import Frame
from .motor import ENGINEER_LEVEL, WATCHDOG_DEFAULT, Motor, MotorState
from .nmt import NMT_ID, NmtCommand
from .params import load_params
from .pdo import SYNC_ID
from .sdo import RX_BASE, TX_BASE
from .session import Session

log = logging.getLogger(__name__)

# ponytail: assumes 1 Mbit/s (the SDK never reads or sets the bitrate); pass the real one if other rates are used
BUS_BITRATE = 1_000_000
_NO_FD = "node {node} is not a MIT id: FD cannot stop its Net IO or RPDO command; cut power if it moves"
PROBE_TIMED_OUT_SENDS = 3
FRAME_BITS = 125  # 8-byte classic frame with worst-case stuffing, theoretical (not measured)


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
        self._access_level = 0
        self._unrestricted = False
        self._closed = False
        self.close_errors: dict[int, list[str]] = {}
        self.last_mit_errors: dict[int, Exception] = {}
        self._mit_calls: collections.deque = collections.deque()
        self._load_warned = False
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
    def uart(
        cls,
        port: str,
        baudrate: int = 115200,
        *,
        slave: int = 255,
        protocol: str = "rtu",
        bytesize: int = 8,
        parity: str = "N",
        stopbits: int = 1,
        serial_port=None,
        **kwargs,
    ):
        """One drive on a USB to RS-485 adapter (Modbus RTU or ASCII, A_HMI's UART; pyserial, optional).
        Parameters, monitor data, history and Net IO work through the SDK's SDO calls; MIT, CiA 402, NMT and
        PDO need CAN and are refused (can_frames is False). Multi-Drive and Mini-Master frames go through
        transport.send_raw(). The drive's node id comes from transport.read_node()."""
        from .transport.modbus_serial import ModbusSerialTransport

        transport = ModbusSerialTransport(
            port,
            baudrate,
            slave=slave,
            protocol=protocol,
            bytesize=bytesize,
            parity=parity,
            stopbits=stopbits,
            serial_port=serial_port,
        )
        return cls(transport, **kwargs)

    @property
    def can_frames(self) -> bool:
        """False on a UART link: only SDO-shaped parameter access reaches the drive."""
        return getattr(self._session.transport, "can_frames", True)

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

    @property
    def access_level(self) -> int:
        """A_HMI master level (0..3) every motor's parameter writes are checked with (motor.write_refusal):
        below 3 an engineer-level row is refused when its write takes the motor's lock. Starts at 0. Only
        this side knows it; Motor.write_access_level() tells the drive."""
        return self._access_level

    @access_level.setter
    def access_level(self, level: int) -> None:
        if isinstance(level, bool) or level not in (0, 1, 2, 3):
            raise ConfigError(f"access level {level!r} is not 0, 1, 2 or 3")
        self._access_level = level
        for motor in list(self._motors.values()):
            motor.access_level = level
        if level < ENGINEER_LEVEL:
            self.unrestricted = False

    @property
    def unrestricted(self) -> bool:
        """True lifts, for every motor: the control gate, "a control is on", the block after an unknown result,
        the 01-11 checks of prepare(), the file and drive ranges, the object-write rules, Net IO X != 0 under
        inverted logic. What stays: every stop and the latch after one, confirm=True, what cannot be encoded or
        sent, a value or file that changed since it was shown, X = 0 under inverted logic (it is the stop), the
        caps the caller set. Only at access level 3; a lower level clears it. The HMI sets it with the level;
        a script that only sets the level keeps every refusal. Clearing it changes no other state: each
        call asks the flag when it acts. A Multi-Drive or CiA 402 prepare() that passed a 01-11 check only
        under the flag (another mode, or 01-11 written and not applied) counts while the flag holds; one that
        needed no lift stays good, so a run's zero set-point still goes out. MIT ranges read under the flag
        serve, once it is gone, only the stream in force (without them its next frame is refused, the
        watchdog sends FD and a held load drops); a new enable() needs prepare() again."""
        return self._unrestricted

    @unrestricted.setter
    def unrestricted(self, lifted: bool) -> None:
        if lifted and self._access_level < ENGINEER_LEVEL:
            raise ConfigError(f"unrestricted needs access level {ENGINEER_LEVEL}")
        self._unrestricted = bool(lifted)
        for motor in list(self._motors.values()):
            motor.unrestricted = self._unrestricted

    def add_motor(self, node: int, *, watchdog: float | None = WATCHDOG_DEFAULT) -> Motor:
        """watchdog: seconds without send_mit after enable before the SDK sends FD; None turns it off."""
        if self._closed:
            raise SessionClosedError("controller is closed")
        if node in self._motors:
            raise ConfigError(f"node {node} already added")
        motor = Motor(self._session, node, self._params, watchdog=watchdog)
        self._motors[node] = motor
        # after the insert: a level or flag change on another thread sets it on every motor in _motors
        motor.access_level = self._access_level
        motor.unrestricted = self._unrestricted
        return motor

    def probe_node(self, node: int) -> bool:
        """One SDO read of 1001h, no retry: True if the node answered (an abort or a malformed reply counts),
        False on timeout. No Motor is created and nothing is subscribed."""
        s = self._session
        client = s.client(node, upload_retries=0)
        try:
            client.read_u8(0x1001, 0)
        except (SdoAbortError, SdoProtocolError):
            pass
        except SdoTimeoutError:
            return False
        return True

    def probe_nodes(self, nodes, wait: float = 0.3, gap: float = 0.0) -> list[int]:
        """The nodes that answer an SDO read of 1001h (an abort about 1001h counts, any other frame does not):
        every request is sent first, `gap` seconds apart (a frame time, so the adapter's send queue does not
        fill), then the replies of all are collected for `wait` seconds. For a search of a whole id range on a
        controller without motors: no Motor is created. A send that fails at once (a full queue on a busy bus)
        skips its node only. PROBE_TIMED_OUT_SENDS in a row that each waited out the adapter's write timeout
        (SendTimeoutError: a gs_usb adapter off the bus, 1 s per write in pyusb) stop the sending. TransportError
        only when no node answered and a send failed or the session's receive thread has failed."""
        s, answered, error, timed_out_in_a_row = self._session, set(), None, 0
        request = bytes([0x40, 0x01, 0x10, 0x00, 0, 0, 0, 0])
        nodes = list(dict.fromkeys(nodes))

        def on_reply(frame: Frame, n: int) -> None:
            data = bytes(frame.data)
            upload_or_abort = len(data) >= 4 and (data[0] == 0x80 or data[0] >> 5 == 2)
            if upload_or_abort and data[1:4] == request[1:4]:
                answered.add(n)

        with contextlib.ExitStack() as scan:
            for n in sorted(nodes):
                scan.enter_context(s.node_lock(n))
            for n in nodes:
                s.subscribe(RX_BASE + n, lambda frame, n=n: on_reply(frame, n))
                scan.callback(s.unsubscribe, RX_BASE + n)
            for n in nodes:
                try:
                    s.send_best_effort(Frame(TX_BASE + n, request))
                    timed_out_in_a_row = 0
                except TransportError as exc:
                    error = error or exc
                    timed_out = isinstance(exc, SendTimeoutError)
                    timed_out_in_a_row = timed_out_in_a_row + 1 if timed_out else 0
                    if timed_out_in_a_row == PROBE_TIMED_OUT_SENDS:
                        break
                if gap:
                    time.sleep(gap)
            time.sleep(wait)
        if not answered:
            if s.failure is not None:
                raise TransportError(f"CAN receive failed: {s.failure}")
            if error is not None:
                raise error
        return sorted(answered)

    def send_mit_many(self, commands: dict[int, tuple[float, float, float, float, float]]) -> dict[int, bool]:
        """One MIT frame per motor, all sent before any reply is awaited. Each goes through Motor.send_mit
        (every check applies); a refused or busy motor is skipped, the others are still sent. Errors are in
        last_mit_errors. Pair with wait_states() for the replies."""
        epochs = {node: motor.stop_count for node, motor in self._motors.items()}
        self.last_mit_errors = {}
        sent = {}
        for node, command in commands.items():
            try:
                pos, vel, kp, kd, tau = command
                motor = self._motor(node)
                motor.send_mit(
                    pos,
                    vel,
                    kp,
                    kd,
                    tau,
                    blocking=False,
                    stop=lambda m=motor: m.stop_count != epochs.get(m.node),
                )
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
    def nmt(self, command: int, node: int, *, confirm: bool = False, stop=None) -> None:
        """stop: asked right before the NMT frame, after the stops it sends first (SDO stops wait on their
        replies); True (or a raise) refuses the frame."""
        if not confirm:
            raise SafetyError("NMT commands need confirm=True (reset node restarts the drive)")
        if command not in (0x01, 0x02, 0x80, 0x81, 0x82):
            raise ConfigError(f"unknown NMT command 0x{command:02X}")
        if isinstance(node, bool) or not isinstance(node, int) or not 0 <= node <= 127:
            raise ConfigError(f"NMT node {node!r} outside 0..127")
        affected = [m for n, m in sorted(self._motors.items()) if node in (0, n)]
        epochs = {m.node: m.stop_count for m in affected}
        reset = command in (NmtCommand.RESET_NODE, NmtCommand.RESET_COMMUNICATION)
        with contextlib.ExitStack() as stack:
            for motor in affected:  # node order, so two callers never lock in opposite orders
                stack.enter_context(motor._op_lock)
            if command != NmtCommand.START:
                # Multi-Drive has no stop but the RPDO FREE, and RPDOs are not processed outside Operational
                # (mock; hardware UNKNOWN): stop first. A failed stop raises and no NMT is sent. Frames for
                # every motor first, then SDO stops, which can wait sdo_timeout each (as in close()). A command
                # set whose RPDO was written since prepare() has no FREE to send, as at close().
                for motor in affected:
                    for md in (motor._multidrive, motor._multidrive_lite):
                        if md is not None:
                            md._stop_on_close()
                for motor in affected:
                    if motor._cia402 is not None and motor._cia402.enabled:
                        motor._cia402.disable_voltage()  # SDO: not processed in Stopped (CiA 301)
                    motor._net_io_off()
            if stop is not None and stop():
                raise SafetyError(f"NMT 0x{command:02X} to node {node}: stopped before the frame; not sent")
            comm = command == NmtCommand.RESET_COMMUNICATION
            if comm:  # before the send: the boot-up may be handled before send() returns
                for motor in affected:
                    with motor._cond:
                        motor._comm_reset = True
            sent = False
            try:
                frame = Frame(NMT_ID, bytes([command, node]))
                if command == NmtCommand.START:
                    self._session.send(frame, group=epochs)
                else:
                    self._session.send(frame)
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

    def send_sync(self, *, confirm: bool = False, stop=None) -> None:
        """SYNC (080h): synchronous TPDOs answer and synchronous RPDOs take effect. Operator-only on hardware."""
        if not confirm:
            raise SafetyError("send_sync needs confirm=True")
        epochs = {n: m.stop_count for n, m in self._motors.items()}
        if stop is not None and stop():
            raise SafetyError("stopped before SYNC")
        self._session.send(Frame(SYNC_ID, b""), group=epochs)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._session.stop_control()  # no enable/MIT/gated download can slip in after the disables below
        motors = list(self._motors.values())
        try:
            # Single frames for every motor first; then SDO stops, which can wait sdo_timeout per motor.
            for motor in motors:
                if motor.enable_attempted and not motor.mit_capable:
                    self.close_errors[motor.node] = [_NO_FD.format(node=motor.node)]
                    log.warning(_NO_FD.format(node=motor.node))
                elif motor.enable_attempted:
                    try:
                        motor.disable()
                    except Exception as exc:  # cleanup must reach every motor
                        self.close_errors[motor.node] = [f"{type(exc).__name__}: {exc}"]
                        log.warning("disable of node %d failed during close: %s", motor.node, exc)
            for node, errs in self.run_stops(motors).items():
                self.close_errors.setdefault(node, []).extend(errs)
                for error in errs:
                    log.warning("stop action of node %d failed during close: %s", node, error)
        finally:
            self._session.close()

    def run_stops(self, motors: list[Motor]) -> dict[int, list[str]]:
        """Registered Multi-Drive / CiA 402 stops: single frames for every motor first, then SDO ones."""
        errors: dict[int, list[str]] = {}
        for motor in motors:
            if failed := motor.run_stop_actions(sdo=False):
                errors[motor.node] = failed
        for node, failed in self._session.run_sdo_stops(motors).items():
            if failed:
                errors.setdefault(node, []).extend(failed)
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
