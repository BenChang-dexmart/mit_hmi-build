# 多馬達（同一條 CAN 匯流排）實作計畫

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** SDK 支援多軸批次 MIT 與全部停機；HMI 可連多顆、切換目前軸、開獨立的多軸總覽與單軸監視視窗。

**Architecture:** SDK 只在 `Controller`／`Motor` 加少量方法（`send_mit_many`、`wait_states`、`disable_all`、非 MIT node 只供 SDO），所有安全規則仍在 `Motor`。HMI 沿用 `on_connected(motor)`／`on_disconnected()` 的頁面介面切換目前軸；總覽與單軸視窗是新的 Toplevel，SDO 一律經同一條 `Worker`。

**Tech Stack:** Python 3.11+ 標準函式庫、tkinter、pytest（mock）。

**Spec:** `docs/superpowers/specs/2026-10-07-multi-motor-design.md`

## Global Constraints

- 只用標準函式庫；不加相依套件。
- 一律用 `bash scripts/check.sh`（或 `bash scripts/check.sh tests/x.py::test_y`）跑測試；格式化用 `.venv/bin/ruff format src tests`。不要直接呼叫 `pytest`（本機 ROS 環境會壞）。
- 程式與註解英文；HMI 每個 `T("...")` 字串都要在 `src/dexmart_hmi/strings.py` 加簡中與英文（`test_every_interface_string_has_simplified_and_english` 會檢查）。
- MIT 合法 ID：`mit.VALID_MOTOR_IDS`；CANopen node 範圍 1～127。
- 非 MIT node（不在 `VALID_MOTOR_IDS`）絕不送 MIT 類 frame（FC／FD／FE／MIT）：CAN ID 0x10～0x20 等同其他馬達的回饋 ID。
- 看門狗與 error 只影響該顆；人按的急停一律全部停。
- 所有 HMI 型號共用連線設定的同一個 `model`（spec 未要求每顆不同型號；目前只有 PJI106 有 `verified_firmware`）。
- 所有驗證都是 mock；不得宣稱實機通過。
- commit：每個 task 結尾 commit 到本機 `master`（使用者已核准本計畫才算要求 commit），只 stage 列出的路徑，不 push。

## Review Focus

- 非 MIT node 在 `Controller.close()`、急停、看門狗路徑都不會送出 FD frame（ID 衝突）→ Task 1 測試。
- `send_mit_many` 中一顆的 `_op_lock` 被 SDO 佔住時，其他顆不被延遲 → Task 2 測試。
- 連線時一顆離線（不回 SDO），連線仍成功且目前軸是在線的那顆 → Task 5 測試。
- 切換目前軸時 MIT 視窗正在連續送出 → 拒絕切換、MIT 不中斷 → Task 5 測試。
- 急停時有一顆 FD 送失敗，其他顆仍送出 FD → Task 3（SDK）與 Task 7（HMI）測試。

---

### Task 1: 非 MIT node 只供 SDO

**Files:**
- Modify: `src/dexmart/motor.py:107-180`（`__init__` 的 ID 檢查與訂閱）、`:880-934`（`prepare`／`enable`／`disable`）、`:1022-1035`（`set_zero`／`send_mit`）
- Test: `tests/test_multi_motor.py`（新檔）

**Interfaces:**
- Produces: `Motor.mit_capable: bool`（property）；非 MIT node 的 `prepare()`／`enable()`／`set_zero()`／`send_mit()` 丟 `ConfigError`；`disable()` 對非 MIT node 不送任何 frame、不丟例外。node 不在 1～127 時 `Motor(...)` 丟 `ConfigError`。

- [ ] **Step 1: 加 `BusyError`，寫失敗測試**

`src/dexmart/errors.py`，放在 `SafetyError` 之後（Task 2 會用到；先加好，測試檔頭才 import 得到）：

```python
class BusyError(SafetyError):
    """The motor's operation lock is held (an SDO exchange is running); nothing was sent."""
```

```python
# tests/test_multi_motor.py
"""Several motors on one bus (mock only)."""

import logging
import threading
import time

import pytest

from dexmart import Controller, MockDrive, mit
from dexmart.errors import BusyError, ConfigError, SafetyError

from conftest import FW


@pytest.fixture
def pair(verified_model):
    """(controller, {node: motor}, {node: drive}) with nodes 6 and 7."""
    drives = {n: MockDrive(n, firmware_version=FW) for n in (6, 7)}
    controller = Controller.mock(*drives.values(), sdo_timeout=0.2)
    motors = {n: controller.add_motor(n, verified_model, watchdog=None) for n in drives}  # no FD mid-test
    yield controller, motors, drives
    controller.close()


def test_non_mit_node_reads_sdo_but_refuses_mit(verified_model):
    drive = MockDrive(20, firmware_version=FW)
    controller = Controller.mock(drive, sdo_timeout=0.2)
    m = controller.add_motor(20, verified_model)
    assert not m.mit_capable
    assert m.read_raw("01-11", "ram") == 6
    for call in (m.prepare, m.enable, lambda: m.set_zero(confirm=True), lambda: m.send_mit(0, 0, 0, 0, 0)):
        with pytest.raises(ConfigError, match="MIT"):
            call()
    sent_before = len(controller.transport.sent)
    m.disable()  # stop path: never raises, sends nothing on CAN ID 0x14
    controller.close()
    assert len(controller.transport.sent) == sent_before


def test_node_outside_canopen_range_is_refused(verified_model):
    controller = Controller.mock(sdo_timeout=0.2)
    for node in (0, 128):
        with pytest.raises(ConfigError):
            controller.add_motor(node, verified_model)
    controller.close()
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `bash scripts/check.sh tests/test_multi_motor.py -k "non_mit or outside"`
Expected: FAIL，`add_motor(20, ...)` 丟 `ConfigError: node 0x14 is not a valid MIT motor_id`

- [ ] **Step 3: 實作**

`Motor.__init__` 把原本的 ID 檢查換成：

```python
        if isinstance(node, bool) or not isinstance(node, int) or not 1 <= node <= 127:
            raise ConfigError(f"node {node!r} is outside the CANopen range 1-127")
        self.node = node
```

並把回饋訂閱改成只對 MIT node：

```python
        if node in mit.VALID_MOTOR_IDS:  # other ids share CAN ids with MIT replies (0x10 + motor_id)
            session.subscribe(mit.feedback_id(node), self._on_feedback)
