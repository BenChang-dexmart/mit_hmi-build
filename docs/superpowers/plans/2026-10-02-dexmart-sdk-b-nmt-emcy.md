# 子專案 B：NMT、EMCY、心跳 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** 接收 EMCY 與心跳、讀寫錯誤暫存器、錯誤歷史與心跳時間，並送出 NMT 命令。另外補上 u8／u32 的 SDO 存取，子專案 C 也會用到。

**Architecture:** `sdo.py` 加入通用的 expedited download 與 u8／u32 讀寫。`Motor` 訂閱 `0x80+node`（EMCY）與 `0x700+node`（心跳），結果存在 Motor 內。`Controller` 送 NMT 命令（ID `0x000`），走 `Session.send`，所以 `close()` 開始後一律拒絕。

**Spec:** `docs/superpowers/specs/2026-10-02-dexmart-sdk-b-nmt-emcy-design.md`

## Global Constraints

沿用子專案 A plan 的全部約束。另外：
- NMT 命令、1003h 清除、1017h 寫入都要 `confirm=True`。1003h 清除與 1017h 寫入另外要通過 `_check_writable`：韌體在 verified 名單內，且沒有結果未知的寫入。
- EMCY 與心跳只做記錄，SDK 不據此自動送出任何封包。
- 實機上的 NMT 命令、1003h 清除、1017h 寫入都只由操作員執行。

## Review Focus

1. 驅動器在 Stopped 狀態時不回應 SDO：呼叫應該在逾時後拋 `SdoTimeoutError`，不能卡住（Task 3 測試）。
2. 收到格式錯誤的 EMCY（長度不是 8）或心跳（長度不是 1）時：要記錄 log 並丟棄，不能讓 RX thread 停掉（Task 2 測試）。
3. NMT 的 node 超出 0～127 時：拋 `ConfigError`，不送出任何封包（Task 3 測試）。
4. `close()` 開始後送 NMT：拋 `SessionClosedError`（Task 3 測試）。
5. 1003h:00 的筆數超過 16 時：只讀到 16 筆，不會讀到不存在的 sub-index（Task 2 測試）。

---

### Task 1: SDO u8／u32

**Files:** Modify `src/dexmart/sdo.py`; Create `tests/test_sdo_sizes.py`

**Produces:** `download_request(index, sub, data: bytes) -> bytes`（data 長度為 1、2 或 4）；`SdoClient.write_u8`、`write_u32`、`read_u8`、`read_u32`。`write_u16` 改為經 `download_request` 實作。

- [ ] **Step 1: 失敗測試 `tests/test_sdo_sizes.py`**

```python
import pytest

from dexmart import sdo
from dexmart.errors import ConfigError, SdoProtocolError


class Script:
    def __init__(self, *pairs):
        self.pairs = [(bytes.fromhex(a), bytes.fromhex(b)) for a, b in pairs]

    def __call__(self, node, request):
        want, reply = self.pairs.pop(0)
        assert request == want
        return reply


@pytest.mark.parametrize(
    "data, command",
    [(b"\x00", 0x2F), (b"\x21\x00", 0x2B), (b"\x06\x02\x00\x80", 0x23)],  # CANopen v8 §4.2: n = 4 - len
)
def test_download_request_command_byte(data, command):
    assert sdo.download_request(0x1400, 1, data)[0] == command


def test_download_request_rejects_other_lengths():
    with pytest.raises(ConfigError):
        sdo.download_request(0x1400, 1, b"\x00\x00\x00")


def test_write_u8_and_u32():
    ex = Script(
        ("2F 03 10 00 00 00 00 00", "60 03 10 00 00 00 00 00"),  # clear 1003h error history
        ("23 00 14 01 06 02 00 80", "60 00 14 01 00 00 00 00"),
    )
    c = sdo.SdoClient(ex, 6)
    c.write_u8(0x1003, 0, 0)
    c.write_u32(0x1400, 1, 0x80000206)
    with pytest.raises(ConfigError):
        c.write_u8(0x1003, 0, 256)
    with pytest.raises(ConfigError):
        c.write_u32(0x1400, 1, 1 << 32)


def test_read_u8_and_u32():
    ex = Script(
        ("40 01 10 00 00 00 00 00", "4F 01 10 00 02 00 00 00"),
        ("40 03 10 01 00 00 00 00", "43 03 10 01 10 23 05 00"),
        ("40 01 10 00 00 00 00 00", "4B 01 10 00 02 00 00 00"),
    )
    c = sdo.SdoClient(ex, 6)
    assert c.read_u8(0x1001, 0) == 2
    assert c.read_u32(0x1003, 1) == 0x00052310
    with pytest.raises(SdoProtocolError, match="expected u8"):
        c.read_u8(0x1001, 0)
```

