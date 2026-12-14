"""Multi-Drive and Multi-Drive Lite commands (DEXMART CANopen v8 §15) sent over RPDO (§16.1).

Commands go out in one RPDO frame so CMD and data arrive together; when SDO writes to 3051h would take
effect is not documented. The drive answers on the TPDO with the same number when its transmission type
is FEh (§5.2.3). Stop commands (FREE, ISTOP, SVOFF, BRAKE) use a best-effort path that no write gate can
block, the same way disable() works for MIT. The motion commands take stop=, asked under the op lock right
before the frame: a true answer refuses the command.
"""

import contextlib

from .errors import ClosedBeforeSendError, ConfigError, SafetyError, SdoAbortError
from .frame import Frame
from .pdo import COMM_BASE, MapEntry, PdoMapping, default_cob_id

MULTI_DRIVE = {  # §15.1, Echo codes
    "ISTOP": 0,
    "FREE": 5,
    "SVON": 6,
    "SVOFF": 7,
    "ALM_RST": 8,
    "BRAKE": 9,
    "JG": 10,
    "IMR": 11,
    "CS": 14,
    "CMR": 15,
    "CMA": 16,
    "NET_IO": 20,
    "SO": 30,  # OMS1 only (§15.1)
    "NULL": 99,
}
NOECHO_OFFSET = 100
LITE = {
    "ISTOP": 0,
    "JG": 1,
    "FREE": 5,
    "SVON": 6,
    "SVOFF": 7,
    "ALM_RST": 8,
    "BRAKE": 9,
    "NET_IO": 0x14,
    "NULL": 0x63,
}
STOPS = frozenset({"ISTOP", "FREE", "SVOFF", "BRAKE"})
MOTION = frozenset({"SVON", "JG", "IMR", "CS", "CMR", "CMA", "NET_IO", "SO"})


def starts_motion(name: str) -> bool:
    """The command may set the drive running: MOTION, and ALM_RST (whether the drive resumes after it is
    UNKNOWN). Such a command sets motion_sent and is gated like motion."""
    return name in MOTION or name == "ALM_RST"


MULTI_DRIVE_MAPPING = PdoMapping((MapEntry(0x3051, 1, 8), MapEntry(0x3051, 2, 16), MapEntry(0x3051, 3, 16)))
LITE_MAPPING = PdoMapping((MapEntry(0x305B, 1, 8), MapEntry(0x305B, 2, 16)))
DUTY_MODE = 1  # 01-11 = 1 (Duty, §16): Lite JG DATA is PWM duty in 0.1 % (§15.2)
SIGNED = frozenset({(0x3051, 1), (0x3051, 2), (0x3051, 3), (0x305B, 1), (0x305B, 2)})  # signed16 (§14.2)


def code(name: str, echo: bool = True, lite: bool = False) -> int:
    table = LITE if lite else MULTI_DRIVE
    if name not in table:
        raise ConfigError(f"{name} is not a Multi-Drive{' Lite' if lite else ''} command")
    if echo:
        return table[name]
    if lite:
        raise ConfigError("Multi-Drive Lite has no NoEcho codes (§15.2)")
    value = table[name] + NOECHO_OFFSET
    if (
        value > 0x7F
    ):  # CMD is mapped as 8 bits of a signed16 object: whether the drive sees 130/199 is UNKNOWN
        raise ConfigError(f"NoEcho {name} ({value}) does not fit the 8-bit signed CMD mapping; use echo=True")
    return value


