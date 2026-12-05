"""One drive on the bus: identity, parameters, MIT control. All SDK safety rules live here."""

import collections
import contextlib
import functools
import logging
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum

from . import mit
from . import monitor as _monitor
from . import nmt as _nmt
from . import pdo as _pdo
from .catalog import Entry, build_catalog
from .driverlist import DriverFile, driver_file_for, firmware_matches, load_driver_file, modbus_to_sdo
from .eds import OdEntry
from .errors import (
    BusyError,
    ClosedBeforeSendError,
    ConfigError,
    DexmartError,
    MotorFaultError,
    PageChangedError,
    ReadbackError,
    ReadbackMismatchError,
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SdoTimeoutError,
    SessionClosedError,
    StaleStateError,
    StopNotSentError,
)
from .frame import Frame
from .models import ModelSpec, model_for_device
from .params import (
    EEP_BASE,
    LIMIT_TABLES,
    MAX_BASE,
    MIN_BASE,
    RAM_BASE,
    READ_TARGETS,
    WRITE_TARGETS,
    ParamId,
    ParamSpec,
    parameter_at,
)
from .sdo import SdoClient
from .snapshot import Snapshot

log = logging.getLogger(__name__)

LIMIT_PARAMS = ("07-23", "07-24", "07-25")
WATCHDOG_DEFAULT = 0.1  # s without send_mit after enable before the SDK sends FD (user decision 2026-10-05)
NODE_ID_PARAM = "09-19"  # RS485/CAN node id
# 07-21 / 07-22 (Basic Joint Control Kp / Ks, v8 §17.12) in EEP and RAM
_JOINT_GAIN_OBJECTS = frozenset((index, sub) for index in (0x3007, 0x3043) for sub in (21, 22))
MAINTENANCE_INDEX = 0x300A  # CANopen v8 §14.3, write-only, sub 00h
WARNING_HISTORY_SUBS = range(1, 33)
UNKNOWN = "UNKNOWN"  # identity string the drive did not give (SDO abort or protocol error); Motor.identity
ALARM_RESET, CLEAR_ALARM_HISTORY, CLEAR_COM_ERROR_HISTORY, CONFIGURE = 0x0000, 0x0022, 0x0026, 0x0027
# A_HMI (UART) command codes 32, 33 and 37. CANopen v8 §14.3 lists only the four above, whose values equal
# the A_HMI codes 0, 34, 38 and 39; that these three work on 300Ah is inferred from that, UNKNOWN on hardware.
PARAMETER_RESET, IO_FUNCTION_RESET, CLEAR_WARNING_HISTORY = 0x0020, 0x0021, 0x0025
# A_HMI master level: Modbus 100-123 (COM_MASTER_LV_INDEX, MASTER_LEVEL_PASSWROD). Not in CANopen v8.
# Bench 2026-11-12 (node 6, OMS2MD1V100b, SDO reads only): 3064h sub 7Bh answers 06010001 (write only),
# sub 00h and 7Ch answer 06020000 (no such object).
ACCESS_LEVEL_INDEX, ACCESS_LEVEL_SUB = 0x3064, 0x7B
NET_IO_X, NET_IO_Y = 0x3014, 0x301E  # VAR objects, sub 00h
ENGINEER_LEVEL = 3  # A_HMI: .mdi2 Lv 1 rows need master level 3 (password)
# controlword, mode, targets, offsets (§17)
_CIA402_COMMANDS = frozenset({0x6040, 0x6060, 0x60FF, 0x6071, 0x607A, 0x60B0, 0x60B1, 0x60B2})
_UNSET = object()


class _Stopped(SafetyError):
    pass


# SafetyError and ConfigError mean nothing was sent (errors.py); an SDO abort means the drive refused it
_NOT_SENT = (SafetyError, ConfigError, ClosedBeforeSendError, SdoAbortError)


def write_refusal(entry: Entry, access_level: int) -> str | None:
    """Why a parameter row is not written at this access level, or None. A row the file marks reserved and
    gives no name (its meaning is UNKNOWN) and an engineer-level row (.mdi2 Lv 1) both need access level 3,
    as A_HMI writes every PA at a master level above 0."""
    if entry.unnamed and access_level < ENGINEER_LEVEL:
        return f"{entry.id} is reserved in the parameter file; it needs access level {ENGINEER_LEVEL}"
    if entry.lv == "1" and access_level < ENGINEER_LEVEL:
        return f"{entry.id} is an engineer-level parameter; it needs access level {ENGINEER_LEVEL}"
    return None


def _is_net_io_input_row(param: ParamId) -> bool:
    return param.group == 9 and param.item <= 16


def _monitor_signed(driver: DriverFile):
    """(index, sub) of signed monitor registers, from the .ddi2 file."""
    for item in (i for items in driver.monitor.values() for i in items):
        if item.signed:
            yield modbus_to_sdo(item.modbus)


@dataclass(frozen=True)
class Identity:
    device_name: str  # 1008h
    hardware_version: str  # 1009h
    firmware_version: str  # 100Ah


@dataclass(frozen=True)
class MotorState:
    """Last decoded MIT feedback. `received_at` is time.monotonic(). Stale data does not mean stopped."""

    pos: float
    vel: float
    tau: float
    error_code: int
    error_name: str
    mos_temp_raw: int
    motor_temp_raw: int
    received_at: float
    seq: int

    @property
    def age(self) -> float:
        return time.monotonic() - self.received_at


@dataclass(frozen=True)
class WriteResult:
    id: str
    status: str  # "written" | "unchanged" | "failed" | "not_run"
    raw: int
    error: str = ""


_MULTI_DRIVE_OBJECTS = (0x3051, 0x305B, 0x3052, 0x305C)  # M1 and M2 Multi-Drive / -Lite (CANopen v8 §15)
# Never written by RPDO (CANopen v8 §8.2): EEP 3001h..3009h, maintenance 300Ah, Default 300Bh..3013h, Max 3015h..301Dh,
# Min 301Fh..3027h (the drive's own range, which _check_drive_range trusts), RAM 303Dh..3045h. 3014h/301Eh are Net IO.
_PARAMETER_OBJECTS = frozenset(
    (
        *range(EEP_BASE + 1, MAX_BASE),
        *range(MAX_BASE + 1, MIN_BASE),
        *range(MIN_BASE + 1, MIN_BASE + 10),
        *range(RAM_BASE + 1, RAM_BASE + 10),
    )
)


class ObjectPath(Enum):
    """How write_object() writes an object: the path that already owns its rules, and so its stop."""

    PARAMETER = "parameter"
    MAINTENANCE = "maintenance"
    NET_IO = "net_io"
    PDO = "pdo"
    CIA402 = "cia402"
    PLAIN = "plain"

    @property
    def moves(self) -> bool:
        """The write can start motion or energize the drive (the HMI warns more strongly). An alarm reset
        (300Ah) may resume a run."""
        return self in (ObjectPath.MAINTENANCE, ObjectPath.NET_IO, ObjectPath.CIA402)


@dataclass(frozen=True)
class ObjectRefusal:
    """No path of write_object() covers the object."""

    reason: str


_PARAMETER_TABLES = frozenset((*range(EEP_BASE + 1, EEP_BASE + 10), *range(RAM_BASE + 1, RAM_BASE + 10)))
# CiA 402 objects of the second axis (+800h, I04VDU1 V0503): the close stop writes disable voltage to 6040h only
_SECOND_AXIS_COMMANDS = frozenset(index + 0x800 for index in _CIA402_COMMANDS)
_PDO_OBJECTS = range(_pdo.COMM_BASE["rpdo"], _pdo.MAP_BASE["tpdo"] + 0x200)  # 1400h..1BFFh (v8 §8.1.2)
_OBJECT_ROUTES: tuple[tuple[frozenset[int] | range, ObjectPath | ObjectRefusal], ...] = (
    (frozenset({MAINTENANCE_INDEX}), ObjectPath.MAINTENANCE),
    (frozenset({NET_IO_X}), ObjectPath.NET_IO),
    (_PARAMETER_TABLES, ObjectPath.PARAMETER),
    (_PARAMETER_OBJECTS, ObjectRefusal("a Default, Max or Min table: the drive's own reference")),
    (_PDO_OBJECTS, ObjectPath.PDO),
    (_CIA402_COMMANDS, ObjectPath.CIA402),
    (_SECOND_AXIS_COMMANDS, ObjectRefusal("a second-axis CiA 402 command: no stop covers that axis")),
    (
        frozenset(_MULTI_DRIVE_OBJECTS),
        ObjectRefusal("a Multi-Drive command written by SDO: no stop covers it (FREE goes by RPDO)"),
    ),
)


def object_route(index: int) -> ObjectPath | ObjectRefusal:
    return next((route for indexes, route in _OBJECT_ROUTES if index in indexes), ObjectPath.PLAIN)


# the frames the SDK's own stops send: X = 0, disable voltage, quick stop. Shutdown, switch on and halt are not
# here: 0x06 advances from switch on disabled, 0x07 energizes from ready to switch on, 0x10F enables operation.
_STOP_WRITES = frozenset({(NET_IO_X, 0), (0x6040, 0x00), (0x6040, 0x02)})


def object_is_stop(index: int, raw: int) -> bool:
    """The write is itself a stop: no overlapping stop refuses it."""
    return (index, raw) in _STOP_WRITES


def _send_rpdo_allowed(mapping, values) -> bool:
    """True when the mapping carries no Multi-Drive object, or carries only its CMD set to NULL (no action,
    asks for the echo, §15.1). Anything else must go through MultiDrive and its limits and stops."""
    entries = [(e.index, e.sub) for e in mapping.entries]
    if not any(index in _MULTI_DRIVE_OBJECTS for index, _ in entries):
        return True
    null = {
        (0x3051, 1): (99,),
        (0x305B, 1): (0x63,),
        (0x3052, 1): (99,),
        (0x305C, 1): (0x63,),
    }  # NoEcho NULL (199) does not fit the 8-bit CMD
    md = [(key, value) for key, value in zip(entries, values, strict=False) if key[0] in _MULTI_DRIVE_OBJECTS]
    commands = [(key, value) for key, value in md if key in null]
    return (
        bool(commands)
        and all(value in null[key] for key, value in commands)
        and all(key in null or value == 0 for key, value in md)
    )