- [ ] **Step 2: 確認 RED**：`env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_sdo_sizes.py` → `AttributeError: module 'dexmart.sdo' has no attribute 'download_request'`

- [ ] **Step 3: 實作**：把 `download_u16_request` 換成下列兩個函式（`download_u16_request` 保留為 wrapper，供既有測試使用）：

```python
def download_request(index: int, sub: int, data: bytes) -> bytes:
    """Expedited download (§4.2) of 1, 2 or 4 bytes: ccs=1, e=1, s=1, n = 4 - len(data)."""
    if len(data) not in (1, 2, 4):
        raise ConfigError(f"expedited download needs 1, 2 or 4 bytes, not {len(data)}")
    return bytes([0x23 | (4 - len(data)) << 2]) + _mux(index, sub) + data.ljust(4, b"\0")


def download_u16_request(index: int, sub: int, value: int) -> bytes:
    return download_request(index, sub, _pack(value, 2))


def _pack(value: int, size: int) -> bytes:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << (8 * size):
        raise ConfigError(f"u{8 * size} value {value!r} out of range")
    return value.to_bytes(size, "little")
```

把 `SdoClient` 的寫入改成依大小分派：
```python
    def write_u8(self, index: int, sub: int, value: int) -> None:
        self._download(index, sub, _pack(value, 1))

    def write_u16(self, index: int, sub: int, value: int) -> None:
        self._download(index, sub, _pack(value, 2))

    def write_u32(self, index: int, sub: int, value: int) -> None:
        self._download(index, sub, _pack(value, 4))

    def _download(self, index: int, sub: int, data: bytes) -> None:
        request = download_request(index, sub, data)
        with self._lock:
            reply = self._call(index, sub, request)
            self._check_initiate(index, sub, reply, scs=3)

    def read_u8(self, index: int, sub: int) -> int:
        data = self.upload(index, sub)
        if len(data) == 1 or (len(data) == 4 and data[1:] == b"\0\0\0"):
            return data[0]
        raise SdoProtocolError(f"node {self.node} {index:04X}h:{sub:02X}h: expected u8, got {data.hex(' ')}")

    def read_u32(self, index: int, sub: int) -> int:
        data = self.upload(index, sub)
        if len(data) == 4:
            return struct.unpack("<I", data)[0]
        raise SdoProtocolError(f"node {self.node} {index:04X}h:{sub:02X}h: expected u32, got {data.hex(' ')}")
```
並刪除舊的 `write_u16`／`_write_u16`。值檢查放在 `_pack` 中，所以超出範圍時會在送出前就拋 `ConfigError`（`test_write_u16_rejects_out_of_range_before_sending` 仍會通過）。

- [ ] **Step 4: 檢查點**：`.venv/bin/ruff format src tests && bash scripts/check.sh` → 全部通過

---

### Task 2: EMCY、心跳、錯誤暫存器與歷史、心跳時間（Motor＋Mock）

**Files:** Create `src/dexmart/nmt.py`；Modify `src/dexmart/motor.py`、`src/dexmart/transport/mock.py`；Create `tests/test_nmt_emcy.py`