def _int16(value: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not -0x8000 <= value <= 0x7FFF:
        raise ConfigError(f"{what} {value!r} does not fit 16 bits")
    return value


def split32(value: int) -> tuple[int, int]:
    """Signed 32-bit position as (upper, lower) signed 16-bit words, the DATA1/DATA2 order of §15.1."""
    if isinstance(value, bool) or not isinstance(value, int) or not -(1 << 31) <= value < 1 << 31:
        raise ConfigError(f"position {value!r} is not a signed 32-bit value")
    raw = value & 0xFFFFFFFF
    hi, lo = raw >> 16, raw & 0xFFFF
    return (hi - 0x10000 if hi & 0x8000 else hi), (lo - 0x10000 if lo & 0x8000 else lo)


@contextlib.contextmanager
def rpdo_object_download(motor, index: int):
    """Around every SDO download of a motor. Any download to the communication or mapping object of the RPDO
    prepare() found the command set on takes that RPDO from it, at every access level and whatever the value:
    its stops pack FREE for 3051h / 305Bh, and guessing which writes keep that true sent a stale FREE (Codex
    8798c91). Until prepare() finds the set again it has no stop of its own: _stop_on_close() sends nothing.
    Only a download the drive aborts, or one refused before it was sent, changed nothing."""
    aborted = False
    try:
        yield
    except (SdoAbortError, ClosedBeforeSendError):
        aborted = True
        raise
    finally:
        if not aborted and COMM_BASE["rpdo"] <= index < COMM_BASE["tpdo"]:
            for md in (motor._multidrive, motor._multidrive_lite):
                if md is not None and md.rpdo == (index & 0x1FF) + 1:
                    md.rpdo, md.prepared = None, False


class MultiDrive:
    """Create through Motor.multidrive() or Motor.multidrive_lite(). Call prepare() first."""

    def __init__(self, motor, *, lite: bool = False):
        self._motor = motor
        self.lite = lite
        # kept for stops even after prepared is cleared; None again after a write to that RPDO's objects
        self.rpdo: int | None = None
        self._lifted = False  # prepare() passed a 01-11 check only because the motor was unrestricted
        self.prepared = False  # cleared by a reset, boot-up or 01-11 write: motion needs prepare() again
        self.motion_sent = False
        self._pending_run: object | None = None
        self._stops = 0  # bumped by every stop: a motion command racing one re-sends it (see _send)
        self._last_stop: str | None = None
        self.max_jog: int | None = None  # |JG DATA| cap set by the caller; None refuses jog
        self.mode: int | None = None  # 01-11 read by prepare()
        self._mapping = LITE_MAPPING if lite else MULTI_DRIVE_MAPPING

    @property
    def running(self) -> bool:
        """A run still needs a successful stop submission, even after a remap."""
        with self._motor._cond:
            return self._pending_run is not None

    def _arm_stop(self) -> None:
        with self._motor._cond:
            self.motion_sent = True
            self._pending_run = object()

    def prepare(self) -> int:
        """Check firmware and control mode, find the RPDO that carries this command set. Returns its number."""
        m = self._motor
        m._require_can("Multi-Drive over RPDO")
        generation = m._mode_generation()  # before the gate: a file reload after it bumps the generation
        m._require_control()
        m._require_mode_applied()
        mode = m.read_raw("01-11", "ram")
        if mode not in (0, 1, 2) and not m.unrestricted:
            raise SafetyError(
                f"node {m.node}: RAM 01-11 = {mode}; Multi-Drive PDO mapping needs 0, 1 or 2 (§16)"
            )
        for n in range(1, 5):
            config = m.read_pdo("rpdo", n)
            if config.mapping == self._mapping:
                cob = default_cob_id("rpdo", n, m.node)
                if not config.valid or config.cob_id is None or config.cob_id & 0x1FFFFFFF != cob:
                    raise SafetyError(
                        f"node {m.node}: RPDO{n} COB-ID {config.cob_id!r} is disabled or not the default "
                        f"{cob:03X}h; the SDK sends commands and stops to {cob:03X}h"
                    )
                m.read_pdo("tpdo", n)  # the echo arrives on the TPDO with the same number (§5.2.3)
                self.rpdo = n
                with m._cond:  # compare and set as one step against _invalidate_modes
                    if m._mode_gen != generation:
                        raise SafetyError(
                            f"node {m.node}: 01-11 may have changed during prepare(); call it again"
                        )
                    self.mode = mode
                    self._lifted, self.prepared = mode not in (0, 1, 2) or m._mode_pending, True
                m._register_stop(self._stop_or_report)
                return n
        name = "Multi-Drive Lite" if self.lite else "Multi-Drive"
        # the mapping is built at power-on from EEP 01-11 (v8 §9.2.2, §16); Configure does not rebuild it (bench
        # 2026-11-12: EEP 01-11 = 5, RAM 2 + Configure left the CiA 402 CAN mapping in place)
        raise SafetyError(
            f"node {m.node}: no RPDO carries the {name} mapping of §16.1. The drive builds its PDO mapping at "
            "power-on from EEP 01-11: write EEP 01-11 = 0, 1 or 2, then reset or power-cycle the drive"
        )

    def _values(self, name: str, echo: bool, data1: int, data2: int) -> list[int]:
        cmd = code(name, echo, self.lite)
        return (
            [cmd, _int16(data2, "data")]
            if self.lite
            else [cmd, _int16(data1, "data1"), _int16(data2, "data2")]
        )

    @property
    def prepared(self) -> bool:
        """As Cia402.prepared: one the flag let through counts while the flag holds; a lower level clears none."""
        return self._prepared and (not self._lifted or self._motor.unrestricted)

    @prepared.setter
    def prepared(self, value: bool) -> None:
        self._prepared = value

    def _require_prepared(self) -> int:
        if self.rpdo is None or not self.prepared:
            raise SafetyError("call prepare() first")
        return self.rpdo

    def _send(
        self,
        name: str,
        data1: int = 0,
        data2: int = 0,
        *,
        stops: int,
        epoch: int | None,
        echo: bool = True,
        stop=None,
    ) -> None:
        values = self._values(name, echo, data1, data2)
        with self._motor._op_lock:  # an SDK 01-11 write or configure() cannot slip in before the send
            n = self._require_prepared()
            motion = starts_motion(name)
            if motion and self._stops != stops:
                raise SafetyError(f"a stop was sent while {name} waited to be sent: it was not sent")
            if stop is not None and stop():
                raise SafetyError(f"node {self._motor.node}: stopped before {name}; not sent")
            if motion:
                self._motor._require_control()  # again at the action: the file may have changed since prepare()
            if motion:
                self._arm_stop()
            try:
                self._motor._send_rpdo(
                    n,
                    values,
                    confirm=True,
                    expect_mapping=self._mapping,
                    signed=SIGNED,
                    multidrive=True,
                    epoch=epoch,
                )
            finally:
                changed = self._stops != stops  # before _last_stop: _stop() sets the name first
                last = self._last_stop
                if motion and changed and last is not None:
                    self._arm_stop()  # the racing stop could have cleared it before send
                    self._stop(last)  # a stop (not under _op_lock) landed before this command went out

    def _stop(self, name: str, echo: bool = True) -> None:
        """Stop commands bypass confirm and write gates: they must work when everything else is refused,
        also after prepared was cleared (the RPDO number found by prepare() is kept)."""
        self._motor._count_stop()
        n = self.rpdo
        if n is None:
            raise SafetyError("call prepare() first: no RPDO is known for this command set")
        data = self._mapping.pack(self._values(name, echo, 0, 0), SIGNED)
        m = self._motor
        with m._cond:
            self._last_stop, self._stops = name, self._stops + 1
            pending = self._pending_run
        m._session.send_stop(m.node, Frame(default_cob_id("rpdo", n, m.node), data))
        with m._cond:
            if self._pending_run is pending:
                self._pending_run = None

    def _stop_on_close(self) -> None:
        if self.motion_sent and self.rpdo is not None:
            self._stop("FREE")

    def _stop_or_report(self) -> None:
        """The registered stop (run_stop_actions, so Esc and close): FREE, or an error when a run has no FREE to
        send because its RPDO was written (rpdo_object_download). NMT keeps calling _stop_on_close."""
        self._stop_on_close()
        if self.running and self.rpdo is None:
            raise SafetyError(
                f"node {self._motor.node}: Multi-Drive FREE not sent, its RPDO was written after the run"
            )

    def _refuse_rpdo_write(self) -> None:
        """Before Motor.write_object changes an object of this RPDO: only an unrestricted motor sends it, as
        asked and with no FREE before it."""
        m = self._motor
        if not m.unrestricted:
            raise SafetyError(
                f"node {m.node}: RPDO{self.rpdo} carries the Multi-Drive commands and their FREE stop; not changed"
            )

    @staticmethod
    def _need(confirm: bool, name: str) -> None:
        if not confirm:
            raise SafetyError(f"{name} can move the motor: pass confirm=True")

    # commands that do not start motion
    def null(self, *, echo: bool = True) -> None:
        epoch = self._motor.stop_count
        self._send("NULL", stops=self._stops, epoch=epoch, echo=echo)

    def alarm_reset(self, *, confirm: bool = False, echo: bool = True, stop=None) -> None:
        """Whether the drive resumes motion after ALM-RST is UNKNOWN, so it needs confirm=True."""
        epoch = self._motor.stop_count
        self._need(confirm, "ALM-RST")
        self._send("ALM_RST", stops=self._stops, epoch=epoch, echo=echo, stop=stop)

    def free(self, *, echo: bool = True) -> None:
        self._stop("FREE", echo)

    def istop(self, *, echo: bool = True) -> None:
        self._stop("ISTOP", echo)

    def svoff(self, *, echo: bool = True) -> None:
        self._stop("SVOFF", echo)

    def brake(self, *, echo: bool = True) -> None:
        self._stop("BRAKE", echo)

    # commands that can start motion or move the position reference
    def svon(self, *, confirm: bool = False, echo: bool = True, stop=None) -> None:
        epoch = self._motor.stop_count
        self._need(confirm, "SVON")
        self._send("SVON", stops=self._stops, epoch=epoch, echo=echo, stop=stop)

    def set_speed_limit(self, rpm: int) -> None:
        """Cap for |JG DATA| in its own unit (r/min; Lite in Duty mode 0.1 %). No default: jog refuses until set."""
        if isinstance(rpm, bool) or not isinstance(rpm, int) or rpm <= 0:
            raise ConfigError(f"speed limit must be a positive int, not {rpm!r}")
        self.max_jog = rpm

    def jog(self, rpm: int, *, confirm: bool = False, echo: bool = True, stop=None) -> None:
        """JG: speed in r/min (Lite in Duty mode: 0.1 %). Positive = CW, 0 = stop (§15)."""
        epoch = self._motor.stop_count
        self._need(confirm, "JG")
        _int16(rpm, "data")
        if self.max_jog is None:
            raise SafetyError("call set_speed_limit() first: the SDK has no default jog speed cap")
        if self.lite and self.mode == 0 and 0 < abs(rpm) < 60:
            rpm_eff = 60  # Lite speed mode runs at least 60 r/min for any non-zero DATA (§15.2)
        else:
            rpm_eff = abs(rpm)
        if rpm_eff > self.max_jog:
            raise SafetyError(f"jog {rpm} ({rpm_eff} r/min effective) exceeds the limit {self.max_jog}")
        if self.lite and self.mode == DUTY_MODE and abs(rpm) > 1000:
            raise SafetyError(f"jog {rpm} exceeds 100.0 % duty (0.1 % units, §15.2)")
        self._send("JG", 0, rpm, stops=self._stops, epoch=epoch if rpm else None, echo=echo, stop=stop)

    def net_io(
        self, bits: int, *, confirm: bool = False, echo: bool = True, stop=None, writer: object | None = None
    ) -> None:
        """NET_IO: set the Net IO X word. stop, writer: as Motor.write_net_io, checked under the Net IO lock; stop
        must only read state, never block, send, or run the stops (Controller.run_stops). 0 is refused where it
        might not switch every input off, as Motor.clear_net_io."""
        epoch = self._motor.stop_count
        self._need(confirm, "NET-IO")
        if isinstance(bits, bool) or not isinstance(bits, int) or not 0 <= bits <= 0xFFFF:
            raise ConfigError(f"net io bits {bits!r} do not fit 16 bits")
        m, stops = self._motor, self._stops
        with m._op_lock:
            self._require_prepared()
            m._check_writable()
            m._require_control()
            logic = m._net_io_logic() if not bits and m.net_io_logic_row else None
            if not bits and (refusal := m.net_io_stop_refusal(logic)):
                raise SafetyError(f"{refusal}; X = 0 not written")
            with m._net_io_x(bits, stop, logic, writer):
                data2 = bits - 0x10000 if bits & 0x8000 else bits  # DATA2 is signed16
                self._send("NET_IO", 0, data2, stops=stops, epoch=epoch if bits else None, echo=echo)

    def _position(self, name: str, value: int, confirm: bool, echo: bool, stop) -> None:
        epoch = self._motor.stop_count
        if self.lite:
            raise ConfigError(f"{name} is not a Multi-Drive Lite command (§15.2)")
        self._need(confirm, name)
        self._send(name, *split32(value), stops=self._stops, epoch=epoch, echo=echo, stop=stop)

    def move_absolute(self, position: int, *, confirm: bool = False, echo: bool = True, stop=None) -> None:
        self._position("CMA", position, confirm, echo, stop)

    def move_relative(self, distance: int, *, confirm: bool = False, echo: bool = True, stop=None) -> None:
        self._position("CMR", distance, confirm, echo, stop)

    def interrupt_move(self, distance: int, *, confirm: bool = False, echo: bool = True, stop=None) -> None:
        self._position("IMR", distance, confirm, echo, stop)

    def set_position(self, position: int, *, confirm: bool = False, echo: bool = True, stop=None) -> None:
        self._position("CS", position, confirm, echo, stop)

    def set_origin(self, position: int, *, confirm: bool = False, echo: bool = True, stop=None) -> None:
        """SO: like CS but kept across power cycles; OMS1 only (§15.1)."""
        self._position("SO", position, confirm, echo, stop)

    def wait_echo(self, timeout: float, after_seq: int = 0):
        """Next TPDO echo. It carries the drive state from before the command was processed (bench
        2026-10-05, ACCEPTANCE round 3): a command's effect shows in the echo of the following command."""
        if self.rpdo is None:
            raise SafetyError("call prepare() first")
        return self._motor.wait_tpdo(self.rpdo, timeout, after_seq)
