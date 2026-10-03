# 子專案 C：PDO Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** 實作通用 PDO 引擎：讀寫 PDO 設定與 mapping、收 TPDO、送 RPDO、送 SYNC。
**Spec:** `docs/superpowers/specs/2026-10-02-dexmart-sdk-c-pdo-design.md`
**Global Constraints:** 沿用子專案 A、B 的全部約束。RPDO、SYNC、mapping 修改與 timing 修改都要 `confirm=True`。RX thread 中不得做任何 SDO 呼叫，否則 RX thread 會等自己分派的回覆而 deadlock。

## Review Focus

1. TPDO 在 mapping 未知時抵達：只保留原始 bytes，`values` 為 None，RX thread 不中斷。
2. 送 RPDO 時 mapping 未知：拋 `SafetyError`，不送出。
3. mapping 修改中途失敗：寫入封鎖生效，並移除快取中的 mapping，避免下次依錯誤的 mapping 打包。
4. 驅動器在 Pre-operational 時送 RPDO：mock 不回應，`wait_tpdo` 逾時拋 `StaleStateError`。
5. 打包數值超出位元寬度（例如 8-bit 欄位給 300）：拋 `ConfigError`，不送出。

---

### Task 1: `pdo.py`（純函式）

**Files:** Create `src/dexmart/pdo.py`、`tests/test_pdo.py`

**Produces:** `KINDS`、`COMM_BASE`、`MAP_BASE`、`SYNC_ID = 0x080`、`MAX_ENTRIES = 8`、`check(kind, n)`、`default_cob_id(kind, n, node)`、`MapEntry(index, sub, bits)`（含 `from_u32`、`to_u32`）、`PdoMapping(entries)`（含 `length`、`pack(values)`、`unpack(data, signed=frozenset())`）、`PdoConfig(kind, number, cob_id, transmission_type, inhibit_time, event_time, sync_start, mapping)`（含 `valid`）、`TpdoSample(number, values, raw, received_at, seq)`（含 `age`）

- [ ] **Step 1: 失敗測試 `tests/test_pdo.py`**

```python
import pytest

from dexmart import pdo
from dexmart.errors import ConfigError


def test_map_entry_u32_roundtrip():
    e = pdo.MapEntry.from_u32(0x30460510)  # CANopen v8 §5.4 / §16.1 TPDO1 entry 3
    assert (e.index, e.sub, e.bits) == (0x3046, 0x05, 16) and e.to_u32() == 0x30460510
    with pytest.raises(ConfigError):
        pdo.MapEntry(0x3046, 5, 24)  # only 8/16/32 bits (§16)


def test_default_cob_ids():
    assert pdo.default_cob_id("tpdo", 1, 6) == 0x186
    assert pdo.default_cob_id("rpdo", 4, 6) == 0x506
    for kind, n in (("xpdo", 1), ("tpdo", 0), ("rpdo", 5)):
        with pytest.raises(ConfigError):
            pdo.default_cob_id(kind, n, 6)


def test_mapping_pack_unpack():
    m = pdo.PdoMapping((pdo.MapEntry(0x3051, 1, 8), pdo.MapEntry(0x3051, 2, 16), pdo.MapEntry(0x3051, 3, 16)))
    assert m.length == 5
    data = m.pack([16, -1, 0x1234])
    assert data == bytes([16, 0xFF, 0xFF, 0x34, 0x12])
    assert m.unpack(data) == {(0x3051, 1): 16, (0x3051, 2): 0xFFFF, (0x3051, 3): 0x1234}
    assert m.unpack(data, signed={(0x3051, 2)})[(0x3051, 2)] == -1


@pytest.mark.parametrize("values", [[300, 0, 0], [0, 70000, 0], [0, -40000, 0], [0, 0], [True, 0, 0]])
def test_pack_rejects_bad_values(values):
    m = pdo.PdoMapping((pdo.MapEntry(0x3051, 1, 8), pdo.MapEntry(0x3051, 2, 16), pdo.MapEntry(0x3051, 3, 16)))
    with pytest.raises(ConfigError):
        m.pack(values)


def test_mapping_limits():
    with pytest.raises(ConfigError):
        pdo.PdoMapping(tuple(pdo.MapEntry(0x3046, s, 16) for s in range(1, 6)))  # 80 bits > 8 bytes
    with pytest.raises(ConfigError):
        pdo.PdoMapping(tuple(pdo.MapEntry(0x3046, s, 8) for s in range(1, 10)))  # 9 entries
    with pytest.raises(ConfigError):
        pdo.PdoMapping((pdo.MapEntry(0x3046, 1, 16),)).unpack(b"\x01")


def test_pdo_config_valid_bit():
    cfg = pdo.PdoConfig("tpdo", 1, 0x80000186, 0xFE, 10, 10, 0, None)
    assert cfg.valid is False
    assert pdo.PdoConfig("tpdo", 1, 0x186, 0xFE, 10, 10, 0, None).valid is True
    assert pdo.PdoConfig("tpdo", 1, None, None, None, None, None, None).valid is None
```