**Produces:**
- `dexmart.nmt`：
  - 常數：`EMCY_BASE = 0x80`、`HEARTBEAT_BASE = 0x700`、`NMT_ID = 0x000`、`NmtCommand`（START=0x01、STOP=0x02、PRE_OPERATIONAL=0x80、RESET_NODE=0x81、RESET_COMMUNICATION=0x82）、`NMT_STATES = {0x00: "boot-up", 0x04: "stopped", 0x05: "operational", 0x7F: "pre-operational"}`、`EMCY_CODES`（§6 表）、`ERROR_REGISTER_BITS`
  - 資料結構：`EmcyEvent(error_code, error_register, m1_alarm, m2_alarm, raw, received_at, seq)`，屬性 `description`、`error_reset`；`Heartbeat(state, name, received_at, seq)`，屬性 `age`；`ErrorHistoryEntry(alarm, error_code, raw)`
  - 函式：`decode_emcy(data, received_at, seq)`
- `Motor`：
  - 屬性：`emcy_events`、`last_emcy`、`heartbeat`
  - 等待：`wait_emcy(timeout, after_seq=0)`、`wait_heartbeat(timeout, after_seq=0)`
  - 讀取：`read_error_register()`、`read_error_history()`、`read_heartbeat_time()`
  - 寫入：`clear_error_history(*, confirm=False)`、`set_heartbeat_time(ms, *, confirm=False)`
- `MockDrive`：
  - 屬性：`nmt_state`（預設 0x7F）、`od_size`
  - 新增物件：1001h、1003h、1017h
  - 方法：`emcy_frame(code, register, m1, m2)`、`heartbeat_frame()`
  - NMT 處理：Stopped 時不回應 SDO；Reset node 時斷電重開，並送出上線報文

- [ ] **Step 1: 失敗測試 `tests/test_nmt_emcy.py`**

```python
import time

import pytest

from dexmart.errors import SafetyError
from dexmart.frame import Frame


def wait_until(cond, timeout=1.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline
        time.sleep(0.005)


def test_emcy_decoded_and_kept(bench):
    motor, drive, transport, _ = bench
    transport.inject_rx(drive.emcy_frame(0x2310, 0x02, 5, 0))
    event = motor.wait_emcy(1.0)
    assert (event.error_code, event.error_register, event.m1_alarm, event.m2_alarm) == (0x2310, 0x02, 5, 0)
    assert "Current" in event.description and not event.error_reset
    transport.inject_rx(Frame(0x86, bytes(8)))
    assert motor.wait_emcy(1.0, after_seq=event.seq).error_reset
    assert len(motor.emcy_events) == 2 and motor.last_emcy.error_reset


def test_emcy_history_is_bounded(bench):
    motor, drive, transport, _ = bench
    for i in range(70):
        transport.inject_rx(drive.emcy_frame(0x1000, 0x01, i, 0))
    wait_until(lambda: motor.last_emcy is not None and motor.last_emcy.m1_alarm == 69)
    assert len(motor.emcy_events) == 64 and motor.emcy_events[0].m1_alarm == 6


def test_malformed_emcy_and_heartbeat_are_dropped(bench):
    motor, drive, transport, session = bench
    transport.inject_rx(Frame(0x86, bytes(3)))
    transport.inject_rx(Frame(0x706, bytes(2)))
    transport.inject_rx(drive.heartbeat_frame())
    hb = motor.wait_heartbeat(1.0)
    assert hb.state == 0x7F and motor.emcy_events == []
    assert session.failure is None


def test_heartbeat_states(bench):
    motor, drive, transport, _ = bench
    transport.inject_rx(Frame(0x706, b"\x05"))
    hb = motor.wait_heartbeat(1.0)
    assert (hb.state, hb.name) == (0x05, "operational") and hb.age < 1.0
    transport.inject_rx(Frame(0x706, b"\x00"))
    assert motor.wait_heartbeat(1.0, after_seq=hb.seq).name == "boot-up"


def test_error_register_and_history(bench):
    motor, drive, *_ = bench
    drive.od[(0x1001, 0)] = 0x02
    drive.od[(0x1003, 0)] = 2
    drive.od[(0x1003, 1)] = (5 << 16) | 0x2310
    drive.od[(0x1003, 2)] = (0 << 16) | 0x8130
    assert motor.read_error_register() == 0x02
    history = motor.read_error_history()
    assert [(h.alarm, h.error_code) for h in history] == [(5, 0x2310), (0, 0x8130)]
    with pytest.raises(SafetyError, match="confirm"):
        motor.clear_error_history()
    motor.clear_error_history(confirm=True)
    assert drive.od[(0x1003, 0)] == 0 and motor.read_error_history() == []


def test_error_history_count_is_capped(bench):
    motor, drive, *_ = bench
    drive.od[(0x1003, 0)] = 40  # a corrupt count must not make us read past sub-index 10h
    assert len(motor.read_error_history()) == 16


def test_heartbeat_time(bench):
    motor, drive, *_ = bench
    assert motor.read_heartbeat_time() == 0
    with pytest.raises(SafetyError, match="confirm"):
        motor.set_heartbeat_time(100)
    motor.set_heartbeat_time(100, confirm=True)
    assert drive.od[(0x1017, 0)] == 100
```