```

加 property 與檢查（放在 `limits` property 之前）：

```python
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
```

在 `prepare()`（`with self._op_lock:` 之前）、`enable()`、`set_zero()`（confirm 檢查之後）、`send_mit()`（`with self._op_lock:` 之前）第一行呼叫 `self._require_mit_id()`。`disable()` 開頭加：

```python
        if not self.mit_capable:
            return  # MIT was never possible on this id; an FD here would spoof another motor's reply id
```

- [ ] **Step 4: 跑測試確認通過**

Run: `bash scripts/check.sh tests/test_multi_motor.py`
Expected: PASS（2 passed）

- [ ] **Step 5: 全部測試**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部 passed（基準 462 passed、1 skipped，加上本 task 的 2 個）

- [ ] **Step 6: Commit**

```bash
git add src/dexmart/errors.py src/dexmart/motor.py tests/test_multi_motor.py
git commit -m "mit_hmi: SDO-only motors for ids outside the MIT range"
```

---

### Task 2: 批次 MIT（`send_mit_many`、`wait_states`、頻寬警告）

**Files:**
- Modify: `src/dexmart/motor.py:1029-1058`（`send_mit` 加 `blocking`）
- Modify: `src/dexmart/controller.py`（新方法；檔頭 import）
- Test: `tests/test_multi_motor.py`

**Interfaces:**
- Consumes: `BusyError`（Task 1）。
- Produces:
  - `Motor.send_mit(pos, vel, kp, kd, tau, *, blocking: bool = True) -> None`；`blocking=False` 且 `_op_lock` 被佔時丟 `BusyError`，什麼都不送。
  - `Controller.send_mit_many(commands: dict[int, tuple[float, float, float, float, float]]) -> dict[int, bool]`
  - `Controller.last_mit_errors: dict[int, Exception]`（每次 `send_mit_many` 重設）
  - `Controller.wait_states(timeout: float, after: dict[int, int]) -> dict[int, MotorState | None]`
  - 模組常數 `controller.BUS_BITRATE = 1_000_000`、`controller.FRAME_BITS = 125`

- [ ] **Step 1: 寫失敗測試**（附加到 `tests/test_multi_motor.py`）

```python
def _prepared(motors):
    for m in motors.values():
        m.prepare()
        m.enable()
    return {n: m.wait_state(1.0).seq for n, m in motors.items()}


def test_send_mit_many_sends_every_motor(pair):
    controller, motors, drives = pair
    seqs = _prepared(motors)
    sent = controller.send_mit_many({6: (0.5, 0, 10, 1, 0), 7: (-0.5, 0, 10, 1, 0)})
    assert sent == {6: True, 7: True} and controller.last_mit_errors == {}
    states = controller.wait_states(1.0, after=seqs)
    assert abs(states[6].pos - 0.5) < 0.001 and abs(states[7].pos + 0.5) < 0.001


def test_send_mit_many_skips_a_busy_or_refused_motor(pair):
    controller, motors, drives = pair
    _prepared(motors)
    held, release = threading.Event(), threading.Event()

    def hold():
        with motors[6]._op_lock:  # what an SDO write on node 6 does
            held.set()
            release.wait(2.0)

    t = threading.Thread(target=hold)
    t.start()
    held.wait(1.0)
    start = time.monotonic()
    sent = controller.send_mit_many({6: (0, 0, 10, 1, 0), 7: (0, 0, 10, 1, 999.0)})
    assert time.monotonic() - start < 0.05  # node 6 did not delay the batch
    release.set()
    t.join()
    assert sent == {6: False, 7: False}
    assert isinstance(controller.last_mit_errors[6], BusyError)
    assert isinstance(controller.last_mit_errors[7], SafetyError)  # tau above peak torque


def test_wait_states_returns_none_for_a_silent_motor(pair):
    controller, motors, drives = pair
    seqs = _prepared(motors)
    controller.send_mit_many({6: (0, 0, 10, 1, 0)})
    states = controller.wait_states(0.1, after=seqs)
    assert states[6] is not None and states[7] is None


def test_bus_load_warning_is_logged_once(pair, caplog, monkeypatch):
    import dexmart.controller as ctl

    controller, motors, drives = pair
    _prepared(motors)
    monkeypatch.setattr(ctl, "BUS_BITRATE", 1000)  # 2 motors x 2 frames x 125 bit = 500 bit per call
    with caplog.at_level(logging.WARNING, logger="dexmart.controller"):
        for _ in range(3):
            controller.send_mit_many({6: (0, 0, 10, 1, 0), 7: (0, 0, 10, 1, 0)})
    assert len([r for r in caplog.records if "bus load" in r.message]) == 1
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `bash scripts/check.sh tests/test_multi_motor.py`
Expected: FAIL，`AttributeError: 'Controller' object has no attribute 'send_mit_many'`

- [ ] **Step 3: 實作 `Motor.send_mit(blocking)`**

把簽名改成 `def send_mit(self, pos, vel, kp, kd, tau, *, blocking: bool = True) -> None:`，docstring 末尾加一句 `blocking=False raises BusyError instead of waiting for _op_lock (used by Controller.send_mit_many).`。把 `with self._op_lock:` 換成：

```python
        self._require_mit_id()  # already added in Task 1: keep the single call, before the lock
        if not self._op_lock.acquire(blocking=blocking):
            raise BusyError(f"node {self.node}: busy with an SDO exchange; MIT frame not sent")
        try:
            ...原本 with 區塊內的全部內容（縮排不變，往內一層改成 try 內）...
        finally:
            self._op_lock.release()
```

並在檔頭 `from .errors import ...` 加入 `BusyError`。

- [ ] **Step 4: 實作 Controller 方法**

`controller.py` 檔頭：

```python
import collections
import time

from .errors import ConfigError, SafetyError, SessionClosedError, StaleStateError
from .motor import WATCHDOG_DEFAULT, Motor, MotorState

# ponytail: assumes 1 Mbit/s (the SDK never reads or sets the bitrate); pass the real one if other rates are used
BUS_BITRATE = 1_000_000
FRAME_BITS = 125  # 8-byte classic frame with worst-case stuffing, theoretical (not measured)
```

`__init__` 末尾加：

```python
        self.last_mit_errors: dict[int, Exception] = {}
        self._mit_calls: collections.deque = collections.deque()
        self._load_warned = False
```

新方法（放在 `nmt` 之前）：

```python
    def send_mit_many(self, commands: dict[int, tuple[float, float, float, float, float]]) -> dict[int, bool]:
        """One MIT frame per motor, all sent before any reply is awaited. Each goes through Motor.send_mit
        (every check applies); a refused or busy motor is skipped, the others are still sent. Errors are in
        last_mit_errors. Pair with wait_states() for the replies."""
        self.last_mit_errors = {}
        sent = {}
        for node, (pos, vel, kp, kd, tau) in commands.items():
            try:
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
```