- [ ] **Step 2: RED**：`ModuleNotFoundError: No module named 'dexmart.pdo'`

- [ ] **Step 3: 實作 `src/dexmart/pdo.py`**

```python
"""CANopen PDO definitions and pure pack/unpack (DEXMART CANopen v8 §5, §14.2, §16)."""

import time
from dataclasses import dataclass

from .errors import ConfigError

KINDS = ("rpdo", "tpdo")
COMM_BASE = {"rpdo": 0x1400, "tpdo": 0x1800}
MAP_BASE = {"rpdo": 0x1600, "tpdo": 0x1A00}
_COB_BASE = {"tpdo": (0x180, 0x280, 0x380, 0x480), "rpdo": (0x200, 0x300, 0x400, 0x500)}
SYNC_ID = 0x080
MAX_ENTRIES = 8


def check(kind: str, n: int) -> None:
    if kind not in KINDS:
        raise ConfigError(f"PDO kind must be 'rpdo' or 'tpdo', not {kind!r}")
    if n not in (1, 2, 3, 4):
        raise ConfigError(f"PDO number {n!r} outside 1..4")


def default_cob_id(kind: str, n: int, node: int) -> int:
    """Pre-defined COB-ID (§3). OMSX COB-IDs are read-only (§14.2.1)."""
    check(kind, n)
    return _COB_BASE[kind][n - 1] + node


@dataclass(frozen=True)
class MapEntry:
    index: int
    sub: int
    bits: int

    def __post_init__(self):
        if self.bits not in (8, 16, 32):
            raise ConfigError(f"PDO mapping supports 8, 16 or 32 bits, not {self.bits}")
        if not (0 <= self.index <= 0xFFFF and 0 <= self.sub <= 0xFF):
            raise ConfigError(f"bad mapped object {self.index:#x}:{self.sub:#x}")

    @classmethod
    def from_u32(cls, raw: int) -> "MapEntry":
        return cls(raw >> 16, (raw >> 8) & 0xFF, raw & 0xFF)

    def to_u32(self) -> int:
        return self.index << 16 | self.sub << 8 | self.bits


@dataclass(frozen=True)
class PdoMapping:
    entries: tuple[MapEntry, ...]

    def __post_init__(self):
        if len(self.entries) > MAX_ENTRIES:
            raise ConfigError(f"PDO mapping has {len(self.entries)} entries; at most {MAX_ENTRIES}")
        if sum(e.bits for e in self.entries) > 64:
            raise ConfigError("PDO mapping exceeds 8 bytes")

    @property
    def length(self) -> int:
        return sum(e.bits for e in self.entries) // 8

    def pack(self, values) -> bytes:
        values = list(values)
        if len(values) != len(self.entries):
            raise ConfigError(f"PDO needs {len(self.entries)} values, got {len(values)}")
        out = bytearray()
        for e, v in zip(self.entries, values):
            if isinstance(v, bool) or not isinstance(v, int) or not -(1 << (e.bits - 1)) <= v < 1 << e.bits:
                raise ConfigError(f"{e.index:04X}h:{e.sub:02X}h value {v!r} does not fit {e.bits} bits")
            out += (v & ((1 << e.bits) - 1)).to_bytes(e.bits // 8, "little")
        return bytes(out)

    def unpack(self, data: bytes, signed=frozenset()) -> dict[tuple[int, int], int]:
        if len(data) < self.length:
            raise ConfigError(f"PDO has {len(data)} bytes; mapping needs {self.length}")
        out, pos = {}, 0
        for e in self.entries:
            n = e.bits // 8
            raw = int.from_bytes(data[pos : pos + n], "little")
            if (e.index, e.sub) in signed and raw & (1 << (e.bits - 1)):
                raw -= 1 << e.bits
            out[(e.index, e.sub)] = raw
            pos += n
        return out


@dataclass(frozen=True)
class PdoConfig:
    kind: str
    number: int
    cob_id: int | None
    transmission_type: int | None
    inhibit_time: int | None  # raw; unit conflicts between §5.1 (0.1 ms) and §14.2.1 (0.1 us)
    event_time: int | None  # ms
    sync_start: int | None
    mapping: PdoMapping | None

    @property
    def valid(self) -> bool | None:
        return None if self.cob_id is None else not (self.cob_id >> 31) & 1


@dataclass(frozen=True)
class TpdoSample:
    number: int
    values: dict[tuple[int, int], int] | None  # None while the mapping is unknown
    raw: str
    received_at: float
    seq: int

    @property
    def age(self) -> float:
        return time.monotonic() - self.received_at
```