- [ ] **Step 2: 確認 RED**：`... pytest -q tests/test_nmt_emcy.py` → `AttributeError: 'MockDrive' object has no attribute 'emcy_frame'`

- [ ] **Step 3: 實作 `src/dexmart/nmt.py`**

```python
"""CANopen NMT, heartbeat and EMCY definitions (DEXMART CANopen v8 §6, §7)."""

import time
from dataclasses import dataclass

EMCY_BASE = 0x80
HEARTBEAT_BASE = 0x700
NMT_ID = 0x000


class NmtCommand:
    START = 0x01
    STOP = 0x02
    PRE_OPERATIONAL = 0x80
    RESET_NODE = 0x81
    RESET_COMMUNICATION = 0x82


NMT_STATES = {0x00: "boot-up", 0x04: "stopped", 0x05: "operational", 0x7F: "pre-operational"}

EMCY_CODES = {  # §6
    0x0000: "Error reset or no error",
    0x1000: "Generic error",
    0x2000: "Current - generic error",
    0x2100: "Current, CANopen device input side - generic",
    0x2200: "Current inside the CANopen device - generic",
    0x2300: "Current, CANopen device output side - generic",
    0x3000: "Voltage - generic error",
    0x3100: "Mains voltage - generic",
    0x3200: "Voltage inside the CANopen device - generic",
    0x3300: "Output voltage - generic",
    0x4000: "Temperature - generic error",
    0x4100: "Ambient temperature - generic",
    0x4200: "Device temperature - generic",
    0x5000: "CANopen device hardware - generic error",
    0x6000: "CANopen device software - generic error",
    0x6100: "Internal software - generic",
    0x6200: "User software - generic",
    0x6300: "Data set - generic",
    0x7000: "Additional modules - generic error",
    0x8000: "Monitoring - generic error",
    0x8100: "Communication - generic",
    0x8110: "CAN overrun (objects lost)",
    0x8120: "CAN in error passive mode",
    0x8130: "Life guard error or heartbeat error",
    0x8140: "recovered from bus off",
    0x8150: "CAN-ID collision",
    0x8200: "Protocol error - generic",
    0x8210: "PDO not processed due to length error",
    0x8220: "PDO length exceeded",
    0x8230: "DAM MPDO not processed, destination object not available",
    0x8240: "Unexpected SYNC data length",
    0x8250: "RPDO timeout",
    0x9000: "External error - generic error",
    0xF000: "Additional functions - generic error",
    0xFF00: "Device specific - generic error",
}

ERROR_REGISTER_BITS = (
    "Generic error",
    "Current",
    "Voltage",
    "Temperature",
    "Communication error",
    "Device profile specific",
    "Reserved",
    "Manufacturer specific",
)


def describe_emcy(code: int) -> str:
    """Exact §6 text, else the text of the code's group (high byte, then high nibble)."""
    for key in (code, code & 0xFFF0, code & 0xFF00, code & 0xF000):
        if key in EMCY_CODES:
            return EMCY_CODES[key]
    return "unknown"


@dataclass(frozen=True)
class EmcyEvent:
    """One EMCY frame. Bytes 6 and 7 carry the M1/M2 alarm codes (§6; UNKNOWN for OMS until checked)."""

    error_code: int
    error_register: int
    m1_alarm: int
    m2_alarm: int
    raw: str
    received_at: float
    seq: int

    @property
    def error_reset(self) -> bool:
        return self.error_code == 0

    @property
    def description(self) -> str:
        return describe_emcy(self.error_code)


@dataclass(frozen=True)
class Heartbeat:
    state: int
    name: str
    received_at: float
    seq: int

    @property
    def age(self) -> float:
        return time.monotonic() - self.received_at


@dataclass(frozen=True)
class ErrorHistoryEntry:
    alarm: int  # high 16 bits of the 1003h entry
    error_code: int  # low 16 bits
    raw: int


def decode_emcy(data: bytes, received_at: float, seq: int) -> EmcyEvent:
    if len(data) != 8:
        raise ValueError(f"EMCY needs 8 bytes, got {len(data)}")
    return EmcyEvent(data[0] | data[1] << 8, data[2], data[6], data[7], data.hex(" "), received_at, seq)
```