注意：`_motor()` 對未加入的 node 丟 `ConfigError`，在 `send_mit_many` 中被收進 `last_mit_errors`。

- [ ] **Step 5: 跑測試確認通過**

Run: `bash scripts/check.sh tests/test_multi_motor.py`
Expected: PASS（6 passed）

- [ ] **Step 6: 全部測試與 commit**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部 passed

```bash
git add src/dexmart/motor.py src/dexmart/controller.py tests/test_multi_motor.py
git commit -m "mit_hmi: batch MIT send and wait for several motors"
```

---

### Task 3: `disable_all()`、`read_monitor(keys)`

**Files:**
- Modify: `src/dexmart/controller.py:136-155`（`close()` 抽出停機順序）
- Modify: `src/dexmart/motor.py:410-411`（`read_monitor`）
- Test: `tests/test_multi_motor.py`

**Interfaces:**
- Produces:
  - `Controller.disable_all(*, stops: bool = True) -> dict[int, list[str]]`：對每顆送 FD（`Motor.disable()`）；`stops=True` 再跑 frame-only 停止、再跑 SDO 停止。回傳每顆的錯誤字串（無錯誤的 node 不列）。不關 Controller。
  - `Controller.run_stops(motors: list[Motor]) -> dict[int, list[str]]`：只跑已註冊停止（先 frame 後 SDO）。
  - `Motor.read_monitor(keys: tuple[str, ...] | None = None) -> dict[str, Reading]`

- [ ] **Step 1: 寫失敗測試**

```python
def test_disable_all_sends_fd_to_every_motor_even_if_one_fails(pair, monkeypatch):
    controller, motors, drives = pair
    _prepared(motors)
    real = motors[6].disable

    def broken():
        raise OSError("no buffer")

    monkeypatch.setattr(motors[6], "disable", broken)
    errors = controller.disable_all()
    assert drives[7].mit_frames[-1] == mit.EXIT_MOTOR_MODE and not drives[7].enabled
    assert "OSError" in errors[6][0] and 7 not in errors
    monkeypatch.setattr(motors[6], "disable", real)
    controller.disable_all(stops=False)
    assert not drives[6].enabled
    assert not controller.session.control_stopped  # the controller stays usable
    motors[7].enable()


def test_read_monitor_reads_only_the_requested_keys(pair):
    controller, motors, drives = pair
    before = len(controller.transport.sent)
    values = motors[6].read_monitor(keys=("Data01", "Data02", "Data08"))
    assert set(values) == {"Data01", "Data02", "Data08"}
    assert len(controller.transport.sent) - before == 3
```

- [ ] **Step 2: 跑測試確認失敗**

Run: `bash scripts/check.sh tests/test_multi_motor.py -k "disable_all or read_monitor"`
Expected: FAIL，`AttributeError: ... 'disable_all'`

- [ ] **Step 3: 實作**

`motor.py`：

```python
    def read_monitor(self, keys: tuple[str, ...] | None = None) -> dict[str, "_monitor.Reading"]:
        """User monitor items (Data01..); keys limits the read to those items (one SDO each)."""
        items = self._require_driver().monitor_user
        if keys is not None:
            items = [i for i in items if i.key in keys]
        return _monitor.read_items(self._sdo, items)
```

`controller.py`：把 `close()` 的停機段改成呼叫新方法，並加 `disable_all`：

```python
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
            try:
                motor.disable()
            except Exception as exc:
                errors.setdefault(motor.node, []).append(f"{type(exc).__name__}: {exc}")
        if stops:
            for node, errs in self.run_stops(motors).items():
                errors.setdefault(node, []).extend(errs)
        return errors
```

`close()` 內原本的 `for sdo in (False, True): ...` 迴圈改為：

```python
            for node, errs in self.run_stops(motors).items():
                for error in errs:
                    log.warning("stop action of node %d failed during close: %s", node, error)
```

- [ ] **Step 4: 跑測試確認通過，全部測試，commit**

Run: `bash scripts/check.sh tests/test_multi_motor.py && .venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部 passed（含既有 `test_controller.py` 的 close 測試）

```bash
git add src/dexmart/motor.py src/dexmart/controller.py tests/test_multi_motor.py
git commit -m "mit_hmi: disable_all and partial monitor reads"
```

---

### Task 4: 01-11／09-19 說明補註，SDK 文件

**Files:**
- Modify: `src/dexmart/catalog.py:69-100`（`build_catalog`）
- Modify: `README.md`（新增「多馬達」一節，放在「看門狗」一節之後）
- Test: `tests/test_multi_motor.py`

**Interfaces:**
- Produces: `catalog.MIT_NOTES: dict[str, str]`；MIT 參數檔（`MIT_FILES`）的 01-11、09-19 `Entry.description` 以補註結尾。

- [ ] **Step 1: 寫失敗測試**

```python
def test_mit_notes_are_appended_to_01_11_and_09_19(pair):
    controller, motors, drives = pair
    m = motors[6]
    assert m.param_info("01-11").description.endswith("；6 = MIT_Mode（MIT v7 §6）")
    assert m.param_info("09-19").description.endswith("；MIT 只能用 1～15（MIT 合法 ID 與參數檔 Max 32 的交集）")
```

- [ ] **Step 2: 確認失敗**

Run: `bash scripts/check.sh tests/test_multi_motor.py -k mit_notes`
Expected: FAIL（description 不含補註）

- [ ] **Step 3: 實作**

`catalog.py`（`MIT_FILES` 之後）：

```python
# Shown after the file's own text on MIT firmware: the files predate MIT (spec 2026-10-07 multi-motor).
MIT_NOTES = {
    "01-11": "；6 = MIT_Mode（MIT v7 §6）",
    "09-19": "；MIT 只能用 1～15（MIT 合法 ID 與參數檔 Max 32 的交集）",
}
```

`build_catalog` 在建立 `Entry` 之前加：

```python
        if mit_file and pid in MIT_NOTES:
            description += MIT_NOTES[pid]
