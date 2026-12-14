"""CiA 402 drive profile over SDO (DEXMART CANopen v8 §17). Needs control mode 01-11 = 5 (CIA402_CAN).

Synchronous modes (CSP/CSV/CST) use the PDO engine directly: read the §16.3 mappings with Motor.read_pdo,
then Motor.send_rpdo and Controller.send_sync. Stops (disable voltage, quick stop, halt) use a direct SDO write
that no write gate blocks, the same idea as disable() for MIT.
"""

import logging
import sys
import threading
import time

from .errors import (
    AmbiguousDownloadError,
    ConfigError,
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SessionClosedError,
    StaleStateError,
    TorqueModeError,
    TransportError,
)
from .sdo import download_u16_request

log = logging.getLogger(__name__)

PROFILE_POSITION, PROFILE_VELOCITY, PROFILE_TORQUE, HOMING, CSP, CSV, CST = 1, 3, 4, 6, 8, 9, 10
# Basic Joint Control (v8 §17.12): torque = 6071h + 60B2h + Kp x (607Ah - 6064h) + Ks x (60FFh - 606Ch), with
# Kp/Ks in RAM 07-21/07-22. On the PJI106 (OMS2MD1V100b, bench 2026-11-12) it is the only mode in which 6071h
# produces torque (PT and CST leave 6074h at 0); 6071h is then 0.1 % of the rated torque (150 gave 1.46 Nm).
# Ks = 300 and 1000 made the velocity loop oscillate at +/-600 per mille of current with no torque asked.
BASIC_JOINT = -1
BASIC_JOINT_GAINS = ("07-21", "07-22")  # Kp, Ks: enable_operation() refuses unless both read 0
TORQUE_MODES = frozenset({BASIC_JOINT, PROFILE_TORQUE, CST})
CSP_STEP_S = 0.01  # set_position: one step of the velocity cap per 10 ms at most
MODES = {
    -1: "basic joint control",
    1: "profile position",
    3: "profile velocity",
    4: "profile torque",
    6: "homing",
    8: "CSP",
    9: "CSV",
    10: "CST",
}

# §17.1.4.1 command words (bits 0..3, 7)
SHUTDOWN, SWITCH_ON, ENABLE_OPERATION, DISABLE_VOLTAGE, QUICK_STOP, FAULT_RESET = (
    0x06,
    0x07,
    0x0F,
    0x00,
    0x02,
    0x80,
)
NEW_SET_POINT, CHANGE_IMMEDIATELY, RELATIVE, HALT = 1 << 4, 1 << 5, 1 << 6, 1 << 8
HOMING_START = 1 << 4

_STATES = (  # (mask, value, name), §17.1.4.2
    (0x4F, 0x00, "not_ready_to_switch_on"),
    (0x4F, 0x40, "switch_on_disabled"),
    (0x6F, 0x21, "ready_to_switch_on"),
    (0x6F, 0x23, "switched_on"),
    (0x6F, 0x27, "operation_enabled"),
    (0x6F, 0x07, "quick_stop_active"),
    (0x4F, 0x0F, "fault_reaction_active"),
    (0x4F, 0x08, "fault"),
)

# index -> (bytes, signed), from the §17 object tables. 6071h is listed as u16 in §17.9 and i16 in §17.10: i16.
OBJECTS = {
    0x6040: (2, False),
    0x6041: (2, False),
    0x6060: (1, True),
    0x6061: (1, True),
    0x6062: (4, True),
    0x6064: (4, True),
    0x606C: (4, True),
    0x6071: (2, True),
    0x6072: (2, False),
    0x6073: (2, False),  # max current, per mille: PJI106 reads 3000 (bench 2026-11-12)
    0x6074: (2, True),  # torque demand: the drive's own ramp output (§17.9.8)
    0x6075: (
        4,
        False,
    ),  # motor rated current, mA: the base of 6071h (§17); PJI106 reads 15000 (bench 2026-10-06)
    0x6076: (4, False),  # motor rated torque: PJI106 reads 1000, unit UNKNOWN (bench 2026-11-12)
    0x6077: (2, True),
    0x6078: (2, True),
    0x607A: (4, True),
    0x607C: (4, True),
    0x607F: (4, False),
    0x6080: (4, False),  # max motor speed: PJI106 reads 620000 (bench 2026-10-06)
    0x6081: (4, False),
    0x6083: (4, False),
    0x6084: (4, False),
    0x6085: (4, False),
    0x6087: (4, False),
    0x608F: (4, False),
    0x6091: (4, False),
    0x6092: (4, False),
    0x6096: (4, False),
    0x6097: (4, False),
    0x6098: (1, True),
    0x6099: (4, False),
    0x609A: (4, False),
    0x60B2: (2, True),  # torque offset, added to 6071h (§17.10.7, §17.12)
    # §17.10.7 velocity limits in the torque modes: PJI106 reads 60C8h = 60C9h = 0, 60CAh = 0, 60CCh = 0 while
    # disabled (bench 2026-11-12); whether they act in PT/CST is UNKNOWN
    0x60C8: (4, True),
    0x60C9: (4, True),
    0x60CA: (1, True),
    0x60CB: (4, True),
    0x60CC: (2, False),  # v8 §17.10.7 says Unsigned8; the PJI106 answers with 2 bytes (bench 2026-11-12)
    0x60E3: (1, True),  # supported homing methods: sub 0 count, subs 1.. method numbers (§17.6.6.2)
    0x60E0: (2, False),
    0x60E1: (2, False),
    0x60F4: (4, True),
    0x60FD: (4, False),
    0x60FF: (4, True),
}
_ZERO_TARGET = {
    PROFILE_VELOCITY: 0x60FF,
    PROFILE_TORQUE: 0x6071,
    9: 0x60FF,
    10: 0x6071,
}  # cleared before enable
FACTORS = ((0x608F, 1), (0x608F, 2), (0x6091, 1), (0x6091, 2), (0x6092, 1), (0x6092, 2), (0x6096, 1), (0x6096, 2),
           (0x6097, 1), (0x6097, 2))  # fmt: skip