- [ ] **Step 4: Motor 加入**（imports：`import collections`、`from . import nmt as _nmt`）

在 `__init__` 中 `session.subscribe(mit.feedback_id(node), self._on_feedback)` 的下一行加入：
```python
        self._emcy = collections.deque(maxlen=64)
        self._emcy_seq = 0
        self._heartbeat: _nmt.Heartbeat | None = None
        self._hb_seq = 0
        session.subscribe(_nmt.EMCY_BASE + node, self._on_emcy)
        session.subscribe(_nmt.HEARTBEAT_BASE + node, self._on_heartbeat)
```
`Motor._download` 加一個參數 `size: int = 2`，依大小呼叫 `write_u8`／`write_u16`／`write_u32`：
```python
    def _download(self, index: int, sub: int, value: int, what: str, size: int = 2) -> None:
        """SDO download. Any failure except an SDO abort leaves the result unknown and blocks writes."""
        write = {1: self._sdo.write_u8, 2: self._sdo.write_u16, 4: self._sdo.write_u32}[size]
        try:
            write(index, sub, value)
        ...（其餘不變）
```
在 `read_dynamic` 之後加入：
```python
    # EMCY, heartbeat, error history (CANopen v8 §6, §7, §14.1)
    def _on_emcy(self, frame: Frame) -> None:  # RX thread
        with self._cond:
            self._emcy_seq += 1
            event = _nmt.decode_emcy(frame.data, time.monotonic(), self._emcy_seq)  # ValueError: logged, dropped
            self._emcy.append(event)
            self._cond.notify_all()

    def _on_heartbeat(self, frame: Frame) -> None:  # RX thread
        if len(frame.data) != 1:
            raise ValueError(f"heartbeat needs 1 byte, got {len(frame.data)}")
        state = frame.data[0]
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
        return self._wait(lambda: self._emcy[-1] if self._emcy else None, timeout, after_seq, "EMCY")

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
```

- [ ] **Step 5: Mock 加入**