- [ ] **Step 4: 檢查點**：`.venv/bin/ruff format src tests && bash scripts/check.sh`

---

### Task 2: Mock PDO 物件與行為

**Files:** Modify `src/dexmart/transport/mock.py`、`tests/test_mock.py`

**Produces:**
- MockDrive 新增屬性：
  - `od_writable: set[tuple[int, int]]`：取代原本寫死的可寫判斷。
  - `rpdo_log: list[tuple[int, dict]]`：收到的 RPDO 紀錄。
  - `on_rpdo(n, values)` hook：子專案 D 用來覆寫 Multi-Drive 的行為。
- 預設 PDO 物件：照 §16.1 的 MultiCMD mapping（09-26 = 0）。
- 3051h:01～03、305Bh:01～02：只能寫入。
- 規則：
  - mapping 項只能在項數（sub 00h）為 0 時寫入，否則回 abort `0x08000022`。
  - 項數大於 8 時回 abort `0x06090031`。
- NMT Operational 時：
  - 收到 RPDOn：依 mapping 寫入對應物件、記錄到 `rpdo_log`、呼叫 hook。如果 TPDOn 的傳輸型態是 FEh，就回 TPDOn。
  - 收到 SYNC：傳輸型態為 0 或 1 的 TPDO 每次都送；型態 k（2～240）每第 k 次送一次。

- [ ] **Step 1: 失敗測試（加到 `tests/test_mock.py`）**

