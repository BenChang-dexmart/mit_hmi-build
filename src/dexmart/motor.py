"""One drive on the bus: identity, parameters, MIT control. All SDK safety rules live here."""

import collections
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from . import mit
from . import monitor as _monitor
from . import nmt as _nmt
from . import pdo as _pdo
from .catalog import Entry, build_catalog
from .driverlist import DriverFile, driver_file_for
from .errors import (
    ConfigError,
    DexmartError,
    MotorFaultError,
    ReadbackMismatchError,
    SafetyError,
    SdoAbortError,
    SdoProtocolError,
    SdoTimeoutError,
    SessionClosedError,
    StaleStateError,
)
from .frame import Frame
from .models import ModelSpec
from .params import READ_TARGETS, WRITE_TARGETS, ParamId, ParamSpec
from .sdo import SdoClient
from .snapshot import Snapshot

log = logging.getLogger(__name__)

LIMIT_PARAMS = ("07-23", "07-24", "07-25")
WATCHDOG_DEFAULT = 0.1  # s without send_mit after enable before the SDK sends FD (user decision 2026-10-05)
MAINTENANCE_INDEX = 0x300A  # CANopen v8 §14.3, write-only, sub 00h
ALARM_RESET, CLEAR_ALARM_HISTORY, CLEAR_COM_ERROR_HISTORY, CONFIGURE = 0x0000, 0x0022, 0x0026, 0x0027
NET_IO_X, NET_IO_Y = 0x3014, 0x301E  # VAR objects, sub 00h
_UNSET = object()