在 `__init__` 中 `self.maintenance: list[int] = []` 的下一行加入：
```python
        self.nmt_state = 0x7F  # pre-operational after power-on (§7.1)
        self.od_size: dict[tuple[int, int], int] = {}  # bytes per object; default 2
        for key, size in (((0x1001, 0), 1), ((0x1003, 0), 1), ((0x1017, 0), 2)):
            self.od[key] = 0
            self.od_size[key] = size
        for sub in range(1, 17):
            self.od[(0x1003, sub)] = 0
            self.od_size[(0x1003, sub)] = 4
```
`_object` 的最後一個 `if (index, sub) in self.od` 改為：
```python
        if (index, sub) in self.od:
            return self.od, (index, sub), index in (_NET_IO_X, 0x1017) or (index, sub) == (0x1003, 0)
```
`_upload_initiate` 結尾的 u16 回覆改為依大小編碼：
```python
        store, key, _ = found
        size = self.od_size.get(key, 2) if store is self.od else 2
        return bytes([0x43 | (4 - size) << 2]) + mux + store[key].to_bytes(size, "little").ljust(4, b"\0")
```
`_download` 開頭的指令檢查改為：
```python
        size = {0x2F: 1, 0x2B: 2, 0x23: 4}.get(req[0])
        if size is None:
            return self._abort(index, sub, 0x06070010)
        value = int.from_bytes(req[4 : 4 + size], "little")
```
並在 `found = self._object(...)` 之後、寫入之前加入大小檢查：
```python
        expected = self.od_size.get(key, 2) if store is self.od else 2
        if size != expected:
            return self._abort(index, sub, 0x06070010)
```
（`store, key, writable = found` 要放在這段之前。）`_maintenance` 處理 `0x1003:00` 寫 0 的情形：在 `store[key] = value` 之後加入
```python
            if key == (0x1003, 0) and value == 0:
                for sub in range(1, 17):
                    self.od[(0x1003, sub)] = 0
```
最後新增方法：
```python
    def emcy_frame(self, code: int, register: int, m1: int, m2: int) -> Frame:
        return Frame(0x80 + self.node, bytes([code & 0xFF, code >> 8, register, 0, 0, 0, m1, m2]))

    def heartbeat_frame(self) -> Frame:
        return Frame(0x700 + self.node, bytes([self.nmt_state]))
```

- [ ] **Step 6: 檢查點**：`.venv/bin/ruff format src tests && bash scripts/check.sh` → 全部通過

---

### Task 3: NMT 命令（Controller）與 Mock NMT

**Files:** Modify `src/dexmart/controller.py`、`src/dexmart/transport/mock.py`、`tests/test_nmt_emcy.py`

**Produces:** `Controller.nmt(command, node=0, *, confirm=False)`、`nmt_start`／`nmt_stop`／`nmt_pre_operational`／`nmt_reset_node`／`nmt_reset_communication(node=0, *, confirm=False)`

- [ ] **Step 1: 在 `tests/test_nmt_emcy.py` 加失敗測試**

```python
from dexmart import Controller, MockDrive
from dexmart.errors import ConfigError, SdoTimeoutError, SessionClosedError


def test_nmt_commands(rig):
    controller, motor, drive = rig
    with pytest.raises(SafetyError, match="confirm"):
        controller.nmt_start(6)
    controller.nmt_start(6, confirm=True)
    assert controller.transport.sent[-1] == Frame(0x000, bytes([0x01, 6]))
    assert drive.nmt_state == 0x05
    controller.nmt_pre_operational(0, confirm=True)  # broadcast
    assert drive.nmt_state == 0x7F
    for node in (-1, 128):
        with pytest.raises(ConfigError):
            controller.nmt_stop(node, confirm=True)


def test_stopped_drive_does_not_answer_sdo(rig):
    controller, motor, drive = rig
    controller.nmt_stop(6, confirm=True)
    assert drive.nmt_state == 0x04
    with pytest.raises(SdoTimeoutError):
        motor.read_raw("07-23", "ram")
    controller.nmt_pre_operational(6, confirm=True)
    assert motor.read_raw("07-23", "ram") == 0


def test_reset_node_reboots_and_announces(rig):
    controller, motor, drive = rig
    drive.ram[(7, 23)] = 33
    controller.nmt_reset_node(6, confirm=True)
    assert motor.wait_heartbeat(1.0).name == "boot-up"
    assert drive.ram[(7, 23)] == drive.eep[(7, 23)]


def test_nmt_refused_after_close_starts():
    controller = Controller.mock(MockDrive(6))
    controller.close()
    with pytest.raises(SessionClosedError):
        controller.nmt_start(6, confirm=True)
```