class Motor:
    """Create through Controller.add_motor(). Each call sends at most one control frame; nothing repeats."""

    def __init__(
        self,
        session,
        node: int,
        model: ModelSpec,
        params: dict[str, ParamSpec],
        *,
        watchdog: float | None = WATCHDOG_DEFAULT,
    ):
        if isinstance(node, bool) or not isinstance(node, int) or not 1 <= node <= 127:
            raise ConfigError(f"node {node!r} is outside the CANopen range 1-127")
        self.node = node
        self.model = model
        self.enable_attempted = False
        self._name_warned = False  # the unlisted device name warning is logged once
        self._session = session
        self._params = params
        self._sdo = SdoClient(session.sdo_exchange, node, session.node_lock(node), send=session.sdo_send)
        # Every gated download (_download) goes through this client: refused atomically once close() starts.
        self._sdo_gated = SdoClient(
            functools.partial(session.sdo_exchange, gated=True),
            node,
            session.node_lock(node),
            send=session.sdo_send,
        )
        self._identity: Identity | None = None
        self.driver_error = ""  # why the DRIVERLIST lookup failed (duplicate or broken file), else ""
        self.identity_errors: dict[str, str] = {}  # "1008h" etc. -> reason, for each string read as UNKNOWN
        self._driver = _UNSET  # DriverFile | None once the identity is known
        self.forced_file: tuple[str, str, int] | None = None  # use_driver_file(): chosen by hand
        self._catalog: dict[str, Entry] | None = None
        self._limits: mit.MitLimits | None = None
        self._write_blocked = False
        # A_HMI master level 0..3 that write_refusal() is asked with; Controller.access_level sets it. A plain
        # int read once under _op_lock by each write: a caller on the Tk thread never waits behind an SDO.
        self.access_level = 0
        self._state: MotorState | None = None
        self._seq = 0
        self._cond = threading.Condition()
        self._watchdog: float | None = None
        self._wd_deadline: float | None = None  # armed while not None
        self._mit_active = False  # FC or a MIT frame sent and no FD since: set_watchdog() arms on this
        self._wd_thread: threading.Thread | None = None
        self.watchdog_tripped = False
        self._enable_gen = 0  # bumped by enable(): disable() does not disarm an enable() that followed its FD
        self.malformed_frames = 0  # EMCY/heartbeat/MIT feedback frames dropped as malformed
        self._mode_gen = 0  # bumped whenever RAM 01-11 may have changed (see _invalidate_modes)
        self._mode_pending = False  # RAM 01-11 written, not yet applied by Configure, reset or boot-up
        self._config_pending = False
        self._comm_reset = False  # the next boot-up follows a reset communication: RAM 01-11 may be unapplied
        self.set_watchdog(watchdog)
        # Serializes prepare/write_param/enable/set_zero/send_mit so a control frame is never encoded
        # with ranges that a concurrent write has made stale. disable() stays lock-free.
        self._op_lock = threading.RLock()
        self._dynamic_lock = (
            threading.RLock()
        )  # page select + page read as one step; also held by 09-17 writes
        # The page read_dynamic() selects when called without one, read when it runs (not when it was queued).
        self.dynamic_page: int | None = None
        self._emcy: collections.deque = collections.deque(maxlen=64)
        self._emcy_seq = 0
        self._heartbeat: _nmt.Heartbeat | None = None
        self._hb_seq = 0
        self._stop_actions: list = []  # best-effort stops run by Controller.close (Multi-Drive, CiA 402, Net IO)
        self._stop_gen = 0
        self._stop_gen_lock = threading.Lock()
        self._net_io_written = False  # write_net_io() was called: the stops clear X (_net_io_off)
        # One X download at a time, write or stop: a stop's X = 0 always follows an X write that passed its
        # stop check. Taken after _op_lock, before the node's SDO lock; _net_io_off never takes _op_lock.
        self._net_io_lock = threading.Lock()
        self._net_io_stops = 0
        self._net_io_owner: int | None = None
        self._net_io_writer: object | None = None
        self._multidrive = None
        self._cia402 = None
        self._multidrive_lite = None
        self._pdo_maps: dict[tuple[str, int], tuple[_pdo.PdoMapping, frozenset]] = {}
        self._pdo_gen = 0  # bumped by every reset and mapping change; stale reads must not be cached
        self._tpdo: dict[int, _pdo.TpdoSample] = {}
        self._tpdo_seq = {1: 0, 2: 0, 3: 0, 4: 0}
        # Subscribe last: handlers run on the RX thread and use every field above.
        if node in mit.VALID_MOTOR_IDS:  # other ids share CAN ids with MIT replies (0x10 + motor_id)
            session.subscribe(mit.feedback_id(node), self._on_feedback)
        session.subscribe(_nmt.EMCY_BASE + node, self._on_emcy)
        session.subscribe(_nmt.HEARTBEAT_BASE + node, self._on_heartbeat)
        for n in range(1, 5):
            session.subscribe(_pdo.default_cob_id("tpdo", n, node), lambda f, n=n: self._on_tpdo(n, f))

    # identity
    @property
    def identity(self) -> Identity:
        """1008h, 1009h, 100Ah. An SDO abort or protocol error makes that string UNKNOWN (reason in
        identity_errors). A timeout propagates and nothing is cached, so the next access reads again."""
        if self._identity is None:
            values, errors = [], {}
            for index in (0x1008, 0x1009, 0x100A):
                try:
                    values.append(self._sdo.read_string(index, 0))
                except (SdoAbortError, SdoProtocolError) as exc:
                    values.append(UNKNOWN)
                    errors[f"{index:04X}h"] = str(exc)
            self.identity_errors = errors
            self._identity = Identity(*values)
        return self._identity

    def _require_control(self) -> None:
        """Gate for every path that can make the motor produce force: MIT prepare(), Multi-Drive and CiA 402
        prepare(), Net IO X. Allowed when the firmware is verified, or (user decision 2026-10-19) when the
        DRIVERLIST file has its .ddi2. The 1008h device name does not gate (user decision 2026-11-09: test
        drives carry names like "test"); the tau cap is then the model the caller gave, so a wrong model gives
        a wrong cap. A name that no model lists is logged once per motor. A name that another model lists is
        still refused when this model lists names of its own (PJI78 given for a PJI106 drive): that drive is
        known to be the other model. A model without names (PJI57 so far, test models) is not compared."""
        if not (
            isinstance(self.model.peak_torque_nm, (int, float))
            and 0 < self.model.peak_torque_nm < float("inf")
        ):
            raise SafetyError(  # no tau cap: never control
                f"node {self.node}: model {self.model.name} has no peak torque; control is refused"
            )
        ident = self.identity
        named = model_for_device(ident.device_name)
        if named is not None and self.model.device_names and ident.device_name not in self.model.device_names:
            raise SafetyError(
                f"node {self.node}: device {ident.device_name!r} is listed for {named.name}, not {self.model.name}; "
                f"use the {named.name} model (its peak torque sets the tau cap)"
            )
        if ident.firmware_version not in self.model.verified_firmware:
            driver = self.driver
            if driver is None or not driver.has_ddi2:
                raise SafetyError(
                    f"node {self.node}: firmware {ident.firmware_version!r} is not in {self.model.name} "
                    "verified_firmware and has no DRIVERLIST file with a .ddi2; control is refused"
                )
            if not driver.published:
                raise SafetyError(
                    f"node {self.node}: firmware {ident.firmware_version!r} is not in {self.model.name} "
                    f"verified_firmware and its DRIVERLIST file {driver.source} is not a published file; "
                    "control is refused"
                )
        if ident.device_name not in self.model.device_names and not self._name_warned:
            self._name_warned = True
            log.warning(
                "node %d: device name %r is not listed for %s %s; control uses %s limits (peak torque %s Nm)",
                self.node,
                ident.device_name,
                self.model.name,
                list(self.model.device_names),
                self.model.name,
                self.model.peak_torque_nm,
            )

    def _require_can(self, what: str) -> None:
        """MIT, CiA 402 and Multi-Drive RPDOs are CAN frames: refused in prepare() on a link without them
        (Controller.uart), not later at the first frame."""
        if not getattr(self._session.transport, "can_frames", True):
            raise SafetyError(f"node {self.node}: {what} needs a CAN link; this link carries no CAN frame")

    @property
    def verified(self) -> bool:
        """Device name (when the model lists any) and firmware string are both on the model's lists. This only
        answers: _require_control() raises for the control paths. An identity SDO timeout still propagates."""
        ident = self.identity
        if self.model.device_names and ident.device_name not in self.model.device_names:
            return False
        return ident.firmware_version in self.model.verified_firmware

    @property
    def control_allowed(self) -> bool:
        """True when _require_control() passes. Reads the identity and the DRIVERLIST file if not cached."""
        try:
            self._require_control()
        except SafetyError:
            return False
        return True

    # parameters
    @property
    def driver(self) -> DriverFile | None:
        """DRIVERLIST file for this drive's exact firmware, or None (then only read_raw is available). Nothing
        is searched while the firmware string is UNKNOWN. A duplicate or broken file gives None and driver_error."""
        if self._driver is _UNSET:
            with self._op_lock:  # one first match: two would install two DriverFile objects
                if self._driver is _UNSET:
                    self._match_driver()
        return self._driver

    def _match_driver(self) -> None:
        firmware = self.identity.firmware_version
        try:
            driver = None if firmware == UNKNOWN else driver_file_for(firmware)
        except ConfigError as exc:  # duplicate or broken DRIVERLIST file: no file, writes stay refused
            self.driver_error = str(exc)
            driver = None
        self._catalog = build_catalog(driver, self._params) if driver else None  # before _driver: readers
        self._driver = driver  # on other threads take the catalog once the driver is set

    def reload_driver_texts(self) -> None:
        """Load the DRIVERLIST file again after driverlist.set_language(). Only names and descriptions change:
        the numbers always come from the CH file. Does nothing before the file was first loaded."""
        # read, load and replace under one lock, as use_driver_file(): a file change cannot land in between,
        # and a write cannot land between its driver check and its download
        with self._op_lock:
            current = self._driver
            if not isinstance(current, DriverFile):  # not loaded yet, or no file
                return
            try:
                if self.forced_file is not None:
                    driver = load_driver_file(*self.forced_file)
                else:
                    driver = driver_file_for(self.identity.firmware_version)
            except ConfigError:
                return  # keep the file already in use
            if driver is not None:
                if (driver.published, driver.has_ddi2) != (current.published, current.has_ddi2):
                    # the file was edited: every prepare() passed the control gate with the old one
                    with self._cond:
                        self._limits = None
                    self._invalidate_modes()
                self._catalog = build_catalog(driver, self._params)
                self._driver = driver

    def use_driver_file(self, key: tuple[str, str, int] | None) -> None:
        """Use the DRIVERLIST file (model, fw, version) instead of the one the firmware names, as the A_HMI
        driver model box does; None goes back to the firmware match. Names, ranges, monitor and diagnosis
        addresses then come from that file, and it counts as this drive's file everywhere, as in A_HMI (user
        decision 2026-11-12): parameter writes are checked against its ranges, and a file with a .ddi2 opens
        the control gate (_require_control) also for a firmware that has no file of its own. The tau cap stays
        the model's. prepare() is cleared. A missing or broken file raises ConfigError and changes nothing."""
        with self._op_lock:
            driver = None
            if key is not None:
                driver = load_driver_file(*key)
                if driver is None:
                    model, fw, version = key
                    raise ConfigError(f"no DRIVERLIST file {model}{fw} V{version:04d}")
            with self._cond:
                self._limits = None
            self._invalidate_modes()
            self.forced_file = key
            self.driver_error = ""
            if key is None:
                self._match_driver()
            else:
                self._catalog = build_catalog(driver, self._params)
                self._driver = driver

    @property
    def driver_mismatch(self) -> bool:
        """True while a file chosen with use_driver_file() is not the file of this drive's firmware."""
        key = self.forced_file
        return key is not None and not firmware_matches(self.identity.firmware_version, *key)

    @property
    def firmware_catalog(self) -> dict[str, Entry] | None:
        """The catalog of the file this firmware names, also while use_driver_file() chose another one (then
        read from disk on every call); None when the firmware has no file."""
        if not self.driver_mismatch:
            return self.catalog
        try:
            driver = driver_file_for(self.identity.firmware_version)
        except ConfigError:
            return None
        return build_catalog(driver, self._params) if driver else None

    @property
    def catalog(self) -> dict[str, Entry] | None:
        self.driver
        return self._catalog

    def _require_driver(self) -> DriverFile:
        driver = self.driver
        if driver is None:
            raise ConfigError(
                f"node {self.node}: no DRIVERLIST file for firmware {self.identity.firmware_version!r}; "
                "only read_raw() is available"
            )
        return driver

    def _require_data_file(self) -> DriverFile:
        """The .ddi2 pages (monitor, history, diagnosis, dynamic). An .mdi2 file alone gives parameters."""
        driver = self._require_driver()
        if not driver.has_ddi2:
            raise ConfigError(
                f"node {self.node}: firmware {self.identity.firmware_version!r} has no .ddi2 data file; "
                "monitor, history, diagnosis and dynamic pages are unavailable"
            )
        return driver

    def param_info(self, pid: str) -> Entry:
        ParamId.parse(pid)
        driver = self._require_driver()
        entry = (self._catalog or {}).get(pid)
        if entry is None:
            raise ConfigError(
                f"{pid}: not in the parameter file {driver.model}{driver.fw} V{driver.version:04d}"
            )
        return entry

    def read_raw(self, pid: str, target: str) -> int:
        return self._sdo.read_u16(*ParamId.parse(pid).address(target))

    def read_object(self, index: int, sub: int) -> bytes:
        """The bytes of any object: one SDO upload, with the upload retries. An SDO abort raises. Like
        read_raw() it takes no _op_lock, so a read that waits for a timeout does not hold up send_mit."""
        return self._sdo.upload(index, sub)

    def read_param(self, pid: str, target: str) -> float | int:
        return self.param_info(pid).to_value(self.read_raw(pid, target))

    def write_param(self, pid: str, value: float, target: str, *, confirm: bool = False) -> int:
        """Write an engineering value within the DRIVERLIST range, then read it back. Returns the raw value."""
        with self._op_lock:  # the file that converts the value is the file the write is checked against
            driver = self._require_driver()
            raw = self.param_info(pid).to_raw(value)
        return self._write(pid, raw, target, confirm=confirm, driver=driver)

    def write_raw(
        self,
        pid: str,
        raw: int,
        target: str,
        *,
        confirm: bool = False,
        driver: DriverFile | None = None,
        stop=None,
        expected: int | None = None,
    ) -> int:
        """Write a raw register value within the DRIVERLIST range, then read it back. With `driver` (the file
        whose name and range the caller showed), refused unless that file is still the one in use, checked under
        the same lock as the write: a file change or language reload cannot land between check and write.
        stop: optional callable checked right before the download; True refuses the write (SafetyError).
        target may also be a limit table ('default', 'max', 'min'): see _check_limit_table(). A table write
        needs `expected`, the table value the caller showed: refused when the drive holds another one.
        A failed read-back after the acknowledged download raises ReadbackError (written, value unknown)."""
        return self._write(pid, raw, target, confirm=confirm, driver=driver, stop=stop, expected=expected)

    def write_object(self, entry: OdEntry, value: int, *, confirm: bool = False, stop=None) -> int | None:
        """Write one EDS object at access level 3 (the OD tab), then read it back when the file calls it
        readable: returns the value read back, None for a write-only object. Size, sign and range come from
        the entry's data type and the file's limits (OdEntry.value_range). Each object takes the path that
        owns its rules and its stop (object_route): a parameter write_raw(), 300Ah its command's method, 3014h
        write_net_io() (refused where net_io_stop_refusal() refuses its stop), a CiA 402 command marks CiA 402
        enabled so close() sends disable voltage, a PDO object drops the cached mapping. Refused while
        MIT is on, and while CiA 402, Net IO or a Multi-Drive run is on unless the object is that control's
        own. Values are not capped, except that a CiA 402 command meets the caps of the CiA 402 method that
        writes it (Cia402.check_object_write): a nonzero 60FFh or any 607Ah in CSP operation (0 is a position)
        needs set_velocity_limit(), a nonzero 6071h the model's currents or torques. Otherwise what the
        drive does is the caller's to confirm.
        A stop for this motor during the call (any stop this SDK issues for it: stop_count; or `stop`)
        refuses the write before its frame, unless the write is itself a stop (object_is_stop: X = 0,
        disable voltage, quick stop), which goes out whatever stop overlaps it. Landing while the frame
        goes out, it is followed by a stop of its own only after a write that can start the motor: a
        controlword that can enable operation (the stop's own word again, else disable voltage) and 3014h
        (X = 0), also when the download itself failed.
        StopNotSentError when that stop could not be sent.
        A controlword that can enable operation is an enable like enable_operation(): the CiA 402 stops
        before it are history (a halt after it is a halt word again, the set-points wait for no other
        enable), and a CSP target needs enable_operation() to set its start again.
        stop: optional callable, True once a stop for this motor ran that the SDK did not send itself (one
        still waiting on another thread). A stop of another axis must not turn it True: the stop that
        follows the write would go to this one."""
        # first: a stop from here on refuses the write, even one that found nothing to stop
        gen = self._stop_gen
        where = f"{entry.index:04X}h:{entry.sub:02X}h"
        if not confirm:
            raise SafetyError(f"write_object needs confirm=True: {where} may change how the drive runs")
        route = object_route(entry.index)
        raw = entry.encode(value)
        self._check_object_write(entry, raw)
        if route is ObjectPath.PDO:
            self._check_pdo_cob_id(entry, raw, where)
        if route is ObjectPath.MAINTENANCE and raw not in self._MAINTENANCE_COMMANDS:
            raise ConfigError(f"{raw:04X}h is not a known maintenance command (300Ah); not written")
        cia = self.cia402() if route is ObjectPath.CIA402 else None
        is_stop = object_is_stop(entry.index, raw)

        def stopped() -> bool:
            return not is_stop and (self._stop_gen != gen or (stop is not None and stop()))

        if route is ObjectPath.PARAMETER:
            self._write_parameter_object(entry, raw, stopped)
            return value
        with self._op_lock:
            self._check_object_write(entry, raw)
            if stopped():
                raise _Stopped(f"node {self.node}: stopped before {where} was sent; not written")
            if route is ObjectPath.MAINTENANCE:
                self._MAINTENANCE_COMMANDS[raw](self, confirm=True)
            elif route is ObjectPath.NET_IO:
                self._write_net_io_object(raw, where, stopped)
            elif cia is not None:
                self._write_cia402_object(cia, entry, raw, where, stopped)
            else:
                self._check_writable()
                if route is ObjectPath.PDO:
                    self._forget_pdo_object(entry.index)
                self._download(entry.index, entry.sub, raw, f"write {where} = {value}", size=entry.size)
            if not entry.readable:
                return None
            back = entry.decode(self._sdo.upload(entry.index, entry.sub))
            if back != value:
                raise ReadbackMismatchError(f"node {self.node} {where}: wrote {value}, read back {back!r}")
            return value

    def object_write_refusal(self, entry: OdEntry, raw: int | None = None) -> str | None:
        """Why write_object() refuses this object now, else None: no path covers it, the access level, or a
        control that is on. No SDO; write_object() asks again under _op_lock right before the download.
        raw: the value to write. CiA 402 being on does not refuse a write that is itself a stop."""
        route = object_route(entry.index)
        stop_write = raw is not None and object_is_stop(entry.index, raw)
        if isinstance(route, ObjectRefusal):
            return f"{entry.index:04X}h is {route.reason}"
        if self.access_level < ENGINEER_LEVEL:
            return f"object writes need access level {ENGINEER_LEVEL}"
        with self._cond:
            mit_on = self._mit_active
        multidrive = (md for md in (self._multidrive, self._multidrive_lite) if md is not None)
        running = (
            ("MIT", mit_on),
            (
                "CiA 402",
                route is not ObjectPath.CIA402
                and not stop_write
                and self._cia402 is not None
                and self._cia402.enabled,
            ),
            ("Net IO", route is not ObjectPath.NET_IO and self._net_io_written),
            ("Multi-Drive", any(md.running for md in multidrive)),
        )
        return next((f"{name} control is on: stop it first" for name, on in running if on), None)

    def _check_object_write(self, entry: OdEntry, raw: int | None = None) -> None:
        reason = self.object_write_refusal(entry, raw)
        if reason:
            raise SafetyError(f"node {self.node}: {reason}; {entry.index:04X}h:{entry.sub:02X}h not written")

    def _write_parameter_object(self, entry: OdEntry, raw: int, stop) -> None:
        found = parameter_at(entry.index, entry.sub)
        if found is None:
            raise ConfigError(f"{entry.index:04X}h:{entry.sub:02X}h holds no parameter; not written")

        def gate() -> bool:
            self._check_object_write(entry)
            return stop is not None and stop()

        # no outer _op_lock: write_raw takes _dynamic_lock before _op_lock for 09-17
        pid, target = found
        self.write_raw(pid, raw, target, confirm=True, stop=gate)

    def _write_net_io_object(self, raw: int, where: str, stopped) -> None:
        """3014h through write_net_io. Refused where its stop (_net_io_off) could not clear what it sets. A stop
        that does not clear X itself (FD, a Multi-Drive stop) landing while X != 0 went out is followed by the
        Net IO stop, also when the download failed."""
        refusal = self.net_io_stop_refusal()
        if refusal:
            raise SafetyError(f"{refusal}; {where} not written")
        failure: BaseException | None = None
        try:
            self.write_net_io(raw, confirm=True, stop=stopped)
        except _NOT_SENT:
            raise
        except BaseException as exc:
            failure = exc  # X may have gone out all the same: the X = 0 below still follows it
        if raw and stopped():
            sent, why = True, ""
            try:
                self._net_io_off()
            except Exception as exc:
                sent, why = False, str(exc)
                log.warning("node %d: X = 0 after a racing Net IO write failed: %s", self.node, exc)
            raise self._stop_overlapped("Net IO X", "X = 0", sent, failure, why)
        if failure is not None:
            raise failure

    def _write_cia402_object(self, cia, entry: OdEntry, raw: int, where: str, stopped) -> None:
        self._check_writable()
        self._require_control()
        cia.check_object_write(entry.index, raw)
        self.enable_attempted = True
        was_on = cia._mark_enabled()
        enables = cia.enables(entry.index, raw)
        go = cia._enable_starts(stopped) if enables else not stopped()
        if not go:
            if not was_on:
                # the stop found CiA 402 off and sent nothing: disable voltage never energizes, and its answer
                # takes this call's mark off again. An axis that was on keeps the torque its stop left it.
                cia._stop_on_close()
            raise _Stopped(f"node {self.node}: stopped before {where} went out; not written")
        words = cia._stops
        failure: BaseException | None = None
        try:
            self._download(entry.index, entry.sub, raw, f"write {where} = {raw:#x}", size=entry.size)
        except BaseException as exc:
            failure = exc  # the word may have gone out all the same: the stop below still follows it
        if enables and stopped():
            sent = cia._resend_last_stop(f"{where} write", since=words)
            raise self._stop_overlapped(where, "a CiA 402 stop", sent, failure)
        if failure is not None:
            raise failure
        cia.object_written(entry.index, raw)

    def _stop_overlapped(
        self, what: str, stop: str, sent: bool, failure: BaseException | None, why: str = ""
    ) -> BaseException:
        if sent:
            return failure or _Stopped(
                f"node {self.node}: a stop ran while {what} went out; {stop} was sent after it"
            )
        failed = f", the write failed ({failure})" if failure is not None else ""
        error = StopNotSentError(
            f"node {self.node}: a stop ran while {what} went out{failed} and {stop} could not be sent after it"
            f"{f' ({why})' if why else ''}: stop again or cut the motor power"
        )
        error.__cause__ = failure
        return error

    def _check_pdo_cob_id(self, entry: OdEntry, raw: int, where: str) -> None:
        """A PDO COB-ID that is another node's pre-defined PDO COB-ID: as an RPDO this drive follows that axis's
        frames, as a TPDO its frames command that axis or overwrite its feedback; no stop of this axis covers
        either. Only pre-defined COB-IDs are known here (see ACCEPTANCE 56)."""
        comm = any(base <= entry.index < base + 0x200 for base in _pdo.COMM_BASE.values())
        if not (comm and entry.sub == 1):
            return
        owner = _pdo.default_cob_owner(raw)
        if not raw & 0x80000000 and owner not in (None, self.node):
            raise SafetyError(
                f"node {self.node}: {raw & 0x7FF:03X}h is a PDO COB-ID of node {owner}; {where} not written"
            )

    def _forget_pdo_object(self, index: int) -> None:
        """Before a write to a PDO communication or mapping object: the cached mapping no longer holds."""
        kind, n = ("rpdo" if index < _pdo.COMM_BASE["tpdo"] else "tpdo"), (index & 0x1FF) + 1
        if kind == "rpdo" and any(
            md is not None and md.rpdo == n for md in (self._multidrive, self._multidrive_lite)
        ):
            raise SafetyError(
                f"node {self.node}: RPDO{n} carries the Multi-Drive commands and their FREE stop; not changed"
            )
        with self._cond:
            self._pdo_maps.pop((kind, n), None)
            self._pdo_gen += 1

    def _write(
        self,
        pid: str,
        raw: int,
        target: str,
        *,
        confirm: bool,
        invalidate: bool = True,
        driver: DriverFile | None = None,
        page_select: bool = False,
        stop=None,
        expected: int | None = None,
        marks_pending: bool = True,
    ) -> int:
        """marks_pending=False: an Apply-C write that leaves config_pending as it was (read_dynamic's page
        select, which would otherwise mark it at every Monitor page change)."""
        if target not in WRITE_TARGETS + LIMIT_TABLES:
            raise ConfigError(f"writes go to {', '.join(WRITE_TARGETS + LIMIT_TABLES)}, not {target!r}")
        if target == "eep" and not confirm:
            raise SafetyError("EEPROM write needs confirm=True")
        if target in LIMIT_TABLES and not confirm:
            raise SafetyError(f"a write to the {target} table needs confirm=True")
        if target in LIMIT_TABLES and expected is None:
            raise SafetyError(
                f"a write to the {target} table needs expected=, the {target} value shown before the write"
            )
        param = ParamId.parse(pid)
        index, sub = param.address(target)
        # 09-17 selects the dynamic page: never between read_dynamic()'s select and read
        page_lock = self._dynamic_lock if pid == "09-17" else contextlib.nullcontext()
        with page_lock, self._op_lock:
            self._check_pinned_locked(driver, pid)
            # under the lock: the file and the level in force when the write goes out
            entry = self.param_info(pid)
            self._check_rule(entry, page_select=page_select)
            if target in LIMIT_TABLES:
                self._check_limit_table(entry)
            raw = entry.check_raw(raw, table=target in LIMIT_TABLES)
            joint_gain = raw and (index, sub) in _JOINT_GAIN_OBJECTS
            if joint_gain and self._cia402 is not None and self._cia402.enabled:
                # Basic Joint Control gains act at once: Ks >= 300 oscillated on the PJI106 (bench 2026-11-12),
                # and Kp pulls the shaft back to the 607Ah recorded at enable. Under _op_lock, as the check in
                # enable_operation(): a write waiting for the lock cannot land between that check and enable.
                raise SafetyError(f"{pid} (Basic Joint Control gain) is not written while CiA 402 is enabled")
            self._check_net_io_row(param, target)
            return self._write_locked(
                pid, entry, index, sub, raw, target, invalidate, stop, page_select, expected, marks_pending
            )

    def _check_pinned_locked(self, driver: DriverFile | None, what: str) -> None:
        if driver is not None and self._driver is not driver:
            raise SafetyError(
                f"node {self.node}: the driver file changed after {what} was shown; not written"
            )

    def _check_writable(self, *, need_published: bool = True) -> None:
        """Gates shared by every gated SDO download: session not closing, no earlier unknown result, and a
        DRIVERLIST file or verified firmware (2026-10-16: the file enables SDO writes; motion paths go through
        _require_control()). Stop paths (CiA 402 stop words) do not come through here."""
        if self._session.control_stopped:
            raise ClosedBeforeSendError("session is closing; SDO writes are refused")
        if self._write_blocked:
            raise SafetyError(
                f"node {self.node}: an earlier write ended with its result unknown; "
                "create a new Controller and re-read before writing"
            )
        driver = self.driver
        if driver is None and not self.verified:
            raise ConfigError(
                f"node {self.node}: no DRIVERLIST file for firmware {self.identity.firmware_version!r} and "
                "firmware not verified; SDO writes are refused"
            )
        if (
            need_published
            and driver is not None
            and not driver.published
            and self.access_level < ENGINEER_LEVEL
            and not self.verified
        ):
            raise ConfigError(
                f"node {self.node}: firmware not verified and its DRIVERLIST file {driver.source} is not a "
                f"published file; SDO writes need access level {ENGINEER_LEVEL}"
            )

    def _download(self, index: int, sub: int, value: int, what: str, size: int = 2) -> None:
        """Gated SDO download: refused once close() has started, as one step with the send (see
        Session.sdo_exchange). Any failure except an SDO abort leaves the result unknown and blocks writes."""
        sdo = self._sdo_gated
        write = {1: sdo.write_u8, 2: sdo.write_u16, 4: sdo.write_u32}[size]
        try:
            with self._unknown_result_blocks_writes():
                write(index, sub, value)
        except SdoTimeoutError as exc:
            raise SdoTimeoutError(
                f"node {self.node}: {what} timed out, result unknown; do not retry. Reconnect and re-read."
            ) from exc

    @contextlib.contextmanager
    def _unknown_result_blocks_writes(self):
        """An SDO abort means the drive refused the write: nothing was written. Any other failure leaves the
        result unknown and blocks writes."""
        try:
            yield
        except SdoAbortError:
            raise
        except BaseException:
            self._write_blocked = True
            raise

    def _check_mask(self, pid: str, mask: int, index: int, sub: int, raw: int) -> None:
        if mask != 0xFFFF:
            current = self._sdo.read_u16(index, sub)
            if (raw ^ current) & ~mask & 0xFFFF:
                raise SafetyError(f"{pid}: only bits 0x{mask:04X} may change (current 0x{current:04X})")

    def _check_drive_range(self, pid: str, raw: int) -> None:
        """For rows whose range comes from params.json, the drive's own Max/Min table can be narrower
        (OMS2 V0100: 07-23..25 are 0..0 and the drive aborts other values, bench 2026-10-05). Compares the
        whole word, also for masked rows (05-30): fail-closed, since how the drive treats reserved bits is
        UNKNOWN."""
        p = ParamId.parse(pid)
        lo, hi = (self._sdo.read_u16(*p.address(t)) for t in ("min", "max"))
        if not lo <= raw <= hi:
            raise ConfigError(f"node {self.node} {pid}: the drive's own range is {lo}..{hi}; {raw} not sent")

    def _check_limit_table(self, entry: Entry) -> None:
        """A Default/Max/Min write needs access level 3, a range from the parameter file (rows ranged by
        params.json keep the drive's own Max/Min as their guard, bench 2026-10-05), unsigned values (the
        order check reads u16) and no control in force. Multi-Drive and Net IO count from their first command
        in this session. Whether the drive accepts these writes is UNKNOWN."""
        if self.access_level < ENGINEER_LEVEL:
            raise SafetyError(
                f"node {self.node}: {entry.id} Default/Max/Min writes need access level {ENGINEER_LEVEL}"
            )
        if entry.check_drive_range:
            raise SafetyError(
                f"node {self.node}: {entry.id}'s range comes from params.json, not the parameter file; "
                "its Default/Max/Min are not written"
            )
        if entry.raw_min < 0:
            raise SafetyError(f"node {self.node}: {entry.id} is signed; its Default/Max/Min are not written")
        with self._cond:
            mit_on = self._mit_active
        multidrive = (self._multidrive, self._multidrive_lite)
        running = [
            name
            for name, on in (
                ("MIT", mit_on),
                ("CiA 402", self._cia402 is not None and self._cia402.enabled),
                ("Multi-Drive", any(md is not None and md.motion_sent for md in multidrive)),
                ("Net IO", self._net_io_written),
            )
            if on
        ]
        if running:
            raise SafetyError(
                f"node {self.node}: {', '.join(running)} control is in force; {entry.id}'s Default/Max/Min "
                "are not written"
            )

    def _check_limit_order(self, pid: str, target: str, raw: int, expected: int | None) -> None:
        """The table must still hold `expected`, the value the caller showed (compare-and-set: these are the
        last reads before the download), and with raw in its table the drive must keep
        Min <= Default, EEP, RAM <= Max: how it treats a value outside its own range is UNKNOWN."""
        p = ParamId.parse(pid)
        now = {t: self._sdo.read_u16(*p.address(t)) for t in READ_TARGETS}
        if now[target] != expected:
            raise SafetyError(
                f"node {self.node} {pid}: the {target} table now holds {now[target]}, not the {expected} "
                f"shown; {raw} not sent. Re-read and try again"
            )
        now[target] = raw
        lo, hi = now["min"], now["max"]
        for t, name in (("default", "Default"), ("eep", "EEP"), ("ram", "RAM")):
            if not lo <= now[t] <= hi:
                raise ConfigError(
                    f"node {self.node} {pid}: {name} {now[t]} would be outside Min {lo}..Max {hi}; "
                    f"{raw} not sent"
                )

    def _write_locked(
        self,
        pid: str,
        entry: Entry,
        index: int,
        sub: int,
        raw: int,
        target: str,
        invalidate: bool,
        stop,
        page_select: bool,
        expected: int | None,
        marks_pending: bool,
    ) -> int:
        """The last checks before the download, after the round-trip reads: a stop or a lower access level
        may have landed during them. The driver file cannot change: use_driver_file() waits for _op_lock."""
        self._check_writable()
        self._check_mask(pid, entry.writable_mask, index, sub, raw)
        limit_table = target in LIMIT_TABLES
        if limit_table:
            self._check_limit_order(pid, target, raw, expected)
        elif entry.check_drive_range:
            self._check_drive_range(pid, raw)
        if stop is not None and stop():
            raise _Stopped(f"node {self.node}: stopped before {pid} was sent; not written")
        self._check_rule(entry, page_select=page_select)
        if limit_table:
            self._check_limit_table(entry)
        # RAM or EEP: an EEP write also changed RAM 01-11 at once while the drive kept its power-on mode
        # (bench 2026-11-19, OMS2MD1 V100b and V101b)
        mode_write = pid == "01-11" and not limit_table
        needs_configure = marks_pending and not limit_table and entry.apply.strip().upper() == "C"
        if mode_write:
            self._invalidate_modes()
        if invalidate:
            with self._cond:
                self._limits = None  # a write may change the MIT ranges or the mode: prepare() again
        with self._cond:
            was_pending = self._mode_pending
        try:
            if mode_write:
                self._set_mode_pending()
            self._download(index, sub, raw, f"write {pid}={raw} to {target}")
        except SdoAbortError:
            if mode_write and not was_pending:
                with self._cond:
                    self._mode_pending = False  # the drive refused the write: nothing was written
            raise
        except BaseException:
            if mode_write:  # result unknown: keep it pending, also over a boot-up seen meanwhile
                self._set_mode_pending()
            if needs_configure:
                self._mark_config_pending()
            raise
        if mode_write:  # again: a boot-up seen during the download must not clear it
            self._set_mode_pending()
        if needs_configure:
            self._mark_config_pending()
        try:
            back = self._sdo.read_u16(index, sub)
        except DexmartError as exc:  # the download was acknowledged: written, as for a mismatch no block
            raise ReadbackError(
                f"node {self.node} {pid} {target}: {raw} written, read-back failed, value unknown: {exc}"
            ) from exc
        if back != raw:
            raise ReadbackMismatchError(f"node {self.node} {pid} {target}: wrote {raw}, read back {back}")
        return raw

    def read_all(self, target: str) -> Snapshot:
        """All 288 registers of groups 01..09 from one target ('ram', 'eep', 'default', 'max', 'min')."""
        if target not in READ_TARGETS:
            raise ConfigError(f"target must be one of {', '.join(READ_TARGETS)}, not {target!r}")
        values = {
            f"{g:02d}-{i:02d}": self.read_raw(f"{g:02d}-{i:02d}", target)
            for g in range(1, 10)
            for i in range(1, 33)
        }
        taken_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return Snapshot(target, values, self.identity.firmware_version, taken_at)

    def read_pelb_columns(self) -> dict[str, Snapshot]:
        """eep, default, max, min and ram snapshots, as save_pelb() needs them."""
        from .snapshot import PELB_COLUMNS

        return {target: self.read_all(target) for target in PELB_COLUMNS}

    # maintenance (300Ah) and Net IO
    def _maintenance(self, code: int) -> None:
        with self._op_lock:
            self._check_writable()
            self._download(MAINTENANCE_INDEX, 0, code, f"maintenance command {code:04X}h")

    def alarm_reset(self, *, confirm: bool = False) -> None:
        """Send Alarm Reset (300Ah). It does not clear the CAN communication timeout alarm (alarm 21, MIT
        error 0xD) on OMS2 V0100; Controller.nmt_reset_node or a power cycle does (bench 2026-10-05).
        Whether a Net IO or Multi-Drive run command resumes after it is UNKNOWN, so it needs confirm=True."""
        if not confirm:
            raise SafetyError("alarm_reset needs confirm=True (a pending run command may resume: UNKNOWN)")
        self._maintenance(ALARM_RESET)

    def configure(self, *, confirm: bool = False) -> None:
        """Send Configure (0027h): makes RAM values of Apply-C parameters take effect (05-23 on OMS2 V0100,
        bench 2026-10-05). It does not copy RAM to EEP or EEP to RAM. prepare() is cleared."""
        if not confirm:
            raise SafetyError("configure needs confirm=True")
        with self._op_lock:
            self._check_writable()
            with self._cond:
                self._limits = None
            self._invalidate_modes()  # before the download: a pending RAM 01-11 (Apply C) takes effect now
            self._download(MAINTENANCE_INDEX, 0, CONFIGURE, f"maintenance command {CONFIGURE:04X}h")
            with self._cond:
                self._mode_pending = False
                self._config_pending = False

    @property
    def config_pending(self) -> bool:
        """An Apply-C row (RAM or EEP) was written in this session, or its write ended with an unknown result,
        and no acknowledged configure(), NMT reset or boot-up has followed. Not seen: writes by another tool
        or an earlier session."""
        with self._cond:
            return self._config_pending

    def _mark_config_pending(self) -> None:
        with self._cond:
            self._config_pending = True

    def clear_alarm_history(self, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("clear_alarm_history needs confirm=True")
        self._maintenance(CLEAR_ALARM_HISTORY)

    def clear_com_error_history(self, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("clear_com_error_history needs confirm=True")
        self._maintenance(CLEAR_COM_ERROR_HISTORY)

    def _reset_command(self, code: int, what: str, confirm: bool, *, mode: bool = False) -> None:
        """mode: RAM 01-11 may change and whether it applies at once is UNKNOWN, so prepare() refuses until
        configure(), an NMT reset node or a boot-up, as after a RAM 01-11 write. An aborted command does not."""
        if not confirm:
            raise SafetyError(f"{what} needs confirm=True")
        with self._op_lock:
            self._check_writable()
            with self._cond:
                self._limits = None  # parameters may change: prepare() again
                was_pending = self._mode_pending
            self._invalidate_modes()
            if mode:
                self._set_mode_pending()
            try:
                self._download(MAINTENANCE_INDEX, 0, code, f"maintenance command {code:04X}h")
            except SdoAbortError:
                if mode and not was_pending:
                    with self._cond:
                        self._mode_pending = False  # the drive refused the command: nothing changed
                raise
            if mode:  # again: a boot-up seen during the download must not clear it
                self._set_mode_pending()

    def reset_parameters(self, *, confirm: bool = False) -> None:
        """A_HMI command 32 (parameter reset) as 300Ah = 0020h. Not in CANopen v8 §14.3: whether the drive
        accepts it on CAN, which parameters it resets (calibration, node id) and when they take effect are
        UNKNOWN. prepare() is cleared and refused until configure() or a reset (01-11 may have changed)."""
        self._reset_command(PARAMETER_RESET, "reset_parameters", confirm, mode=True)

    def reset_io_functions(self, *, confirm: bool = False) -> None:
        """A_HMI command 33 (IO function reset) as 300Ah = 0021h. Not in CANopen v8 §14.3: UNKNOWN on CAN."""
        self._reset_command(IO_FUNCTION_RESET, "reset_io_functions", confirm)

    def clear_warning_history(self, *, confirm: bool = False) -> None:
        """A_HMI command 37 (warning history reset) as 300Ah = 0025h. Not in CANopen v8 §14.3: UNKNOWN on CAN."""
        if not confirm:
            raise SafetyError("clear_warning_history needs confirm=True")
        self._maintenance(CLEAR_WARNING_HISTORY)

    _MAINTENANCE_COMMANDS = {  # 300Ah value -> the method that sends it (write_object)
        ALARM_RESET: alarm_reset,
        PARAMETER_RESET: reset_parameters,
        IO_FUNCTION_RESET: reset_io_functions,
        CLEAR_ALARM_HISTORY: clear_alarm_history,
        CLEAR_WARNING_HISTORY: clear_warning_history,
        CLEAR_COM_ERROR_HISTORY: clear_com_error_history,
        CONFIGURE: configure,
    }

    def write_access_level(self, level: int, *, stop=None) -> None:
        """Tell the drive the master's access level (0..3), as A_HMI does on its password Ok: 3064h sub 7Bh
        (see ACCESS_LEVEL_INDEX). The object is write only, so nothing is read back. Whether the drive takes
        a 16-bit download there and what the level changes inside the drive are UNKNOWN."""
        if isinstance(level, bool) or level not in (0, 1, 2, 3):
            raise ConfigError(f"access level {level!r} outside 0..3")
        with self._op_lock:
            self._check_writable(need_published=False)  # the level itself, not a parameter
            if stop is not None and stop():  # the stop may land while this waited for the lock
                raise _Stopped(f"node {self.node}: stopped before the access level was sent; not written")
            self._download(ACCESS_LEVEL_INDEX, ACCESS_LEVEL_SUB, level, f"access level {level}")

    def read_net_io(self) -> tuple[int, int]:
        """(X input word 3014h, Y output word 301Eh)."""
        return self._sdo.read_u16(NET_IO_X, 0), self._sdo.read_u16(NET_IO_Y, 0)

    def write_net_io(self, x: int, *, confirm: bool = False, stop=None, writer: object | None = None) -> None:
        """Set the Net IO X word. X functions can start motion (09-01..15: FWD, REV, SERVO-ON).
        A stop for this motor since the call began (stop_count) refuses the write, checked with stop, unless X = 0
        and net_io_stop_refusal() is empty: that X = 0 is itself the Net IO stop.
        stop: optional callable checked right before the download, under the lock the Net IO stop takes;
        True refuses the write. Turn it True before the stops run, and their X = 0 never precedes this X.
        stop must only read state: it must not block, send, or run the stops (Controller.run_stops), which
        take the same lock; a stop that runs them gets a SafetyError from the Net IO stop.
        writer: kept as net_io_writer once this X != 0 passes the stop check; another X != 0 write, an
        acknowledged X = 0 or a stop sets it back to None.
        An X = 0 whose result is unknown (no reply, transport error) leaves the stops sending X = 0."""
        gen = self._stop_gen  # first: a stop from here on refuses the write
        if not confirm:
            raise SafetyError("write_net_io needs confirm=True: X inputs can start the motor")
        if isinstance(x, bool) or not isinstance(x, int) or not 0 <= x <= 0xFFFF:
            raise ConfigError(f"Net IO value {x!r} outside 0..65535")

        def stopped() -> bool:
            if stop is not None and stop():
                return True
            # X = 0 is itself the Net IO stop, except where it might not switch every input off
            return self._stop_gen != gen and (x != 0 or bool(self.net_io_stop_refusal()))

        self._write_net_io(x, stopped, writer=writer)

    def _write_net_io(
        self, x: int, stop, logic_read_under_lock: int | None = None, writer: object | None = None
    ) -> None:
        with self._op_lock:
            self._check_writable()
            with self._net_io_x(x, stop, logic_read_under_lock, writer) as logic:
                try:
                    self._download(NET_IO_X, 0, x, f"Net IO X = {x:04X}h")
                except _NOT_SENT:
                    raise
                except BaseException:
                    self._net_io_written = True
                    raise
                stops = self._net_io_stops
            if self._net_io_stop_done(x, logic):
                with self._net_io_lock:
                    if self._net_io_stops == stops:
                        self._net_io_written, self._net_io_writer = False, None

    @property
    def net_io_on(self) -> bool:
        """X may be on: a write_net_io() set the mark and no acknowledged X = 0 cleared it; the stops send X = 0."""
        return self._net_io_written

    @property
    def net_io_writer(self) -> object | None:
        """writer= of the X != 0 write that left X on; None once X = 0 was acknowledged or a stop ran."""
        return self._net_io_writer

    def clear_net_io(self, *, confirm: bool = False) -> None:
        """X = 0 as the Net IO stop, under the write gates. Refused where X = 0 might not switch every input off
        (net_io_stop_refusal)."""
        if not confirm:
            raise SafetyError("clear_net_io needs confirm=True")
        with self._op_lock:
            self._clear_net_io_locked()

    def stop_net_io(self, *, confirm: bool = False) -> None:
        """X = 0 as a stop: ungated (_net_io_off) when this session wrote X, else clear_net_io. The mark is read
        under the Net IO lock, so a send that passed its stop= check before the caller's stop counted is seen,
        and read again under _op_lock, which every X write holds, so one that ended in between is seen too."""
        if not confirm:
            raise SafetyError("stop_net_io needs confirm=True")
        if self._net_io_off():
            return
        with self._op_lock:
            if not self._net_io_off():
                self._clear_net_io_locked()

    def _clear_net_io_locked(self) -> None:
        self._check_writable()
        self._require_control()
        logic_read_under_lock = self._net_io_logic() if self.net_io_logic_row else None
        refusal = self.net_io_stop_refusal(logic_read_under_lock)
        if refusal:
            raise SafetyError(f"{refusal}; X = 0 not written")
        self._write_net_io(0, None, logic_read_under_lock)

    @contextlib.contextmanager
    def _net_io_x(
        self, x: int, stop=None, logic_read_under_lock: int | None = None, writer: object | None = None
    ):
        if not x and logic_read_under_lock is None and self.net_io_logic_row:
            logic_read_under_lock = self._net_io_logic()
        with self._net_io_lock:
            self._net_io_owner = threading.get_ident()
            try:
                self._check_writable()
                logic = self._require_net_io(x, logic_read_under_lock)
                written, last_writer = self._net_io_written, self._net_io_writer
                self._register_stop(self._net_io_off)
                if x:
                    self._net_io_written = True
                try:
                    if stop is not None and stop():
                        raise _Stopped(f"node {self.node}: stopped before Net IO X was sent; not written")
                except BaseException:
                    self._net_io_written = written
                    raise
                if x:
                    self._net_io_writer = writer
                self.enable_attempted = True
                try:
                    yield logic
                except _NOT_SENT:
                    self._net_io_written, self._net_io_writer = written, last_writer
                    raise
            finally:
                self._net_io_owner = None

    def _net_io_stop_done(self, x: int, logic: int | None) -> bool:
        if x:
            return False
        if not self.net_io_logic_row:
            return True
        return not (self._net_io_logic() if logic is None else logic)

    def _require_net_io(self, x: int, logic_read_under_lock: int | None = None) -> int | None:
        self._require_control()
        driver = self.driver
        gated = driver is not None and not driver.published and self.access_level < ENGINEER_LEVEL
        logic = logic_read_under_lock
        if logic is None and self.net_io_logic_row:
            logic = self._net_io_logic()
        refusal = self.net_io_stop_refusal(logic)
        if x and refusal:
            raise SafetyError(refusal)
        if driver is not None and gated and (x or refusal):
            raise SafetyError(
                f"node {self.node}: the DRIVERLIST file {driver.source} is not a published file; "
                f"Net IO X needs access level {ENGINEER_LEVEL}"
            )
        if logic:
            raise SafetyError(
                f"node {self.node}: 09-16 = {logic:04X}h inverts Net IO inputs; X = 0 would switch them on, not written"
            )
        return logic

    @property
    def net_io_logic_row(self) -> bool:
        """The DRIVERLIST file names 09-16 the Net IO ON logic (category NET-IO). Other files use 09-16 for
        the RS485 or RS232 setting, the communication ID, the APP password, Fake Battery, or reserve it."""
        driver = self.driver
        row = driver.params.get("09-16") if driver is not None else None
        return row is not None and row.category == "NET-IO"

    def net_io_stop_refusal(self, logic: int | None = None) -> str:
        """Why X = 0 might not switch every Net IO input off; "" when it does. logic: RAM 09-16 already read,
        else read here."""
        if not self.net_io_logic_row:
            return (
                f"node {self.node}: the DRIVERLIST file does not name 09-16 the Net IO ON logic; "
                "X = 0 may not switch the inputs off"
            )
        if logic is None:
            logic = self._net_io_logic()
        if logic:
            return f"node {self.node}: 09-16 = {logic:04X}h inverts Net IO inputs; X = 0 would not switch them off"
        return ""

    def _net_io_logic(self) -> int:
        """RAM 09-16, read at its fixed object: each set bit inverts one Net IO input (DRIVERLIST 09-16 NET-IO note)."""
        return self._sdo.read_u16(0x303C + 9, 16)

    def _net_io_off(self) -> bool:
        """Stop action: X = 0 after a write_net_io() of this session. FD does not stop a run that a Net IO
        input started (bench 2026-11-16, PJI106: FWD kept turning through five FDs, X = 0 stopped it).
        Ungated, like the CiA 402 stop words. Under inverted logic 0 would switch inputs on (v8; UNKNOWN on
        hardware), so X is left alone there and the caller is told; net_io_writer is cleared even then. False
        when this session wrote no X."""
        self._check_net_io_owner()
        with self._net_io_lock:
            self._net_io_writer = None
            if not self._net_io_written:
                return False
            self._net_io_off_locked()
            return True

    def _check_net_io_owner(self) -> None:
        if self._net_io_owner == threading.get_ident():
            raise SafetyError(
                f"node {self.node}: a Net IO stop= check ran the stops; it must only read state, X not cleared"
            )

    def _net_io_off_locked(self) -> None:
        logic = self._net_io_logic()
        if logic and not self.net_io_logic_row:
            raise SafetyError(
                f"node {self.node}: 09-16 = {logic:04X}h and the DRIVERLIST file does not name 09-16 the "
                "Net IO ON logic; X not cleared"
            )
        if logic:
            raise SafetyError(f"node {self.node}: 09-16 = {logic:04X}h inverts Net IO inputs; X not cleared")
        self._net_io_stops += 1
        self._count_stop()
        with self._unknown_result_blocks_writes():
            self._sdo.write_u16(NET_IO_X, 0, 0)
        self._net_io_written = False

    # monitoring (.ddi2 pages)
    def read_monitor(
        self, keys: tuple[str, ...] | None = None, group: str = "User"
    ) -> dict[str, "_monitor.Reading"]:
        """Monitor items (Data01..) of one .ddi2 Monitor section (User by default; some boards add Motor1,
        Motor2, "HIMI, GW"); keys limits the read to those items (one SDO each)."""
        driver = self._require_data_file()
        if group not in driver.monitor:
            raise ConfigError(f"{driver.model} V{driver.version:04d} has no Monitor section {group!r}")
        items = driver.monitor[group]
        if keys is not None:
            items = [i for i in items if i.key in keys]
        return _monitor.read_items(self._sdo, items)

    def read_monitor_engineer(self) -> dict[str, "_monitor.Reading"]:
        try:
            return _monitor.read_items(self._sdo, self._require_data_file().monitor_engineer)
        except SdoAbortError as exc:
            if exc.code != 0x06020000:
                raise
            raise ConfigError(  # OMS2 V0100 aborts 3049h and 304Ah (bench 2026-10-05)
                f"node {self.node}: firmware {self.identity.firmware_version!r} has no engineer monitor "
                f"object ({exc.index:04X}h) over CANopen"
            ) from exc

    def read_alarm_history(self) -> dict[str, "_monitor.Reading"]:
        return _monitor.read_items(self._sdo, self._require_data_file().alarm_history)

    def read_com_error_history(self) -> dict[str, "_monitor.Reading"]:
        return _monitor.read_items(self._sdo, self._require_data_file().com_error_history)

    def read_warning_history_raw(self) -> list[int]:
        """3047h sub 1..32. The .ddi2 files do not describe this page, so values stay raw."""
        return [self._sdo.read_u16(0x3047, sub) for sub in WARNING_HISTORY_SUBS]

    def read_diagnosis(self) -> list["_monitor.DiagReading"]:
        data = self._require_data_file()
        return _monitor.read_diagnosis(self._sdo, data.diagnosis, data.optables)

    def read_dynamic(self, page: int | None = None, stop=None) -> dict[str, "_monitor.Reading"]:
        """Select a dynamic page with RAM 09-17, then read 3000h. Does not clear prepare().
        page: None reads dynamic_page as it is when this runs.
        stop: optional callable checked right before the page write; True refuses it (SafetyError)."""
        driver = self._require_data_file()
        with self._dynamic_lock:  # another thread must not switch pages between select and read
            if page is None:
                page = self.dynamic_page
            if page is None:
                raise ConfigError("no dynamic page selected")
            if page not in driver.dynamic:
                raise ConfigError(f"page {page} not in {sorted(driver.dynamic)}")
            self._catalog["09-17"].check_raw(page)  # the file limits 09-17 to 0..3
            if self.read_raw("09-17", "ram") != page:
                self._write(
                    "09-17",
                    page,
                    "ram",
                    confirm=False,
                    invalidate=False,
                    driver=driver,
                    page_select=True,
                    stop=stop,
                    marks_pending=False,
                )
            return _monitor.read_items(self._sdo, driver.dynamic[page])

    def read_hw_info(self) -> "_monitor.HwInfo":
        """The .ddi2 HWInfor rows of the page the drive shows now (its WatchPage Address register), as A_HMI's
        進階設定 lists them. Reads only: the page is never selected. A drive without 3081h raises its
        SdoAbortError at the first row; a page change during the read raises PageChangedError."""
        driver = self._require_data_file()
        if driver.watch_page is None or not driver.hw_info:
            raise ConfigError(
                f"{driver.model}{driver.fw} V{driver.version}: no HWInfor page in the .ddi2 file"
            )
        page_at = modbus_to_sdo(driver.watch_page)
        with self._dynamic_lock:  # read_dynamic() must not select another page between these reads
            page = self._sdo.read_u16(*page_at)
            rows = driver.hw_info.get(page) or [
                replace(i, name="", description="") for i in next(iter(driver.hw_info.values()))
            ]
            readings = _monitor.read_rows(self._sdo, rows, _monitor.hw_info_address)
            after = self._sdo.read_u16(*page_at)
        if after != page:
            raise PageChangedError(f"watch page changed from {page} to {after} during the HWEEP read")
        return _monitor.HwInfo(page, readings)

    def select_hw_page(self, page: int, stop=None) -> "_monitor.HwInfo":
        """A_HMI's 進階設定 page select: write the page to RAM 09-17 (Apply C, so config_pending is set), then
        read_hw_info(), as one step against read_dynamic(). Refused unless the file's WatchPage register is
        RAM 09-17; a page outside the file's 09-17 range is refused, never clipped. The page becomes
        dynamic_page unless the write was refused (unsent, or aborted by the drive), also when its result is
        unknown or its read-back failed.
        stop: optional callable checked right before the page write and again before the HWEEP read; True
        refuses the step (SafetyError)."""
        driver = self._require_data_file()
        register = driver.watch_page
        if register is None or modbus_to_sdo(register) != ParamId.parse("09-17").address("ram"):
            where = "no page register" if register is None else f"page register {register:04X}h"
            raise ConfigError(
                f"{driver.model}{driver.fw} V{driver.version}: {where}, not RAM 09-17; page {page} not written"
            )
        with self._dynamic_lock:
            previous, self.dynamic_page = self.dynamic_page, page
            try:
                self._write(
                    "09-17",
                    page,
                    "ram",
                    confirm=False,
                    invalidate=False,
                    driver=driver,
                    page_select=True,
                    stop=stop,
                )
            except _NOT_SENT:
                self.dynamic_page = previous
                raise
            if stop is not None and stop():
                raise _Stopped(
                    f"node {self.node}: page {page} written to RAM 09-17; stopped before the HWEEP read"
                )
            return self.read_hw_info()

    # EMCY, heartbeat, error history (CANopen v8 §6, §7, §14.1)
    def _malformed(self, what: str, exc: ValueError) -> None:  # RX thread
        """Count a malformed EMCY/heartbeat frame; warn on the first only, so a broken node cannot flood the log."""
        self.malformed_frames += 1
        if self.malformed_frames == 1:
            log.warning(
                "node %d: malformed %s frame dropped (%s); further ones are only counted",
                self.node,
                what,
                exc,
            )

    def _on_emcy(self, frame: Frame) -> None:  # RX thread
        with self._cond:
            try:
                event = _nmt.decode_emcy(frame.data, time.monotonic(), self._emcy_seq + 1)
            except ValueError as exc:
                self._malformed("EMCY", exc)
                return
            self._emcy_seq = event.seq
            self._emcy.append(event)
            self._cond.notify_all()

    def _forget_drive_state(self, *, reset: bool, applied: bool = True) -> None:
        """NMT state changed: cached MIT ranges and feedback no longer hold. After a reset the drive also
        rebuilds its PDO mappings from 01-11 and 09-26 (§16), so cached mappings are dropped too.
        applied: the reset certainly happened (boot-up seen, or the NMT frame was sent), so RAM holds the EEP
        values and no RAM 01-11 write is pending any more."""
        with self._cond:
            self._limits = None
            self._state = None
            if reset and applied:
                self._mode_pending = False
                self._config_pending = False
        if reset:
            self._invalidate_modes()

    def _invalidate_modes(self) -> None:
        """RAM 01-11 may have changed (reset reloads EEP, Configure applied it, or it was written): Multi-Drive
        and CiA 402 objects need prepare() again before motion; their stop paths keep working. Cached PDO
        mappings are dropped too, since whether Configure rebuilds them is UNKNOWN (fail-closed)."""
        with self._cond:  # one step with prepare()'s compare-and-set under _cond
            self._mode_gen += 1  # a prepare() that read 01-11 before this must not set prepared
            for obj in (self._multidrive, self._multidrive_lite, self._cia402):
                if obj is not None:
                    obj.prepared = False
            self._pdo_maps.clear()
            self._pdo_gen += 1

    def _set_mode_pending(self) -> None:
        with self._cond:  # with the invalidation, so no prepare() between the two sees an old generation
            self._mode_pending = True
            self._invalidate_modes()

    def _require_mode_applied(self) -> None:
        """Refuse when 01-11 (RAM or EEP) was written in this session and no configure(), NMT reset or boot-up
        has happened since: the drive may still run the old mode (RAM 01-11 is Apply C, ACCEPTANCE rounds 2-4;
        after an EEP write RAM read the new value and Enter Motor Mode got no answer until a power cycle,
        ACCEPTANCE step 42 (p)). After an EEP write and Configure the drive answered Enter Motor Mode (step 42
        (r), node 6, firmware V100b; other firmware UNKNOWN).
        Not seen here: a write by another tool (A_HMI) or by an earlier Controller (e.g. one whose write
        timed out) without Configure. A reset communication does not clear it (whether it applies RAM: UNKNOWN)."""
        with self._cond:
            if self._mode_pending:
                raise SafetyError(
                    f"node {self.node}: 01-11 was written but not applied; power-cycle or reset the node, "
                    "or call configure(confirm=True), then prepare() again"
                )

    def _mode_generation(self) -> int:
        with self._cond:
            return self._mode_gen

    def _on_heartbeat(self, frame: Frame) -> None:  # RX thread
        if len(frame.data) != 1:
            self._malformed("heartbeat", ValueError(f"needs 1 byte, got {len(frame.data)}"))
            return
        state = frame.data[0]
        if state == 0x00:  # boot-up: RAM was reloaded from EEP, unless it follows a reset communication
            with self._cond:
                comm_reset, self._comm_reset = self._comm_reset, False
            self._forget_drive_state(reset=True, applied=not comm_reset)
        with self._cond:
            self._hb_seq += 1
            self._heartbeat = _nmt.Heartbeat(
                state, _nmt.NMT_STATES.get(state, f"unknown 0x{state:02X}"), time.monotonic(), self._hb_seq
            )
            self._cond.notify_all()

    @property
    def emcy_events(self) -> list["_nmt.EmcyEvent"]:
        with self._cond:
            return list(self._emcy)

    @property
    def last_emcy(self) -> "_nmt.EmcyEvent | None":
        with self._cond:
            return self._emcy[-1] if self._emcy else None

    @property
    def heartbeat(self) -> "_nmt.Heartbeat | None":
        with self._cond:
            return self._heartbeat

    def _wait(self, get, timeout: float, after_seq: int, what: str):
        deadline = time.monotonic() + timeout
        with self._cond:
            while (item := get()) is None or item.seq <= after_seq:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise StaleStateError(f"node {self.node}: no {what} within {timeout}s")
                self._cond.wait(left)
            return item

    def wait_emcy(self, timeout: float, after_seq: int = 0) -> "_nmt.EmcyEvent":
        """The first EMCY after `after_seq` (not the newest), so a burst is read one event at a time."""

        def first_after():
            return next((e for e in self._emcy if e.seq > after_seq), None)

        return self._wait(first_after, timeout, after_seq, "EMCY")

    def wait_heartbeat(self, timeout: float, after_seq: int = 0) -> "_nmt.Heartbeat":
        return self._wait(lambda: self._heartbeat, timeout, after_seq, "heartbeat")

    def read_error_register(self) -> int:
        return self._sdo.read_u8(0x1001, 0)

    def read_serial_number(self) -> str:
        """3082h sub 0, ASCII (the CANopen v8 segmented-upload example). Whether a PJI drive answers it is
        UNKNOWN (docs/ACCEPTANCE.md step 60); the UART link has no such register and aborts."""
        return self._sdo.read_string(0x3082, 0)

    def read_error_history(self) -> list["_nmt.ErrorHistoryEntry"]:
        """1003h entries, newest first. The count is capped at 16 sub-indices (01h..10h)."""
        count = min(self._sdo.read_u8(0x1003, 0), 16)
        out = []
        for sub in range(1, count + 1):
            raw = self._sdo.read_u32(0x1003, sub)
            out.append(_nmt.ErrorHistoryEntry(raw >> 16, raw & 0xFFFF, raw))
        return out

    def clear_error_history(self, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("clear_error_history needs confirm=True")
        with self._op_lock:
            self._check_writable()
            self._download(0x1003, 0, 0, "clear 1003h error history", size=1)

    def read_heartbeat_time(self) -> int:
        """1017h producer heartbeat time in ms; 0 means the drive sends no heartbeat."""
        return self._sdo.read_u16(0x1017, 0)

    def set_heartbeat_time(self, ms: int, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("set_heartbeat_time needs confirm=True")
        if isinstance(ms, bool) or not isinstance(ms, int) or not 0 <= ms <= 0xFFFF:
            raise ConfigError(f"heartbeat time {ms!r} outside 0..65535 ms")
        with self._op_lock:
            self._check_writable()
            self._download(0x1017, 0, ms, f"heartbeat time {ms} ms")
            back = self._sdo.read_u16(0x1017, 0)
            if back != ms:
                raise ReadbackMismatchError(f"node {self.node} 1017h: wrote {ms}, read back {back}")

    # PDO (CANopen v8 §5, §16). Never call SDO from the RX thread: TPDO decoding uses cached mappings only.
    def _pdo_generation(self) -> int:
        with self._cond:
            return self._pdo_gen

    def _remember_mapping(self, kind: str, n: int, mapping: "_pdo.PdoMapping", generation: int) -> None:
        """Cache a mapping only if no reset or mapping change happened since `generation` was taken.
        Signed fields: the .ddi2 monitor registers and the signed CiA 402 objects (6064h, 60FFh, ...)."""
        from .cia402 import OBJECTS

        signed = {(e.index, e.sub) for e in mapping.entries if OBJECTS.get(e.index, (0, False))[1]}
        if self._driver is not _UNSET and self._driver is not None:
            signed.update(_monitor_signed(self._driver))
        signed = frozenset(signed)
        with self._cond:
            if self._pdo_gen == generation:
                self._pdo_maps[(kind, n)] = (mapping, signed)

    def read_pdo(self, kind: str, n: int) -> "_pdo.PdoConfig":
        _pdo.check(kind, n)
        comm, mp = _pdo.COMM_BASE[kind] + n - 1, _pdo.MAP_BASE[kind] + n - 1

        def optional(read, index, sub):
            try:
                return read(index, sub)
            except SdoAbortError:
                return None

        self.driver  # load the DRIVERLIST file now (user thread) so TPDO decoding knows signed fields
        with self._op_lock:  # no set_pdo_mapping in between the count and the entries
            generation = self._pdo_generation()
            try:
                cob_id = optional(self._sdo.read_u32, comm, 1)
                count = optional(self._sdo.read_u8, mp, 0)
                mapping = None
                if count is not None:
                    if count > _pdo.MAX_ENTRIES:
                        raise SdoProtocolError(f"node {self.node}: {kind}{n} mapping count {count} > 8")
                    mapping = _pdo.PdoMapping(
                        tuple(_pdo.MapEntry.from_u32(self._sdo.read_u32(mp, s)) for s in range(1, count + 1))
                    )
            except BaseException:
                with self._cond:  # an older cached mapping may no longer hold
                    self._pdo_maps.pop((kind, n), None)
                raise
            default = _pdo.default_cob_id(kind, n, self.node)
            if cob_id is None or cob_id & 0x1FFFFFFF != default:
                # The SDK sends RPDOs and listens for TPDOs on the default COB-ID only: never use this mapping
                # (also when the COB-ID could not be read)
                if cob_id is not None:
                    log.warning(
                        "node %d: %s%d COB-ID %#x is not the default %#x", self.node, kind, n, cob_id, default
                    )
                with self._cond:
                    self._pdo_maps.pop((kind, n), None)
            elif mapping is not None:
                self._remember_mapping(kind, n, mapping, generation)
        return _pdo.PdoConfig(
            kind,
            n,
            cob_id,
            optional(self._sdo.read_u8, comm, 2),
            optional(self._sdo.read_u16, comm, 3),
            optional(self._sdo.read_u16, comm, 5),
            optional(self._sdo.read_u8, comm, 6),
            mapping,
        )

    def read_all_pdo(self) -> list["_pdo.PdoConfig"]:
        return [self.read_pdo(kind, n) for kind in _pdo.KINDS for n in range(1, 5)]

    def set_pdo_mapping(self, kind: str, n: int, entries, *, confirm: bool = False) -> None:
        """§16 procedure: sub 00h = 0, write entries, sub 00h = count. Operator-only on hardware."""
        if not confirm:
            raise SafetyError("set_pdo_mapping needs confirm=True")
        _pdo.check(kind, n)
        mapping = _pdo.PdoMapping(tuple(entries))
        mp = _pdo.MAP_BASE[kind] + n - 1
        self.driver  # signed fields for TPDO decoding
        with self._op_lock:
            self._check_writable()
            with self._cond:
                self._pdo_maps.pop((kind, n), None)  # unknown until the procedure completes
                self._pdo_gen += 1
                generation = self._pdo_gen
            self._download(mp, 0, 0, f"{kind}{n} mapping count = 0", size=1)
            try:
                for sub, e in enumerate(mapping.entries, 1):
                    self._download(mp, sub, e.to_u32(), f"{kind}{n} mapping {sub}", size=4)
                self._download(mp, 0, len(mapping.entries), f"{kind}{n} mapping count", size=1)
            except DexmartError as exc:
                exc.add_note(
                    f"{kind}{n} mapping count may be left at 0: that PDO is disabled until set again"
                )
                raise
            self._remember_mapping(kind, n, mapping, generation)

    def set_tpdo_timing(
        self,
        n: int,
        transmission_type: int,
        *,
        inhibit: int | None = None,
        event_time: int | None = None,
        confirm: bool = False,
    ) -> None:
        if not confirm:
            raise SafetyError("set_tpdo_timing needs confirm=True")
        _pdo.check("tpdo", n)
        if not (0 <= transmission_type <= 0xF0 or transmission_type in (0xFE, 0xFF)):
            raise ConfigError(f"transmission type {transmission_type:#x} not supported (§5.1)")
        for name, v in (("inhibit", inhibit), ("event_time", event_time)):
            if v is not None and (isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 0xFFFF):
                raise ConfigError(f"{name} {v!r} outside 0..65535")
        comm = _pdo.COMM_BASE["tpdo"] + n - 1
        with self._op_lock:
            self._check_writable()
            self._download(comm, 2, transmission_type, f"tpdo{n} transmission type", size=1)
            if inhibit is not None:
                self._download(comm, 3, inhibit, f"tpdo{n} inhibit")
            if event_time is not None:
                self._download(comm, 5, event_time, f"tpdo{n} event time")

    def _on_tpdo(self, n: int, frame: Frame) -> None:  # RX thread
        with self._cond:
            known = self._pdo_maps.get(("tpdo", n))
            values, note = None, ""
            if known is None:
                note = "mapping unknown: call read_pdo('tpdo', n)"
            elif len(frame.data) != known[0].length:
                note = (
                    f"length {len(frame.data)} != mapping length {known[0].length}; mapping may have changed"
                )
            else:
                values = known[0].unpack(frame.data, known[1])
            self._tpdo_seq[n] += 1
            self._tpdo[n] = _pdo.TpdoSample(
                n, values, frame.data.hex(" "), time.monotonic(), self._tpdo_seq[n], note
            )
            self._cond.notify_all()

    def tpdo(self, n: int) -> "_pdo.TpdoSample | None":
        with self._cond:
            return self._tpdo.get(n)

    def wait_tpdo(self, n: int, timeout: float, after_seq: int = 0) -> "_pdo.TpdoSample":
        _pdo.check("tpdo", n)
        return self._wait(lambda: self._tpdo.get(n), timeout, after_seq, f"TPDO{n}")

    def send_rpdo(self, n: int, values, *, confirm: bool = False, signed=None) -> None:
        """Pack with the mapping read or written in this session and send once. Operator-only on hardware.
        close() sends MIT FD to motors that sent RPDOs; whether FD stops RPDO-commanded motion is UNKNOWN,
        so Multi-Drive and CiA 402 objects register their own stop for close(). A mapping with a CiA 402
        controlword, mode or target (6040h, 6060h, 60FFh, 6071h, 607Ah) needs cia402().prepare() first, is
        refused after a stop and makes close() send disable voltage. The SDK does not range-check those
        values (no velocity or torque cap here), and a mapped 6060h can change the mode while operation is
        enabled (set_mode() refuses that; what the drive then does is UNKNOWN)."""
        self._send_rpdo(n, list(values), confirm=confirm, signed=signed)  # read once: packed and gated

    def _send_rpdo(self, n, values, *, confirm, signed, expect_mapping=None, multidrive=False) -> None:
        """multidrive=True is the Multi-Drive object's private path: it applies its own speed limit and stop."""
        if not confirm:
            raise SafetyError("send_rpdo needs confirm=True: an RPDO can carry motion commands")
        _pdo.check("rpdo", n)
        with self._op_lock:
            with self._cond:
                known = self._pdo_maps.get(("rpdo", n))
            if known is None:
                raise SafetyError(
                    f"RPDO{n} mapping unknown: call read_pdo('rpdo', {n}) or set_pdo_mapping() first"
                )
            if expect_mapping is not None and known[0] != expect_mapping:
                raise SafetyError(f"RPDO{n} mapping changed since prepare(): call prepare() again")
            data = known[0].pack(values, signed)
            params = sorted({f"{e.index:04X}h" for e in known[0].entries if e.index in _PARAMETER_OBJECTS})
            if params:
                raise SafetyError(
                    f"RPDO{n} maps drive parameter objects ({', '.join(params)}): write parameters with "
                    "write_raw() / write_many(), which check Max/Min and read back; remap the RPDO first"
                )
            if not multidrive and not _send_rpdo_allowed(known[0], values):
                raise SafetyError(
                    f"RPDO{n} carries Multi-Drive commands: use multidrive() or multidrive_lite(), which "
                    "apply the speed limit and send FREE before NMT and at close()"
                )
            self._check_writable()
            cia = None
            if any(e.index in _CIA402_COMMANDS for e in known[0].entries):
                cia = self.cia402()
                if not cia.prepared:
                    raise SafetyError(
                        f"RPDO{n} carries CiA 402 commands: call cia402().prepare() first (01-11 = 5)"
                    )
                if cia._stopped:
                    raise SafetyError(
                        f"RPDO{n} carries CiA 402 commands after a stop: enable_operation() first"
                    )
                self._require_control()  # again at the action, as Cia402._write
            x = [v for e, v in zip(known[0].entries, values) if e.index == NET_IO_X]
            if len(x) > 1:
                raise SafetyError(f"RPDO{n} maps Net IO X (3014h) more than once: remap the RPDO first")
            with self._net_io_x(x[0]) if x else contextlib.nullcontext():
                self.enable_attempted = True
                if cia is not None:
                    # 6040h can switch on and enable operation (CANopen v8 §17.1.4.1): close() sends disable voltage
                    cia.enabled = True
                    self._register_stop(cia._stop_on_close)
                try:
                    with self._unknown_result_blocks_writes():
                        self._session.send(Frame(_pdo.default_cob_id("rpdo", n, self.node), data))
                finally:
                    if cia is not None:
                        cia.resend_stop_after_racing_write()

    # Multi-Drive (CANopen v8 §15)
    def multidrive(self):
        from .multidrive import MultiDrive

        if self._multidrive is None:
            self._multidrive = MultiDrive(self)
        return self._multidrive

    def multidrive_lite(self):
        from .multidrive import MultiDrive

        if self._multidrive_lite is None:
            self._multidrive_lite = MultiDrive(self, lite=True)
        return self._multidrive_lite

    def cia402(self):
        from .cia402 import Cia402

        if self._cia402 is None:
            self._cia402 = Cia402(self)
        return self._cia402

    def _register_stop(self, action) -> None:
        if action not in self._stop_actions:
            self._stop_actions.append(action)

    @property
    def stop_count(self) -> int:
        """Stops this SDK has issued for this motor: every FD (disable(), the watchdog), Multi-Drive stop
        command, CiA 402 stop word, Net IO X = 0 and run_stop_actions() call, each counted before its
        frame. Two readings that differ had a stop between them, whoever asked for it; a stop of another
        motor never moves it."""
        return self._stop_gen

    def _count_stop(self) -> None:
        with self._stop_gen_lock:
            self._stop_gen += 1

    def run_stop_actions(self, *, sdo: bool | None = None) -> list[str]:
        """Best-effort stops registered by Multi-Drive / CiA 402 objects. Returns the errors, never raises.
        sdo=False runs only the single-frame stops (Multi-Drive FREE), sdo=True only the SDO ones (CiA 402 and
        Net IO X = 0, which can wait for a reply), None all of them."""
        self._count_stop()
        errors = []
        for action in list(self._stop_actions):
            owner = getattr(action, "__self__", None)
            if sdo is not None and (owner is self._cia402 or owner is self) != sdo:
                continue
            try:
                action()
            except Exception as exc:  # cleanup must try every action
                errors.append(f"{type(exc).__name__}: {exc}")
        return errors

    def _check_batch_node_id(self, values: dict[str, int]) -> None:
        node_id = values.get(NODE_ID_PARAM)
        if node_id is not None and (node_id or 1) != self.node:  # 0 means id 1 (parameter file note)
            raise SafetyError(
                f"{NODE_ID_PARAM} (CAN node id) = {node_id} differs from node {self.node}: a batch write would give "
                "two drives the same id after the power cycle; change the id alone with write_raw()"
            )

    def _check_rule(self, entry: Entry, *, page_select: bool = False) -> None:
        """page_select: read_dynamic()'s 09-17 write, past write_refusal (K04MDS2 and F02MDA2 files mark 09-17
        reserved yet list dynamic pages) but not past the published-file rule: the pages come from the file."""
        reason = None if page_select else write_refusal(entry, self.access_level)
        driver = self._require_driver()
        if reason is None and not driver.published and self.access_level < ENGINEER_LEVEL:
            reason = (
                f"{entry.id}: the parameter file {driver.source} is not a published file; "
                f"writes from it need access level {ENGINEER_LEVEL}"
            )
        if reason:
            raise SafetyError(f"node {self.node}: {reason}")

    def _check_net_io_row(self, param: ParamId, target: str) -> None:
        if self._net_io_written and target in WRITE_TARGETS and _is_net_io_input_row(param):
            raise SafetyError(
                f"node {self.node}: {param} is not written while Net IO X may be on; "
                "clear X first (an acknowledged X = 0, or a stop), then write"
            )

    def _check_row_writable(self, pid: str, raw: int, target: str) -> None:
        entry = self.param_info(pid)
        self._check_rule(entry)
        raw = entry.check_raw(raw)
        param = ParamId.parse(pid)
        self._check_net_io_row(param, target)
        index, sub = param.address(target)
        self._check_mask(pid, entry.writable_mask, index, sub, raw)
        if entry.check_drive_range:
            self._check_drive_range(pid, raw)

    def check_many(self, values: dict[str, int], target: str) -> dict[str, DexmartError]:
        """The rows write_many(values, target) would refuse before its first frame, each with the error it
        would raise; {} when all pass. Reads only (current value of a masked row, the drive's own Max/Min).
        Whatever refuses the whole batch (no DRIVERLIST file, an earlier unknown result, a closing session)
        raises, and so does a failed read."""
        if target not in WRITE_TARGETS:
            raise ConfigError(f"writes go to 'ram' or 'eep', not {target!r}")
        refused: dict[str, DexmartError] = {}
        with self._op_lock:
            self._check_writable()
            self._require_driver()
            for pid, raw in sorted(values.items()):
                try:
                    if pid == NODE_ID_PARAM:  # write_many's order: the file's range, then the id rule
                        self.param_info(pid).check_raw(raw)
                        self._check_batch_node_id(values)
                    self._check_row_writable(pid, raw, target)
                except (ConfigError, SafetyError) as exc:
                    refused[pid] = exc
        return refused

    def write_many(
        self,
        values: dict[str, int],
        target: str,
        *,
        confirm: bool = False,
        skip_unchanged: bool = True,
        stop=None,
        driver: DriverFile | None = None,
    ) -> list[WriteResult]:
        """Write raw values in id order. Everything is validated before the first frame; stops at the first failure.
        stop: optional callable checked before each row; when it returns True the remaining rows are not_run
        (the HMI passes its emergency-stop check). driver: as write_raw(), checked for every row."""
        if target not in WRITE_TARGETS:
            raise ConfigError(f"writes go to 'ram' or 'eep', not {target!r}")
        if target == "eep" and not confirm:
            raise SafetyError("EEPROM write needs confirm=True")
        plan = [(pid, self.param_info(pid).check_raw(raw)) for pid, raw in sorted(values.items())]
        self._check_batch_node_id(values)
        with self._op_lock:  # every gate is checked before the first download
            self._check_pinned_locked(driver, "the batch")
            self._check_writable()
            for pid, raw in plan:
                self._check_row_writable(pid, raw, target)
        results: list[WriteResult] = []
        for n, (pid, raw) in enumerate(plan):
            if stop is not None and stop():
                results.extend(WriteResult(p, "not_run", r) for p, r in plan[n:])
                break
            try:
                if skip_unchanged and self.read_raw(pid, target) == raw:
                    results.append(WriteResult(pid, "unchanged", raw))
                    continue
                self._write(pid, raw, target, confirm=confirm, stop=stop, driver=driver)
                results.append(WriteResult(pid, "written", raw))
            except _Stopped:
                results.extend(WriteResult(p, "not_run", r) for p, r in plan[n:])
                break
            except DexmartError as exc:
                results.append(WriteResult(pid, "failed", raw, str(exc)))
                results.extend(WriteResult(p, "not_run", r) for p, r in plan[n + 1 :])
                break
        return results

    # MIT control
    @property
    def mit_capable(self) -> bool:
        """MIT v7 §1.4: only 0x01-0x0F, 0x21-0x2F, 0x41-0x4F, 0x61-0x6F can use MIT; others are SDO only."""
        return self.node in mit.VALID_MOTOR_IDS

    def _require_mit_id(self) -> None:
        if not self.mit_capable:
            raise ConfigError(
                f"node {self.node} cannot use MIT (valid ids 0x01-0x0F, 0x21-0x2F, 0x41-0x4F, 0x61-0x6F); "
                "SDO access still works"
            )

    @property
    def limits(self) -> mit.MitLimits | None:
        return self._limits

    def prepare(self) -> mit.MitLimits:
        """Check identity and RAM control mode, then read the MIT ranges used for encoding."""
        self._require_mit_id()
        with self._op_lock:
            return self._prepare_locked()

    def _prepare_locked(self) -> mit.MitLimits:
        self._require_can("MIT")
        self._require_control()
        generation = self._mode_generation()
        self._require_mode_applied()
        mode = self.read_raw("01-11", "ram")
        if mode != mit.MIT_CONTROL_MODE:
            raise SafetyError(
                f"node {self.node}: RAM 01-11 = {mode}; MIT control needs {mit.MIT_CONTROL_MODE}"
            )
        limits = mit.MitLimits.from_raw(*(self.read_raw(pid, "ram") for pid in LIMIT_PARAMS))
        with self._cond:
            if self._mode_gen != generation:  # e.g. a boot-up arrived during the reads
                raise SafetyError(f"node {self.node}: 01-11 may have changed during prepare(); call it again")
            self._limits = limits
            self._state = None
        return limits

    def _require_prepared(self) -> mit.MitLimits:
        limits = self._limits
        if limits is None:
            raise SafetyError(f"node {self.node}: call prepare() first (again after any parameter write)")
        return limits

    def enable(self) -> None:
        """Send Enter Motor Mode once. Acceptance by the drive is not confirmed. Arms the watchdog."""
        self._require_mit_id()
        with self._op_lock:
            self._require_prepared()
            self._require_control()  # again at the action: the file may have changed since prepare()
            self.enable_attempted = True  # set before sending: the outcome may be unknown
            self._arm_watchdog(enabling=True)
            self._session.send(Frame(self.node, mit.ENTER_MOTOR_MODE))
            with self._cond:  # a disable() between the arm and the FC disarmed it: the FC is out now, re-arm
                self._mit_active = True
                self._start_countdown()

    def disable(self) -> None:
        """Send Exit Motor Mode once, even after an RX failure. Not a hardware stop; not acknowledged."""
        # Send first: if it raises, the armed watchdog or its retry loop keeps trying to send FD. An enable()
        # racing this keeps its watchdog: enable() re-arms after its FC.
        self._count_stop()
        if not self.mit_capable:
            return  # MIT was never possible on this id; an FD here would spoof another motor's reply id
        with self._cond:
            gen = self._enable_gen
        self._session.send_best_effort(Frame(self.node, mit.EXIT_MOTOR_MODE))
        with self._cond:
            if self._enable_gen == gen:  # no enable() since: the drive is disabled, so disarm
                self._wd_deadline = None
                self._mit_active = False
                self.watchdog_tripped = False  # the zero-gain MIT while disabled is allowed again
            self._cond.notify_all()

    @property
    def mit_on(self) -> bool:
        """FC or a MIT frame sent and no FD since (disable() or the watchdog's)."""
        with self._cond:
            return self._mit_active

    # watchdog: the drive's own CAN timeout (05-23) is off by default and any SDO traffic resets it
    @property
    def watchdog(self) -> float | None:
        return self._watchdog

    def set_watchdog(self, seconds: float | None) -> None:
        """Seconds without send_mit (after enable or send_mit) before the SDK sends FD; None turns it off."""
        if seconds is not None and (
            isinstance(seconds, bool) or not isinstance(seconds, int | float) or not 0 < seconds <= 10
        ):
            raise ConfigError(f"watchdog must be None or 0 < seconds <= 10, not {seconds!r}")
        with self._cond:
            self._watchdog = seconds
            if seconds is None:
                self._wd_deadline = None
            elif self._wd_deadline is not None or self._mit_active:
                self._start_countdown()  # also arms a watchdog turned on after enable() or send_mit
            self._cond.notify_all()

    def _arm_watchdog(self, *, enabling: bool) -> float | None:
        """Check the trip latch, then (re)start the countdown, as one step under _cond. enable() clears the
        latch; send_mit is refused while it is set. Returns the deadline before this call."""
        with self._cond:
            if enabling:
                self._enable_gen += 1
                self.watchdog_tripped = False
            elif self.watchdog_tripped:
                raise SafetyError(
                    f"node {self.node}: the watchdog sent Exit Motor Mode; call enable() to continue, "
                    "or disable() to send zero-gain MIT frames while disabled"
                )
            previous = self._wd_deadline
            self._mit_active = True
            self._start_countdown()
            return previous

    def _start_countdown(self) -> None:  # under _cond
        if self._watchdog is None:
            return
        self._wd_deadline = time.monotonic() + self._watchdog
        if self._wd_thread is None:
            thread = threading.Thread(
                target=self._watchdog_loop, name=f"dexmart-watchdog-{self.node}", daemon=True
            )
            thread.start()  # if this raises, _wd_thread stays None and the next arm tries again
            self._wd_thread = thread
        self._cond.notify_all()

    def _watchdog_loop(self) -> None:
        with self._cond:
            while True:
                deadline = self._wd_deadline
                if deadline is None:
                    self._wd_thread = None
                    return
                now = time.monotonic()
                if now >= deadline:
                    self._wd_deadline = None
                    self._wd_thread = None
                    self.watchdog_tripped = True
                    self._count_stop()
                    gen = self._enable_gen
                    break
                self._cond.wait(deadline - now)
        log.warning("node %d: no send_mit for %ss; watchdog sends Exit Motor Mode", self.node, self._watchdog)
        delay, failures = 0.01, 0
        while True:
            with self._cond:
                if not self.watchdog_tripped:
                    return  # disable() or enable() took over (also before the first FD)
            try:
                self._session.send_best_effort(Frame(self.node, mit.EXIT_MOTOR_MODE))
                with self._cond:
                    if self._enable_gen == gen:
                        self._mit_active = False
                if failures:
                    log.warning(
                        "node %d: watchdog Exit Motor Mode sent after %d failures", self.node, failures
                    )
                return
            except SessionClosedError:
                log.warning("node %d: session closed before the watchdog Exit Motor Mode went out", self.node)
                return  # Controller.close() sent its own FD unless that failed too (then logged there)
            except Exception as exc:  # e.g. ENOBUFS: the motor still holds its last command, so retry
                if failures % 50 == 0:  # first failure, then about every 5 s
                    log.warning("node %d: watchdog Exit Motor Mode not sent (%s); retrying", self.node, exc)
                failures += 1
            with self._cond:
                if not self.watchdog_tripped:
                    return  # disable() or enable() took over
                self._cond.wait(delay)
            delay = min(delay * 2, 0.1)

    def set_zero(self, *, confirm: bool = False, in_motor_mode: bool = False) -> None:
        """FE. Refused in motor mode (FC or a MIT frame sent, no FD since): with Kp set the new zero is a
        position step. in_motor_mode=True: the caller sent a zero-gain MIT frame first (bench measurements)."""
        if not confirm:
            raise SafetyError("set_zero needs confirm=True")
        self._require_mit_id()
        with self._op_lock:
            if self.mit_on and not in_motor_mode:
                raise SafetyError(f"node {self.node}: set_zero in motor mode; send FD (disable) first")
            self._require_prepared()
            self._session.send(Frame(self.node, mit.SET_ZERO))

    def send_mit(
        self, pos: float, vel: float, kp: float, kd: float, tau: float, *, blocking: bool = True
    ) -> None:
        """Send one MIT frame. No repeat: the caller's loop sets the rate.

        tau is capped at the model's peak torque, but that caps only the feed-forward term: the drive adds
        kp*(pos - p) + kd*(vel - v), which this SDK does not limit. send_mit waits for _op_lock, which
        parameter writes, prepare(), read_pdo() and the other SDO calls of this motor hold for their whole
        exchange: an SDO timeout there (sdo_timeout, 1 s default) can outlast the watchdog, which then sends FD.
        Do not mix those calls into a MIT loop on the same motor. blocking=False raises BusyError instead of
        waiting for _op_lock (used by Controller.send_mit_many)."""
        self._require_mit_id()
        if not self._op_lock.acquire(blocking=blocking):
            raise BusyError(f"node {self.node}: busy with an SDO exchange; MIT frame not sent")
        try:
            limits = self._require_prepared()
            data = mit.encode_command(pos, vel, kp, kd, tau, limits)  # rejects NaN, Inf, out of range
            if abs(tau) > self.model.peak_torque_nm:
                raise SafetyError(
                    f"tau={tau} exceeds {self.model.name} peak torque {self.model.peak_torque_nm} Nm"
                )
            if data[:7] == mit.COMMAND_PREFIX:
                # FF×7 FC/FD/FE are enter/exit/set-zero; other endings are undocumented. Never send them.
                raise SafetyError(f"MIT values encode to a command frame {data.hex(' ')}; refused")
            # Armed even without enable(): a MIT frame can act on a drive enabled elsewhere.
            previous = self._arm_watchdog(enabling=False)  # refuses after a trip until enable() or disable()
            self.enable_attempted = True
            try:
                self._session.send(Frame(self.node, data))
            except BaseException:
                with self._cond:  # a frame that was not sent does not feed the watchdog
                    if previous is not None and self._wd_deadline is not None:
                        self._wd_deadline = min(self._wd_deadline, previous)
                        self._cond.notify_all()
                raise
        finally:
            self._op_lock.release()

    # feedback
    def _on_feedback(self, frame: Frame) -> None:  # RX thread
        with self._cond:
            limits = self._limits
            if limits is None:
                return  # ranges unknown: decoding would give wrong numbers
            try:
                fb = mit.decode_feedback(frame.data, limits)
            except ConfigError as exc:
                self._malformed("MIT feedback", exc)
                return
            self._seq += 1
            self._state = MotorState(
                fb.pos,
                fb.vel,
                fb.tau,
                fb.error_code,
                fb.error_name,
                fb.mos_temp_raw,
                fb.motor_temp_raw,
                time.monotonic(),
                self._seq,
            )
            self._cond.notify_all()

    @property
    def state(self) -> MotorState | None:
        with self._cond:
            return self._state

    def wait_state(self, timeout: float, after_seq: int = 0) -> MotorState:
        """Block until feedback with seq > after_seq arrives."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._state is None or self._state.seq <= after_seq:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise StaleStateError(f"node {self.node}: no MIT feedback within {timeout}s")
                self._cond.wait(left)
            return self._state

    def fresh_state(self, max_age: float) -> MotorState:
        """Last feedback if it is newer than max_age seconds and reports no error."""
        state = self.state
        if state is None or state.age > max_age:
            raise StaleStateError(f"node {self.node}: no MIT feedback in the last {max_age}s")
        if state.error_code:
            raise MotorFaultError(state)
        return state