def decode_state(statusword: int) -> str:
    for mask, value, name in _STATES:
        if statusword & mask == value:
            return name
    return "unknown"


def _spec(index: int) -> tuple[int, bool]:
    if index not in OBJECTS:
        raise ConfigError(f"object {index:04X}h is unknown to the SDK's CiA 402 table")
    return OBJECTS[index]


def to_raw(value: int, index: int) -> int:
    size, signed = _spec(index)
    bits = 8 * size
    low, high = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if signed else (0, (1 << bits) - 1)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ConfigError(f"{index:04X}h value {value!r} outside {low}..{high}")
    return value & ((1 << bits) - 1)


def _require_not_stopped(stop, node: int, what: str) -> None:
    if stop is not None and stop():
        raise SafetyError(f"node {node}: stopped before {what}; not written")


def from_raw(raw: int, index: int) -> int:
    size, signed = _spec(index)
    bits = 8 * size
    return raw - (1 << bits) if signed and raw & (1 << (bits - 1)) else raw


def homing_status(statusword: int) -> str:
    """§17.6.4: bits 13, 12, 10."""
    bits = ((statusword >> 13) & 1, (statusword >> 12) & 1, (statusword >> 10) & 1)
    return {
        (0, 0, 0): "in_progress",
        (0, 0, 1): "interrupted_or_not_started",
        (0, 1, 0): "attained_target_not_reached",
        (0, 1, 1): "attained",
        (1, 0, 0): "error_moving",
        (1, 0, 1): "error_stopped",
    }.get(bits, "reserved")