```python
def test_mock_pdo_defaults_and_mapping_rules():
    drive = MockDrive(6)
    c = client(drive)
    assert c.read_u32(0x1800, 1) == 0x186 and c.read_u8(0x1800, 2) == 0xFE
    assert c.read_u8(0x1A00, 0) == 5 and c.read_u32(0x1A00, 3) == 0x30460510
    assert c.read_u8(0x1600, 0) == 3 and c.read_u32(0x1600, 1) == 0x30510108
    reply = drive.handle(Frame(0x606, bytes.fromhex("23 00 1A 01 10 01 46 30")))[0]
    assert reply.data[0] == 0x80  # entry write while count != 0
    c.write_u8(0x1A00, 0, 0)
    c.write_u32(0x1A00, 1, 0x30460110)
    c.write_u8(0x1A00, 0, 1)
    assert c.read_u32(0x1A00, 1) == 0x30460110


def test_mock_rpdo_echoes_tpdo_only_when_operational():
    drive = MockDrive(6)
    drive.od[(0x3046, 1)] = 2
    rpdo1 = Frame(0x206, bytes([99, 0, 0, 0, 0]))
    assert drive.handle(rpdo1) == []  # pre-operational: PDO not processed (§7.1)
    drive.handle(Frame(0x000, bytes([0x01, 6])))
    (tpdo,) = drive.handle(rpdo1)
    assert tpdo.can_id == 0x186 and tpdo.data[0] == 2 and len(tpdo.data) == 8
    assert drive.rpdo_log == [(1, {(0x3051, 1): 99, (0x3051, 2): 0, (0x3051, 3): 0})]


def test_mock_sync_sends_synchronous_tpdos():
    drive = MockDrive(6)
    c = client(drive)
    c.write_u8(0x1802, 2, 1)  # TPDO3 cyclic every SYNC
    drive.handle(Frame(0x000, bytes([0x01, 6])))
    frames = drive.handle(Frame(0x080, b""))
    assert [f.can_id for f in frames] == [0x386]
```

- [ ] **Step 2: RED**：`AssertionError`（abort 或屬性不存在）

- [ ] **Step 3: 實作**：在 `MockDrive.__init__` 末尾呼叫 `self._init_pdo()`，新增：

```python
_RPDO_DEFAULT = ([0x30510108, 0x30510210, 0x30510310], [], [0x30140010, 0x303F0110], [0x305B0108, 0x305B0210])
_TPDO_DEFAULT = (
    [0x30460108, 0x30460208, 0x30460510, 0x30461610, 0x30461710],
    [],
    [0x30460910, 0x30460A10],
    [0x30460810, 0x30460608, 0x30461208, 0x30460E10],
)  # CANopen v8 §16.1, parameter 09-26 = 0
```

```python
    def _init_pdo(self) -> None:
        self.od_writable = {(_NET_IO_X, 0), (0x1017, 0), (0x1003, 0)}
        self.rpdo_log: list[tuple[int, dict]] = []
        self._sync_count = 0
        for kind, comm, mapping, defaults, cob in (
            ("rpdo", 0x1400, 0x1600, _RPDO_DEFAULT, (0x200, 0x300, 0x400, 0x500)),
            ("tpdo", 0x1800, 0x1A00, _TPDO_DEFAULT, (0x180, 0x280, 0x380, 0x480)),
        ):
            for n in range(4):
                c, m = comm + n, mapping + n
                for sub, value, size, writable in (
                    (0, 6, 1, False), (1, cob[n] + self.node, 4, False), (2, 0xFE, 1, True),
                    (3, 0x0A, 2, True), (4, 0, 1, False), (5, 0x0A, 2, True), (6, 0, 1, True),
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

    def on_rpdo(self, n: int, values: dict) -> None:
        """Hook for sub-project D (Multi-Drive). The base mock only stores the values."""

    def _mapping(self, base: int, n: int) -> list[tuple[int, int, int]]:
        m = base + n - 1
        return [(raw >> 16, (raw >> 8) & 0xFF, raw & 0xFF) for raw in (self.od[(m, s)] for s in range(1, self.od[(m, 0)] + 1))]

    def _tpdo_frame(self, n: int) -> Frame:
        data = bytearray()
        for index, sub, bits in self._mapping(0x1A00, n):
            found = self._object(index, sub)
            value = found[0][found[1]] if found else 0
            data += (value & ((1 << bits) - 1)).to_bytes(bits // 8, "little")
        return Frame((0x180, 0x280, 0x380, 0x480)[n - 1] + self.node, bytes(data))

    def _rpdo(self, n: int, data: bytes) -> list[Frame]:
        values, pos = {}, 0
        for index, sub, bits in self._mapping(0x1600, n):
            raw = int.from_bytes(data[pos : pos + bits // 8], "little")
            pos += bits // 8
            values[(index, sub)] = raw
            found = self._object(index, sub)
            if found:
                found[0][found[1]] = raw
        self.rpdo_log.append((n, values))
        self.on_rpdo(n, values)
        if self.od[(0x1800 + n - 1, 2)] == 0xFE:
            return [self._tpdo_frame(n)]
        return []

    def _sync(self) -> list[Frame]:
        self._sync_count += 1
        out = []
        for n in range(1, 5):
            t = self.od[(0x1800 + n - 1, 2)]
            if t == 0 or (1 <= t <= 240 and self._sync_count % t == 0):
                out.append(self._tpdo_frame(n))
        return out
```
在 `handle` 中 NMT 分支之後加入：
```python
        if self.nmt_state == 0x05:
            if frame.can_id == 0x080:
                return self._sync()
            for n, base in enumerate((0x200, 0x300, 0x400, 0x500), 1):
                if frame.can_id == base + self.node:
                    return self._rpdo(n, frame.data)
```
`_object` 的 od 分支改為 `return self.od, (index, sub), (index, sub) in self.od_writable`。`_download` 在 `store[key] = value` 之前加入 mapping 規則：
```python
        if 0x1600 <= index <= 0x1603 or 0x1A00 <= index <= 0x1A03:
            if sub == 0 and value > 8:
                return self._abort(index, sub, 0x06090031)
            if sub != 0 and self.od[(index, 0)] != 0:
                return self._abort(index, sub, 0x08000022)
```