- [ ] **Step 2: 確認 RED**：`AttributeError: 'Controller' object has no attribute 'nmt_start'`

- [ ] **Step 3: Controller 實作**（import `from .frame import Frame`、`from .nmt import NMT_ID, NmtCommand`、`from .errors import SafetyError`）

```python
    # NMT (CANopen v8 §7.4). Every command needs confirm=True; node 0 addresses every node.
    def nmt(self, command: int, node: int = 0, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("NMT commands need confirm=True (reset node restarts the drive)")
        if command not in (0x01, 0x02, 0x80, 0x81, 0x82):
            raise ConfigError(f"unknown NMT command 0x{command:02X}")
        if isinstance(node, bool) or not isinstance(node, int) or not 0 <= node <= 127:
            raise ConfigError(f"NMT node {node!r} outside 0..127")
        self._session.send(Frame(NMT_ID, bytes([command, node])))

    def nmt_start(self, node: int = 0, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.START, node, confirm=confirm)

    def nmt_stop(self, node: int = 0, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.STOP, node, confirm=confirm)

    def nmt_pre_operational(self, node: int = 0, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.PRE_OPERATIONAL, node, confirm=confirm)

    def nmt_reset_node(self, node: int = 0, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.RESET_NODE, node, confirm=confirm)

    def nmt_reset_communication(self, node: int = 0, *, confirm: bool = False) -> None:
        self.nmt(NmtCommand.RESET_COMMUNICATION, node, confirm=confirm)
```

- [ ] **Step 4: Mock NMT**：`handle` 開頭加入
```python
        if frame.can_id == 0x000 and len(frame.data) == 2 and frame.data[1] in (0, self.node):
            return self._nmt(frame.data[0])
```
`_sdo` 開頭加入 `if self.nmt_state == 0x04: return []  # stopped: only NMT and heartbeat (§7.1)`，新增方法：
```python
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
```

- [ ] **Step 5: 檢查點**：`.venv/bin/ruff format src tests && bash scripts/check.sh && bash scripts/check-vcan.sh` → 全部通過

---

### Task 4: 驗收工具與文件

- [ ] `scripts/bench_readonly.py` 加入以下段落：`read_error_register`、`read_error_history`、`read_heartbeat_time`，以及一段 2 秒的被動監聽，記錄期間收到的 `heartbeat`、`emcy_events` 與 `session.dropped`。這段監聽只聽，不送任何封包。
- [ ] `scripts/bench_operator.py` 加入兩個步驟：
  - `nmt-cycle`：pre-op → start → 等待心跳 → pre-op，測試前先以 `set_heartbeat_time(100, confirm=True)` 開啟心跳，最後恢復原值。
  - `reset-node`：重開機，並記錄上線報文。
- [ ] `docs/ACCEPTANCE.md`：A 部分加入 EMCY 與心跳監聽、1001h／1003h／1017h 讀取；B 部分加入 NMT 步驟，以及 spec B §6 的三項 UNKNOWN。
- [ ] `docs/MONDAY_RUNBOOK.md`：第 3 步表格加入 `nmt-cycle` 與 `reset-node`。
- [ ] README 與 CLAUDE.md 各加一段 B 的說明。
- [ ] 最終驗證：`bash scripts/check.sh && bash scripts/check-vcan.sh`。之後交 reviewer 審查。