```

- [ ] **Step 4: README「多馬達」一節**（繁中）

````markdown
### 多馬達（同一條匯流排，mock 驗證）

```python
with Controller.socketcan("can0") as bus:
    motors = {n: bus.add_motor(n, "PJI106") for n in (6, 7)}
    for m in motors.values():
        m.prepare(); m.enable()
    seqs = {n: m.wait_state(0.3).seq for n, m in motors.items()}
    for _ in range(200):
        bus.send_mit_many({6: (0.2, 0, 20, 1, 0), 7: (-0.2, 0, 20, 1, 0)})
        states = bus.wait_states(0.01, after=seqs)
        seqs = {n: s.seq if s else seqs[n] for n, s in states.items()}
        if any(s and s.error_code for s in states.values()):
            bus.disable_all()                      # 連動停機由呼叫端決定
            break
        time.sleep(0.004)
    bus.disable_all()
```

- MIT 只能用 node 1～15（MIT 合法 ID 0x01～0x0F 與參數檔 09-19 Max 32 的交集；驅動器是否接受大於 32：UNKNOWN）。其他 ID 可以加入，但只能做 SDO（`mit_capable` 為 False）。
- `send_mit_many` 先把每顆的命令送出再等回覆；某顆被拒絕或正在做 SDO 時跳過那顆，原因在 `bus.last_mit_errors`。頻寬估算超過 50%（以 1 Mbps、每幀 125 bit 的理論值）時記一次 warning。
- 看門狗與 error 只影響該顆。`disable_all()` 對每顆送 FD 並執行已註冊的停止指令，不關閉 Controller。
- SDO 全匯流排共用一把鎖：離線的 node 每次 SDO 都要等滿逾時，期間其他 node 的 SDO 也在等（MIT 不受影響）。
- 實機只接過一顆 PJI106；多顆同時運轉：UNKNOWN（見 `docs/ACCEPTANCE.md`）。
````

- [ ] **Step 5: 全部測試與 commit**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部 passed

```bash
git add src/dexmart/catalog.py README.md tests/test_multi_motor.py
git commit -m "mit_hmi: MIT notes on 01-11 and 09-19, multi-motor README"
```

---

### Task 5: HMI 連多顆、掃描、目前軸切換

**Files:**
- Modify: `src/dexmart_hmi/app.py`（`ConnectDialog`、`App.__init__`／`_build`／`connect`／`_show_connection`／`disconnect`，新 `parse_nodes`、`_mock_drives`、`_open_controller`、`scan_nodes`、`select_axis`、`_refresh_axis_box`）
- Modify: `src/dexmart_hmi/__main__.py`（`nodes`、`current` 設定與舊設定相容）
- Modify: `src/dexmart_hmi/strings.py`
- Modify: `scripts/hmi_readonly_check.py:40`（`"node": args.node` 改為 `"nodes": str(args.node), "current": None`）
- Test: `tests/test_hmi.py`

**Interfaces:**
- Consumes: Task 1 的非 MIT node 行為（`add_motor` 接受 1～127）。
- Produces:
  - `parse_nodes(text: str) -> list[int]`（排序、去重；空字串、超出 1～127、格式錯誤丟 `ValueError`）
  - `_mock_drives(nodes: list[int]) -> list[MockDrive]`（測試以 monkeypatch 取代以模擬離線）
  - `scan_nodes(settings: dict) -> list[int]`
  - `App.online: set[int]`、`App.select_axis(node: int) -> None`
  - 設定鍵：`nodes`（字串，如 `"6"`、`"1-4,6"`）、`current`（int 或 None）；舊鍵 `node` 不再使用。

- [ ] **Step 1: 改測試 fixture，寫失敗測試**

`tests/test_hmi.py` 的 `app` fixture settings 改為 `"nodes": "6", "current": None,`（移除 `"node": 6`）。新增：

```python
def test_parse_nodes():
    from dexmart_hmi.app import parse_nodes

    assert parse_nodes("6") == [6]
    assert parse_nodes(" 1-3, 6,2 ") == [1, 2, 3, 6]
    for bad in ("", "0", "128", "3-1", "a"):
        with pytest.raises(ValueError):
            parse_nodes(bad)


@pytest.fixture
def multi(app, monkeypatch):
    """The app set to nodes 6, 7, 8 where node 8 never answers."""
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    monkeypatch.setattr(
        app_mod, "_mock_drives", lambda nodes: [MockDrive(n) for n in nodes if n != 8]
    )
    app.settings["nodes"] = "6-8"
    app.connect()
    _pump(app, 4.0)
    return app


def test_connect_marks_a_silent_node_offline(multi):
    assert multi.online == {6, 7} and multi.motor.node == 6
    assert set(multi.controller.motors) == {6, 7, 8}
    assert "Node 6" in multi.conn_text.cget("text")


def test_select_axis_moves_every_page_to_the_new_motor(multi, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: None)
    multi.select_axis(7)
    _pump(multi, 1.0)
    assert multi.motor.node == 7 and multi.pages["params"].motor is multi.motor
    assert multi.mit.page.motor is multi.motor and "Node 7" in multi.conn_text.cget("text")
    assert multi.settings["current"] == 7
    multi.select_axis(8)  # offline: refused
    _pump(multi, 0.3)
    assert multi.motor.node == 7


def test_select_axis_is_refused_while_mit_streams(multi, monkeypatch):
    monkeypatch.setattr(multi, "confirm", lambda *a: True)
    monkeypatch.setattr("tkinter.messagebox.showwarning", lambda *a, **k: None)
    mit = multi.mit.page
    multi.run(multi.motor.prepare)
    mit.enable()
    _pump(multi, 1.0)
    assert mit.active()
    multi.select_axis(7)
    _pump(multi, 0.3)
    assert multi.motor.node == 6 and mit.active()
    multi.emergency_stop()


def test_scan_finds_the_answering_nodes(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod

    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [MockDrive(3), MockDrive(6)])
    assert app_mod.scan_nodes(dict(app.settings)) == [3, 6]
```

- [ ] **Step 2: 確認失敗**

Run: `bash scripts/check.sh tests/test_hmi.py`
Expected: FAIL（`ImportError: cannot import name 'parse_nodes'` 與 `KeyError: 'node'`）

- [ ] **Step 3: 實作 app.py 模組層函式**（`model_names` 之後）

```python
def parse_nodes(text: str) -> list[int]:
    """'6' or '1-4,6' -> sorted unique node ids in 1..127."""
    nodes: set[int] = set()
    for part in text.replace(" ", "").split(","):
        lo, _, hi = part.partition("-")
        a, b = int(lo), int(hi or lo)  # ValueError on '' or text
        if not 1 <= a <= b <= 127:
            raise ValueError(f"node ids must be 1-127 in ascending ranges: {part!r}")
        nodes.update(range(a, b + 1))
    return sorted(nodes)