- [ ] **Step 4: 檢查點**

---

### Task 3: Motor 與 Controller 的 PDO API

**Files:** Modify `src/dexmart/motor.py`、`src/dexmart/controller.py`；Create `tests/test_pdo_motor.py`

**Produces:**
- `Motor` 讀取：`read_pdo(kind, n) -> PdoConfig`、`read_all_pdo() -> list[PdoConfig]`
- `Motor` 寫入：`set_pdo_mapping(kind, n, entries, *, confirm=False)`、`set_tpdo_timing(n, transmission_type, *, inhibit=None, event_time=None, confirm=False)`
- `Motor` TPDO：`tpdo(n)`、`wait_tpdo(n, timeout, after_seq=0)`
- `Motor` RPDO：`send_rpdo(n, values, *, confirm=False)`
- `Controller.send_sync(*, confirm=False)`

- [ ] **Step 1: 失敗測試 `tests/test_pdo_motor.py`**

```python
import pytest

from dexmart import pdo
from dexmart.errors import ConfigError, SafetyError, StaleStateError
from dexmart.frame import Frame


def test_read_pdo_defaults(rig):
    controller, motor, drive = rig
    cfg = motor.read_pdo("tpdo", 1)
    assert (cfg.cob_id, cfg.valid, cfg.transmission_type) == (0x186, True, 0xFE)
    assert [e.to_u32() for e in cfg.mapping.entries][2] == 0x30460510
    assert len(motor.read_all_pdo()) == 8


def test_set_mapping_and_timing(rig):
    controller, motor, drive = rig
    entries = [pdo.MapEntry(0x3046, 1, 8), pdo.MapEntry(0x3046, 5, 16)]
    with pytest.raises(SafetyError, match="confirm"):
        motor.set_pdo_mapping("tpdo", 2, entries)
    motor.set_pdo_mapping("tpdo", 2, entries, confirm=True)
    assert drive.od[(0x1A01, 0)] == 2 and drive.od[(0x1A01, 2)] == 0x30460510
    motor.set_tpdo_timing(2, 0xFF, event_time=20, confirm=True)
    assert (drive.od[(0x1801, 2)], drive.od[(0x1801, 5)]) == (0xFF, 20)
    with pytest.raises(ConfigError):
        motor.set_tpdo_timing(2, 0xFC, confirm=True)  # RTR types are not supported (§5.1)


def test_rpdo_tpdo_roundtrip_with_signed_speed(rig):
    controller, motor, drive = rig
    drive.od[(0x3046, 1)] = 2
    drive.od[(0x3046, 5)] = 0xFFF6
    motor.read_pdo("rpdo", 1)
    motor.read_pdo("tpdo", 1)
    controller.nmt_start(6, confirm=True)
    motor.send_rpdo(1, [99, 0, 0], confirm=True)  # Multi-Drive NULL
    sample = motor.wait_tpdo(1, 1.0)
    assert sample.values[(0x3046, 1)] == 2 and sample.values[(0x3046, 5)] == -10
    assert motor.enable_attempted


def test_rpdo_guards(rig):
    controller, motor, drive = rig
    with pytest.raises(SafetyError, match="mapping"):
        motor.send_rpdo(1, [99, 0, 0], confirm=True)
    motor.read_pdo("rpdo", 1)
    with pytest.raises(SafetyError, match="confirm"):
        motor.send_rpdo(1, [99, 0, 0])
    with pytest.raises(ConfigError):
        motor.send_rpdo(1, [300, 0, 0], confirm=True)
    assert drive.rpdo_log == []


def test_rpdo_ignored_in_pre_operational(rig):
    controller, motor, drive = rig
    motor.read_pdo("rpdo", 1)
    motor.read_pdo("tpdo", 1)
    motor.send_rpdo(1, [99, 0, 0], confirm=True)
    with pytest.raises(StaleStateError):
        motor.wait_tpdo(1, 0.2)


def test_tpdo_without_known_mapping_keeps_raw(rig):
    controller, motor, drive = rig
    controller.transport.inject_rx(Frame(0x186, bytes(8)))
    sample = motor.wait_tpdo(1, 1.0)
    assert sample.values is None and sample.raw == "00 " * 7 + "00"


def test_failed_mapping_change_forgets_mapping(rig):
    controller, motor, drive = rig
    motor.read_pdo("tpdo", 2)
    drive.inject = "sdo_timeout"
    with pytest.raises(Exception):
        motor.set_pdo_mapping("tpdo", 2, [pdo.MapEntry(0x3046, 1, 8)], confirm=True)
    controller.transport.inject_rx(Frame(0x286, b"\x01"))
    assert motor.wait_tpdo(2, 1.0).values is None


def test_sync(rig):
    controller, motor, drive = rig
    motor.read_pdo("tpdo", 3)
    motor.set_tpdo_timing(3, 1, confirm=True)
    controller.nmt_start(6, confirm=True)
    with pytest.raises(SafetyError, match="confirm"):
        controller.send_sync()
    controller.send_sync(confirm=True)
    assert motor.wait_tpdo(3, 1.0).number == 3
```