def _monitor_signed(driver: DriverFile):
    """(index, sub) of signed monitor registers, from the .ddi2 file."""
    from .driverlist import modbus_to_sdo

    for item in driver.monitor_user + driver.monitor_engineer:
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
        if node not in mit.VALID_MOTOR_IDS:
            raise ConfigError(
                f"node 0x{node:02X} is not a valid MIT motor_id (0x01-0x0F, 0x21-0x2F, 0x41-0x4F, 0x61-0x6F)"
            )
        self.node = node
        self.model = model
        self.enable_attempted = False
        self._session = session
        self._params = params
        self._sdo = SdoClient(session.sdo_exchange, node, session.node_lock(node), send=session.sdo_send)
        self._identity: Identity | None = None
        self._driver = _UNSET  # DriverFile | None once the identity is known
        self._catalog: dict[str, Entry] | None = None
        self._limits: mit.MitLimits | None = None
        self._write_blocked = False
        self._state: MotorState | None = None
        self._seq = 0
        self._cond = threading.Condition()
        self._watchdog: float | None = None
        self._wd_deadline: float | None = None  # armed while not None
        self._wd_thread: threading.Thread | None = None
        self.watchdog_tripped = False
        self._enable_gen = 0  # bumped by enable(): disable() does not disarm an enable() that followed its FD
        self.malformed_frames = 0  # EMCY/heartbeat frames dropped as malformed
        self._mode_gen = 0  # bumped whenever RAM 01-11 may have changed (see _invalidate_modes)
        self.set_watchdog(watchdog)
        # Serializes prepare/write_param/enable/set_zero/send_mit so a control frame is never encoded
        # with ranges that a concurrent write has made stale. disable() stays lock-free.
        self._op_lock = threading.RLock()
        self._dynamic_lock = threading.Lock()  # page select + page read as one step
        session.subscribe(mit.feedback_id(node), self._on_feedback)
        self._emcy: collections.deque = collections.deque(maxlen=64)
        self._emcy_seq = 0
        self._heartbeat: _nmt.Heartbeat | None = None
        self._hb_seq = 0
        session.subscribe(_nmt.EMCY_BASE + node, self._on_emcy)
        session.subscribe(_nmt.HEARTBEAT_BASE + node, self._on_heartbeat)
        self._stop_actions: list = []  # best-effort stops run by Controller.close (Multi-Drive, CiA 402)
        self._multidrive = None
        self._cia402 = None
        self._multidrive_lite = None
        self._pdo_maps: dict[tuple[str, int], tuple[_pdo.PdoMapping, frozenset]] = {}
        self._pdo_gen = 0  # bumped by every reset and mapping change; stale reads must not be cached
        self._tpdo: dict[int, _pdo.TpdoSample] = {}
        self._tpdo_seq = {1: 0, 2: 0, 3: 0, 4: 0}
        for n in range(1, 5):
            session.subscribe(_pdo.default_cob_id("tpdo", n, node), lambda f, n=n: self._on_tpdo(n, f))

    # identity
    @property
    def identity(self) -> Identity:
        if self._identity is None:
            self._identity = Identity(
                *(self._sdo.read_string(index, 0) for index in (0x1008, 0x1009, 0x100A))
            )
        return self._identity

    def _require_verified(self) -> None:
        ident = self.identity
        if self.model.device_names and ident.device_name not in self.model.device_names:
            raise SafetyError(
                f"node {self.node}: device {ident.device_name!r} is not listed for {self.model.name} "
                f"{list(self.model.device_names)}"
            )
        if ident.firmware_version not in self.model.verified_firmware:
            raise SafetyError(
                f"node {self.node}: firmware {ident.firmware_version!r} is not in {self.model.name} "
                "verified_firmware; the motor is read-only until it is added to models.json"
            )

    # parameters
    @property
    def driver(self) -> DriverFile | None:
        """DRIVERLIST file for this drive's exact firmware, or None (then only read_raw is available)."""
        if self._driver is _UNSET:
            driver = driver_file_for(self.identity.firmware_version)
            self._catalog = build_catalog(driver, self._params) if driver else None
            self._driver = driver
        return self._driver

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

    def param_info(self, pid: str) -> Entry:
        ParamId.parse(pid)
        self._require_driver()
        return self._catalog[pid]

    def read_raw(self, pid: str, target: str) -> int:
        return self._sdo.read_u16(*ParamId.parse(pid).address(target))

    def read_param(self, pid: str, target: str) -> float | int:
        return self.param_info(pid).to_value(self.read_raw(pid, target))

    def write_param(self, pid: str, value: float, target: str, *, confirm: bool = False) -> int:
        """Write an engineering value within the DRIVERLIST range, then read it back. Returns the raw value."""
        return self._write(pid, self.param_info(pid).to_raw(value), target, confirm=confirm)

    def write_raw(self, pid: str, raw: int, target: str, *, confirm: bool = False) -> int:
        """Write a raw register value within the DRIVERLIST range, then read it back."""
        return self._write(pid, self.param_info(pid).check_raw(raw), target, confirm=confirm)

    def _write(self, pid: str, raw: int, target: str, *, confirm: bool, invalidate: bool = True) -> int:
        if target not in WRITE_TARGETS:
            raise ConfigError(f"writes go to 'ram' or 'eep', not {target!r}")
        if target == "eep" and not confirm:
            raise SafetyError("EEPROM write needs confirm=True")
        index, sub = ParamId.parse(pid).address(target)
        mask = self._catalog[pid].writable_mask
        with self._op_lock:
            return self._write_locked(pid, mask, index, sub, raw, target, invalidate)

    def _check_writable(self) -> None:
        """Gates shared by every gated SDO download: session not closing, no earlier unknown result,
        verified firmware. Stop paths (CiA 402 stop words) do not come through here."""
        if self._session._control_stopped.is_set():
            raise SessionClosedError("session is closing; SDO writes are refused")
        if self._write_blocked:
            raise SafetyError(
                f"node {self.node}: an earlier write ended with its result unknown; "
                "create a new Controller and re-read before writing"
            )
        self._require_verified()

    def _download(self, index: int, sub: int, value: int, what: str, size: int = 2) -> None:
        """SDO download. Any failure except an SDO abort leaves the result unknown and blocks writes."""
        write = {1: self._sdo.write_u8, 2: self._sdo.write_u16, 4: self._sdo.write_u32}[size]
        try:
            write(index, sub, value)
        except SdoAbortError:
            raise  # the drive refused the write: nothing was written
        except SdoTimeoutError as exc:
            self._write_blocked = True
            raise SdoTimeoutError(
                f"node {self.node}: {what} timed out, result unknown; do not retry. Reconnect and re-read."
            ) from exc
        except BaseException:
            self._write_blocked = True  # any other failure also leaves the write result unknown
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

    def _write_locked(
        self, pid: str, mask: int, index: int, sub: int, raw: int, target: str, invalidate: bool
    ) -> int:
        self._check_writable()
        self._check_mask(pid, mask, index, sub, raw)
        if self._catalog[pid].check_drive_range:
            self._check_drive_range(pid, raw)
        if pid == "01-11":
            self._invalidate_modes()
        if invalidate:
            with self._cond:
                self._limits = None  # a write may change the MIT ranges or the mode: prepare() again
        self._download(index, sub, raw, f"write {pid}={raw} to {target}")
        back = self._sdo.read_u16(index, sub)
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
    def _maintenance(self, code: int, *, invalidate: bool = False) -> None:
        with self._op_lock:
            self._check_writable()
            if invalidate:
                with self._cond:
                    self._limits = None
            self._download(MAINTENANCE_INDEX, 0, code, f"maintenance command {code:04X}h")

    def alarm_reset(self) -> None:
        """Send Alarm Reset (300Ah). It does not clear the CAN communication timeout alarm (alarm 21, MIT
        error 0xD) on OMS2 V0100; Controller.nmt_reset_node or a power cycle does (bench 2026-10-05)."""
        self._maintenance(ALARM_RESET)

    def configure(self, *, confirm: bool = False) -> None:
        """Send Configure (0027h): makes RAM values of Apply-C parameters take effect (05-23 on OMS2 V0100,
        bench 2026-10-05). It does not copy RAM to EEP or EEP to RAM. prepare() is cleared."""
        if not confirm:
            raise SafetyError("configure needs confirm=True")
        self._maintenance(CONFIGURE, invalidate=True)
        self._invalidate_modes()  # a pending RAM 01-11 (Apply C) takes effect now

    def clear_alarm_history(self, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("clear_alarm_history needs confirm=True")
        self._maintenance(CLEAR_ALARM_HISTORY)

    def clear_com_error_history(self, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("clear_com_error_history needs confirm=True")
        self._maintenance(CLEAR_COM_ERROR_HISTORY)

    def read_net_io(self) -> tuple[int, int]:
        """(X input word 3014h, Y output word 301Eh)."""
        return self._sdo.read_u16(NET_IO_X, 0), self._sdo.read_u16(NET_IO_Y, 0)

    def write_net_io(self, x: int, *, confirm: bool = False) -> None:
        """Set the Net IO X word. X functions can start motion (09-01..15: FWD, REV, SERVO-ON)."""
        if not confirm:
            raise SafetyError("write_net_io needs confirm=True: X inputs can start the motor")
        if isinstance(x, bool) or not isinstance(x, int) or not 0 <= x <= 0xFFFF:
            raise ConfigError(f"Net IO value {x!r} outside 0..65535")
        with self._op_lock:
            self._check_writable()
            self.enable_attempted = True  # X functions can start the motor; close() then sends FD
            self._download(NET_IO_X, 0, x, f"Net IO X = {x:04X}h")

    # monitoring (.ddi2 pages)
    def read_monitor(self) -> dict[str, "_monitor.Reading"]:
        return _monitor.read_items(self._sdo, self._require_driver().monitor_user)

    def read_monitor_engineer(self) -> dict[str, "_monitor.Reading"]:
        try:
            return _monitor.read_items(self._sdo, self._require_driver().monitor_engineer)
        except SdoAbortError as exc:
            if exc.code != 0x06020000:
                raise
            raise ConfigError(  # OMS2 V0100 aborts 3049h and 304Ah (bench 2026-10-05)
                f"node {self.node}: firmware {self.identity.firmware_version!r} has no engineer monitor "
                f"object ({exc.index:04X}h) over CANopen"
            ) from exc

    def read_alarm_history(self) -> dict[str, "_monitor.Reading"]:
        return _monitor.read_items(self._sdo, self._require_driver().alarm_history)

    def read_com_error_history(self) -> dict[str, "_monitor.Reading"]:
        return _monitor.read_items(self._sdo, self._require_driver().com_error_history)

    def read_warning_history_raw(self) -> list[int]:
        """3047h sub 1..32. The .ddi2 files do not describe this page, so values stay raw."""
        return [self._sdo.read_u16(0x3047, sub) for sub in range(1, 33)]

    def read_diagnosis(self) -> list["_monitor.DiagReading"]:
        return _monitor.read_diagnosis(self._sdo, self._require_driver().diagnosis)

    def read_dynamic(self, page: int) -> dict[str, "_monitor.Reading"]:
        """Select a dynamic page with RAM 09-17, then read 3000h. Does not clear prepare()."""
        driver = self._require_driver()
        if page not in driver.dynamic:
            raise ConfigError(f"page {page} not in {sorted(driver.dynamic)}")
        self._catalog["09-17"].check_raw(page)  # the file limits 09-17 to 0..3
        with self._dynamic_lock:  # another thread must not switch pages between select and read
            if self.read_raw("09-17", "ram") != page:
                self._write("09-17", page, "ram", confirm=False, invalidate=False)
            return _monitor.read_items(self._sdo, driver.dynamic[page])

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

    def _forget_drive_state(self, *, reset: bool) -> None:
        """NMT state changed: cached MIT ranges and feedback no longer hold. After a reset the drive also
        rebuilds its PDO mappings from 01-11 and 09-26 (§16), so cached mappings are dropped too."""
        with self._cond:
            self._limits = None
            self._state = None
            if reset:
                self._pdo_maps.clear()
                self._pdo_gen += 1
        if reset:
            self._invalidate_modes()

    def _invalidate_modes(self) -> None:
        """RAM 01-11 may have changed (reset reloads EEP, or it was written): Multi-Drive and CiA 402 objects
        need prepare() again before motion. Their stop paths keep working."""
        with self._cond:
            self._mode_gen += 1  # a prepare() that read 01-11 before this must not set prepared
        for obj in (self._multidrive, self._multidrive_lite, self._cia402):
            if obj is not None:
                obj.prepared = False

    def _mode_generation(self) -> int:
        with self._cond:
            return self._mode_gen

    def _on_heartbeat(self, frame: Frame) -> None:  # RX thread
        if len(frame.data) != 1:
            self._malformed("heartbeat", ValueError(f"needs 1 byte, got {len(frame.data)}"))
            return
        state = frame.data[0]
        if state == 0x00:  # boot-up: RAM was reloaded from EEP
            self._forget_drive_state(reset=True)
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
        """Cache a mapping only if no reset or mapping change happened since `generation` was taken."""
        signed = frozenset()
        if self._driver is not _UNSET and self._driver is not None:
            signed = frozenset(_monitor_signed(self._driver))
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
            if cob_id is not None and cob_id & 0x1FFFFFFF != default:
                # The SDK sends RPDOs and listens for TPDOs on the default COB-ID only: never use this mapping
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

    def send_rpdo(self, n: int, values, *, confirm: bool = False, expect_mapping=None, signed=None) -> None:
        """Pack with the mapping read or written in this session and send once. Operator-only on hardware.
        close() sends MIT FD to motors that sent RPDOs; whether FD stops RPDO-commanded motion is UNKNOWN,
        so Multi-Drive and CiA 402 objects register their own stop for close()."""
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
            self._check_writable()
            self.enable_attempted = True
            self._session.send(Frame(_pdo.default_cob_id("rpdo", n, self.node), data))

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

    def run_stop_actions(self) -> list[str]:
        """Best-effort stops registered by Multi-Drive / CiA 402 objects. Returns the errors, never raises."""
        errors = []
        for action in list(self._stop_actions):
            try:
                action()
            except Exception as exc:  # cleanup must try every action
                errors.append(f"{type(exc).__name__}: {exc}")
        return errors

    def write_many(
        self, values: dict[str, int], target: str, *, confirm: bool = False, skip_unchanged: bool = True
    ) -> list[WriteResult]:
        """Write raw values in id order. Everything is validated before the first frame; stops at the first failure."""
        if target not in WRITE_TARGETS:
            raise ConfigError(f"writes go to 'ram' or 'eep', not {target!r}")
        if target == "eep" and not confirm:
            raise SafetyError("EEPROM write needs confirm=True")
        plan = [(pid, self.param_info(pid).check_raw(raw)) for pid, raw in sorted(values.items())]
        with self._op_lock:  # every gate is checked before the first download
            self._check_writable()
            for pid, raw in plan:
                index, sub = ParamId.parse(pid).address(target)
                self._check_mask(pid, self._catalog[pid].writable_mask, index, sub, raw)
                if self._catalog[pid].check_drive_range:
                    self._check_drive_range(pid, raw)
        results: list[WriteResult] = []
        for n, (pid, raw) in enumerate(plan):
            try:
                if skip_unchanged and self.read_raw(pid, target) == raw:
                    results.append(WriteResult(pid, "unchanged", raw))
                    continue
                self._write(pid, raw, target, confirm=confirm)
                results.append(WriteResult(pid, "written", raw))
            except DexmartError as exc:
                results.append(WriteResult(pid, "failed", raw, str(exc)))
                results.extend(WriteResult(p, "not_run", r) for p, r in plan[n + 1 :])
                break
        return results

    # MIT control
    @property
    def limits(self) -> mit.MitLimits | None:
        return self._limits

    def prepare(self) -> mit.MitLimits:
        """Check identity and RAM control mode, then read the MIT ranges used for encoding."""
        with self._op_lock:
            return self._prepare_locked()

    def _prepare_locked(self) -> mit.MitLimits:
        self._require_verified()
        mode = self.read_raw("01-11", "ram")
        if mode != mit.MIT_CONTROL_MODE:
            raise SafetyError(
                f"node {self.node}: RAM 01-11 = {mode}; MIT control needs {mit.MIT_CONTROL_MODE}"
            )
        limits = mit.MitLimits.from_raw(*(self.read_raw(pid, "ram") for pid in LIMIT_PARAMS))
        with self._cond:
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
        with self._op_lock:
            self._require_prepared()
            self.enable_attempted = True  # set before sending: the outcome may be unknown
            self._arm_watchdog(enabling=True)
            self._session.send(Frame(self.node, mit.ENTER_MOTOR_MODE))

    def disable(self) -> None:
        """Send Exit Motor Mode once, even after an RX failure. Not a hardware stop; not acknowledged."""
        # Send first: if it raises, the armed watchdog or its retry loop keeps trying to send FD. Lock-free, so
        # an enable() whose FC goes out after this FD but armed before it is left disarmed (inherent, as before).
        with self._cond:
            gen = self._enable_gen
        self._session.send_best_effort(Frame(self.node, mit.EXIT_MOTOR_MODE))
        with self._cond:
            if self._enable_gen == gen:  # no enable() since: the drive is disabled, so disarm
                self._wd_deadline = None
                self.watchdog_tripped = False  # the zero-gain MIT while disabled is allowed again
            self._cond.notify_all()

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
            elif self._wd_deadline is not None:
                self._wd_deadline = time.monotonic() + seconds
            self._cond.notify_all()

    def _arm_watchdog(self, *, enabling: bool) -> None:
        """Check the trip latch, then (re)start the countdown, as one step under _cond. enable() clears the
        latch; send_mit is refused while it is set."""
        with self._cond:
            if enabling:
                self._enable_gen += 1
                self.watchdog_tripped = False
            elif self.watchdog_tripped:
                raise SafetyError(f"node {self.node}: the watchdog sent Exit Motor Mode; call enable() again")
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
                    break
                self._cond.wait(deadline - now)
        log.warning("node %d: no send_mit for %ss; watchdog sends Exit Motor Mode", self.node, self._watchdog)
        delay, failures = 0.01, 0
        while True:
            with self._cond:
                if failures and not self.watchdog_tripped:
                    return  # disable() or enable() took over during the wait
            try:
                self._session.send_best_effort(Frame(self.node, mit.EXIT_MOTOR_MODE))
                if failures:
                    log.warning(
                        "node %d: watchdog Exit Motor Mode sent after %d failures", self.node, failures
                    )
                return
            except SessionClosedError:
                log.warning("node %d: session closed before the watchdog Exit Motor Mode went out", self.node)
                return  # Controller.close() sent its own FD unless that failed too (then logged there)
            except DexmartError as exc:  # e.g. ENOBUFS: the motor still holds its last command, so retry
                if failures % 50 == 0:  # first failure, then about every 5 s
                    log.warning("node %d: watchdog Exit Motor Mode not sent (%s); retrying", self.node, exc)
                failures += 1
            with self._cond:
                if not self.watchdog_tripped:
                    return  # disable() or enable() took over
                self._cond.wait(delay)
            delay = min(delay * 2, 0.1)

    def set_zero(self, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("set_zero needs confirm=True")
        with self._op_lock:
            self._require_prepared()
            self._session.send(Frame(self.node, mit.SET_ZERO))

    def send_mit(self, pos: float, vel: float, kp: float, kd: float, tau: float) -> None:
        """Send one MIT frame. No repeat: the caller's loop sets the rate."""
        with self._op_lock:
            limits = self._require_prepared()
            data = mit.encode_command(pos, vel, kp, kd, tau, limits)  # rejects NaN, Inf, out of range
            if abs(tau) > self.model.peak_torque_nm:
                raise SafetyError(
                    f"tau={tau} exceeds {self.model.name} peak torque {self.model.peak_torque_nm} Nm"
                )
            if data[:7] == mit.COMMAND_PREFIX:
                # FF×7 FC/FD/FE are enter/exit/set-zero; other endings are undocumented. Never send them.
                raise SafetyError(f"MIT values encode to a command frame {data.hex(' ')}; refused")
            self._arm_watchdog(enabling=False)  # refuses after a trip until enable() or disable()
            self.enable_attempted = True  # a MIT frame can act on a drive enabled elsewhere
            self._session.send(Frame(self.node, data))

    # feedback
    def _on_feedback(self, frame: Frame) -> None:  # RX thread
        with self._cond:
            limits = self._limits
            if limits is None:
                return  # ranges unknown: decoding would give wrong numbers
            fb = mit.decode_feedback(frame.data, limits)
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