def _mock_drives(nodes: list[int]):
    from dexmart import MockDrive

    return [MockDrive(n) for n in nodes]


def _open_controller(s: dict, nodes: list[int], sdo_timeout: float) -> Controller:
    if s["backend"] == "socketcan":
        return Controller.socketcan(s["channel"], sdo_timeout=sdo_timeout)
    if s["backend"] == "mock":
        return Controller.mock(*_mock_drives(nodes), sdo_timeout=sdo_timeout)
    return Controller.pycan(s["backend"], s["channel"], s["bitrate"], sdo_timeout=sdo_timeout)


SCAN_NODES = list(range(1, 16))  # the MIT ids that 09-19 (Max 32) can hold


def scan_nodes(s: dict) -> list[int]:
    """Nodes 1-15 that answer an SDO read of 1001h within 0.1 s. Not while connected (gs_usb opens once)."""
    from dexmart.errors import DexmartError

    controller = _open_controller(s, SCAN_NODES, 0.1)
    found = []
    try:
        for n in SCAN_NODES:
            try:
                controller.add_motor(n, get_model(s["model"])).read_error_register()
                found.append(n)
            except DexmartError:
                pass
    finally:
        controller.close()
    return found
```

- [ ] **Step 4: ConnectDialog**

把 `(comm, "Node ID", ttk.Spinbox(...))` 這列換成：

```python
            (comm, "Node IDs", ttk.Entry(comm, textvariable=self.vars["nodes"], width=16)),
```

在 `ttk.Label(port, text=T("socketcan：can0..."))` 之後加：

```python
        scan = ttk.Button(comm, text=T("掃描 1～15"), command=self._scan)
        scan.grid(row=counts[comm], column=1, sticky="w", pady=(4, 0))
        if master.controller is not None:
            scan.state(["disabled"])
        ttk.Label(comm, text=T("例：6 或 1-4,6；MIT 只能用 1～15"), style="Muted.TLabel").grid(
            row=counts[comm] + 1, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )
```

方法：

```python
    def _scan(self):
        s = {k: v.get() for k, v in self.vars.items()}
        s["bitrate"] = int(s["bitrate"])
        self.configure(cursor="watch")
        self.update_idletasks()
        try:  # ponytail: blocks the dialog for up to 1.5 s; move to the worker if that ever matters
            found = scan_nodes(s)
        except Exception as exc:
            messagebox.showerror(T("掃描 1～15"), f"{type(exc).__name__}: {exc}", parent=self)
            return
        finally:
            self.configure(cursor="")
        if found:
            self.vars["nodes"].set(",".join(map(str, found)))
        messagebox.showinfo(
            T("掃描 1～15"), T("找到：{n}", n=", ".join(map(str, found)) or T("無")), parent=self
        )
```

`_ok()` 中 `"node": int(...)` 換成：

```python
                "nodes": ",".join(map(str, parse_nodes(self.vars["nodes"].get()))),
```

（`self.vars` 由 settings 建立，`current` 也在其中但 `_ok` 不回傳它；`App.edit_settings` 用 `update` 合併，`current` 保留。）

- [ ] **Step 5: App 連線與切換**

`App.__init__` 在 `self.motor = None` 之後加 `self.online: set[int] = set()`。

`connect()` 內的 `open_bus` 換成：

```python
        def open_bus():
            from dexmart.errors import DexmartError, SdoTimeoutError

            nodes = parse_nodes(s["nodes"])
            controller = _open_controller(s, nodes, s["sdo_timeout"])
            try:
                online = []
                for n in nodes:
                    motor = controller.add_motor(n, get_model(s["model"]))
                    try:
                        motor.identity  # first SDO exchange: proves the node answers
                        online.append(n)
                    except DexmartError:
                        pass  # offline: kept, the overview retries it
                if not online:
                    raise SdoTimeoutError(f"no node answered: {', '.join(map(str, nodes))}")
            except BaseException:
                controller.close()
                raise
            current = s.get("current") if s.get("current") in online else online[0]
            return controller, online, current
```

`done(result)` 中 `self.controller, self.motor = result` 換成：

```python
            self.controller, online, current = result
            self.online = set(online)
            self.motor = self.controller.motors[current]
            self.settings["current"] = current
```

並在 `_update_buttons()` 之後呼叫 `self._refresh_axis_box()`。

`_show_connection` 的 `Node {s['node']}` 改為 `Node {self.motor.node}`。

`disconnect()`：`controller, self.controller, self.motor = ...` 之後加 `self.online = set()` 與 `self._refresh_axis_box()`。

`_build()` 中 `self.notebook = ttk.Notebook(self.body)` 之前加目前軸列：

```python
        axis = ttk.Frame(self.body, padding=(6, 4, 0, 0))
        axis.pack(side="top", fill="x")
        ttk.Label(axis, text=T("目前軸")).pack(side="left")
        self.axis_box = ttk.Combobox(axis, state="readonly", width=28)
        self.axis_box.pack(side="left", padx=(6, 0))
        self.axis_box.bind("<<ComboboxSelected>>", lambda _e: self._axis_picked())
        self._axis_nodes: list[int] = []
```

`_build()` 最後（`_set_status` 之後）加 `self._refresh_axis_box()`。

新方法（放在 `_show_connection` 之後）：

```python
    def _refresh_axis_box(self):
        motors = self.controller.motors if self.controller else {}
        self._axis_nodes = sorted(motors)
        self.axis_box.configure(
            values=[
                f"Node {n}  {motors[n].model.name}" + ("" if n in self.online else "  " + T("（離線）"))
                for n in self._axis_nodes
            ]
        )
        if self.motor is not None:
            self.axis_box.current(self._axis_nodes.index(self.motor.node))
        else:
            self.axis_box.set("")

    def _axis_picked(self):
        self.select_axis(self._axis_nodes[self.axis_box.current()])
        self._refresh_axis_box()  # a refused switch shows the current axis again

    def select_axis(self, node: int):
        """Point every page and tool window at another connected motor."""
        if self.controller is None or self.motor is None or node == self.motor.node:
            return
        if node not in self.online:
            messagebox.showwarning(T("目前軸"), T("Node {n} 離線，不能切換。", n=node))
            return
        if self.mit.active():
            messagebox.showwarning(T("目前軸"), T("MIT 控制執行中，請先停止再切換軸。"))
            return
        for page in self._listeners:
            page.on_disconnected()
        self.motor = self.controller.motors[node]
        self.settings["current"] = node
        self.save()
        self._show_connection()
        for page in self._listeners:
            page.on_connected(self.motor)