- [ ] **Step 2: RED**：`AttributeError: 'Motor' object has no attribute 'read_pdo'`

- [ ] **Step 3: Motor 實作**（import `from . import pdo as _pdo`）

`__init__` 在心跳訂閱之後加入：
```python
        self._pdo_maps: dict[tuple[str, int], tuple["_pdo.PdoMapping", frozenset]] = {}
        self._tpdo: dict[int, _pdo.TpdoSample] = {}
        self._tpdo_seq = {1: 0, 2: 0, 3: 0, 4: 0}
        for n in range(1, 5):
            session.subscribe(_pdo.default_cob_id("tpdo", n, node), lambda f, n=n: self._on_tpdo(n, f))
```
方法（放在 EMCY 區段之後）：
```python
    # PDO (CANopen v8 §5, §16). Never call SDO from the RX thread: TPDO decoding uses cached mappings only.
    def _remember_mapping(self, kind: str, n: int, mapping: "_pdo.PdoMapping") -> None:
        signed = frozenset()
        if self._driver is not _UNSET and self._driver is not None:
            signed = frozenset(_monitor_signed(self._driver))
        with self._cond:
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
        count = optional(self._sdo.read_u8, mp, 0)
        mapping = None
        if count is not None:
            if count > _pdo.MAX_ENTRIES:
                raise SdoProtocolError(f"node {self.node}: {kind}{n} mapping count {count} > 8")
            mapping = _pdo.PdoMapping(
                tuple(_pdo.MapEntry.from_u32(self._sdo.read_u32(mp, s)) for s in range(1, count + 1))
            )
            self._remember_mapping(kind, n, mapping)
        return _pdo.PdoConfig(
            kind,
            n,
            optional(self._sdo.read_u32, comm, 1),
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
        with self._op_lock:
            self._check_writable()
            with self._cond:
                self._pdo_maps.pop((kind, n), None)  # unknown until the procedure completes
            self._download(mp, 0, 0, f"{kind}{n} mapping count = 0", size=1)
            for sub, e in enumerate(mapping.entries, 1):
                self._download(mp, sub, e.to_u32(), f"{kind}{n} mapping {sub}", size=4)
            self._download(mp, 0, len(mapping.entries), f"{kind}{n} mapping count", size=1)
        self._remember_mapping(kind, n, mapping)

    def set_tpdo_timing(
        self, n: int, transmission_type: int, *, inhibit: int | None = None, event_time: int | None = None,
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
            values = known[0].unpack(frame.data, known[1]) if known else None
            self._tpdo_seq[n] += 1
            self._tpdo[n] = _pdo.TpdoSample(n, values, frame.data.hex(" "), time.monotonic(), self._tpdo_seq[n])
            self._cond.notify_all()

    def tpdo(self, n: int) -> "_pdo.TpdoSample | None":
        with self._cond:
            return self._tpdo.get(n)

    def wait_tpdo(self, n: int, timeout: float, after_seq: int = 0) -> "_pdo.TpdoSample":
        _pdo.check("tpdo", n)
        return self._wait(lambda: self._tpdo.get(n), timeout, after_seq, f"TPDO{n}")

    def send_rpdo(self, n: int, values, *, confirm: bool = False) -> None:
        """Pack with the mapping read or written in this session and send once. Operator-only on hardware."""
        if not confirm:
            raise SafetyError("send_rpdo needs confirm=True: an RPDO can carry motion commands")
        _pdo.check("rpdo", n)
        with self._op_lock:
            with self._cond:
                known = self._pdo_maps.get(("rpdo", n))
            if known is None:
                raise SafetyError(f"RPDO{n} mapping unknown: call read_pdo('rpdo', {n}) or set_pdo_mapping() first")
            data = known[0].pack(values)
            self._check_writable()
            self.enable_attempted = True
            self._session.send(Frame(_pdo.default_cob_id("rpdo", n, self.node), data))
```
模組層級 helper（放在 `_UNSET` 之後）：
```python
def _monitor_signed(driver: DriverFile):
    """(index, sub) of signed monitor registers, from the .ddi2 file."""
    from .driverlist import modbus_to_sdo

    for item in driver.monitor_user + driver.monitor_engineer:
        if item.signed:
            yield modbus_to_sdo(item.modbus)
```
（errors import 加入 `SdoProtocolError`。）

Controller：
```python
    def send_sync(self, *, confirm: bool = False) -> None:
        """SYNC (080h): synchronous TPDOs answer and synchronous RPDOs take effect. Operator-only on hardware."""
        if not confirm:
            raise SafetyError("send_sync needs confirm=True")
        self._session.send(Frame(SYNC_ID, b""))
```
（import `from .pdo import SYNC_ID`。）

- [ ] **Step 4: 檢查點**（mock＋vcan）

---

### Task 4: 驗收工具與文件

- [ ] `bench_readonly.py`：加入 `read_all_pdo` 段落。
- [ ] `bench_operator.py`：加入 `pdo-echo` 步驟。先讀 RPDO1 與 TPDO1，再 NMT start，送一次 Multi-Drive NULL（cmd 99，資料 0），記錄 TPDO1，最後 NMT pre-op。此步驟需要 01-11 為 0、1 或 2，否則驅動器會用不同的 mapping（§16）。
- [ ] ACCEPTANCE、RUNBOOK、README、CLAUDE.md 加上 PDO 的說明，以及 spec C §6 的 UNKNOWN。
- [ ] 最終驗證，之後交 reviewer 審查。