class Cia402:
    """Create through Motor.cia402(). Every call that can energize or move the motor needs confirm=True."""

    def __init__(self, motor):
        self._motor = motor
        self._lifted = False  # prepare() passed a 01-11 check only because the motor was unrestricted
        self.prepared = False
        self.enabled = False
        self._stopped = False
        self.max_velocity: int | None = None
        self.csp_target: int | None = None  # last 607Ah written in CSP (set_position steps from it)
        self._csp_time = 0.0
        self._enable_word = False  # the last controlword sent has bits 0..3 set (see _operating)
        self._last_stop: int | None = None
        self._stops = 0
        self._strong_stop = False  # quick stop / disable voltage sent: a halt word must not follow it
        # one stop frame at a time; only an OD-typed stop word (Motor.write_object) holds _op_lock here
        self._stop_lock = threading.Lock()
        motor._register_stop(self._stop_on_close)  # also covers a stop or switch_on() without prepare()

    # objects
    def read_object(self, index: int, sub: int = 0) -> int:
        size, _ = _spec(index)
        sdo = self._motor._sdo
        raw = {1: sdo.read_u8, 2: sdo.read_u16, 4: sdo.read_u32}[size](index, sub)
        return from_raw(raw, index)

    def _write(
        self, index: int, sub: int, value: int, what: str, *, motion: bool = False, stop=None,
        torque_epoch: int | None = None, generation: int | None = None,
    ) -> None:  # fmt: skip
        size, _ = _spec(index)
        raw = to_raw(value, index)
        m = self._motor
        with m._op_lock:
            if m._session.control_stopped:
                raise SessionClosedError("session is closing; SDO writes are refused")
            self._require_prepared()  # under _op_lock: an SDK 01-11 write or configure() cannot slip in
            if motion and self._stopped:
                raise SafetyError("a stop was sent: call enable_operation(confirm=True) to move again")
            _require_not_stopped(stop, m.node, what)
            m._require_control()  # again at the action: the file may have changed since prepare(); stops skip _write
            m._check_writable()
            if torque_epoch is not None and m._torque_epoch != torque_epoch:
                raise SafetyError(
                    f"node {m.node}: the torque limit (6072h) changed, or a stop or zero torque was sent, while "
                    f"{what} was checked; not sent"
                )
            if index == 0x6040 and raw & ENABLE_OPERATION == ENABLE_OPERATION:
                self._enable_word = True  # before the frame: the outcome may be unknown
            try:
                m._download(index, sub, raw, what, size=size, epoch=generation)
                if index == 0x6040:
                    self._sent_word(raw)
            finally:
                if motion:
                    self.resend_stop_after_racing_write()

    def resend_stop_after_racing_write(self) -> None:
        """A stop that landed during a write (stop buttons never take _op_lock) may precede it on the bus, and
        controlword 0x0F re-enables from quick stop and clears halt: send that stop again."""
        if self._stopped:
            self._resend_last_stop("write")

    @property
    def stopped(self) -> bool:
        """A stop was sent since the last enable (enable_operation(), or a controlword that can enable written
        with Motor.write_object): motion writes are refused until the next one."""
        return self._stopped

    def _resend_last_stop(self, what: str, *, since: int | None = None) -> bool:
        """Resend the last stop after a racing `what` (stops do not take _op_lock), so it cannot undo the stop.
        since: the _stops count before `what`, from a caller whose stop may have sent no word (another
        control's stop, a stop flag): disable voltage goes out then. Never raises: a failure is logged.
        Returns whether a stop word went out. The state is not read: 6041h may not show that write yet, and
        0x10F, 0x06 and 0x07 advance the state machine from a lower state. Shutdown goes out as disable
        voltage (both cut power), halt and disable operation as quick stop; neither ever energizes."""
        word = self._last_stop
        if since is not None and (word is None or self._stops == since):
            word = DISABLE_VOLTAGE
        if word is None:
            return False
        # the stop's own disable voltage may have been acknowledged and taken the mark off, while `what` may
        # have reached the drive after it: on again until this one is acknowledged, so the next stop retries
        self.enabled = True
        try:
            self._stop_word(DISABLE_VOLTAGE if word in (DISABLE_VOLTAGE, SHUTDOWN) else QUICK_STOP)
        except AmbiguousDownloadError:
            # This method reports dispatch, not acknowledgement. Keep enabled for close.
            return True
        except Exception as exc:
            log.warning("node %d: stop resend after a racing %s failed: %s", self._motor.node, what, exc)
            return False
        return True

    def _stop_word(self, word: int, *, unconfirmed_raises: bool = False) -> None:
        """Ungated controlword write for stops: works when writes are blocked or close() is running.

        If the SDO exchange fails (RX dead, no reply) the same expedited download goes out unacknowledged.
        """
        m = self._motor
        with m._session.stops_first(m.node), self._stop_lock:
            if word & HALT and self._strong_stop:
                # stops only escalate: 0x10F after quick stop would re-enable (transition 16)
                word = QUICK_STOP
            halt_word = bool(word & HALT)
            self._stopped = True
            m._new_torque_epoch()
            self._last_stop = word
            self._stops += 1
            m._count_stop()
            self._strong_stop = self._strong_stop or not halt_word
            if word & ENABLE_OPERATION == ENABLE_OPERATION:
                self._enable_word = True  # halt keeps operation enabled
            try:
                m._sdo.write_u16(0x6040, 0, word)
                self._sent_word(word)  # acknowledged; unacknowledged keeps the flag
                if word == DISABLE_VOLTAGE:
                    self.enabled = False  # acknowledged; unacknowledged keeps enabled so close() retries
            except AmbiguousDownloadError:
                # Already sent. Repeating a halt or a transition here can be unsafe.
                self.enabled = True
                raise
            except SdoAbortError:
                if (
                    unconfirmed_raises
                ):  # the drive answered: a second frame's reply would go to a later exchange
                    raise
                self.enabled = True
                m._session.sdo_send(m.node, download_u16_request(0x6040, 0, word))
            except Exception as exc:
                # with RX alive a resend's late ack could confirm the next stop word, so a typed stop resends
                # only on a transport failure (RX broken, or the word never went out)
                if not unconfirmed_raises or isinstance(exc, TransportError):
                    self.enabled = True
                    m._session.sdo_send(m.node, download_u16_request(0x6040, 0, word))
                if unconfirmed_raises:
                    raise

    # state
    def prepare(self) -> str:
        m = self._motor
        m._require_can("CiA 402")
        generation = m._mode_generation()  # before the gate: a file reload after it bumps the generation
        m._require_control()
        m._require_mode_applied()
        mode = m.read_raw("01-11", "ram")
        if mode != 5 and not m.unrestricted:
            raise SafetyError(f"node {m.node}: RAM 01-11 = {mode}; CiA 402 over CAN needs 5 (CIA402_CAN)")
        with m._cond:  # compare and set as one step against _invalidate_modes
            if m._mode_gen != generation:
                raise SafetyError(f"node {m.node}: 01-11 may have changed during prepare(); call it again")
            self._lifted, self.prepared = mode != 5 or m._mode_pending, True
        return self.state()

    @property
    def prepared(self) -> bool:
        """prepare() passed and no reset, boot-up, Configure or 01-11 write came since. One that passed a 01-11
        check only because the motor was unrestricted counts while the motor is. A lower level clears nothing:
        a run prepared within the rules still gets its set-points, the zero included."""
        return self._prepared and (not self._lifted or self._motor.unrestricted)

    @prepared.setter
    def prepared(self, value: bool) -> None:
        self._prepared = value

    def _require_prepared(self) -> None:
        if not self.prepared:
            raise SafetyError("call prepare() first")

    def statusword(self) -> int:
        return self.read_object(0x6041)

    def state(self) -> str:
        return decode_state(self.statusword())

    def _wait_state(self, wanted: str, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while (state := self.state()) != wanted:
            if time.monotonic() > deadline:
                raise StaleStateError(
                    f"CiA 402 state stayed {state!r}; expected {wanted!r} within {timeout}s"
                )
            time.sleep(0.01)

    def _control(self, word: int, what: str, *, generation: int, motion: bool = False, stop=None) -> None:
        self._write(0x6040, 0, word, what, generation=generation, motion=motion, stop=stop)

    def _stop_down(self, word: int) -> None:
        """Ungated stop word, but never from a lower state where it would advance the state machine
        (0x06 from switch_on_disabled, 0x07 from ready_to_switch_on). Unreadable state: disable voltage."""
        with self._motor._session.stops_first(self._motor.node):
            try:
                state = self.state()
            except Exception:
                self._stop_word(DISABLE_VOLTAGE)  # 0x06/0x07 could be transition 2 or 3 from a lower state
                return
            lower = {
                SHUTDOWN: (
                    "switch_on_disabled",
                    "not_ready_to_switch_on",
                    "ready_to_switch_on",
                    "quick_stop_active",
                ),
                SWITCH_ON: (
                    "switch_on_disabled",
                    "not_ready_to_switch_on",
                    "ready_to_switch_on",
                    "switched_on",
                    "quick_stop_active",  # 0x06/0x07 have no transition there; disable voltage is transition 12
                ),
            }
            if state in lower[word]:
                # 6041h may lag a write that just re-enabled the drive: disable voltage never advances
                self._stop_word(DISABLE_VOLTAGE)
            else:
                self._stop_word(word)

    def shutdown(self) -> None:
        """Stop-like (operation enabled -> ready to switch on): ungated, like disable_voltage()."""
        self._stop_down(SHUTDOWN)

    def switch_on(self, *, confirm: bool = False, stop=None) -> None:
        """Transition 3 switches the power stage on (§17.1.4.1). stop: as in enable_operation()."""
        generation = self._motor.stop_count
        if not confirm:
            raise SafetyError("switch_on energizes the power stage: pass confirm=True")
        self._require_prepared()
        _require_not_stopped(stop, self._motor.node, "controlword switch on")
        self.enabled = True  # set before the frame: close() must disable voltage
        try:
            self._control(SWITCH_ON, "controlword switch on", stop=stop, generation=generation)
        finally:
            self._resend_disable_voltage_if_stopped()

    def _resend_disable_voltage_if_stopped(self) -> None:
        if not self.enabled:
            self._stop_word(DISABLE_VOLTAGE)

    def disable_operation(self) -> None:
        """Stop-like (operation enabled -> switched on): ungated, like disable_voltage()."""
        self._stop_down(SWITCH_ON)

    def fault_reset(self, *, stop=None) -> None:
        """Rising edge on bit 7 (§17.1.4.1). Does not enable anything. stop: as in enable_operation()."""
        generation = self._motor.stop_count
        self._control(DISABLE_VOLTAGE, "controlword fault reset (low)", stop=stop, generation=generation)
        self._control(FAULT_RESET, "controlword fault reset (high)", stop=stop, generation=generation)

    def disable_voltage(self) -> None:
        self._stop_word(DISABLE_VOLTAGE)

    def quick_stop(self) -> None:
        self.enabled = True  # may be energized by someone else: close() must disable voltage
        self._stop_word(QUICK_STOP)

    def stop_from_object(self, raw: int) -> None:
        """Surface an unconfirmed stop. Only transport failures trigger a best-effort resend."""
        if raw not in (DISABLE_VOLTAGE, QUICK_STOP):
            raise SafetyError(f"node {self._motor.node}: {raw:#06x} is not a stop word; not written")
        self._mark_enabled()
        self._stop_word(raw, unconfirmed_raises=True)

    def halt(self) -> None:
        """Halt bit only while operating: 0x0F is "switch on + enable operation" (§17.1.4.1) and can
        energize a drive that is ready or switched on, so anywhere else (or when the state cannot be read)
        this sends quick stop instead. A halt word is never sent after a quick stop or disable voltage:
        quick stop goes out again."""
        self.enabled = True
        with self._motor._session.stops_first(self._motor.node):
            try:
                operating = self.state() == "operation_enabled"
            except Exception:
                operating = False
            if operating:
                self._stop_word(ENABLE_OPERATION | HALT)
            else:
                self._stop_word(QUICK_STOP)

    def enable_operation(
        self,
        *,
        confirm: bool = False,
        timeout: float = 1.0,
        allow_gains: bool = False,
        allow_torque: bool = True,
        stop=None,
    ) -> None:
        """Walk shutdown -> switch on -> enable operation, checking the statusword after each step.
        allow_gains: Basic Joint Control with Kp or Ks set (bench measurements only). allow_torque=False:
        refused in a torque mode (6060h or 6061h in TORQUE_MODES), for callers that run no torque or speed
        guard; checked again right before the enable word.
        A stop ends the walk (SafetyError, nothing more written): any stop this SDK issues for the motor from
        the start of this call on (Motor.stop_count, so also one that found nothing to stop), and `stop`, an
        optional callable that is True (or raises) once a stop ran that the SDK did not send itself. Both are
        asked when the walk begins and right before each write, there under _op_lock: `stop` may read through
        this SDK and must not wait for another thread. A walk ended half way leaves the drive where its last
        word put it, marked enabled: the stops and close() send disable voltage."""
        m = self._motor
        count = m.stop_count

        def stopped() -> bool:
            return (stop is not None and stop()) or m.stop_count != count

        if not confirm:
            raise SafetyError("enable_operation energizes the motor: pass confirm=True")
        self._require_prepared()
        modes = {self.read_object(0x6060), self.mode_display()}
        if not allow_torque:
            self._require_no_torque_mode(modes)
        if not allow_gains and BASIC_JOINT in modes:
            self._require_no_gains()
        if stopped() or not self._begin_enable_unless_stopped_since(count):
            raise SafetyError(f"node {m.node}: stopped before enable operation began; nothing written")
        state = self.state()
        if state in ("fault", "fault_reaction_active"):
            raise SafetyError(f"drive is in {state}; call fault_reset() first")
        _require_not_stopped(stop, self._motor.node, "the enable walk")
        self.enabled = True  # set before the first frame: the outcome may be unknown
        if state == "quick_stop_active":  # Shutdown is not legal here; Disable voltage is (transition 12)
            self._control(
                DISABLE_VOLTAGE, "controlword disable voltage", motion=True, stop=stopped, generation=count
            )
            self._wait_state("switch_on_disabled", timeout)
            state = "switch_on_disabled"
        if state in ("switch_on_disabled", "not_ready_to_switch_on"):
            self._control(SHUTDOWN, "controlword shutdown", motion=True, stop=stopped, generation=count)
            self._wait_state("ready_to_switch_on", timeout)
        if self.state() == "ready_to_switch_on":
            self._control(SWITCH_ON, "controlword switch on", motion=True, stop=stopped, generation=count)
            self._wait_state("switched_on", timeout)
        # _op_lock from the gain check to the enable word: a 07-21/07-22 write (Motor._write checks `enabled`
        # under the same lock) lands before the check or is refused, never in between
        with m._op_lock:
            mode = self.mode_display()
            if not allow_torque:
                self._require_no_torque_mode({self.read_object(0x6060), mode})

            def set_point(index: int, value: int, what: str) -> None:
                self._write(
                    index,
                    0,
                    value,
                    f"{what} before enable operation",
                    motion=True,
                    stop=stopped,
                    generation=count,
                )

            target = _ZERO_TARGET.get(mode)
            if target is not None:  # an old set-point must not act the moment operation is enabled
                set_point(target, 0, f"{target:04X}h = 0")
            elif mode == 8:  # CSP: an old 607Ah would be a step to it; hold the present position instead
                pos = self.position()
                set_point(0x607A, pos, "607Ah = 6064h")
                self.csp_target, self._csp_time = pos, time.monotonic()
            elif mode == BASIC_JOINT:  # every term of the torque sum starts at 0
                if not allow_gains:
                    self._require_no_gains()
                for index in (0x6071, 0x60B2, 0x60FF):
                    set_point(index, 0, f"{index:04X}h = 0")
                set_point(0x607A, self.position(), "607Ah = 6064h")
            self._control(
                ENABLE_OPERATION, "controlword enable operation", motion=True, stop=stopped, generation=count
            )
        self._wait_state("operation_enabled", timeout)

    def _begin_enable_unless_stopped_since(self, count: int) -> bool:
        with self._stop_lock:
            if self._motor.stop_count != count:
                return False
            self._stopped = False
            self._last_stop = None
            self._strong_stop = False
        self.csp_target = None
        return True

    @staticmethod
    def _require_no_torque_mode(modes: set[int]) -> None:
        if modes & TORQUE_MODES:
            raise TorqueModeError(
                "enable_operation in a torque mode needs allow_torque=True and a torque guard"
            )

    def _require_no_gains(self) -> None:
        for pid in () if self._motor.unrestricted else BASIC_JOINT_GAINS:
            gain = self._motor.read_raw(pid, "ram")
            if gain:
                raise SafetyError(
                    f"RAM {pid} = {gain}: Basic Joint Control is enabled only with Kp = Ks = 0 (a gain acts "
                    "on 607Ah/60FFh the moment operation is enabled; Ks >= 300 oscillated on the PJI106)"
                )

    def check_object_write(self, index: int, raw: int) -> None:
        """A CiA 402 command written as a plain object (Motor.write_object, under _op_lock) meets the rules of
        the page method that writes it: refused, never changed. Unlike those methods, a velocity or torque
        target of 0 needs no cap (the enable check asks for 0; a 607Ah of 0 is a position and meets the CSP
        step), and no prepare() or mode is required. The mode is 6060h and 6061h both, since 6061h may lag
        6060h. To an unrestricted motor only the caps apply, where one is set or readable."""
        if index == 0x6060:
            self._require_not_operating()
            return
        if index == 0x6040:
            if raw & ENABLE_OPERATION == ENABLE_OPERATION:
                self._check_enable_word(raw)
            return
        if index == 0x607A:
            if CSP in self._modes() and self._operating():
                self._check_csp_step(from_raw(raw, index))
            return
        value = from_raw(raw, index) if index in (0x60FF, 0x6071) else 0
        if not value:
            return
        if index == 0x60FF:
            self._check_velocity(value)
        else:
            self._check_torque(value)

    @staticmethod
    def enables(index: int, raw: int) -> bool:
        """A controlword with bits 0..3 set: the one command that can take the drive to operation enabled,
        also out of a quick stop or a halt."""
        return index == 0x6040 and raw & ENABLE_OPERATION == ENABLE_OPERATION

    def _mark_enabled(self) -> bool:
        """Before Motor.write_object sends a command: the stops send disable voltage from here on. Returns
        whether CiA 402 was marked on already. Under _stop_lock, where an acknowledged disable voltage takes
        the mark off: read and set are one step against it."""
        with self._stop_lock:
            was_on, self.enabled = self.enabled, True
        return was_on

    def object_written(self, index: int, raw: int) -> None:
        """After Motor.write_object sent `raw` to `index`: a CSP target is the base of the next step, a
        controlword the last one sent."""
        if index == 0x607A and self.csp_target is not None:
            self.csp_target, self._csp_time = from_raw(raw, index), time.monotonic()
        elif index == 0x6040:
            self._sent_word(raw)

    def _sent_word(self, word: int) -> None:
        self._enable_word = word & ENABLE_OPERATION == ENABLE_OPERATION

    def _operating(self) -> bool:
        """Operation enabled, or the last controlword this SDK sent can enable it: 6041h may lag that word."""
        return self._enable_word or self.state() == "operation_enabled"

    def _modes(self) -> set[int]:
        return {self.read_object(0x6060), self.mode_display()}

    def _check_enable_word(self, raw: int) -> None:
        """A word with bits 0..3 set can enable operation (0x0F; 0x1F and 0x10F too), so it is refused wherever
        enable_operation() would first set something: a target of _ZERO_TARGET, 607Ah = 6064h in CSP and Basic
        Joint, the Basic Joint torque terms and gains. With bit 4 it also starts a PP move (move_to() checks
        6081h first) or homing (the HMI's timeout and travel guard watch only the runs its window starts)."""
        modes, limited = self._modes(), not self._motor.unrestricted
        if BASIC_JOINT in modes:
            self._require_no_gains()
        zero = {_ZERO_TARGET[mode] for mode in modes if mode in _ZERO_TARGET}
        if BASIC_JOINT in modes:
            zero.update((0x6071, 0x60B2, 0x60FF))
        for target in sorted(zero) if limited else ():
            if value := self.read_object(target):
                raise SafetyError(
                    f"{target:04X}h = {value} acts the moment operation is enabled: write 0 first, or enable "
                    "from the CiA 402 page"
                )
        if modes & {CSP, BASIC_JOINT} and limited:
            target, position = self.read_object(0x607A), self.position()
            if target != position:
                raise SafetyError(
                    f"607Ah = {target} is not 6064h = {position}: enabling would step there; write 607Ah = "
                    f"{position} first, or enable from the CiA 402 page"
                )
        if raw & NEW_SET_POINT:
            if HOMING in modes and limited:
                raise SafetyError(
                    "homing starts from the CiA 402 page: its timeout and travel guard watch only its own runs"
                )
            if PROFILE_POSITION in modes:
                self._check_drive_velocity(0x6081)

    def zero_torque(self) -> None:
        """6071h = 0. Not a motion write: it goes out after a stop too (it cannot energize anything), because
        what Halt and Quick stop do to the 6071h term in Basic Joint Control is UNKNOWN."""
        m = self._motor
        m._new_torque_epoch()
        with m._op_lock, m._session.stops_first(m.node):
            self._stop_target(velocity=False)

    def zero_velocity(self) -> None:
        """Clear a PV/CSV target. Other modes need a controlword stop instead."""
        m = self._motor
        with m._op_lock, m._session.stops_first(m.node):
            self._stop_target(velocity=True)

    def _stop_target(self, *, velocity: bool) -> None:
        # Fixed zeroes only. Retain reset invalidation and close gating independently of level.
        m = self._motor
        if not self._prepared:
            raise SafetyError("call prepare() first")
        if velocity:
            if self._stopped:
                raise SafetyError("a stop was sent")
            if self.mode_display() not in (PROFILE_VELOCITY, CSV) or self.state() != "operation_enabled":
                raise SafetyError("velocity zero needs operation_enabled in PV or CSV")
            self.enabled = True
            try:
                m._download(0x60FF, 0, 0, "target velocity 0", size=4)
            finally:
                self.resend_stop_after_racing_write()
        else:
            m._download(0x6071, 0, 0, "target torque 0")

    def _stop_on_close(self) -> None:
        if self.enabled:
            self._stop_word(DISABLE_VOLTAGE)  # sets _stopped: a racing motion write gets it re-sent
            if self.enabled:
                raise SdoProtocolError("CiA 402 Disable Voltage not acknowledged")

    # modes and set-points
    def set_mode(self, mode: int, *, confirm: bool = False, stop=None) -> None:
        """stop: as in enable_operation(), asked after the statusword read."""
        generation = self._motor.stop_count
        if not confirm:
            raise SafetyError("set_mode changes how the drive moves: pass confirm=True")
        if mode not in MODES:
            raise ConfigError(f"mode {mode} not in {sorted(MODES)}")
        self._require_prepared()
        self._require_not_operating()
        self._write(0x6060, 0, mode, f"modes of operation = {mode}", stop=stop, generation=generation)

    def _require_not_operating(self) -> None:
        if self._motor.unrestricted:
            return
        if self.state() == "operation_enabled":
            raise SafetyError("a mode change while operation is enabled: disable operation first")
        if self._enable_word:
            raise SafetyError(
                "a mode change after a controlword that can enable operation (6041h may not show it yet): "
                "disable operation first"
            )

    def mode_display(self) -> int:
        return self.read_object(0x6061)

    def _require(self, modes: int | tuple[int, ...], confirm: bool) -> int:
        if not confirm:
            raise SafetyError("this set-point can move the motor: pass confirm=True")
        self._require_prepared()
        modes = (modes,) if isinstance(modes, int) else modes
        shown, free = self.mode_display(), self._motor.unrestricted
        if shown not in modes and not free:
            need = " or ".join(f"{m} ({MODES[m]})" for m in modes)
            raise SafetyError(f"mode display is {shown}; this needs mode {need}")
        if self.state() != "operation_enabled" and not free:
            raise SafetyError("drive is not in operation_enabled")
        self.enabled = True  # enabled elsewhere or not: close() must disable voltage
        return shown

    def set_velocity_limit(self, max_abs: int) -> None:
        """Cap for set_velocity and the 6081h profile velocity, in drive units (inc/s with the PJI106
        factor group, 20000 inc/rev; bench 2026-10-05). It replaces the drive's 607Fh as the cap, larger or
        smaller."""
        if isinstance(max_abs, bool) or not isinstance(max_abs, int) or max_abs <= 0:
            raise ConfigError(f"velocity limit must be a positive int, not {max_abs!r}")
        with self._motor._op_lock:  # a motion check and its download see one cap
            self.max_velocity = max_abs

    def _velocity_cap(self) -> tuple[int, str]:
        """607Fh (Max profile velocity) uses the unit of 6081h (v8 §17). Whether the drive itself holds 6081h
        or 60FFh to 607Fh is UNKNOWN (docs/ACCEPTANCE.md)."""
        if self.max_velocity is not None:
            return self.max_velocity, f"the limit {self.max_velocity}"
        try:
            limit = self.read_object(0x607F)
        except SdoAbortError:
            limit = 0
        if not limit and self._motor.unrestricted:
            return sys.maxsize, "no cap"
        if not limit:
            raise SafetyError(
                f"node {self._motor.node}: no velocity cap: 607Fh (Max profile velocity) is 0 or unreadable "
                "and set_velocity_limit() was not called"
            )
        return limit, f"the drive's 607Fh = {limit}"

    def _check_velocity(self, velocity: int) -> None:
        limit, name = self._velocity_cap()
        if isinstance(velocity, int) and not isinstance(velocity, bool) and abs(velocity) > limit:
            raise SafetyError(f"velocity {velocity} exceeds {name}")

    def _check_drive_velocity(self, index: int, sub: int = 0) -> None:
        limit, name = self._velocity_cap()
        value = self.read_object(index, sub)
        if value > limit:
            raise SafetyError(f"{index:04X}h:{sub:02X}h = {value} exceeds {name}")

    def torque_limit(self) -> int | None:
        """6071h cap: the drive's own 6072h (Max torque), read now, in every torque mode.
        None when the drive aborts the read or reads 0: no cap, so
        no torque. Whether the drive itself holds 6071h to 6072h, and whether both share one unit in Basic
        Joint Control (6071h is 0.1 % of rated torque there), is UNKNOWN (an operator step in docs/ACCEPTANCE.md)."""
        try:
            limit = self.read_object(0x6072)
        except SdoAbortError:
            return None
        return limit or None

    def set_profile(
        self, *, velocity=None, acceleration=None, deceleration=None, confirm: bool = False
    ) -> None:
        if not confirm:
            raise SafetyError("set_profile needs confirm=True")
        self._require_prepared()
        if velocity is not None:
            self._check_velocity(velocity)
        for index, value in ((0x6081, velocity), (0x6083, acceleration), (0x6084, deceleration)):
            if value is not None:
                self._write(index, 0, value, f"{index:04X}h = {value}")

    def set_homing_speeds(self, search: int, zero: int, *, confirm: bool = False) -> None:
        """6099h sub 1 (switch search, the faster one) and sub 2 (zero search), each within set_velocity_limit().
        Not motion by itself; start_homing() checks both again against the cap."""
        if not confirm:
            raise SafetyError("set_homing_speeds needs confirm=True")
        self._require_prepared()
        for sub, value in ((1, search), (2, zero)):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ConfigError(f"homing speed must be a positive int, not {value!r}")
            self._check_velocity(value)
        self._write(0x6099, 1, search, f"6099h:01h = {search}")
        self._write(0x6099, 2, zero, f"6099h:02h = {zero}")

    def move_to(
        self, position: int, *, relative: bool = False, immediate: bool = True, timeout: float = 1.0,
        confirm: bool = False,
    ) -> None:  # fmt: skip
        """PP: write 607Ah, raise bit 4 (new set-point), wait for set-point acknowledge (bit 12), clear bit 4."""
        generation = self._motor.stop_count
        base = ENABLE_OPERATION | (CHANGE_IMMEDIATELY if immediate else 0) | (RELATIVE if relative else 0)
        with self._motor._op_lock:
            self._require(PROFILE_POSITION, confirm)
            self._check_drive_velocity(0x6081)
            self._write(
                0x607A, 0, position, f"target position {position}", motion=True, generation=generation
            )
            self._write(0x6040, 0, base, "controlword PP base", motion=True, generation=generation)
            self._write(
                0x6040,
                0,
                base | NEW_SET_POINT,
                "controlword PP new set-point",
                motion=True,
                generation=generation,
            )
        deadline = time.monotonic() + timeout
        try:
            while not self.statusword() & (1 << 12):
                if time.monotonic() > deadline:
                    raise StaleStateError(f"no set-point acknowledge within {timeout}s")
                time.sleep(0.01)
        except BaseException:
            try:  # a failed clear must not hide the original error
                self._write(
                    0x6040, 0, base, "controlword PP clear new set-point", motion=True, generation=generation
                )
            except Exception:
                pass
            raise
        self._write(0x6040, 0, base, "controlword PP clear new set-point", motion=True, generation=generation)

    def target_reached(self) -> bool:
        return bool(self.statusword() & (1 << 10))

    def set_velocity(self, velocity: int, *, confirm: bool = False, stop=None) -> None:
        """stop: as in enable_operation(), asked after the mode and statusword reads."""
        generation = self._motor.stop_count
        with self._motor._op_lock:
            self._check_velocity(velocity)
            self._require((PROFILE_VELOCITY, CSV), confirm)
            self._write(
                0x60FF,
                0,
                velocity,
                f"target velocity {velocity}",
                motion=True,
                stop=stop,
                generation=generation,
            )

    def set_torque(self, torque: int, *, confirm: bool = False) -> None:
        """6071h in PT, CST (per mille of rated current, §17.9) or Basic Joint Control (0.1 % of rated torque,
        §17.12), capped at the drive's own 6072h (torque_limit)."""
        generation = self._motor.stop_count
        epoch = self._motor._torque_epoch
        self._require((PROFILE_TORQUE, CST, BASIC_JOINT), confirm)
        self._check_torque(torque)
        self._write(
            0x6071,
            0,
            torque,
            f"target torque {torque}",
            motion=True,
            torque_epoch=epoch,
            generation=generation,
        )

    def _check_torque(self, torque: int) -> None:
        limit = self.torque_limit()
        if limit is None and self._motor.unrestricted:
            return
        if limit is None:
            raise SafetyError(
                f"node {self._motor.node}: 6072h (Max torque) is 0 or unreadable: no torque cap"
            )
        if isinstance(torque, int) and not isinstance(torque, bool) and abs(torque) > limit:
            raise SafetyError(f"torque {torque} exceeds the drive's 6072h = {limit}")

    def set_position(self, position: int, *, confirm: bool = False, stop=None) -> None:
        """CSP 607Ah. The drive has no trajectory in CSP (§17.4.7), so each target may move at most
        the velocity cap x min(time since the last target, 10 ms) from the last one (6064h at
        enable_operation). Callers ramp in steps of about 10 ms. stop: as in set_velocity()."""
        generation = self._motor.stop_count
        with self._motor._op_lock:
            self._require(CSP, confirm)
            self._check_csp_step(position)
            self._write(
                0x607A,
                0,
                position,
                f"CSP target position {position}",
                motion=True,
                stop=stop,
                generation=generation,
            )
            self.csp_target, self._csp_time = position, time.monotonic()

    def _check_csp_step(self, position: int) -> None:
        limit, _ = self._velocity_cap()
        last = self.csp_target
        if last is None and self._motor.unrestricted:
            return
        if last is None:
            raise SafetyError("no CSP target yet: call enable_operation(confirm=True) in CSP first")
        allowed = limit * min(time.monotonic() - self._csp_time, CSP_STEP_S)
        if isinstance(position, bool) or not isinstance(position, int) or abs(position - last) > allowed:
            raise SafetyError(f"CSP target {position!r} is more than {allowed:.0f} inc from the last {last}")

    def start_homing(self, method: int | None = None, *, confirm: bool = False) -> None:
        generation = self._motor.stop_count
        with self._motor._op_lock:
            self._require(HOMING, confirm)
            self._check_drive_velocity(0x6099, 1)
            self._check_drive_velocity(0x6099, 2)
            if method is not None:
                self._write(0x6098, 0, method, f"homing method {method}", generation=generation)
            self._write(
                0x6040, 0, ENABLE_OPERATION, "controlword homing base", motion=True, generation=generation
            )
            self._write(
                0x6040,
                0,
                ENABLE_OPERATION | HOMING_START,
                "controlword homing start",
                motion=True,
                generation=generation,
            )

    def homing_methods(self) -> list[int]:
        """The methods the drive lists in 60E3h (§17.6.6.2). PJI106 and PJI78: 1-14, 17-30, 33, 34, 37."""
        return [self.read_object(0x60E3, i) for i in range(1, self.read_object(0x60E3, 0) + 1)]

    def homing_status(self) -> str:
        return homing_status(self.statusword())

    # actual values and factors
    def position(self) -> int:
        return self.read_object(0x6064)

    def velocity(self) -> int:
        return self.read_object(0x606C)

    def torque(self) -> int:
        return self.read_object(0x6077)

    def following_error(self) -> int:
        return self.read_object(0x60F4)

    def read_factors(self) -> dict[str, int]:
        return {f"{i:04X}h:{s:02X}h": self.read_object(i, s) for i, s in FACTORS}

    def write_factor(self, index: int, sub: int, value: int, *, confirm: bool = False) -> None:
        if (index, sub) not in FACTORS:
            raise ConfigError(f"{index:04X}h:{sub:02X}h is not a factor-group object")
        if not confirm:
            raise SafetyError("write_factor changes unit scaling: pass confirm=True")
        self._require_prepared()
        state = self.state()
        if self.enabled or state not in ("switch_on_disabled", "ready_to_switch_on", "switched_on"):
            raise SafetyError(
                f"write_factor changes the meaning of set-points; drive is {state}: disable voltage first"
            )
        self._write(index, sub, value, f"factor {index:04X}h:{sub:02X}h = {value}")