```

- [ ] **Step 6: `__main__.py`**

`defaults` 中 `"node": 6,` 換成 `"nodes": "6", "current": None,`。`--node` 改為：

```python
    ap.add_argument("--node", "--nodes", dest="nodes", help="node ids, e.g. 6 or 1-4,6")
```

`settings = {...}` 那行之前加舊設定相容：

```python
    connection = dict(saved.get("connection", {}))
    if "nodes" not in connection and "node" in connection:  # settings saved before multi-motor
        connection["nodes"] = str(connection["node"])
```

並把 `saved.get("connection", {})` 換成 `connection`。模組 docstring 的 `[--node 6]` 改為 `[--node 6 | --nodes 1-4,6]`。

- [ ] **Step 7: strings.py 加入新字串**

```python
    "掃描 1～15": ("扫描 1～15", "Scan 1-15"),
    "找到：{n}": ("找到：{n}", "Found: {n}"),
    "例：6 或 1-4,6；MIT 只能用 1～15": ("例：6 或 1-4,6；MIT 只能用 1～15", "e.g. 6 or 1-4,6; MIT needs 1-15"),
    "目前軸": ("目前轴", "Axis"),
    "（離線）": ("（离线）", "(offline)"),
    "Node {n} 離線，不能切換。": ("Node {n} 离线，不能切换。", "Node {n} is offline."),
    "MIT 控制執行中，請先停止再切換軸。": ("MIT 控制执行中，请先停止再切换轴。", "Stop MIT control before switching axes."),
```

（`"無"` 已在 TABLE，不要重複加。）

- [ ] **Step 8: 跑測試**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh tests/test_hmi.py`
Expected: 全部 passed（含既有 HMI 測試）

- [ ] **Step 9: 全部測試與 commit**

Run: `bash scripts/check.sh`
Expected: 全部 passed

```bash
git add src/dexmart_hmi/app.py src/dexmart_hmi/__main__.py src/dexmart_hmi/strings.py scripts/hmi_readonly_check.py tests/test_hmi.py
git commit -m "mit_hmi: HMI connects several nodes, scan and current-axis switch"
```

---

### Task 6: 多軸總覽視窗與單軸監視視窗

**Files:**
- Modify: `src/dexmart_hmi/pages.py`（`MonitorPage.__init__` 加 `dynamic` 參數；新 `OverviewWindow`、`AxisMonitorWindow`）
- Modify: `src/dexmart_hmi/app.py`（選單「檢視 → 多軸總覽」、工具列按鈕、`open_overview`、`open_axis_monitor`、`mark_online`、中斷與語言切換時關閉視窗）
- Modify: `src/dexmart_hmi/strings.py`
- Test: `tests/test_hmi.py`

**Interfaces:**
- Consumes: `App.online`、`App._refresh_axis_box`（Task 5）；`Motor.read_monitor(keys=...)`（Task 3）。
- Produces:
  - `MonitorPage(master, app, *, dynamic: bool = True)`
  - `OverviewWindow(app)`：`.tree` 每顆一列（iid = `str(node)`）；`.tick_ms = 500`；`.retry_s = 10.0`
  - `AxisMonitorWindow(app, motor)`：`.page` 為 `MonitorPage(dynamic=False)`
  - `App.overview: OverviewWindow | None`、`App.axis_windows: dict[int, AxisMonitorWindow]`、`App.open_overview()`、`App.open_axis_monitor(node)`、`App.mark_online(node)`、`App._close_axis_windows()`

- [ ] **Step 1: 寫失敗測試**

```python
def test_overview_polls_round_robin_and_retries_offline(multi, monkeypatch):
    from dexmart import MockDrive

    multi.open_overview()
    ov = multi.overview
    ov.retry_s = 0.5
    _pump(multi, 2.0)
    assert ov.tree.set("6", "online") == "在線" and ov.tree.set("8", "online") == "離線"
    assert ov.tree.set("6", "d01") != "" and ov.tree.set("7", "d01") != ""
    multi.controller.transport.drives[8] = MockDrive(8)  # node 8 powers up
    _pump(multi, 2.5)
    assert 8 in multi.online and ov.tree.set("8", "online") == "在線"


def test_axis_monitor_windows_are_independent_of_the_current_axis(multi):
    multi.open_axis_monitor(7)
    multi.open_axis_monitor(7)  # second open only raises the window
    _pump(multi, 1.5)
    assert list(multi.axis_windows) == [7]
    w = multi.axis_windows[7]
    assert w.page.motor.node == 7 and w.page.tree.exists("Data01")
    multi.select_axis(6)
    assert w.page.motor.node == 7
    assert "dynamic" not in [str(c.cget("value")) for c in w.page.source_buttons]
    multi.disconnect()
    _pump(multi, 0.5)
    assert multi.axis_windows == {} and multi.overview is None
```

- [ ] **Step 2: 確認失敗**

Run: `bash scripts/check.sh tests/test_hmi.py -k "overview or axis_monitor"`
Expected: FAIL，`AttributeError: 'App' object has no attribute 'open_overview'`

- [ ] **Step 3: `MonitorPage` 的 `dynamic` 參數**

簽名改為 `def __init__(self, master, app, *, dynamic: bool = True):`。建立 radiobutton 的迴圈改成記住按鈕並略過 Dynamic：

```python
        self.source_buttons = []
        sources = (
            ("Dynamic", "dynamic", self.page_box),
            ("Monitor", "monitor", self.user_box),
            (T("歷史紀錄"), "history", self.hist_box),
        )
        for r, (label, value, widget) in enumerate(s for s in sources if dynamic or s[1] != "dynamic"):
            button = ttk.Radiobutton(
                box, text=label, variable=self.kind, value=value, command=self._source_changed
            )
            button.grid(row=r, column=0, sticky="w", pady=5)
            self.source_buttons.append(button)
            widget.grid(row=r, column=1, padx=(8, 0))
            widget.bind(
                "<<ComboboxSelected>>", lambda _e, v=value: (self.kind.set(v), self._source_changed())
            )
        # without Dynamic, page_box stays ungridded (on_connected still configures it)
```

（`暫停更新` checkbox 的 `row=3` 不變。）

- [ ] **Step 4: 新視窗類別**（`pages.py`，放在 `ToolWindow` 之前）

