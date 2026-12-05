"""In-process mock drive and transport: same frames as a real drive, no hardware.

The mock is not a physics model. A MIT command sets the reported pos/vel/tau directly, and the
mock replies to every MIT frame (the PJI106 bench drive also answers FC/FD and MIT while disabled and in
pre-operational, 2026-10-05; and in NMT Stopped, 2026-10-06, where the drive answered MIT/FC/FD but not SDO:
the mock still answers SDO there). Still UNKNOWN and modelled simply: when a dynamic page select takes effect
(at once), and TPDO event timers (none: the bench drive sent no periodic TPDO1 in modes 0 and 2 although
1800h:05h was 10 ms). The mock powers on in pre-operational, but the bench
drive boots straight into operational; with the CiA 301 rule below (mapping edits refused in Operational,
drive: UNKNOWN) a real drive may refuse mapping edits after power-on. See docs/ACCEPTANCE.md.
The mock answers every SDO request inside send(), so a request never arrives while another waits for its
answer. What a real drive does with one that does (Session.sdo_stop sends a stop that way) is UNKNOWN: step 73.

Apply-C parameters (01-11, 05-23) take effect at Configure or power-on, not on the RAM write (bench).
An EEP write of 01-11 also changes RAM 01-11 at once and leaves the running mode alone (bench 2026-11-19,
OMS2MD1 V100b and V101b); whether other parameters do the same is UNKNOWN (here they do not). Configure
after such a write applies the mode (bench 2026-11-19 on V100b: the drive then answered Enter Motor Mode).
Data01 follows the effective 01-11: 0 -> 0 (Stop), 2 -> 7 (Moving), anything else -> 6 (Servo Off); set
when the mode changes (bench: mode 0 and 2 after Configure; mode 5 showed 6, other modes UNKNOWN). The
Multi-Drive TPDO echo carries the state from before the command is processed (bench round 3).

Diagnosis page: Diag07 and Diag08 (3D0Ah, 3D0Bh) read RAM 01-11 and 01-12, so a test sets the control mode and the
speed setting method there. Diag09 (4602h, the digital number "M1 x 2 + M0") is Data03: the mock keeps 0 until a
test writes `od[(0x3046, 3)]`; how a real drive forms it from its inputs is UNKNOWN. The OP Data rows (4603h,
4608h, 460Ah..460Ch) stay 0: whether they hold the value of the parameter the rule names is UNKNOWN.

CAN timeout (05-23 > 0 and applied, MIT enabled): `tick()` latches it once 05-23 ms pass without a frame
addressed to this node (MIT, SDO, NMT, RPDO): EMCY 8100h with M1 alarm 21, Data01 5 (Fault), Data02 21, MIT
error 0xD. Alarm Reset (300Ah or ALM-RST) does not clear it; NMT reset node and power_cycle() do.
MockTransport.recv ticks every drive; serve() (vcan) ticks only when a frame arrives. The bench drive
tripped only while enabled; whether the timer runs while MIT is disabled is UNKNOWN (here it does not).

Known differences from the bench drive: Multi-Drive JG turns the mock in any mode (the bench drive ignored
it in mode 0); reset node does not reset the CiA 402 objects (6041h, 6061h, ...); FD/FC set Data01 6/7 in
every mode (bench: mode 6 only); the CiA 402 state machine runs in any 01-11 mode.
"""

import queue
import struct
import threading
import time

from .. import mit
from ..frame import Frame
from ..params import DEFAULT_BASE, EEP_BASE, MAX_BASE, MIN_BASE, RAM_BASE
from ..sdo import RX_BASE, TX_BASE

# Values from the MIT v7 §6 defaults and the node 6 capture; everything else starts at 0.
_DATA_OBJECTS = (0x3033, 0x3046, 0x3047, 0x3048, 0x3049, 0x304A)  # history and monitor pages, sub 1..32
_MAINTENANCE = 0x300A
_NET_IO_X, _NET_IO_Y = 0x3014, 0x301E
_RPDO_DEFAULT = ([0x30510108, 0x30510210, 0x30510310], [], [0x30140010, 0x303F0110], [0x305B0108, 0x305B0210])
_TPDO_DEFAULT = (
    [0x30460108, 0x30460208, 0x30460510, 0x30461610, 0x30461710],
    [],
    [0x30460910, 0x30460A10],
    [0x30460810, 0x30460608, 0x30461208, 0x30460E10],
)  # CANopen v8 §16.1, parameter 09-26 = 0
_DEFAULTS = {(1, 11): 6, (1, 29): 9, (1, 30): 1, (1, 31): 1000, (3, 5): 100, (5, 30): 1}
_FIXED = ((7, 23), (7, 24), (7, 25))  # MIT ranges: Max/Min 0..0 on OMS2MD1V100b (bench 2026-10-05)


def _clamp(x: float, limit: float) -> float:
    return max(-limit, min(limit, x))