```python
class OverviewWindow(tk.Toplevel):
    """多軸總覽: one row per node, read-only. Reads one online node every tick_ms (round robin), so the SDO
    load does not grow with the number of motors; an offline node is retried every retry_s."""

    COLUMNS = [
        ("node", "Node", 60, False),
        ("model", T("型號"), 80, False),
        ("fw", T("韌體"), 230, False),
        ("online", T("連線"), 60, False),
        ("d01", T("馬達狀態"), 80, False),
        ("d02", T("報警"), 60, False),
        ("d08", T("電壓 (V)"), 80, False),
        ("emcy", "EMCY", 110, False),
        ("hb", T("心跳"), 150, True),
    ]
    KEYS = ("Data01", "Data02", "Data08")

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title(T("多軸總覽"))
        self.geometry("1000x320")
        self.configure(background=theme.BG)
        self.tree = theme.table(self, self.COLUMNS, height=10)
        self.tree.frame.pack(fill="both", expand=True, padx=8, pady=8)
        self.tree.bind("<Double-1>", self._open_axis)
        ttk.Label(self, text=T("唯讀；雙擊開單軸監視"), style="Muted.TLabel").pack(anchor="w", padx=8)
        self.tick_ms, self.retry_s = 500, 10.0
        self._next = 0
        self._pending = False
        self._last_try: dict[int, float] = {}
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._job = self.after(10, self._tick)

    def close(self):
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self.app.overview = None
        self.destroy()

    def _row(self, node, motor):
        ident = motor.identity if node in self.app.online else None  # cached once online: no SDO here
        hb, emcy = motor.heartbeat, motor.last_emcy
        values = {
            "node": node,
            "model": motor.model.name,
            "fw": ident.firmware_version if ident else "",
            "online": T("在線") if node in self.app.online else T("離線"),
            "emcy": f"{emcy.error_code:04X}h" if emcy else "",
            "hb": f"{hb.name}  {hb.age:.1f} s" if hb else "",
        }
        iid = str(node)
        if not self.tree.exists(iid):
            self.tree.insert("", "end", iid=iid, values=[""] * len(self.COLUMNS))
        for key, value in values.items():
            self.tree.set(iid, key, value)

    def _tick(self):
        self._job = self.after(self.tick_ms, self._tick)
        controller = self.app.controller
        if controller is None:
            return
        motors = controller.motors
        for node, motor in motors.items():
            self._row(node, motor)
        if self._pending or not motors:
            return
        nodes = sorted(motors)
        node = nodes[self._next % len(nodes)]
        self._next += 1
        motor = motors[node]
        if node not in self.app.online:
            now = time.monotonic()
            if now - self._last_try.get(node, 0.0) < self.retry_s:
                return
            self._last_try[node] = now
            job = lambda: motor.identity  # noqa: E731
        else:
            job = lambda: motor.read_monitor(keys=self.KEYS)  # noqa: E731
        self._pending = True

        def done(result):
            self._pending = False
            if not self.winfo_exists() or self.app.controller is not controller:
                return
            if isinstance(result, BaseException):
                return  # the status bar shows the error; the row keeps its last values
            if node not in self.app.online:
                self.app.mark_online(node)
                return
            for key, col in zip(self.KEYS, ("d01", "d02", "d08")):
                r = result.get(key)
                value = "" if r is None else r.value / 100 if key == "Data08" else r.value
                self.tree.set(str(node), col, value)

        self.app.worker.submit(job, done, done)

    def _open_axis(self, _event):
        sel = self.tree.selection()
        if sel:
            self.app.open_axis_monitor(int(sel[0]))


class AxisMonitorWindow(tk.Toplevel):
    """單軸監視: the Monitor page bound to one motor, independent of the current axis. No Dynamic (it
    writes RAM 09-17)."""

    def __init__(self, app, motor):
        super().__init__(app)
        self.app = app
        self.node = motor.node
        self.title(T("Node {n} 監視", n=motor.node))
        self.geometry("900x560")
        self.configure(background=theme.BG)
        self.page = MonitorPage(self, app, dynamic=False)
        self.page.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.page.on_connected(motor)

    def close(self):
        self.page.on_disconnected()
        self.app.axis_windows.pop(self.node, None)
        self.destroy()
```

`pages.py` 檔頭加 `import time`。

- [ ] **Step 5: App 接線**

`App.__init__`（`self.online` 之後）加 `self.overview = None` 與 `self.axis_windows = {}`。

選單 `cascade("檢視", [("驅動器資料", self.show_info)])` 改為：

```python
        cascade("檢視", [("驅動器資料", self.show_info), ("多軸總覽", self.open_overview)])
```

工具列 `top` 清單在 IO 之後加：

```python
            tool("▦", self.open_overview, theme.ACCENT, tip=T("多軸總覽")),
```

新方法（放在 `open_netio` 之後）：

```python
    def open_overview(self):
        from .pages import OverviewWindow

        if self.overview is not None:
            self.overview.deiconify()
            self.overview.lift()
            return
        self.overview = OverviewWindow(self)

    def open_axis_monitor(self, node: int):
        from .pages import AxisMonitorWindow

        if self.controller is None or node not in self.controller.motors:
            return
        if node not in self.online:
            messagebox.showwarning(T("多軸總覽"), T("Node {n} 離線，不能切換。", n=node))
            return
        window = self.axis_windows.get(node)
        if window is not None:
            window.deiconify()
            window.lift()
            return
        self.axis_windows[node] = AxisMonitorWindow(self, self.controller.motors[node])

    def mark_online(self, node: int):
        self.online.add(node)
        self._refresh_axis_box()

    def _close_axis_windows(self):
        for window in list(self.axis_windows.values()):
            window.close()
        if self.overview is not None:
            self.overview.close()
```

在 `disconnect()` 的 `for page in self._listeners: page.on_disconnected()` 之前呼叫 `self._close_axis_windows()`；在 `_rebuild()` 開頭（`for page in self._listeners` 之前）也呼叫 `self._close_axis_windows()`（語言切換時關閉，重新開啟即用新語言）。

- [ ] **Step 6: strings.py**

```python
    "多軸總覽": ("多轴总览", "All axes"),
    "韌體": ("固件", "Firmware"),
    "在線": ("在线", "Online"),
    "離線": ("离线", "Offline"),
    "馬達狀態": ("马达状态", "Motor state"),
    "報警": ("报警", "Alarm"),
    "電壓 (V)": ("电压 (V)", "Voltage (V)"),
    "心跳": ("心跳", "Heartbeat"),
    "唯讀；雙擊開單軸監視": ("只读；双击开单轴监视", "Read-only; double-click opens the axis monitor"),
    "Node {n} 監視": ("Node {n} 监视", "Node {n} monitor"),
```

（`型號`、`連線` 已在 TABLE，不要重複加；欄名 `連線` 沿用既有翻譯。）

- [ ] **Step 7: 跑測試、全部測試、commit**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh tests/test_hmi.py && bash scripts/check.sh`
Expected: 全部 passed

```bash
git add src/dexmart_hmi/pages.py src/dexmart_hmi/app.py src/dexmart_hmi/strings.py tests/test_hmi.py
git commit -m "mit_hmi: overview window and per-axis monitor windows"
```

---

### Task 7: 急停全部停，文件與驗收清單

**Files:**
- Modify: `src/dexmart_hmi/app.py:545-571`（`emergency_stop`）
- Modify: `README.md`（HMI 一節）、`docs/ACCEPTANCE.md`（待查）、`docs/STATUS.md`
- Modify: `src/dexmart_hmi/strings.py`
- Test: `tests/test_hmi.py`

**Interfaces:**
- Consumes: `Controller.disable_all(stops=False)`、`Controller.run_stops(motors)`（Task 3）。

- [ ] **Step 1: 寫失敗測試**

```python
def test_emergency_stop_sends_fd_to_every_motor(multi, monkeypatch):
    monkeypatch.setattr("tkinter.messagebox.showerror", lambda *a, **k: None)
    drives = multi.controller.transport.drives
    for n in (6, 7):
        m = multi.controller.motors[n]
        m.set_watchdog(None)  # otherwise the watchdog FD would stop node 7 by itself
        multi.run(m.prepare)
        multi.run(m.enable)
    _pump(multi, 1.0)
    assert drives[6].enabled and drives[7].enabled
    monkeypatch.setattr(multi.controller.motors[6], "disable", lambda: (_ for _ in ()).throw(OSError("x")))
    multi.emergency_stop()
    _pump(multi, 0.5)
    assert not drives[7].enabled
```

- [ ] **Step 2: 確認失敗**

Run: `bash scripts/check.sh tests/test_hmi.py -k every_motor`
Expected: FAIL：舊實作只對目前軸（node 6）送 FD，node 6 又被設成送失敗，所以 `drives[7].enabled` 仍為 True。

- [ ] **Step 3: 實作**

`emergency_stop` 中：

```python
        m = self.motor
        self.mit._enabling = False
        fd_error = None
        if m is not None:
            try:
                m.disable()  # FD first: nothing below may delay or skip it
            except Exception as exc:
                fd_error = exc
```

換成：

```python
        controller = self.controller
        self.mit._enabling = False
        fd_errors = controller.disable_all(stops=False) if controller is not None else {}  # FD first, every motor
```

並把後段：

```python
        if m is None:
            return
        if fd_error is not None:
            messagebox.showerror(T("緊急停止"), T("FD 送出失敗：{e}\n請直接切斷電源。", e=fd_error))
        threading.Thread(target=lambda: m.run_stop_actions(), name="hmi-estop", daemon=True).start()
```

換成：

```python
        if controller is None:
            return
        if fd_errors:
            detail = "; ".join(f"Node {n}: {', '.join(e)}" for n, e in sorted(fd_errors.items()))
            messagebox.showerror(T("緊急停止"), T("FD 送出失敗：{e}\n請直接切斷電源。", e=detail))
        motors = list(controller.motors.values())
        threading.Thread(target=lambda: controller.run_stops(motors), name="hmi-estop", daemon=True).start()
```

docstring 改為 `"""FD to every motor right now on the Tk thread (disable() is lock-free), then the registered Multi-Drive / CiA 402 stops on a side thread so a slow SDO never delays an FD."""`。工具列 ■ 的 tip 改為 `T("緊急停止 (Esc)：對全部馬達送 FD")`，並在 strings.py 加 `"緊急停止 (Esc)：對全部馬達送 FD": ("紧急停止 (Esc)：对全部马达送 FD", "E-stop (Esc): FD to every motor"),`（舊的 tip 字串若不再使用，從 TABLE 移除）。

- [ ] **Step 4: 跑測試**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh tests/test_hmi.py`
Expected: 全部 passed（含既有 `test_emergency_stop_cancels_a_queued_enable`）

- [ ] **Step 5: 文件**

README「視窗程式」一節加一段：

```markdown
- 多軸：連線設定的 Node IDs 可填 `6` 或 `1-4,6`，「掃描 1～15」找出有回應的 node（只在未連線時可用）。沒回應的 node 標「離線」，總覽每 10 秒重試。上方「目前軸」切換參數、監視、診斷、MIT、Net IO 針對的馬達（MIT 執行中不能切）。「檢視 → 多軸總覽」（工具列 ▦）開獨立視窗，每顆一列、只讀，每 0.5 秒輪流讀一顆；雙擊開該顆的單軸監視視窗（可同時開多個，不含 Dynamic）。所有 SDO 依序執行：開越多視窗，每個更新越慢（約 視窗數 × 單次讀取時間，實際數字待上機量）。急停（■、Esc）對全部馬達送 FD。型號設定套用到所有 node。驗證：只在 mock 上測過。
```

`docs/ACCEPTANCE.md` 待查清單加：

```markdown
- 多馬達（2026-10-07 實作，mock 驗證）：兩顆不同 Node ID 同時連線、總覽、單軸視窗、急停全部 FD；`send_mit_many` 2 顆 × 200 Hz 的掉幀與延遲；一顆斷電時其他顆的監控延遲；匯流排實際負載與估算（每幀 125 bit）比較；出廠 Node ID 是否都是 6；驅動器是否接受大於 32 的 Node ID。需要第二顆馬達。
```

`docs/STATUS.md`「完成狀態」表加一列 `| 多馬達（SDK＋HMI） | 完成 | 待審 | mock |`，「仍未解決」加「多馬達未上實機（需第二顆）」。

- [ ] **Step 6: 全部測試與 commit**

Run: `bash scripts/check.sh`
Expected: 全部 passed

```bash
git add src/dexmart_hmi/app.py src/dexmart_hmi/strings.py tests/test_hmi.py README.md docs/ACCEPTANCE.md docs/STATUS.md
git commit -m "mit_hmi: e-stop disables every motor; multi-motor docs"
```

---

### 完成後

- 交 `reviewer`（class A：`motor.py`、`controller.py`、`app.py` 的 `emergency_stop`）與 `reviewer-b`（其餘 HMI）各一輪，依 `task-model-routing` 規則最多一輪複審。
- 回報：全部為 mock 驗證；實機多軸待第二顆馬達。