class MockDrive:
    """One simulated drive answering SDO and MIT frames addressed to `node`."""

    def __init__(
        self,
        node: int = 6,
        *,
        device_name: str = "01-OMS2C-N015RE",
        hardware_version: str = "02",
        firmware_version: str = "OMS2MD1V100b 2026070210T11",
        bitrate: int | None = None,
    ):
        self.node = node
        self.bitrate = bitrate  # the CAN rate the drive is set to; None = it answers at any rate
        self.strings = {0x1008: device_name, 0x1009: hardware_version, 0x100A: firmware_version}
        self.eep = {(g, i): 0 for g in range(1, 10) for i in range(1, 33)}
        self.eep.update(_DEFAULTS)
        self.eep[(9, 19)] = node
        self.ram = dict(self.eep)
        self.default = dict(self.eep)
        self.max = {key: 0xFFFF for key in self.eep}
        self.max.update(dict.fromkeys(_FIXED, 0))
        self.min = {key: 0 for key in self.eep}
        self.dynamic_pages: dict[int, list[int]] = {}
        # HWEEP rows (3081h sub 1..32) by RAM 09-17, as 3000h serves dynamic_pages. None: no 3081h object.
        # PJI106 answers 3081h (bench 2026-12-02); that the rows follow 09-17 is inferred from A_HMI, UNKNOWN.
        self.hw_pages: dict[int, list[int]] | None = {}
        self.od = {(index, sub): 0 for index in _DATA_OBJECTS for sub in range(1, 33)}
        self.od[(_NET_IO_X, 0)] = 0
        self.od[(_NET_IO_Y, 0)] = 0
        self.maintenance: list[int] = []
        self.access_level: int | None = None  # last value written to 3064h sub 7Bh (A_HMI master level)
        self.nmt_state = 0x7F  # pre-operational after power-on (§7.1)
        self.od_size: dict[tuple[int, int], int] = {}  # bytes per object; default 2
        for key, size in (((0x1001, 0), 1), ((0x1003, 0), 1), ((0x1017, 0), 2)):
            self.od[key] = 0
            self.od_size[key] = size
        for sub in range(1, 17):
            self.od[(0x1003, sub)] = 0
            self.od_size[(0x1003, sub)] = 4
        self.enabled = False
        self.pos = self.vel = self.tau = 0.0
        self.error_code = 0
        self.inject: str | None = None
        self.mit_frames: list[bytes] = []
        self._upload: bytes | None = None
        self._toggle = 0
        self.rpdo_log: list[tuple[int, dict]] = []
        self.rpdo_errors: list[tuple[int, bytes]] = []  # RPDOs whose length did not match the mapping
        self.timed_out = False  # 05-23 CAN timeout latched
        self._timer_lock = threading.Lock()
        self._last_frame = time.monotonic()
        self.mode = None  # effective 01-11 (Apply C)
        self._apply()
        self._init_pdo()
        self._init_cia402()

    def power_cycle(self) -> None:
        self.ram = dict(self.eep)
        self.enabled = False
        self.error_code = 0
        self.timed_out = False
        self.mode = None
        self._apply()
        self.od[(0x3046, 2)] = 0  # Data02 alarm cleared by reset node (bench 2026-10-05)
        self.od[(0x1017, 0)] = self.eep[(9, 29)]  # 1017h is loaded from 09-29 at power-on (§14.1)
        self._init_pdo()  # PDO settings are rebuilt at power-on (§16)

    def _apply(self) -> None:
        """Make the RAM values of Apply-C parameters effective (Configure, power-on)."""
        self.timeout_ms = self.ram[(5, 23)]
        self._last_frame = time.monotonic()
        mode = self.ram[(1, 11)]
        if mode != self.mode:
            self.mode = mode
            self.od[(0x3046, 1)] = {0: 0, 1: 0, 2: 7}.get(mode, 6)

    def tick(self, now: float | None = None) -> list[Frame]:
        """CAN timeout check (see the module docstring). Returns the EMCY frame when it trips."""
        now = time.monotonic() if now is None else now
        with self._timer_lock:
            if self.timed_out or not self.enabled or not self.timeout_ms:
                return []
            if now - self._last_frame < self.timeout_ms / 1000:
                return []
            self.timed_out = True
        self.error_code = 0xD
        self.od[(0x3046, 1)], self.od[(0x3046, 2)] = 5, 21
        return [self.emcy_frame(0x8100, 0x10, 21, 0)]

    def _init_pdo(self) -> None:
        self.od_writable = {(_NET_IO_X, 0), (0x1017, 0), (0x1003, 0)}
        self._sync_count = 0
        for kind, comm, mapping, defaults, cob in (
            ("rpdo", 0x1400, 0x1600, _RPDO_DEFAULT, (0x200, 0x300, 0x400, 0x500)),
            ("tpdo", 0x1800, 0x1A00, _TPDO_DEFAULT, (0x180, 0x280, 0x380, 0x480)),
        ):
            for n in range(4):
                c, m = comm + n, mapping + n
                for sub, value, size, writable in (
                    (0, 6, 1, False),
                    (1, cob[n] + self.node, 4, False),
                    (2, 0xFE, 1, True),
                    (3, 0x0A, 2, True),
                    (4, 0, 1, False),
                    (5, 0x0A, 2, True),
                    (6, 0, 1, True),
                ):
                    self.od[(c, sub)], self.od_size[(c, sub)] = value, size
                    if writable:
                        self.od_writable.add((c, sub))
                entries = defaults[n]
                self.od[(m, 0)], self.od_size[(m, 0)] = len(entries), 1
                self.od_writable.add((m, 0))
                for sub in range(1, 9):
                    self.od[(m, sub)] = entries[sub - 1] if sub <= len(entries) else 0
                    self.od_size[(m, sub)] = 4
                    self.od_writable.add((m, sub))
        for index, subs in ((0x3051, (1, 2, 3)), (0x305B, (1, 2))):
            for sub in subs:
                self.od[(index, sub)] = 0
                self.od_writable.add((index, sub))

    def _init_cia402(self) -> None:
        """CiA 402 objects (§17) with a small state machine; only to check SDK sequencing, not drive physics."""
        from ..cia402 import OBJECTS

        read_only = {
            0x6041,
            0x6061,
            0x6062,
            0x6064,
            0x606C,
            0x6074,
            0x6077,
            0x6078,
            0x60CB,
            0x60CC,
            0x60F4,
            0x60FD,
        }
        for index, (size, _) in OBJECTS.items():
            subs = (1, 2) if index in (0x608F, 0x6091, 0x6092, 0x6096, 0x6097, 0x6099) else (0,)
            for sub in subs:
                self.od[(index, sub)] = 1 if sub else 0
                self.od_size[(index, sub)] = size
                if index not in read_only:
                    self.od_writable.add((index, sub))
        self.od[(0x6041, 0)] = 0x0240  # switch on disabled, remote
        # 60E3h as read from PJI78 node 3, OMS1MD1V101b (bench 2026-11-09)
        supported = [*range(1, 15), *range(17, 31), 33, 34, 37]
        self.od_writable.discard((0x60E3, 0))
        for i, method in enumerate([len(supported), *supported]):
            self.od[(0x60E3, i)], self.od_size[(0x60E3, i)] = method, 1
        self.od[(0x6075, 0)] = 15000  # mA, PJI106 bench 2026-10-06
        # Max torque as PJI106 node 3 and node 6 read it (bench 2026-11-12, 20261127-141807-od-readonly-candump.log);
        # whether the drive holds 6071h to it is UNKNOWN
        self.od[(0x6072, 0)] = 3000
        self.od[(0x605A, 0)], self.od_size[(0x605A, 0)] = 2, 2  # quick stop option, PJI106 bench 2026-10-06
        self.controlwords: list[int] = []
        self.cia_frozen = False  # True: ignore controlwords (to test SDK timeouts)
        self._last_cw = 0

    @staticmethod
    def _signed(raw: int, bits: int) -> int:
        return raw - (1 << bits) if raw & (1 << (bits - 1)) else raw

    def _cia402_write(self, index: int, value: int) -> None:
        from ..cia402 import decode_state

        if index == 0x6060:
            self.od[(0x6061, 0)] = value
            return
        state = decode_state(self.od[(0x6041, 0)])
        mode = self._signed(self.od[(0x6061, 0)], 8)
        if index == 0x60FF and state == "operation_enabled" and mode in (3, 9):  # PV, CSV
            self.od[(0x606C, 0)] = value
            return
        if index == 0x607A and state == "operation_enabled" and mode == 8:  # CSP: no trajectory, jumps there
            self.od[(0x6064, 0)] = value
            return
        if index != 0x6040:
            return
        previous, self._last_cw = self._last_cw, value
        self.controlwords.append(value)
        if self.cia_frozen:
            return
        sw = self.od[(0x6041, 0)]
        extra = sw & 0x1400  # bits 10 and 12 (target reached, set-point acknowledge / homing attained)

        def go(base: int, keep: int = extra) -> None:
            self.od[(0x6041, 0)] = base | 0x0200 | keep

        if state == "fault":
            if value & 0x80 and not previous & 0x80:
                go(0x40, 0)
            return
        if not value & 0x02:  # disable voltage
            go(0x40, 0)
        elif not value & 0x04:  # quick stop
            go(0x07 if state == "operation_enabled" else 0x40, 0)
        elif value & 0x0F == 0x06 and state != "quick_stop_active":  # transitions 2, 6, 8 only (§17.1.4.1)
            go(0x21, 0)
        elif value & 0x0F == 0x07 and state in ("ready_to_switch_on", "switched_on", "operation_enabled"):
            go(0x23, 0)
        elif value & 0x0F == 0x0F and state in ("ready_to_switch_on", "switched_on", "operation_enabled"):
            rising = value & 0x10 and not previous & 0x10
            if state == "operation_enabled" and mode == 1:  # PP: new set-point handshake (§17.3.6)
                if rising:
                    target = self._signed(self.od[(0x607A, 0)], 32)
                    current = self._signed(self.od[(0x6064, 0)], 32)
                    self.od[(0x6064, 0)] = (current + target if value & 0x40 else target) & 0xFFFFFFFF
                    extra = 0x1400
                elif not value & 0x10:
                    extra &= ~0x1000
            elif state == "operation_enabled" and mode == 6 and rising:  # HM: homing attained (§17.6.4)
                self.od[(0x6064, 0)] = 0
                extra = 0x1400
            go(0x27, extra)

    def on_rpdo(self, n: int, values: dict) -> None:
        """Minimal Multi-Drive / Lite effect on the TPDO1 fields (3046h): enough to check packing and flow.
        Not a model of the drive: states follow the .ddi2 Data01 list (0 Stop, 2 Running, 3 Breaking,
        4 Freeing, 6 Servo Off, 7 Moving)."""
        if (0x3051, 1) in values:
            cmd, data1, data2 = values[(0x3051, 1)], values[(0x3051, 2)], values[(0x3051, 3)]
            jog = 10
        elif (0x305B, 1) in values:
            cmd, data1, data2 = values[(0x305B, 1)], 0, values[(0x305B, 2)]
            jog = 1
        else:
            return
        cmd %= 100  # NoEcho codes act like their Echo codes
        state, speed = self.od[(0x3046, 1)], self.od[(0x3046, 5)]
        if cmd == jog:
            state, speed = (2, data2) if data2 else (0, 0)
        elif cmd == 0:  # ISTOP
            state, speed = 0, 0
        elif cmd == 6:  # SVON: servo on reads 7 (bench 2026-10-05, mode 2)
            state, speed = 7, 0
        elif cmd == 5:  # FREE
            state, speed = 4, 0
        elif cmd == 7:  # SVOFF
            state, speed = 6, 0
        elif cmd == 9:  # BRAKE
            state, speed = 3, 0
        elif cmd == 8 and not self.timed_out:  # ALM-RST; the CAN timeout alarm stays (bench, 300Ah)
            self.od[(0x3046, 2)] = 0
        elif cmd in (11, 15, 16):  # IMR, CMR, CMA
            state = 7
            self.od[(0x3046, 0x17)] = (data1 << 16 | data2) & 0xFFFF
        self.od[(0x3046, 1)], self.od[(0x3046, 5)] = state, speed & 0xFFFF

    def _mapping(self, base: int, n: int) -> list[tuple[int, int, int]]:
        m = base + n - 1
        return [
            (raw >> 16, (raw >> 8) & 0xFF, raw & 0xFF)
            for raw in (self.od[(m, s)] for s in range(1, self.od[(m, 0)] + 1))
        ]

    def _tpdo_frame(self, n: int) -> Frame:
        data = bytearray()
        for index, sub, bits in self._mapping(0x1A00, n):
            found = self._object(index, sub)
            value = found[0][found[1]] if found else 0
            data += (value & ((1 << bits) - 1)).to_bytes(bits // 8, "little")
        return Frame((0x180, 0x280, 0x380, 0x480)[n - 1] + self.node, bytes(data))

    def _rpdo(self, n: int, data: bytes) -> list[Frame]:
        if len(data) != sum(bits for _, _, bits in self._mapping(0x1600, n)) // 8:
            self.rpdo_errors.append((n, data))  # CiA 301 PDO length error: not applied (drive: UNKNOWN)
            return []
        values, pos = {}, 0
        for index, sub, bits in self._mapping(0x1600, n):
            raw = int.from_bytes(data[pos : pos + bits // 8], "little")
            pos += bits // 8
            values[(index, sub)] = raw
            found = self._object(index, sub)
            if found:
                found[0][found[1]] = raw
        self.rpdo_log.append((n, values))
        echo = self._tpdo_frame(n)  # state before the command is processed (bench 2026-10-05, round 3)
        self.on_rpdo(n, values)
        return [echo] if self.od[(0x1800 + n - 1, 2)] == 0xFE else []

    def _sync(self) -> list[Frame]:
        self._sync_count += 1
        out = []
        for n in range(1, 5):
            t = self.od[(0x1800 + n - 1, 2)]
            if t == 0 or (1 <= t <= 240 and self._sync_count % t == 0):
                out.append(self._tpdo_frame(n))
        return out

    def limits(self) -> mit.MitLimits:
        return mit.MitLimits.from_raw(self.ram[(7, 23)], self.ram[(7, 24)], self.ram[(7, 25)])

    def handle(self, frame: Frame, now: float | None = None) -> list[Frame]:
        now = time.monotonic() if now is None else now
        out = self.tick(now)
        replies = self._route(frame)
        if self._addressed(frame):
            self._last_frame = now
        return out + replies

    def _addressed(self, frame: Frame) -> bool:
        if frame.can_id == 0x000:
            return len(frame.data) == 2 and frame.data[1] in (0, self.node)
        return frame.can_id in (self.node, TX_BASE + self.node, 0x200 + self.node, 0x300 + self.node,
                                0x400 + self.node, 0x500 + self.node)  # fmt: skip

    def _route(self, frame: Frame) -> list[Frame]:
        if frame.can_id == 0x000 and len(frame.data) == 2 and frame.data[1] in (0, self.node):
            return self._nmt(frame.data[0])
        if self.nmt_state == 0x05:  # PDO only in Operational (§7.1)
            if frame.can_id == 0x080:
                return self._sync()
            for n, base in enumerate((0x200, 0x300, 0x400, 0x500), 1):
                if frame.can_id == base + self.node:
                    return self._rpdo(n, frame.data)
        if frame.can_id == TX_BASE + self.node:
            return self._sdo(frame.data)
        if frame.can_id == self.node:
            return self._mit(frame.data)
        return []

    def _take(self, kind: str) -> bool:
        if self.inject == kind:
            self.inject = None
            return True
        return False

    # SDO server
    def _sdo(self, req: bytes) -> list[Frame]:
        if self.nmt_state == 0x04:
            return []  # stopped: only NMT and heartbeat (§7.1)
        if self._take("sdo_timeout"):
            return []
        index, sub = req[1] | req[2] << 8, req[3]
        if self._take("sdo_abort"):
            return [self._reply(self._abort(index, sub, 0x08000000))]
        ccs = req[0] >> 5
        if ccs == 4:  # client abort: ends the transfer, unconfirmed (CiA 301 abort SDO transfer)
            self._upload = None
            return []
        if ccs == 2:
            data = self._upload_initiate(index, sub)
        elif ccs == 3:
            data = self._upload_segment(req[0] >> 4 & 1)
        elif ccs == 1:
            data = self._download(req, index, sub)
        else:
            data = self._abort(index, sub, 0x05040001)
        return [self._reply(data)]

    def _reply(self, data: bytes) -> Frame:
        return Frame(RX_BASE + self.node, data)

    @staticmethod
    def _abort(index: int, sub: int, code: int) -> bytes:
        return bytes([0x80, index & 0xFF, index >> 8, sub]) + code.to_bytes(4, "little")

    def _object(self, index: int, sub: int):
        """(store, key, writable) for an object this drive has, or None."""
        tables = (
            (RAM_BASE, self.ram),
            (EEP_BASE, self.eep),
            (DEFAULT_BASE, self.default),
            (MAX_BASE, self.max),
            (MIN_BASE, self.min),
        )
        for base, store in tables:
            if base + 1 <= index <= base + 9 and 1 <= sub <= 32:
                return store, (index - base, sub), True
        if index == 0x3000 and 1 <= sub <= 32:
            page = self.dynamic_pages.setdefault(self.ram[(9, 17)], [0] * 32)
            return page, sub - 1, False
        if index == 0x3081 and self.hw_pages is not None and 1 <= sub <= 32:
            return self.hw_pages.setdefault(self.ram[(9, 17)], [0] * 32), sub - 1, False
        if (index, sub) in self.od:
            return self.od, (index, sub), (index, sub) in self.od_writable
        return None

    def _upload_initiate(self, index: int, sub: int) -> bytes:
        mux = bytes([index & 0xFF, index >> 8, sub])
        if index in self.strings and sub == 0:
            payload = self.strings[index].encode("ascii")
            if len(payload) <= 4:
                return bytes([0x43 | (4 - len(payload)) << 2]) + mux + payload.ljust(4, b"\0")
            self._upload, self._toggle, self._upload_mux = payload, 0, (index, sub)
            return b"\x41" + mux + len(payload).to_bytes(4, "little")
        if (index, sub) == (0x3064, 0x7B):  # write only (bench 2026-11-12, node 6)
            return self._abort(index, sub, 0x06010001)
        found = self._object(index, sub)
        if found is None:
            return self._abort(index, sub, 0x06020000)
        store, key, _ = found
        size = self.od_size.get(key, 2) if store is self.od else 2
        return bytes([0x43 | (4 - size) << 2]) + mux + store[key].to_bytes(size, "little").ljust(4, b"\0")

    def _upload_segment(self, toggle: int) -> bytes:
        mux = getattr(self, "_upload_mux", (0, 0))  # segment aborts carry the transfer's mux (CiA 301)
        if self._upload is None:
            return self._abort(*mux, 0x05040001)
        if toggle != self._toggle:
            self._upload = None
            return self._abort(*mux, 0x05030000)
        chunk, rest = self._upload[:7], self._upload[7:]
        self._upload = rest or None
        self._toggle ^= 1
        return bytes([toggle << 4 | (7 - len(chunk)) << 1 | (not rest)]) + chunk.ljust(7, b"\0")

    def _download(self, req: bytes, index: int, sub: int) -> bytes:
        size = {0x2F: 1, 0x2B: 2, 0x23: 4}.get(req[0])
        if size is None:
            return self._abort(index, sub, 0x06070010)
        value = int.from_bytes(req[4 : 4 + size], "little")
        if index == _MAINTENANCE and sub == 0:
            self._maintenance(value)
            return b"\x60" + req[1:4] + bytes(4)
        if (index, sub) == (0x3064, 0x7B):  # that the drive accepts the write, and its size: UNKNOWN
            self.access_level = value
            return b"\x60" + req[1:4] + bytes(4)
        found = self._object(index, sub)
        if found is None:
            return self._abort(index, sub, 0x06020000)
        store, key, writable = found
        if not writable:
            return self._abort(index, sub, 0x06010002)
        if size != (self.od_size.get(key, 2) if store is self.od else 2):
            return self._abort(index, sub, 0x06070010)
        if (store is self.ram or store is self.eep) and not self.min[key] <= value <= self.max[key]:
            return self._abort(index, sub, 0x06090030)  # the drive checks its own Max/Min (bench 07-23)
        if key == (0x1003, 0) and value != 0:
            return self._abort(index, sub, 0x06090030)  # only 0 (clear) may be written (§14.1)
        if 0x1600 <= index <= 0x1603 or 0x1A00 <= index <= 0x1A03:
            if self.nmt_state == 0x05:  # CiA 301: mapping edits only outside Operational (drive: UNKNOWN)
                return self._abort(index, sub, 0x08000022)
            if sub == 0 and value > 8:
                return self._abort(index, sub, 0x06090031)
            if sub != 0 and self.od[(index, 0)] != 0:
                return self._abort(index, sub, 0x08000022)  # §16: set sub 00h to 0 before editing entries
        if not self._take("readback_mismatch"):
            store[key] = value
            if store is self.eep and key == (1, 11):
                self.ram[key] = value
            if 0x6040 <= index <= 0x60FF and store is self.od:
                self._cia402_write(index, value)
            if key == (0x1003, 0) and value == 0:  # writing 0 clears the error history (§14.1)
                for s in range(1, 17):
                    self.od[(0x1003, s)] = 0
        return b"\x60" + req[1:4] + bytes(4)

    def _maintenance(self, code: int) -> None:
        """300Ah effects as documented in CANopen v8 §14.3; Configure (0027h) applies Apply-C RAM values."""
        self.maintenance.append(code)
        if code == 0x0000 and self.error_code != 0xD:  # 0xD survives Alarm Reset (bench 2026-10-05)
            self.error_code = 0
        elif code == 0x0022:
            for sub in range(1, 33):
                self.od[(0x3033, sub)] = 0
        elif code == 0x0026:
            for sub in range(1, 33):
                self.od[(0x3048, sub)] = 0
        elif code == 0x0027:
            self._apply()

    def _nmt(self, command: int) -> list[Frame]:
        if command == 0x01:
            self.nmt_state = 0x05
        elif command == 0x02:
            self.nmt_state = 0x04
        elif command == 0x80:
            self.nmt_state = 0x7F
        elif command in (0x81, 0x82):
            if command == 0x81:
                self.power_cycle()
            self.nmt_state = 0x7F
            return [Frame(0x700 + self.node, b"\x00")]  # boot-up (§7.2)
        return []

    def emcy_frame(self, code: int, register: int, m1: int, m2: int) -> Frame:
        return Frame(0x80 + self.node, bytes([code & 0xFF, code >> 8, register, 0, 0, 0, m1, m2]))

    def heartbeat_frame(self) -> Frame:
        return Frame(0x700 + self.node, bytes([self.nmt_state]))

    # MIT
    def _mit(self, data: bytes) -> list[Frame]:
        self.mit_frames.append(data)
        lim = self.limits()
        if data == mit.ENTER_MOTOR_MODE:
            self.enabled = True
            self.od[(0x3046, 1)] = 7  # Data01 Moving while enabled in MIT (bench 2026-10-05)
        elif data == mit.EXIT_MOTOR_MODE:
            self.enabled = False
            self.od[(0x3046, 1)] = 6  # Servo Off
        elif data == mit.SET_ZERO:
            self.pos = 0.0
        else:
            self.pos, self.vel, _kp, _kd, self.tau = mit.decode_command(data, lim)
        if self._take("no_feedback"):
            return []
        body = mit.encode_feedback(
            self.node,
            self.error_code,
            _clamp(self.pos, lim.p_max),
            _clamp(self.vel, lim.v_max),
            _clamp(self.tau, lim.t_max),
            30,
            31,
            lim,
        )
        return [Frame(mit.feedback_id(self.node), body)]


class MockTransport:
    """Transport that hands each sent frame to in-process MockDrive objects."""

    def __init__(self, drives: list[MockDrive] | None = None, bitrate: int | None = None):
        """bitrate: the rate this bus is opened at; a drive set to another rate (MockDrive.bitrate) does not
        answer. None = any drive answers."""
        self.bitrate = bitrate
        self.drives = {d.node: d for d in (drives or [MockDrive()])}
        self.sent: list[Frame] = []
        self.rx_broken = False  # recv raises OSError, like an unplugged adapter
        self.fail_send = False  # send raises OSError
        self.closed = False
        self._rx: queue.Queue[Frame] = queue.Queue()
        self._last_beat: dict[int, float] = {}

    def send(self, frame: Frame) -> None:
        if self.closed or self.fail_send:
            raise OSError("mock transport cannot send")
        self.sent.append(frame)
        for drive in self.drives.values():
            if None not in (drive.bitrate, self.bitrate) and drive.bitrate != self.bitrate:
                continue
            for reply in drive.handle(frame):
                self._rx.put(reply)

    def recv(self, timeout: float) -> Frame | None:
        if self.rx_broken:
            raise OSError("mock RX failure")
        self._heartbeats()
        try:
            return self._rx.get(timeout=timeout)
        except queue.Empty:
            return None

    def _heartbeats(self) -> None:
        """Producer heartbeat: each drive with 1017h > 0 sends its NMT state every 1017h ms (§7.3).
        Also ticks each drive's CAN timeout."""
        now = time.monotonic()
        for drive in self.drives.values():
            for frame in drive.tick(now):
                self._rx.put(frame)
            period = drive.od.get((0x1017, 0), 0) / 1000
            if period and now - self._last_beat.get(drive.node, 0.0) >= period:
                self._last_beat[drive.node] = now
                self._rx.put(drive.heartbeat_frame())

    def inject_rx(self, frame: Frame) -> None:
        """Deliver an unsolicited frame (late replies, stray feedback) in tests."""
        self._rx.put(frame)

    def close(self) -> None:
        self.closed = True


def serve(drive: MockDrive, transport, stop: threading.Event) -> None:
    """Answer frames from `transport` with `drive` until `stop` is set. Used by vcan tests."""
    while not stop.is_set():
        frame = transport.recv(0.05)
        if frame is not None:
            for reply in drive.handle(frame):
                transport.send(reply)


class _Refused(Exception):
    def __init__(self, code: int):
        self.code = code


class MockSerialPort:
    """A drive's UART port for ModbusSerialTransport: Modbus RTU or ASCII (FC3/FC6) in front of a MockDrive. Each
    register goes to the drive as the SDO object modbus.register_of() maps it to, so ranges, aborts and the mode
    rules are the CAN mock's. com: the COM code at 8000h (83/84 change the string layout, as A_HMI reads it).
    echo: the adapter echoes every request (TXD/RXD shorted, or no drive when `drive` is None). An SDO abort
    becomes exception 3 for a value out of range, else 2. ascii: Modbus ASCII; the string regions answer with
    the characters themselves in place of hex digits, as A_HMI reads them. Multi-Drive broadcasts (slave 0,
    FC 65h/41h) are recorded in `broadcasts` and not answered (the drive's reply is UNKNOWN). `dtr_pulses`
    counts DTR set-and-clear. What a real drive answers for all of these is UNKNOWN."""

    def __init__(
        self,
        drive: MockDrive | None = None,
        *,
        slave: int = 255,
        com: int = 86,
        echo: bool = False,
        ascii: bool = False,
        baud: int | None = None,
        port_baud: int | None = None,
        also: tuple[int, ...] = (),
        line: tuple[int, str, int] | None = None,
    ):
        """baud: the rate the drive is set to; port_baud: the rate the host opened the port at. Both given and
        different: the drive does not answer. ascii is the drive's protocol: a request of the other one is not
        answered either. also: more slave ids the drive answers (the bench PJI106 answers 255 and its 09-19).
        line: the drive's (data bits, parity, stop bits); it does not answer a host whose bytesize, parity
        and stopbits attributes (pyserial's names, 8N1 at first) differ. None = any framing."""
        self.drive, self.slave, self.com, self.echo, self.ascii = drive, slave, com, echo, ascii
        self.baud, self.port_baud = baud, port_baud
        self.also, self.line = tuple(also), line
        self.bytesize, self.parity, self.stopbits = 8, "N", 1
        self.requests: list[bytes] = []
        self.broadcasts: list[bytes] = []
        self.dtr_pulses = 0
        self.closed = False
        self.reply_delay = 0.0  # seconds before a reply can be read
        self.late = 0  # the next `late` replies arrive `late_by` seconds after their request
        self.late_by = 0.0
        self._out = b""
        self._pending: list[tuple[float, bytes]] = []  # (readable at, bytes) still on the wire
        self._dtr = False

    @property
    def baudrate(self) -> int | None:
        return self.port_baud

    @baudrate.setter
    def baudrate(self, value: int) -> None:
        self.port_baud = value

    @property
    def dtr(self) -> bool:
        return self._dtr

    @dtr.setter
    def dtr(self, value: bool) -> None:
        if self._dtr and not value:
            self.dtr_pulses += 1
        self._dtr = bool(value)

    def _arrive(self) -> None:
        now = time.monotonic()
        due = sorted(p for p in self._pending if p[0] <= now)
        self._pending = [p for p in self._pending if p[0] > now]
        self._out += b"".join(data for _, data in due)

    def reset_input_buffer(self) -> None:
        self._arrive()  # only what has arrived is dropped; a late reply still on the wire is not
        self._out = b""

    def write(self, data: bytes) -> int:
        request = bytes(data)
        self.requests.append(request)
        self._arrive()
        self._out += request if self.echo else b""
        reply, delay = self._answer(request), self.reply_delay
        if reply and self.late:
            self.late -= 1
            delay = self.late_by
        if reply:
            self._pending.append((time.monotonic() + delay, reply))
        return len(request)

    def read(self, count: int) -> bytes:
        self._arrive()
        chunk, self._out = self._out[:count], self._out[count:]
        return chunk

    def close(self) -> None:
        self.closed = True

    # Modbus slave
    def _answer(self, request: bytes) -> bytes:
        from .. import modbus

        if self.drive is None or (None not in (self.baud, self.port_baud) and self.baud != self.port_baud):
            return b""
        if self.line is not None and self.line != (self.bytesize, self.parity, self.stopbits):
            return b""
        if self.ascii:
            try:
                body = modbus.ascii_body(request)
            except modbus.ModbusFrameError:
                return b""
        else:
            if len(request) < 4 or modbus.crc16(request[:-2]) != int.from_bytes(request[-2:], "little"):
                return b""
            body = request[:-2]
        if modbus.parse_multidrive(body) is not None:
            self.broadcasts.append(body)
            return b""
        if len(body) != 6 or body[0] not in (self.slave, *self.also):
            return b""
        asked, function, address, value = body[0], body[1], *struct.unpack(">HH", body[2:6])
        if self.ascii and function == 3 and address in self._strings():  # characters in place of hex digits
            text = self._strings()[address][: 4 * value].ljust(4 * value, b"\0")
            head = bytes([asked, 3, 2 * value])
            check = -sum(head + bytes(modbus.ascii_byte(text, i) for i in range(0, len(text), 2))) & 0xFF
            return b":" + head.hex().upper().encode() + text + f"{check:02X}".encode() + b"\r\n"
        try:
            if function == 3:
                values = [self._get(a) for a in range(address, address + value)]
                reply = bytes([asked, 3, 2 * value]) + struct.pack(f">{value}H", *values)
            elif function == 6:
                self._set(address, value)
                reply = body
            else:
                raise _Refused(1)
        except _Refused as exc:
            reply = bytes([asked, function | 0x80, exc.code])
        return modbus.ascii_frame(reply) if self.ascii else reply + struct.pack("<H", modbus.crc16(reply))

    def _strings(self) -> dict[int, bytes]:
        driver, firmware = (self.drive.strings[i].encode("ascii") for i in (0x1008, 0x100A))
        if self.com in (83, 84):
            return {0x6300: driver[:16].ljust(16, b"\0") + firmware[:28].ljust(28, b"\0")}
        return {0x6300: driver[:28].ljust(28, b"\0"), 0x6200: firmware[:28].ljust(28, b"\0")}

    def _get(self, address: int) -> int:
        if 0x8000 <= address <= 0x8004:
            return [self.com, 1, 1, int(self.drive.strings[0x1009] or 0), 100][address - 0x8000]
        for start, text in self._strings().items():  # RTU: 2 characters per register, high byte first
            if start <= address < start + len(text) // 2:
                return int.from_bytes(text[2 * (address - start) : 2 * (address - start) + 2], "big")
        return self._sdo(self._object(address), None)

    def _set(self, address: int, value: int) -> None:
        if address >> 8 == 0x0A:  # command: 0A00h + code, value 1
            if value != 1:
                raise _Refused(3)
            self._sdo((0x300A, 0), address & 0xFF)
            return
        self._sdo(self._object(address), value)

    @staticmethod
    def _object(address: int) -> tuple[int, int]:
        special = {0x1400: (0x3014, 0), 0x1E00: (0x301E, 0), 0x647B: (0x3064, 0x7B)}
        if address in special:
            return special[address]
        if address >> 8 == 0x0A or (address >= 0x6200 and address >> 8 != 0x81):  # 81xxh: HWEEP rows
            raise _Refused(2)
        return 0x3000 + (address >> 8), (address & 0xFF) + 1

    def _sdo(self, obj: tuple[int, int], value: int | None) -> int:
        from ..sdo import download_request, upload_request

        index, sub = obj
        request = (
            upload_request(index, sub)
            if value is None
            else download_request(index, sub, struct.pack("<H", value))
        )
        replies = [
            f
            for f in self.drive.handle(Frame(TX_BASE + self.drive.node, request))
            if f.can_id == RX_BASE + self.drive.node
        ]
        if not replies:
            raise _Refused(4)
        reply = bytes(replies[0].data)
        if reply[0] == 0x80:
            code = int.from_bytes(reply[4:8], "little")
            raise _Refused(3 if code in (0x06090030, 0x06090031, 0x06090032) else 2)
        return int.from_bytes(reply[4:6], "little")
