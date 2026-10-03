# Dexmart Motor SDK Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 以純 Python（只用標準函式庫）重寫 Dexmart motor library `dexmart`：OMX MIT 控制與 CANopen SDO 參數讀寫，可擴充型號資料、Protocol、Transport。

**Architecture:** `Controller → Motor → (mit.py, sdo.py) → Session（唯一 RX thread，依 CAN ID 分派）→ Transport（SocketCAN／Mock）`。協定編解碼是純函式；I/O 集中在 Session；安全規則集中在 Motor；型號與參數定義是 JSON 資料。

**Tech Stack:** Python ≥ 3.11（本機 `.venv` 為 3.14.4）、標準函式庫 `socket.AF_CAN`、pytest、ruff。執行期零第三方相依。

**Spec:** `docs/superpowers/specs/2026-10-02-dexmart-motor-sdk-design.md`

## Global Constraints

- 套件名 `dexmart`，src layout：`src/dexmart/`。測試以 pytest `pythonpath = ["src"]` 匯入，不需安裝（本機 `.venv` 沒有 setuptools，離線無法 editable install）。
- 執行期相依：無（stdlib only）。開發：`pytest`、`ruff`，已在 `.venv`。
- 所有工具一律透過 `env -u PYTHONPATH` 與 `.venv/bin/...` 執行；pytest 加 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`（本機 ROS 的 `PYTHONPATH` 和 plugin 會干擾）。
- 單位：rad、rad/s、Nm。一次呼叫只送一個封包，不在背景重送。
- 安全規則（spec §4）：SDO 讀、聽回饋、disable 直接允許；enable／`send_mit`／`set_zero` 須先 `prepare()`；寫 RAM 只限白名單並讀回核對；寫 EEP 與 `set_zero` 須 `confirm=True`；SDO 寫入逾時代表「結果未知」，之後封鎖該 node 的寫入；`tau` 超過型號峰值轉矩直接拒絕；拒絕 NaN、Inf、超出編碼範圍；韌體不在 `verified_firmware` 時只允許讀取。
- 不參考舊 `omx_mit` 程式。協定事實只來自 `tech file/` 的 PDF（解析版 `tech file/parsed/*.md`），以及 `../中研院機器狗/docs/evidence/*.jsonl` 的實機 capture。
- 本機沒有 CAN 介面。驗證分三級，報告時分開標示：mock、vcan、實機。實機上會讓馬達運轉或出力的動作（enable、MIT、set_zero、參數寫入）只由操作員執行。
- `mit_sdk/` 目前是 git 未追蹤。**未經使用者要求不 commit、不 push**；每個 task 結尾以 `bash scripts/check.sh` 作為檢查點。
- 程式碼與註解用英文；README、docs、給使用者看的文字用繁體中文。
- Ruff：line-length 110，rules `E4,E7,E9,F,I`。每次 check 前先跑 `.venv/bin/ruff format src tests`。

## 已核對的協定事實（實作依據）

| 事實 | 來源 |
|---|---|
| MIT 指令 CAN ID = `motor_id`；回饋 ID = `0x10 + motor_id`；`motor_id` 範圍 `0x01–0x0F, 0x21–0x2F, 0x41–0x4F, 0x61–0x6F` | MIT v7 §1.4、§5 |
| Enter／Exit／Set Zero = `FF×7` + `FC`／`FD`／`FE` | MIT v7 §1.1–1.3 |
| 預設範圍 P ±12.5、V ±65、Kp 0–500、Kd 0–5、T ±18；bit 數 16／12／12／12／12；float→uint 為截斷 | MIT v7 §2.1–2.3 |
| 範例 1、3 的 Data 與公式一致。範例 2 印出的 Data `92 25 80 03 33 66 68 00` 與它自己的 uint（A026、7FF、333、666、7FF）不符，以 uint 打包結果 `A0 26 7F F3 33 66 67 FF` 為準 | MIT v7 §2.4；本機以公式計算 |
| 回饋：`B0 = err<<4 \| id 低 4 bit`、p16、v12、t12、MOS NTC raw、Motor NTC raw；錯誤碼 0x0–0xF | MIT v7 §3、§3.2 |
| `07-23/24/25` 單位 0.1，raw 0 = 12.5 rad／65 rad/s／18 Nm；`01-11` = 6 為 MIT_Mode；`05-30` 只有 bit0 有定義 | MIT v7 §6 |
| SDO：TX `0x600+node`、RX `0x580+node`、DLC 8；只支援 expedited download；upload 支援 expedited 與 segmented；abort `cs=4`，code little-endian | CANopen v8 §4.1–4.4 |
| 參數 EEP index = `0x3000+group`（3001h–3009h）、RAM = `0x303C+group`（303Dh–3045h）、sub-index = item 1–32、型別 unsigned16；`300Ah` 是維修命令 | CANopen v8 §8.2、§14.3 |
| 實機 segmented upload：`41 0A 10 00 1C 00 00 00`（size 在 byte 4–7）。文件 §4.5 範例 `41 0A 10 1C 00…` 少一個 `00`，是筆誤 | `中研院機器狗/docs/evidence/2026-09-29_preflight_id6.jsonl` |
| 實機 u16 讀取回覆：`4B 09 30 13 06 00 00 00`（09-19 = 6） | 同上 |
| 實機身分（node 6）：1008 = `01-OMS2C-N015RE`（空白補齊）、1009 = `02`、100A = `OMS2MD1V100b 2026070210T11` | 同上 |
| 文件 §4.4 abort 範例的 mux（`00 32 21`）與請求（3000h:21h）不符：解析 abort 時不比對 mux | CANopen v8 §4.4 |

## Review Focus

1. CAN 連線在 SDO 呼叫等待中斷線 → 呼叫應立即以 `TransportError` 結束，不等到逾時（Task 6 測試）。
2. MIT 回饋在 `prepare()` 前、或參數寫入後抵達 → 不能用錯誤的範圍解碼，`state` 維持舊值或 `None`（Task 7 測試）。
3. `tau` 在編碼範圍內但超過型號峰值轉矩，或 `tau` 為 NaN／Inf → 拒絕且不送出任何封包（Task 7 測試）。
4. 逾時 SDO 請求的遲到回覆 → 丟棄，不被當成下一個請求的回覆（Task 6 測試；限於遲到回覆在下一個請求送出前抵達的情況）。
5. `close()` 時連線已壞或 disable 失敗 → transport 仍會關閉，使用者在 `with` 內的原始例外不被蓋掉（Task 8 測試）。

---

## 檔案結構

```
mit_sdk/
  pyproject.toml                 # 重寫
  CLAUDE.md, README.md           # Task 10 重寫
  docs/ACCEPTANCE.md             # Task 10 新增：實機驗收清單
  scripts/check.sh               # ruff + pytest（mock）
  scripts/check-vcan.sh          # vcan namespace 測試
  src/dexmart/
    __init__.py                  # 公開 API
    errors.py                    # 例外階層
    frame.py                     # Frame（11-bit classic CAN）
    mit.py                       # MIT 編解碼（純函式）
    sdo.py                       # SDO 編解碼 + SdoClient
    params.py                    # ParamId 位址、ParamSpec 換算
    models.py                    # ModelSpec、JSON 載入
    data/models.json             # PJI57/PJI78/PJI106
    data/params.json             # MIT v7 §6 參數 + 09-19
    session.py                   # Transport 擁有者、RX thread、分派
    motor.py                     # Motor：身分、參數、MIT、安全規則
    controller.py                # Controller：工廠方法、add_motor、close
    transport/__init__.py        # Transport Protocol（擴充點）
    transport/mock.py            # MockDrive、MockTransport、serve()
    transport/socketcan.py       # stdlib AF_CAN
  tests/
    conftest.py
    test_frame.py test_mit.py test_sdo.py test_params_models.py
    test_mock.py test_session.py test_motor.py test_controller.py test_vcan.py
```

---

### Task 1: 清除舊程式、建立骨架、errors、Frame

**Files:**
- Delete: 見 Step 1 清單
- Create: `pyproject.toml`, `scripts/check.sh`, `src/dexmart/__init__.py`, `src/dexmart/errors.py`, `src/dexmart/frame.py`, `tests/test_frame.py`

**Interfaces:**
- Consumes: 無
- Produces:
  - `dexmart.errors`: `DexmartError`, `ConfigError(DexmartError, ValueError)`, `SafetyError`, `TransportError`, `SessionClosedError`, `SdoTimeoutError`, `SdoProtocolError`, `SdoAbortError(node, index, sub, code, text)`（屬性 `.node .index .sub .code`）, `ReadbackMismatchError`, `StaleStateError`, `MotorFaultError(state)`（屬性 `.state`，需要 `state.error_code`、`state.error_name`）
  - `dexmart.frame.Frame(can_id: int, data: bytes)`：frozen dataclass；`can_id` 超出 `0..0x7FF` 或 `len(data) > 8` 時拋 `ValueError`

- [ ] **Step 1: 向使用者確認刪除清單，得到明確「確認」後才執行**

清單（spec §9，`mit_sdk/` 為 git 未追蹤，刪除不可還原）：
`src/ tests/ scripts/ profiles/ artifacts/ dist/ .pytest_cache/ .ruff_cache/ docs/COMPATIBILITY.md docs/PARAMETER_CATALOG.md docs/PARAMETER_GROUPS_10_12.md docs/TUESDAY_ACCEPTANCE.md docs/VERIFICATION.md README.md CAN_HMI_PLAN.md MANIFEST.in install.sh start.sh pyproject.toml`
保留：`tech file/ techfile/ docs/superpowers/ .venv/ .gitignore CLAUDE.md`（CLAUDE.md 於 Task 10 重寫）。

- [ ] **Step 2: 移除舊套件的 editable 安裝，再刪除**

```bash
cd '/home/ben.chang@dexmart.local/桌面/Dexmart/mit_sdk'
env -u PYTHONPATH .venv/bin/pip uninstall -y omx-mit-sdk
rm -rf src tests scripts profiles artifacts dist .pytest_cache .ruff_cache \
  docs/COMPATIBILITY.md docs/PARAMETER_CATALOG.md docs/PARAMETER_GROUPS_10_12.md \
  docs/TUESDAY_ACCEPTANCE.md docs/VERIFICATION.md README.md CAN_HMI_PLAN.md MANIFEST.in \
  install.sh start.sh pyproject.toml
ls -A
```
Expected：只剩 `.gitignore .venv CLAUDE.md docs tech file techfile`（`docs` 內只有 `superpowers`）。

- [ ] **Step 3: 寫 `pyproject.toml`**

```toml
[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "dexmart"
version = "0.1.0"
description = "Dexmart motor SDK: OMX MIT control and CANopen SDO parameters over SocketCAN"
requires-python = ">=3.11"
dependencies = []

[project.optional-dependencies]
dev = ["pytest>=8", "ruff>=0.12"]

[tool.setuptools.packages.find]
where = ["src"]

[tool.setuptools.package-data]
dexmart = ["data/*.json"]

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["src"]

[tool.ruff]
line-length = 110

[tool.ruff.lint]
select = ["E4", "E7", "E9", "F", "I"]
```

- [ ] **Step 4: 寫 `scripts/check.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q "$@"
```
Run: `chmod +x scripts/check.sh`

- [ ] **Step 5: 寫失敗測試 `tests/test_frame.py`**

```python
import pytest

from dexmart.errors import ConfigError, MotorFaultError, SdoAbortError
from dexmart.frame import Frame


def test_frame_accepts_classic_ids_and_up_to_8_bytes():
    frame = Frame(0x7FF, bytes(8))
    assert frame.can_id == 0x7FF and frame.data == bytes(8)


@pytest.mark.parametrize("can_id", [-1, 0x800, 0x1FFFFFFF])
def test_frame_rejects_non_11_bit_ids(can_id):
    with pytest.raises(ValueError):
        Frame(can_id, b"")


def test_frame_rejects_long_data():
    with pytest.raises(ValueError):
        Frame(1, bytes(9))


def test_config_error_is_value_error():
    assert issubclass(ConfigError, ValueError)


def test_sdo_abort_error_message_and_fields():
    err = SdoAbortError(6, 0x3007, 0x17, 0x06020000, "Object does not exist in the object dictionary.")
    assert (err.node, err.index, err.sub, err.code) == (6, 0x3007, 0x17, 0x06020000)
    assert "3007h:17h" in str(err) and "0x06020000" in str(err)


def test_motor_fault_error_keeps_state():
    class State:
        error_code = 0xA
        error_name = "overcurrent"

    err = MotorFaultError(State())
    assert err.state.error_code == 0xA and "overcurrent" in str(err)
```

- [ ] **Step 6: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_frame.py`
Expected: FAIL，`ModuleNotFoundError: No module named 'dexmart'`

- [ ] **Step 7: 實作 `src/dexmart/__init__.py`、`errors.py`、`frame.py`**

`src/dexmart/__init__.py`：
```python
"""Dexmart motor SDK."""

__version__ = "0.1.0"
```

`src/dexmart/errors.py`：
```python
"""Exception types. Every SDK error derives from DexmartError."""


class DexmartError(Exception):
    """Base class for all SDK errors."""


class ConfigError(DexmartError, ValueError):
    """Bad argument, model, parameter id, or value outside its range. Nothing was sent."""


class SafetyError(DexmartError):
    """An SDK safety rule refused the action. Nothing was sent."""


class TransportError(DexmartError):
    """The CAN transport failed. The session then accepts only best-effort disable."""


class SessionClosedError(DexmartError):
    """The controller is closed or closing; the call was cancelled."""


class SdoTimeoutError(DexmartError):
    """No SDO reply in time. For a write, the result is unknown."""


class SdoProtocolError(DexmartError):
    """An SDO reply did not match the request."""


class SdoAbortError(DexmartError):
    """The drive answered with an SDO abort."""

    def __init__(self, node: int, index: int, sub: int, code: int, text: str):
        self.node, self.index, self.sub, self.code = node, index, sub, code
        super().__init__(f"node {node} {index:04X}h:{sub:02X}h SDO abort 0x{code:08X}: {text}")


class ReadbackMismatchError(DexmartError):
    """A write was acknowledged, but reading it back gave a different value."""


class StaleStateError(DexmartError):
    """No MIT feedback newer than the requested age."""


class MotorFaultError(DexmartError):
    """MIT feedback reports a non-zero error code."""

    def __init__(self, state):
        self.state = state
        super().__init__(f"motor error 0x{state.error_code:X}: {state.error_name}")
```

`src/dexmart/frame.py`：
```python
"""Classic CAN data frame."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Frame:
    """Classic CAN data frame with an 11-bit identifier."""

    can_id: int
    data: bytes

    def __post_init__(self):
        if not 0 <= self.can_id <= 0x7FF:
            raise ValueError(f"can_id 0x{self.can_id:X} is not an 11-bit id")
        if len(self.data) > 8:
            raise ValueError(f"data has {len(self.data)} bytes; classic CAN allows 8")
```

- [ ] **Step 8: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: ruff 無錯誤；`8 passed`

---

### Task 2: MIT 編解碼 `mit.py`

**Files:**
- Create: `src/dexmart/mit.py`, `tests/test_mit.py`

**Interfaces:**
- Consumes: `ConfigError`
- Produces（`dexmart.mit`）:
  - 常數 `ENTER_MOTOR_MODE`, `EXIT_MOTOR_MODE`, `SET_ZERO`（`bytes`）、`MIT_CONTROL_MODE = 6`、`VALID_MOTOR_IDS: frozenset[int]`、`ERROR_NAMES: dict[int, str]`
  - `feedback_id(motor_id: int) -> int`
  - `MitLimits(p_max=12.5, v_max=65.0, t_max=18.0, kp_max=500.0, kd_max=5.0)`；`MitLimits.from_raw(pmax_raw, vmax_raw, tmax_raw) -> MitLimits`
  - `float_to_uint(x, lo, hi, bits, name="value") -> int`、`uint_to_float(u, lo, hi, bits) -> float`
  - `encode_command(pos, vel, kp, kd, tau, limits) -> bytes`、`decode_command(data, limits) -> tuple[float, float, float, float, float]`
  - `Feedback(id_nibble, error_code, pos, vel, tau, mos_temp_raw, motor_temp_raw)`，property `error_name`
  - `decode_feedback(data, limits) -> Feedback`、`encode_feedback(motor_id, error_code, pos, vel, tau, mos_temp_raw, motor_temp_raw, limits) -> bytes`

- [ ] **Step 1: 寫失敗測試 `tests/test_mit.py`**

```python
import math

import pytest

from dexmart import mit
from dexmart.errors import ConfigError

DEFAULT = mit.MitLimits()


@pytest.mark.parametrize(
    "args, expected",
    [
        ((0, 5, 0, 1, 0), "7F FF 89 D0 00 33 37 FF"),  # MIT v7 §2.4 example 1
        ((0, 0, 0, 0, 2), "7F FF 7F F0 00 00 08 E3"),  # example 3
        # Example 2: packed from the doc's own uints (A026, 7FF, 333, 666, 7FF). The doc's printed
        # Data line "92 25 80 03 33 66 68 00" contradicts those uints and is treated as a doc error.
        ((3.14, 0, 100, 2, 0), "A0 26 7F F3 33 66 67 FF"),
    ],
)
def test_encode_matches_doc_examples(args, expected):
    assert mit.encode_command(*args, DEFAULT) == bytes.fromhex(expected)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf, 12.6, -12.6])
def test_encode_rejects_bad_pos(bad):
    with pytest.raises(ConfigError, match="pos"):
        mit.encode_command(bad, 0, 0, 0, 0, DEFAULT)


def test_encode_rejects_negative_gain():
    with pytest.raises(ConfigError, match="kp"):
        mit.encode_command(0, 0, -1, 0, 0, DEFAULT)


def test_range_edges_give_all_ones_and_all_zeros():
    assert mit.encode_command(12.5, 65, 500, 5, 18, DEFAULT) == bytes.fromhex("FF" * 8)
    assert mit.encode_command(-12.5, -65, 0, 0, -18, DEFAULT) == bytes(8)


def test_limits_from_raw_zero_means_native_default():
    assert mit.MitLimits.from_raw(0, 0, 0) == DEFAULT
    lim = mit.MitLimits.from_raw(33, 100, 50)
    assert (lim.p_max, lim.v_max, lim.t_max) == (3.3, 10.0, 5.0)


def test_command_roundtrip_within_one_quantization_step():
    lim = mit.MitLimits.from_raw(33, 100, 50)
    got = mit.decode_command(mit.encode_command(1.0, -2.0, 50.0, 1.5, 0.75, lim), lim)
    want = (1.0, -2.0, 50.0, 1.5, 0.75)
    steps = (6.6 / 65535, 20 / 4095, 500 / 4095, 5 / 4095, 10 / 4095)
    for value, target, step in zip(got, want, steps):
        assert abs(value - target) <= step


def test_feedback_byte_layout():
    # §3: B0 = err<<4 | id; p=0x8000, v=0x800, t=0x800, MOS 25, motor 30
    fb = mit.decode_feedback(bytes([0x06, 0x80, 0x00, 0x80, 0x08, 0x00, 25, 30]), DEFAULT)
    assert (fb.id_nibble, fb.error_code, fb.mos_temp_raw, fb.motor_temp_raw) == (6, 0, 25, 30)
    assert fb.pos == pytest.approx(0x8000 / 65535 * 25 - 12.5)
    assert fb.vel == pytest.approx(0x800 / 4095 * 130 - 65)
    assert fb.tau == pytest.approx(0x800 / 4095 * 36 - 18)


def test_feedback_roundtrip_and_error_name():
    data = mit.encode_feedback(6, 0x6, 1.0, -3.0, 2.0, 40, 41, DEFAULT)
    fb = mit.decode_feedback(data, DEFAULT)
    assert (fb.id_nibble, fb.error_code) == (6, 6)
    assert fb.error_name.startswith("position outside")
    assert abs(fb.pos - 1.0) <= 25 / 65535
    assert abs(fb.vel + 3.0) <= 130 / 4095
    assert abs(fb.tau - 2.0) <= 36 / 4095


def test_feedback_rejects_wrong_length():
    with pytest.raises(ConfigError):
        mit.decode_feedback(bytes(7), DEFAULT)


def test_motor_ids_and_feedback_id():
    assert {0x01, 0x0F, 0x21, 0x6F} <= mit.VALID_MOTOR_IDS
    assert not {0x00, 0x10, 0x20, 0x30, 0x70, 0x7F} & mit.VALID_MOTOR_IDS
    assert len(mit.VALID_MOTOR_IDS) == 60
    assert mit.feedback_id(0x06) == 0x16


def test_every_error_code_has_a_name():
    assert sorted(mit.ERROR_NAMES) == list(range(16))
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_mit.py`
Expected: FAIL，`ImportError: cannot import name 'mit'`

- [ ] **Step 3: 實作 `src/dexmart/mit.py`**

```python
"""OMX MIT Mode v7 frame codec. Pure functions, no I/O. Section numbers refer to MIT v7."""

import math
from dataclasses import dataclass

from .errors import ConfigError

ENTER_MOTOR_MODE = bytes.fromhex("FFFFFFFFFFFFFFFC")  # §1.1
EXIT_MOTOR_MODE = bytes.fromhex("FFFFFFFFFFFFFFFD")  # §1.2
SET_ZERO = bytes.fromhex("FFFFFFFFFFFFFFFE")  # §1.3
MIT_CONTROL_MODE = 6  # parameter 01-11 value for MIT_Mode, §6

# §1.4 and §5: the only valid motor_id values (60 ids)
VALID_MOTOR_IDS = frozenset([*range(0x01, 0x10), *range(0x21, 0x30), *range(0x41, 0x50), *range(0x61, 0x70)])

ERROR_NAMES = {  # §3.2
    0x0: "ok",
    0x1: "startup failed (UVW open)",
    0x2: "EEP fault",
    0x3: "overspeed",
    0x4: "encoder fault",
    0x5: "parameter setting error",
    0x6: "position outside -PMax..PMax (protection set by 05-30)",
    0x7: "other protection",
    0x8: "overvoltage",
    0x9: "undervoltage",
    0xA: "overcurrent",
    0xB: "MOS overtemperature",
    0xC: "motor overtemperature",
    0xD: "communication timeout",
    0xE: "overload",
    0xF: "reserved",
}


def feedback_id(motor_id: int) -> int:
    """CAN id of the drive's MIT reply (§1.4)."""
    return 0x10 + motor_id


@dataclass(frozen=True)
class MitLimits:
    """Encoding ranges. P/V/T come from drive RAM 07-23/24/25; Kp/Kd are the §2.1 defaults."""

    p_max: float = 12.5
    v_max: float = 65.0
    t_max: float = 18.0
    kp_max: float = 500.0
    kd_max: float = 5.0

    @classmethod
    def from_raw(cls, pmax_raw: int, vmax_raw: int, tmax_raw: int) -> "MitLimits":
        """Raw unit is 0.1. Raw 0 means the native default (§6)."""
        return cls(
            p_max=pmax_raw / 10 if pmax_raw else 12.5,
            v_max=vmax_raw / 10 if vmax_raw else 65.0,
            t_max=tmax_raw / 10 if tmax_raw else 18.0,
        )


def float_to_uint(x: float, lo: float, hi: float, bits: int, name: str = "value") -> int:
    """§2.3 conversion (truncates). Rejects NaN, Inf, and values outside [lo, hi]."""
    if not math.isfinite(x) or not lo <= x <= hi:
        raise ConfigError(f"{name}={x!r} outside [{lo}, {hi}]")
    return int((x - lo) / (hi - lo) * ((1 << bits) - 1))


def uint_to_float(u: int, lo: float, hi: float, bits: int) -> float:
    """§3.1 conversion."""
    return u / ((1 << bits) - 1) * (hi - lo) + lo


def encode_command(pos: float, vel: float, kp: float, kd: float, tau: float, limits: MitLimits) -> bytes:
    """Pack one MIT control frame (§2.2)."""
    p = float_to_uint(pos, -limits.p_max, limits.p_max, 16, "pos")
    v = float_to_uint(vel, -limits.v_max, limits.v_max, 12, "vel")
    k = float_to_uint(kp, 0.0, limits.kp_max, 12, "kp")
    d = float_to_uint(kd, 0.0, limits.kd_max, 12, "kd")
    t = float_to_uint(tau, -limits.t_max, limits.t_max, 12, "tau")
    return bytes(
        [p >> 8, p & 0xFF, v >> 4, (v & 0xF) << 4 | k >> 8, k & 0xFF, d >> 4, (d & 0xF) << 4 | t >> 8, t & 0xFF]
    )


def decode_command(data: bytes, limits: MitLimits) -> tuple[float, float, float, float, float]:
    """Inverse of encode_command. Used by the mock drive and tests."""
    p = data[0] << 8 | data[1]
    v = data[2] << 4 | data[3] >> 4
    k = (data[3] & 0xF) << 8 | data[4]
    d = data[5] << 4 | data[6] >> 4
    t = (data[6] & 0xF) << 8 | data[7]
    return (
        uint_to_float(p, -limits.p_max, limits.p_max, 16),
        uint_to_float(v, -limits.v_max, limits.v_max, 12),
        uint_to_float(k, 0.0, limits.kp_max, 12),
        uint_to_float(d, 0.0, limits.kd_max, 12),
        uint_to_float(t, -limits.t_max, limits.t_max, 12),
    )


@dataclass(frozen=True)
class Feedback:
    """Decoded MIT reply (§3). Temperatures stay raw: v7 gives no scale for them."""

    id_nibble: int
    error_code: int
    pos: float
    vel: float
    tau: float
    mos_temp_raw: int
    motor_temp_raw: int

    @property
    def error_name(self) -> str:
        return ERROR_NAMES[self.error_code]


def decode_feedback(data: bytes, limits: MitLimits) -> Feedback:
    if len(data) != 8:
        raise ConfigError(f"MIT feedback needs 8 bytes, got {len(data)}")
    p = data[1] << 8 | data[2]
    v = data[3] << 4 | data[4] >> 4
    t = (data[4] & 0xF) << 8 | data[5]
    return Feedback(
        id_nibble=data[0] & 0xF,
        error_code=data[0] >> 4,
        pos=uint_to_float(p, -limits.p_max, limits.p_max, 16),
        vel=uint_to_float(v, -limits.v_max, limits.v_max, 12),
        tau=uint_to_float(t, -limits.t_max, limits.t_max, 12),
        mos_temp_raw=data[6],
        motor_temp_raw=data[7],
    )


def encode_feedback(
    motor_id: int,
    error_code: int,
    pos: float,
    vel: float,
    tau: float,
    mos_temp_raw: int,
    motor_temp_raw: int,
    limits: MitLimits,
) -> bytes:
    """Build a §3 reply. Used by the mock drive and tests."""
    p = float_to_uint(pos, -limits.p_max, limits.p_max, 16, "pos")
    v = float_to_uint(vel, -limits.v_max, limits.v_max, 12, "vel")
    t = float_to_uint(tau, -limits.t_max, limits.t_max, 12, "tau")
    return bytes(
        [
            error_code << 4 | motor_id & 0xF,
            p >> 8,
            p & 0xFF,
            v >> 4,
            (v & 0xF) << 4 | t >> 8,
            t & 0xFF,
            mos_temp_raw,
            motor_temp_raw,
        ]
    )
```

- [ ] **Step 4: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過（Task 1 的 8 個 + 本 task 的測試）

---

### Task 3: SDO 編解碼與 `SdoClient`

**Files:**
- Create: `src/dexmart/sdo.py`, `tests/test_sdo.py`

**Interfaces:**
- Consumes: `ConfigError`, `SdoAbortError`, `SdoProtocolError`
- Produces（`dexmart.sdo`）:
  - 常數 `TX_BASE = 0x600`、`RX_BASE = 0x580`、`MAX_UPLOAD = 256`、`ABORT_CODES: dict[int, str]`
  - `upload_request(index, sub) -> bytes`、`segment_request(toggle) -> bytes`、`download_u16_request(index, sub, value) -> bytes`
  - `SdoClient(exchange, node)`；`exchange(node: int, request: bytes) -> bytes`（回傳 8-byte 回覆，或拋 `SdoTimeoutError`／`TransportError`／`SessionClosedError`）
  - `SdoClient.upload(index, sub) -> bytes`、`.read_u16(index, sub) -> int`、`.read_string(index, sub) -> str`、`.write_u16(index, sub, value) -> None`

- [ ] **Step 1: 寫失敗測試 `tests/test_sdo.py`**

```python
import pytest

from dexmart import sdo
from dexmart.errors import ConfigError, SdoAbortError, SdoProtocolError


class Script:
    """Fake exchange: asserts each request and returns the scripted reply."""

    def __init__(self, *pairs):
        self.pairs = [(bytes.fromhex(a), bytes.fromhex(b)) for a, b in pairs]

    def __call__(self, node, request):
        assert node == 6
        want, reply = self.pairs.pop(0)
        assert request == want
        return reply


# Real captures: ../中研院機器狗/docs/evidence/2026-09-29_preflight_id6.jsonl (node 6, 2026-09-29)
def test_read_device_name_segmented_real_capture():
    ex = Script(
        ("40 08 10 00 00 00 00 00", "41 08 10 00 1C 00 00 00"),
        ("60 00 00 00 00 00 00 00", "00 30 31 2D 4F 4D 53 32"),
        ("70 00 00 00 00 00 00 00", "10 43 2D 4E 30 31 35 52"),
        ("60 00 00 00 00 00 00 00", "00 45 20 20 20 20 20 20"),
        ("70 00 00 00 00 00 00 00", "11 20 20 20 20 20 20 20"),
    )
    assert sdo.SdoClient(ex, 6).read_string(0x1008, 0) == "01-OMS2C-N015RE"
    assert not ex.pairs


def test_read_firmware_segmented_real_capture():
    ex = Script(
        ("40 0A 10 00 00 00 00 00", "41 0A 10 00 1C 00 00 00"),
        ("60 00 00 00 00 00 00 00", "00 4F 4D 53 32 4D 44 31"),
        ("70 00 00 00 00 00 00 00", "10 56 31 30 30 62 20 32"),
        ("60 00 00 00 00 00 00 00", "00 30 32 36 30 37 30 32"),
        ("70 00 00 00 00 00 00 00", "11 31 30 54 31 31 20 00"),
    )
    assert sdo.SdoClient(ex, 6).read_string(0x100A, 0) == "OMS2MD1V100b 2026070210T11"


def test_read_hardware_version_expedited_real_capture():
    ex = Script(("40 09 10 00 00 00 00 00", "4B 09 10 00 30 32 00 00"))
    assert sdo.SdoClient(ex, 6).read_string(0x1009, 0) == "02"


def test_read_u16_real_capture():
    ex = Script(("40 09 30 13 00 00 00 00", "4B 09 30 13 06 00 00 00"))  # EEP 09-19 = node id 6
    assert sdo.SdoClient(ex, 6).read_u16(0x3009, 0x13) == 6


def test_read_u16_accepts_four_byte_payload_with_zero_high_word():
    ex = Script(("40 43 30 17 00 00 00 00", "43 43 30 17 21 00 00 00"))
    assert sdo.SdoClient(ex, 6).read_u16(0x3043, 0x17) == 33


def test_read_u16_rejects_other_lengths():
    ex = Script(("40 43 30 17 00 00 00 00", "4F 43 30 17 21 00 00 00"))  # 1 byte
    with pytest.raises(SdoProtocolError, match="expected u16"):
        sdo.SdoClient(ex, 6).read_u16(0x3043, 0x17)


def test_write_u16_request_and_ack():
    # PMax RAM (07-23 -> 3043h:17h) = raw 33, derived from v8 §4.2 and §14.3
    ex = Script(("2B 43 30 17 21 00 00 00", "60 43 30 17 00 00 00 00"))
    sdo.SdoClient(ex, 6).write_u16(0x3043, 0x17, 33)
    assert not ex.pairs


def test_write_u16_rejects_out_of_range_before_sending():
    with pytest.raises(ConfigError):
        sdo.SdoClient(Script(), 6).write_u16(0x3043, 0x17, 0x10000)


def test_abort_is_reported_even_when_mux_differs():
    # v8 §4.4 example: request 3000h:21h, abort reply mux shows 3200h:21h
    ex = Script(("40 00 30 21 00 00 00 00", "80 00 32 21 00 00 02 06"))
    with pytest.raises(SdoAbortError) as info:
        sdo.SdoClient(ex, 6).upload(0x3000, 0x21)
    assert info.value.code == 0x06020000
    assert "does not exist" in str(info.value)


def test_reply_for_another_object_is_rejected():
    ex = Script(("40 43 30 17 00 00 00 00", "4B 43 30 18 21 00 00 00"))
    with pytest.raises(SdoProtocolError, match="another object"):
        sdo.SdoClient(ex, 6).read_u16(0x3043, 0x17)


def test_wrong_command_byte_is_rejected():
    ex = Script(("2B 43 30 17 21 00 00 00", "4B 43 30 17 00 00 00 00"))  # upload reply to a download
    with pytest.raises(SdoProtocolError, match="command byte"):
        sdo.SdoClient(ex, 6).write_u16(0x3043, 0x17, 33)


def test_segment_toggle_error():
    ex = Script(
        ("40 0A 10 00 00 00 00 00", "41 0A 10 00 0E 00 00 00"),
        ("60 00 00 00 00 00 00 00", "10 4F 4D 53 32 4D 44 31"),  # toggle 1, expected 0
    )
    with pytest.raises(SdoProtocolError, match="toggle"):
        sdo.SdoClient(ex, 6).upload(0x100A, 0)


def test_segment_size_mismatch():
    ex = Script(
        ("40 0A 10 00 00 00 00 00", "41 0A 10 00 0E 00 00 00"),  # announces 14 bytes
        ("60 00 00 00 00 00 00 00", "01 4F 4D 53 32 4D 44 31"),  # last segment after 7
    )
    with pytest.raises(SdoProtocolError, match="size"):
        sdo.SdoClient(ex, 6).upload(0x100A, 0)


def test_upload_size_cap():
    ex = Script(("40 0A 10 00 00 00 00 00", "41 0A 10 00 01 01 00 00"))  # 257 bytes
    with pytest.raises(SdoProtocolError, match="257"):
        sdo.SdoClient(ex, 6).upload(0x100A, 0)


def test_short_reply_is_rejected():
    ex = Script(("40 43 30 17 00 00 00 00", "4B 43 30"))
    with pytest.raises(SdoProtocolError, match="length"):
        sdo.SdoClient(ex, 6).upload(0x3043, 0x17)
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_sdo.py`
Expected: FAIL，`ImportError: cannot import name 'sdo'`

- [ ] **Step 3: 實作 `src/dexmart/sdo.py`**

```python
"""CANopen SDO client per DEXMART CANopen v8 §4: expedited download, expedited and segmented upload."""

import struct
from collections.abc import Callable

from .errors import ConfigError, SdoAbortError, SdoProtocolError

TX_BASE = 0x600  # client -> server (§4.1)
RX_BASE = 0x580  # server -> client
MAX_UPLOAD = 256  # bytes; guards against a corrupt size field

ABORT_CODES = {  # §4.4
    0x05030000: "Toggle bit not alternated.",
    0x05040000: "SDO protocol timed out.",
    0x05040001: "Client/server command specifier not valid or unknown.",
    0x05040005: "Out of memory.",
    0x06010000: "Unsupported access to an object.",
    0x06010001: "Attempt to read a write only object.",
    0x06010002: "Attempt to write a read only object.",
    0x06020000: "Object does not exist in the object dictionary.",
    0x06040043: "General parameter incompatibility reason.",
    0x06040047: "General internal incompatibility in the device.",
    0x06060000: "Access failed due to an hardware error.",
    0x06070010: "Data type does not match, length of service parameter does not match",
    0x06070012: "Data type does not match, length of service parameter too high",
    0x06070013: "Data type does not match, length of service parameter too low",
    0x06090011: "Sub-index does not exist.",
    0x06090030: "Invalid value for parameter (download only).",
    0x06090031: "Value of parameter written too high (download only).",
    0x06090032: "Value of parameter written too low (download only).",
    0x06090036: "Maximum value is less than minimum value.",
    0x060A0023: "Resource not available: SDO connection",
    0x08000000: "General error",
    0x08000020: "Data cannot be transferred or stored to the application.",
    0x08000021: "Data cannot be transferred or stored to the application because of local control.",
    0x08000022: "Data cannot be transferred or stored to the application because of the present device state.",
    0x08000023: "Object dictionary dynamic generation fails or no object dictionary is present.",
    0x08000024: "No data available",
}

Exchange = Callable[[int, bytes], bytes]


def _mux(index: int, sub: int) -> bytes:
    if not (0 <= index <= 0xFFFF and 0 <= sub <= 0xFF):
        raise ConfigError(f"bad SDO address 0x{index:X}:0x{sub:X}")
    return struct.pack("<HB", index, sub)


def upload_request(index: int, sub: int) -> bytes:
    return b"\x40" + _mux(index, sub) + bytes(4)  # ccs=2


def segment_request(toggle: int) -> bytes:
    return bytes([0x60 | toggle << 4]) + bytes(7)  # ccs=3


def download_u16_request(index: int, sub: int, value: int) -> bytes:
    if not 0 <= value <= 0xFFFF:
        raise ConfigError(f"u16 value {value} outside 0..65535")
    return b"\x2b" + _mux(index, sub) + struct.pack("<HH", value, 0)  # ccs=1 n=2 e=1 s=1


class SdoClient:
    """SDO client for one node. `exchange` sends one request and returns the matching 8-byte reply."""

    def __init__(self, exchange: Exchange, node: int):
        self._exchange = exchange
        self.node = node

    def _call(self, index: int, sub: int, request: bytes) -> bytes:
        reply = self._exchange(self.node, request)
        if len(reply) != 8:
            raise SdoProtocolError(f"node {self.node}: SDO reply length {len(reply)}")
        if reply[0] >> 5 == 4:
            # Abort. The mux is not compared: the v8 §4.4 example answers 3000h:21h with 3200h:21h.
            code = struct.unpack_from("<I", reply, 4)[0]
            raise SdoAbortError(self.node, index, sub, code, ABORT_CODES.get(code, "unknown abort code"))
        return reply

    def _check_initiate(self, index: int, sub: int, reply: bytes, scs: int) -> None:
        if reply[0] >> 5 != scs:
            raise SdoProtocolError(f"node {self.node}: unexpected SDO command byte 0x{reply[0]:02X}")
        if reply[1:4] != _mux(index, sub):
            raise SdoProtocolError(f"node {self.node}: SDO reply is for another object ({reply[1:4].hex(' ')})")

    def upload(self, index: int, sub: int) -> bytes:
        reply = self._call(index, sub, upload_request(index, sub))
        self._check_initiate(index, sub, reply, scs=2)
        cmd = reply[0]
        expedited, sized = bool(cmd & 0x02), bool(cmd & 0x01)
        if expedited:
            return reply[4 : 8 - ((cmd >> 2) & 0x3)] if sized else reply[4:8]
        size = struct.unpack_from("<I", reply, 4)[0] if sized else None
        if size is not None and size > MAX_UPLOAD:
            raise SdoProtocolError(f"node {self.node}: upload size {size} exceeds {MAX_UPLOAD}")
        data, toggle = bytearray(), 0
        while True:
            seg = self._call(index, sub, segment_request(toggle))
            if seg[0] >> 5 != 0:
                raise SdoProtocolError(f"node {self.node}: unexpected SDO command byte 0x{seg[0]:02X}")
            if (seg[0] >> 4) & 1 != toggle:
                raise SdoProtocolError(f"node {self.node}: segment toggle bit not alternated")
            data += seg[1 : 8 - ((seg[0] >> 1) & 0x7)]
            if len(data) > MAX_UPLOAD:
                raise SdoProtocolError(f"node {self.node}: upload exceeds {MAX_UPLOAD} bytes")
            if seg[0] & 0x01:
                break
            toggle ^= 1
        if size is not None and len(data) != size:
            raise SdoProtocolError(f"node {self.node}: upload size {len(data)} != announced {size}")
        return bytes(data)

    def read_u16(self, index: int, sub: int) -> int:
        data = self.upload(index, sub)
        if len(data) == 2 or (len(data) == 4 and data[2:] == b"\0\0"):
            return struct.unpack_from("<H", data)[0]
        raise SdoProtocolError(f"node {self.node} {index:04X}h:{sub:02X}h: expected u16, got {data.hex(' ')}")

    def read_string(self, index: int, sub: int) -> str:
        """ASCII string with trailing NUL and space padding removed."""
        return self.upload(index, sub).decode("ascii", errors="replace").strip("\x00 ")

    def write_u16(self, index: int, sub: int, value: int) -> None:
        reply = self._call(index, sub, download_u16_request(index, sub, value))
        self._check_initiate(index, sub, reply, scs=3)
```

- [ ] **Step 4: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過

---

### Task 4: 參數位址、型號與參數資料

**Files:**
- Create: `src/dexmart/params.py`, `src/dexmart/models.py`, `src/dexmart/data/models.json`, `src/dexmart/data/params.json`, `tests/test_params_models.py`

**Interfaces:**
- Consumes: `ConfigError`
- Produces:
  - `dexmart.params`: `EEP_BASE = 0x3000`、`RAM_BASE = 0x303C`；`ParamId(group, item)`，含 `ParamId.parse(text) -> ParamId`、`str(pid) -> "07-23"`、`.address(target: "ram"|"eep") -> (index, sub)`；`ParamSpec(id, name, unit=None, scale=1.0, zero_means=None, writable=False, writable_mask=0xFFFF, enum=None, source="")`，含 `.to_value(raw) -> float|int`、`.to_raw(value) -> int`
  - `dexmart.models`: `ModelSpec(name, peak_torque_nm, rated_torque_nm=None, rated_voltage_v=None, rated_current_a=None, peak_current_a=None, gear_ratio=None, device_names=(), verified_firmware=(), source="")`；`load_models() -> dict[str, ModelSpec]`；`get_model(name) -> ModelSpec`；`load_params() -> dict[str, ParamSpec]`

- [ ] **Step 1: 寫失敗測試 `tests/test_params_models.py`**

```python
import pytest

from dexmart.errors import ConfigError
from dexmart.models import get_model, load_models, load_params
from dexmart.params import ParamId, ParamSpec


def test_param_id_addresses():
    pid = ParamId.parse("07-23")
    assert str(pid) == "07-23"
    assert pid.address("ram") == (0x3043, 23)  # 303Dh = group 01
    assert pid.address("eep") == (0x3007, 23)
    assert ParamId.parse("01-01").address("ram") == (0x303D, 1)
    assert ParamId.parse("09-32").address("eep") == (0x3009, 32)


@pytest.mark.parametrize("text, match", [("10-01", "no CAN mapping"), ("00-01", "no CAN mapping"),
                                         ("07-33", "01..32"), ("07-00", "01..32"),
                                         ("7-23", "07-23"), ("07_23", "07-23")])
def test_param_id_rejects(text, match):
    with pytest.raises(ConfigError, match=match):
        ParamId.parse(text)


def test_param_id_rejects_bad_target():
    with pytest.raises(ConfigError, match="target"):
        ParamId.parse("07-23").address("flash")


def test_maintenance_command_index_is_unreachable():
    every = {ParamId(g, i).address(t)[0] for g in range(1, 10) for i in (1, 32) for t in ("ram", "eep")}
    assert 0x300A not in every


def test_scaled_param_conversions():
    spec = ParamSpec(id="07-23", name="MIT_PMax", unit="rad", scale=0.1, zero_means=12.5, writable=True)
    assert spec.to_value(0) == 12.5
    assert spec.to_value(33) == pytest.approx(3.3)
    assert spec.to_raw(3.3) == 33
    assert spec.to_raw(12.5) == 125
    for bad in (3.33, -0.1, 6553.6, float("nan"), float("inf"), True, "3.3"):
        with pytest.raises(ConfigError):
            spec.to_raw(bad)


def test_enum_param_conversions():
    spec = ParamSpec(id="01-11", name="mode", enum={0: "Speed", 6: "MIT_Mode"}, writable=True)
    assert spec.to_value(6) == 6 and isinstance(spec.to_value(6), int)
    assert spec.to_raw(6) == 6
    with pytest.raises(ConfigError, match="not in"):
        spec.to_raw(3)


def test_models_match_datasheets():
    models = load_models()
    assert sorted(models) == ["PJI106", "PJI57", "PJI78"]
    assert (models["PJI57"].peak_torque_nm, models["PJI57"].gear_ratio) == (14, 10)
    assert (models["PJI78"].peak_torque_nm, models["PJI78"].gear_ratio) == (18, 7.75)
    assert (models["PJI106"].peak_torque_nm, models["PJI106"].gear_ratio) == (60, None)
    for spec in models.values():
        assert spec.verified_firmware == ()  # nothing commissioned yet: read-only until filled in
        assert isinstance(spec.device_names, tuple)


def test_get_model_unknown():
    with pytest.raises(ConfigError, match="PJI106"):
        get_model("PJI999")


def test_params_json():
    params = load_params()
    assert params["07-23"].zero_means == 12.5 and params["07-23"].scale == 0.1
    assert params["01-11"].enum[6] == "MIT_Mode"
    assert params["05-30"].writable_mask == 0x0001
    writable = sorted(p for p, s in params.items() if s.writable)
    assert writable == ["01-11", "05-30", "07-23", "07-24", "07-25"]
    assert not params["09-19"].writable
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_params_models.py`
Expected: FAIL，`ModuleNotFoundError: No module named 'dexmart.models'`

- [ ] **Step 3: 實作 `src/dexmart/params.py`**

```python
"""Drive parameter addressing (CANopen v8 §8.2, §14.3) and engineering-value conversion."""

import math
import re
from dataclasses import dataclass

from .errors import ConfigError

EEP_BASE = 0x3000  # 3001h..3009h = EEP groups 01..09
RAM_BASE = 0x303C  # 303Dh..3045h = RAM groups 01..09
_ID = re.compile(r"(\d{2})-(\d{2})")


@dataclass(frozen=True)
class ParamId:
    """Parameter 'GG-II'. Only groups 01..09 have a CAN mapping; 300Ah (maintenance) is never produced."""

    group: int
    item: int

    @classmethod
    def parse(cls, text: str) -> "ParamId":
        m = _ID.fullmatch(text)
        if not m:
            raise ConfigError(f"parameter id {text!r} must look like '07-23'")
        group, item = int(m[1]), int(m[2])
        if not 1 <= group <= 9:
            raise ConfigError(f"group {group:02d} has no CAN mapping (only 01..09)")
        if not 1 <= item <= 32:
            raise ConfigError(f"item {item:02d} outside 01..32")
        return cls(group, item)

    def __str__(self) -> str:
        return f"{self.group:02d}-{self.item:02d}"

    def address(self, target: str) -> tuple[int, int]:
        """(index, sub-index) for target 'ram' or 'eep'. Sub-index equals the item number."""
        if target == "ram":
            return RAM_BASE + self.group, self.item
        if target == "eep":
            return EEP_BASE + self.group, self.item
        raise ConfigError(f"target must be 'ram' or 'eep', not {target!r}")


@dataclass(frozen=True)
class ParamSpec:
    """One documented parameter. Engineering value = raw * scale; raw 0 means `zero_means` if set."""

    id: str
    name: str
    unit: str | None = None
    scale: float = 1.0
    zero_means: float | None = None
    writable: bool = False
    writable_mask: int = 0xFFFF  # bits the SDK may change; other bits must keep their current value
    enum: dict[int, str] | None = None
    source: str = ""

    def to_value(self, raw: int) -> float | int:
        if raw == 0 and self.zero_means is not None:
            return self.zero_means
        return raw if self.scale == 1 else raw * self.scale

    def to_raw(self, value: float) -> int:
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise ConfigError(f"{self.id}: {value!r} is not a finite number")
        raw = round(value / self.scale)
        if not math.isclose(raw * self.scale, value, rel_tol=0, abs_tol=self.scale * 1e-6):
            raise ConfigError(f"{self.id}: {value} is not a multiple of {self.scale} {self.unit or ''}".rstrip())
        if not 0 <= raw <= 0xFFFF:  # u16 packet capacity, not a motor safety limit
            raise ConfigError(f"{self.id}: raw {raw} outside 0..65535")
        if self.enum is not None and raw not in self.enum:
            raise ConfigError(f"{self.id}: {raw} not in {sorted(self.enum)}")
        return raw
```

- [ ] **Step 4: 實作 `src/dexmart/models.py`**

```python
"""Model and parameter definitions loaded from dexmart/data/*.json. Add a model by editing JSON only."""

import json
from dataclasses import dataclass
from importlib.resources import files

from .errors import ConfigError
from .params import ParamId, ParamSpec


@dataclass(frozen=True)
class ModelSpec:
    """Datasheet facts and commissioning state for one joint module. None means UNKNOWN."""

    name: str
    peak_torque_nm: float
    rated_torque_nm: float | None = None
    rated_voltage_v: float | None = None
    rated_current_a: float | None = None
    peak_current_a: float | None = None
    gear_ratio: float | None = None
    device_names: tuple[str, ...] = ()  # expected 1008h strings; empty = not checked
    verified_firmware: tuple[str, ...] = ()  # exact 100Ah strings allowed to write and control
    source: str = ""


def _read(name: str) -> dict:
    return json.loads(files("dexmart").joinpath("data", name).read_text(encoding="utf-8"))


def load_models() -> dict[str, ModelSpec]:
    models = {}
    for entry in _read("models.json")["models"]:
        entry = {k: tuple(v) if isinstance(v, list) else v for k, v in entry.items()}
        models[entry["name"]] = ModelSpec(**entry)
    return models


def get_model(name: str) -> ModelSpec:
    models = load_models()
    if name not in models:
        raise ConfigError(f"unknown model {name!r}; known: {', '.join(sorted(models))}")
    return models[name]


def load_params() -> dict[str, ParamSpec]:
    params = {}
    for entry in _read("params.json")["params"]:
        ParamId.parse(entry["id"])  # reject ids without a CAN mapping
        if "enum" in entry:
            entry["enum"] = {int(k): v for k, v in entry["enum"].items()}
        params[entry["id"]] = ParamSpec(**entry)
    return params
```

- [ ] **Step 5: 寫 `src/dexmart/data/models.json`**

數值逐項來自 `tech file/parsed/PJI*.md` 的規格表；`null` 代表規格書沒有該欄位。

```json
{
  "models": [
    {
      "name": "PJI57",
      "rated_voltage_v": 48,
      "rated_torque_nm": 5,
      "peak_torque_nm": 14,
      "rated_current_a": 4.7,
      "peak_current_a": 15.5,
      "gear_ratio": 10,
      "device_names": [],
      "verified_firmware": [],
      "source": "PJI57-T5R10N-DE-NB-EC-A0_20260507 (EtherCAT sheet; user states the CAN variant is identical). CAN device name and firmware UNKNOWN."
    },
    {
      "name": "PJI78",
      "rated_voltage_v": 48,
      "rated_torque_nm": 6,
      "peak_torque_nm": 18,
      "rated_current_a": 2.5,
      "peak_current_a": 20,
      "gear_ratio": 7.75,
      "device_names": [],
      "verified_firmware": [],
      "source": "PJI78-T6R7N-DE-NB-CN-FS-A0_20260507"
    },
    {
      "name": "PJI106",
      "rated_voltage_v": 48,
      "rated_torque_nm": 10,
      "peak_torque_nm": 60,
      "rated_current_a": 5.2,
      "peak_current_a": 45,
      "gear_ratio": null,
      "device_names": [],
      "verified_firmware": [],
      "source": "PJI106-T10R9N-DE-NB-CN-FS-A0_20260507 (sheet has no gear ratio row)"
    }
  ]
}
```

- [ ] **Step 6: 寫 `src/dexmart/data/params.json`**

白名單（使用者 2026-10-02 確認）= 01-11、05-30（只限 bit0）、07-23～25。03-05 Duty 因文件沒寫允許範圍而唯讀；減速比與 KT（01-29/30/31）、09-19（Node ID）唯讀。第一版只收 MIT v7 列出的 10 個參數，DRIVERLIST 完整名稱表之後再加。

```json
{
  "params": [
    {"id": "01-11", "name": "Control mode", "writable": true,
     "enum": {"0": "Speed", "1": "Duty", "2": "Position", "4": "CIA402_ECat", "5": "CIA402_CAN", "6": "MIT_Mode"},
     "source": "OMX MIT Mode v7 §6"},
    {"id": "01-29", "name": "Gear ratio numerator", "source": "OMX MIT Mode v7 §6 (0 with 01-30 means ratio 1)"},
    {"id": "01-30", "name": "Gear ratio denominator", "source": "OMX MIT Mode v7 §6"},
    {"id": "01-31", "name": "KT constant (after gearbox)", "unit": "Nm/A", "scale": 0.001, "zero_means": 1.0,
     "source": "OMX MIT Mode v7 §6"},
    {"id": "03-05", "name": "M1 digital duty segment 0", "unit": "%", "scale": 0.1,
     "source": "OMX MIT Mode v7 §6 (limits output duty in MIT mode; read-only: allowed range undocumented)"},
    {"id": "05-30", "name": "MIT mode protection", "writable": true, "writable_mask": 1,
     "source": "OMX MIT Mode v7 §6 (bit0 = PMax position protection; other bits reserved)"},
    {"id": "07-23", "name": "MIT_PMax", "unit": "rad", "scale": 0.1, "zero_means": 12.5, "writable": true,
     "source": "OMX MIT Mode v7 §6"},
    {"id": "07-24", "name": "MIT_VMax", "unit": "rad/s", "scale": 0.1, "zero_means": 65.0, "writable": true,
     "source": "OMX MIT Mode v7 §6"},
    {"id": "07-25", "name": "MIT_TMax", "unit": "Nm", "scale": 0.1, "zero_means": 18.0, "writable": true,
     "source": "OMX MIT Mode v7 §6 (encoding range only, not an output torque limit)"},
    {"id": "09-19", "name": "RS485/CAN node id", "source": "OMX MIT Mode v7 §1.4"}
  ]
}
```

- [ ] **Step 7: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過

---

### Task 5: Transport 介面與 Mock

**Files:**
- Create: `src/dexmart/transport/__init__.py`, `src/dexmart/transport/mock.py`, `tests/test_mock.py`

**Interfaces:**
- Consumes: `Frame`、`mit.*`、`sdo.TX_BASE/RX_BASE`、`params.EEP_BASE/RAM_BASE`
- Produces:
  - `dexmart.transport.Transport`（Protocol）：`send(frame) -> None`、`recv(timeout) -> Frame | None`（連線失敗時拋 `OSError`）、`close() -> None`
  - `dexmart.transport.mock.MockDrive(node=6, *, device_name="01-OMS2C-N015RE", hardware_version="02", firmware_version="OMS2MD1V100b 2026070210T11")`，屬性 `node, ram, eep`（dict `(group, item) -> int`）、`enabled, pos, vel, tau, error_code`、`inject: str | None`（`"sdo_timeout"`、`"sdo_abort"`、`"readback_mismatch"`、`"no_feedback"`，生效一次後清除）、`mit_frames: list[bytes]`；方法 `handle(frame) -> list[Frame]`、`power_cycle()`、`limits() -> MitLimits`
  - `dexmart.transport.mock.MockTransport(drives=None)`，屬性 `drives: dict[int, MockDrive]`、`sent: list[Frame]`、`rx_broken: bool`、`fail_send: bool`、`closed: bool`；方法 `send`、`recv`、`inject_rx(frame)`、`close`
  - `dexmart.transport.mock.serve(drive, transport, stop: threading.Event) -> None`

- [ ] **Step 1: 寫失敗測試 `tests/test_mock.py`**

```python
from dexmart import mit
from dexmart.frame import Frame
from dexmart.sdo import SdoClient
from dexmart.transport.mock import MockDrive, MockTransport


def client(drive):
    def exchange(node, request):
        (reply,) = drive.handle(Frame(0x600 + node, request))
        return reply.data

    return SdoClient(exchange, drive.node)


def test_mock_identity_matches_real_capture_strings():
    c = client(MockDrive(6))
    assert c.read_string(0x1008, 0) == "01-OMS2C-N015RE"
    assert c.read_string(0x1009, 0) == "02"
    assert c.read_string(0x100A, 0) == "OMS2MD1V100b 2026070210T11"


def test_mock_ram_and_eep_are_separate_and_power_cycle_restores_ram():
    drive = MockDrive(6)
    c = client(drive)
    assert c.read_u16(0x303D, 11) == 6  # RAM 01-11 MIT mode
    assert c.read_u16(0x3009, 19) == 6  # EEP 09-19 node id
    c.write_u16(0x3043, 23, 33)  # RAM 07-23
    assert (c.read_u16(0x3043, 23), c.read_u16(0x3007, 23)) == (33, 0)
    drive.power_cycle()
    assert c.read_u16(0x3043, 23) == 0


def test_mock_unknown_object_aborts():
    reply = MockDrive(6).handle(Frame(0x606, bytes.fromhex("40 0A 30 00 00 00 00 00")))[0]
    assert reply.can_id == 0x586 and reply.data[0] == 0x80
    assert reply.data[4:] == (0x06020000).to_bytes(4, "little")


def test_mock_injections_fire_once():
    drive = MockDrive(6)
    request = Frame(0x606, bytes.fromhex("40 43 30 17 00 00 00 00"))
    drive.inject = "sdo_timeout"
    assert drive.handle(request) == []
    assert drive.handle(request)[0].data[0] == 0x4B
    drive.inject = "readback_mismatch"
    drive.handle(Frame(0x606, bytes.fromhex("2B 43 30 17 21 00 00 00")))
    assert drive.ram[(7, 23)] == 0


def test_mock_mit_enable_command_feedback():
    drive = MockDrive(6)
    (reply,) = drive.handle(Frame(6, mit.ENTER_MOTOR_MODE))
    assert drive.enabled and reply.can_id == 0x16
    (reply,) = drive.handle(Frame(6, mit.encode_command(1.0, 0.5, 10, 1, 2.0, mit.MitLimits())))
    fb = mit.decode_feedback(reply.data, mit.MitLimits())
    assert abs(fb.pos - 1.0) < 0.001 and abs(fb.tau - 2.0) < 0.02
    drive.handle(Frame(6, mit.EXIT_MOTOR_MODE))
    assert not drive.enabled


def test_mock_ignores_other_nodes():
    assert MockDrive(6).handle(Frame(7, mit.ENTER_MOTOR_MODE)) == []


def test_transport_routes_replies_and_records_frames():
    t = MockTransport([MockDrive(6), MockDrive(7)])
    t.send(Frame(0x607, bytes.fromhex("40 09 30 13 00 00 00 00")))
    assert t.recv(0.1).data[4] == 7
    assert t.recv(0.01) is None
    assert len(t.sent) == 1
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_mock.py`
Expected: FAIL，`ModuleNotFoundError: No module named 'dexmart.transport'`

- [ ] **Step 3: 實作 `src/dexmart/transport/__init__.py`**

```python
"""Transport extension point. A transport moves classic CAN frames; only Session calls it."""

from typing import Protocol

from ..frame import Frame


class Transport(Protocol):
    def send(self, frame: Frame) -> None:
        """Queue one frame for transmission. Raises OSError when the link fails."""

    def recv(self, timeout: float) -> Frame | None:
        """Next received frame, or None after `timeout` seconds. Raises OSError when the link fails."""

    def close(self) -> None:
        """Release the link. Must be safe to call twice."""
```

- [ ] **Step 4: 實作 `src/dexmart/transport/mock.py`**

```python
"""In-process mock drive and transport: same frames as a real drive, no hardware.

The mock is not a physics model. A MIT command sets the reported pos/vel/tau directly, and the
mock replies to every MIT frame; whether a real drive replies to enter/exit or while disabled is
not documented (see docs/ACCEPTANCE.md).
"""

import queue
import threading

from .. import mit
from ..frame import Frame
from ..params import EEP_BASE, RAM_BASE
from ..sdo import RX_BASE, TX_BASE

# Values from the MIT v7 §6 defaults and the node 6 capture; everything else starts at 0.
_DEFAULTS = {(1, 11): 6, (1, 29): 9, (1, 30): 1, (1, 31): 1000, (3, 5): 100, (5, 30): 1}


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
    ):
        self.node = node
        self.strings = {0x1008: device_name, 0x1009: hardware_version, 0x100A: firmware_version}
        self.eep = {(g, i): 0 for g in range(1, 10) for i in range(1, 33)}
        self.eep.update(_DEFAULTS)
        self.eep[(9, 19)] = node
        self.ram = dict(self.eep)
        self.enabled = False
        self.pos = self.vel = self.tau = 0.0
        self.error_code = 0
        self.inject: str | None = None
        self.mit_frames: list[bytes] = []
        self._upload: bytes | None = None
        self._toggle = 0

    def power_cycle(self) -> None:
        self.ram = dict(self.eep)
        self.enabled = False

    def limits(self) -> mit.MitLimits:
        return mit.MitLimits.from_raw(self.ram[(7, 23)], self.ram[(7, 24)], self.ram[(7, 25)])

    def handle(self, frame: Frame) -> list[Frame]:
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
        if self._take("sdo_timeout"):
            return []
        index, sub = req[1] | req[2] << 8, req[3]
        if self._take("sdo_abort"):
            return [self._reply(self._abort(index, sub, 0x08000000))]
        ccs = req[0] >> 5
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

    def _param(self, index: int, sub: int):
        if 1 <= sub <= 32:
            if RAM_BASE + 1 <= index <= RAM_BASE + 9:
                return self.ram, (index - RAM_BASE, sub)
            if EEP_BASE + 1 <= index <= EEP_BASE + 9:
                return self.eep, (index - EEP_BASE, sub)
        return None

    def _upload_initiate(self, index: int, sub: int) -> bytes:
        mux = bytes([index & 0xFF, index >> 8, sub])
        if index in self.strings and sub == 0:
            payload = self.strings[index].encode("ascii")
            if len(payload) <= 4:
                return bytes([0x43 | (4 - len(payload)) << 2]) + mux + payload.ljust(4, b"\0")
            self._upload, self._toggle = payload, 0
            return b"\x41" + mux + len(payload).to_bytes(4, "little")
        found = self._param(index, sub)
        if found is None:
            return self._abort(index, sub, 0x06020000)
        store, key = found
        return b"\x4b" + mux + store[key].to_bytes(2, "little") + b"\0\0"

    def _upload_segment(self, toggle: int) -> bytes:
        if self._upload is None:
            return self._abort(0, 0, 0x05040001)
        if toggle != self._toggle:
            self._upload = None
            return self._abort(0, 0, 0x05030000)
        chunk, rest = self._upload[:7], self._upload[7:]
        self._upload = rest or None
        self._toggle ^= 1
        return bytes([toggle << 4 | (7 - len(chunk)) << 1 | (not rest)]) + chunk.ljust(7, b"\0")

    def _download(self, req: bytes, index: int, sub: int) -> bytes:
        if req[0] != 0x2B:
            return self._abort(index, sub, 0x06070010)
        found = self._param(index, sub)
        if found is None:
            return self._abort(index, sub, 0x06020000)
        store, key = found
        if not self._take("readback_mismatch"):
            store[key] = req[4] | req[5] << 8
        return b"\x60" + req[1:4] + bytes(4)

    # MIT
    def _mit(self, data: bytes) -> list[Frame]:
        self.mit_frames.append(data)
        lim = self.limits()
        if data == mit.ENTER_MOTOR_MODE:
            self.enabled = True
        elif data == mit.EXIT_MOTOR_MODE:
            self.enabled = False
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

    def __init__(self, drives: list[MockDrive] | None = None):
        self.drives = {d.node: d for d in (drives or [MockDrive()])}
        self.sent: list[Frame] = []
        self.rx_broken = False  # recv raises OSError, like an unplugged adapter
        self.fail_send = False  # send raises OSError
        self.closed = False
        self._rx: queue.Queue[Frame] = queue.Queue()

    def send(self, frame: Frame) -> None:
        if self.closed or self.fail_send:
            raise OSError("mock transport cannot send")
        self.sent.append(frame)
        for drive in self.drives.values():
            for reply in drive.handle(frame):
                self._rx.put(reply)

    def recv(self, timeout: float) -> Frame | None:
        if self.rx_broken:
            raise OSError("mock RX failure")
        try:
            return self._rx.get(timeout=timeout)
        except queue.Empty:
            return None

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
```

- [ ] **Step 5: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過

---

### Task 6: Session（RX thread、分派、SDO 交易）

**Files:**
- Create: `src/dexmart/session.py`, `tests/test_session.py`

**Interfaces:**
- Consumes: `Transport`、`Frame`、`sdo.TX_BASE/RX_BASE`、`SdoTimeoutError`、`SessionClosedError`、`TransportError`
- Produces（`dexmart.session.Session(transport, *, sdo_timeout=1.0, poll=0.05)`）:
  - 屬性 `transport`、`sdo_timeout`、`failure: BaseException | None`、`dropped: int`
  - `subscribe(can_id, handler: Callable[[Frame], None])`（handler 在 RX thread 執行）
  - `sdo_exchange(node, request: bytes) -> bytes`（全 bus 一次一筆）
  - `send(frame)`：closed 或 RX 失效時拒絕
  - `send_best_effort(frame)`：RX 失效後仍會送；closed 時拒絕
  - `close()`：冪等，喚醒等待中的 SDO 呼叫，join RX thread，關閉 transport

- [ ] **Step 1: 寫失敗測試 `tests/test_session.py`**

```python
import threading
import time

import pytest

from dexmart.errors import SdoTimeoutError, SessionClosedError, TransportError
from dexmart.frame import Frame
from dexmart.session import Session
from dexmart.transport.mock import MockDrive, MockTransport

READ_PMAX = bytes.fromhex("40 43 30 17 00 00 00 00")


def wait_until(cond, timeout=1.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.005)


@pytest.fixture
def setup():
    drive = MockDrive(6)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=0.2)
    yield session, transport, drive
    session.close()


def test_sdo_exchange_returns_reply(setup):
    session, _, _ = setup
    assert session.sdo_exchange(6, READ_PMAX)[:4] == bytes.fromhex("4B 43 30 17")


def test_sdo_timeout(setup):
    session, _, drive = setup
    drive.inject = "sdo_timeout"
    start = time.monotonic()
    with pytest.raises(SdoTimeoutError):
        session.sdo_exchange(6, READ_PMAX)
    assert time.monotonic() - start < 0.5


def test_unrequested_sdo_reply_is_dropped_not_used_later(setup):
    session, transport, _ = setup
    transport.inject_rx(Frame(0x586, bytes.fromhex("4B 43 30 17 63 00 00 00")))  # stale value 99
    wait_until(lambda: session.dropped == 1)
    assert session.sdo_exchange(6, READ_PMAX)[4] == 0  # real RAM value


def test_feedback_goes_to_subscriber(setup):
    session, transport, _ = setup
    got = []
    session.subscribe(0x16, got.append)
    transport.inject_rx(Frame(0x16, bytes(8)))
    wait_until(lambda: got)


def test_handler_exception_does_not_kill_rx(setup):
    session, transport, _ = setup
    session.subscribe(0x16, lambda frame: 1 / 0)
    transport.inject_rx(Frame(0x16, bytes(8)))
    time.sleep(0.05)
    assert session.sdo_exchange(6, READ_PMAX)[0] == 0x4B


def test_rx_failure_blocks_new_work_but_allows_best_effort(setup):
    session, transport, _ = setup
    transport.rx_broken = True
    wait_until(lambda: session.failure is not None)
    with pytest.raises(TransportError):
        session.sdo_exchange(6, READ_PMAX)
    with pytest.raises(TransportError):
        session.send(Frame(6, bytes(8)))
    session.send_best_effort(Frame(6, bytes.fromhex("FFFFFFFFFFFFFFFD")))
    assert transport.sent[-1].data[-1] == 0xFD


def test_rx_failure_wakes_pending_sdo_call():
    drive = MockDrive(6)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=5.0)
    drive.inject = "sdo_timeout"
    threading.Timer(0.1, lambda: setattr(transport, "rx_broken", True)).start()
    start = time.monotonic()
    with pytest.raises(TransportError):
        session.sdo_exchange(6, READ_PMAX)
    assert time.monotonic() - start < 1.0
    session.close()


def test_close_wakes_pending_sdo_call_and_is_idempotent():
    drive = MockDrive(6)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=5.0)
    drive.inject = "sdo_timeout"
    threading.Timer(0.1, session.close).start()
    with pytest.raises(SessionClosedError):
        session.sdo_exchange(6, READ_PMAX)
    session.close()
    assert transport.closed
    with pytest.raises(SessionClosedError):
        session.send_best_effort(Frame(6, bytes(8)))


def test_send_failure_becomes_transport_error(setup):
    session, transport, _ = setup
    transport.fail_send = True
    with pytest.raises(TransportError, match="send failed"):
        session.send(Frame(6, bytes(8)))
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_session.py`
Expected: FAIL，`ModuleNotFoundError: No module named 'dexmart.session'`

- [ ] **Step 3: 實作 `src/dexmart/session.py`**

```python
"""Owns the transport and the only RX thread; routes SDO replies and MIT feedback by CAN id."""

import logging
import queue
import threading
from collections.abc import Callable

from .errors import SdoTimeoutError, SessionClosedError, TransportError
from .frame import Frame
from .sdo import RX_BASE, TX_BASE

log = logging.getLogger(__name__)
_RX_FAILED = object()
_CLOSED = object()


class Session:
    """One CAN link. At most one SDO transaction runs on the bus at a time."""

    def __init__(self, transport, *, sdo_timeout: float = 1.0, poll: float = 0.05):
        self.transport = transport
        self.sdo_timeout = sdo_timeout
        self.failure: BaseException | None = None
        self.dropped = 0
        self._poll = poll
        self._sdo_lock = threading.Lock()
        self._sdo_replies: queue.Queue = queue.Queue()
        self._sdo_expect: int | None = None
        self._handlers: dict[int, Callable[[Frame], None]] = {}
        self._close_lock = threading.Lock()
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._rx_loop, name="dexmart-rx", daemon=True)
        self._thread.start()

    def subscribe(self, can_id: int, handler: Callable[[Frame], None]) -> None:
        """Call `handler(frame)` on the RX thread for every frame with `can_id`."""
        self._handlers[can_id] = handler

    def _rx_loop(self) -> None:
        while not self._closed.is_set():
            try:
                frame = self.transport.recv(self._poll)
            except Exception as exc:  # any receive failure ends the session
                if not self._closed.is_set():
                    self.failure = exc
                    log.error("CAN receive failed: %s", exc)
                    self._sdo_replies.put(_RX_FAILED)
                return
            if frame is None:
                continue
            if frame.can_id == self._sdo_expect:
                self._sdo_replies.put(frame.data)
            elif (handler := self._handlers.get(frame.can_id)) is not None:
                try:
                    handler(frame)
                except Exception:
                    log.exception("handler for CAN id 0x%X failed", frame.can_id)
            else:
                self.dropped += 1

    def _check_open(self) -> None:
        if self._closed.is_set():
            raise SessionClosedError("session is closed")
        if self.failure is not None:
            raise TransportError(f"CAN receive failed: {self.failure}")

    def _send(self, frame: Frame) -> None:
        try:
            self.transport.send(frame)
        except OSError as exc:
            raise TransportError(f"CAN send failed: {exc}") from exc

    def send(self, frame: Frame) -> None:
        self._check_open()
        self._send(frame)

    def send_best_effort(self, frame: Frame) -> None:
        """Send even after an RX failure (used for disable). Refused once closed."""
        if self._closed.is_set():
            raise SessionClosedError("session is closed")
        self._send(frame)

    def sdo_exchange(self, node: int, request: bytes) -> bytes:
        with self._sdo_lock:
            self._check_open()
            while not self._sdo_replies.empty():  # drop replies that arrived after an earlier timeout
                self._sdo_replies.get_nowait()
            self._check_open()  # the drain may have discarded an RX-failure or close sentinel
            self._sdo_expect = RX_BASE + node
            try:
                self._send(Frame(TX_BASE + node, request))
                try:
                    reply = self._sdo_replies.get(timeout=self.sdo_timeout)
                except queue.Empty:
                    raise SdoTimeoutError(f"node {node}: no SDO reply in {self.sdo_timeout}s") from None
            finally:
                self._sdo_expect = None
        if reply is _RX_FAILED:
            raise TransportError(f"CAN receive failed: {self.failure}")
        if reply is _CLOSED:
            raise SessionClosedError("session closed while waiting for an SDO reply")
        return reply

    def close(self) -> None:
        with self._close_lock:
            if self._closed.is_set():
                return
            self._closed.set()
        self._sdo_replies.put(_CLOSED)
        self._thread.join(timeout=1.0)
        self.transport.close()
```

- [ ] **Step 4: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過

---

### Task 7: Motor（身分、參數、MIT、安全規則）

**Files:**
- Create: `src/dexmart/motor.py`, `tests/conftest.py`, `tests/test_motor.py`

**Interfaces:**
- Consumes: `Session`（`sdo_exchange`、`send`、`send_best_effort`、`subscribe`）、`SdoClient`、`mit.*`、`ParamId`、`ParamSpec`、`ModelSpec`、errors
- Produces（`dexmart.motor`）:
  - `Identity(device_name, hardware_version, firmware_version)`
  - `MotorState(pos, vel, tau, error_code, error_name, mos_temp_raw, motor_temp_raw, received_at, seq)`，property `age`
  - `Motor(session, node, model, params)`，屬性 `node, model, enable_attempted: bool`；property `identity`、`limits`、`state`；方法 `read_raw(pid, target="ram") -> int`、`read_param(pid, target="ram")`、`write_param(pid, value, target="ram", *, confirm=False) -> int`、`prepare() -> MitLimits`、`enable()`、`disable()`、`set_zero(*, confirm=False)`、`send_mit(pos, vel, kp, kd, tau)`、`wait_state(timeout, after_seq=0) -> MotorState`、`fresh_state(max_age) -> MotorState`
- 測試 fixture（`tests/conftest.py`）：`FW`、`verified_model`、`rig -> (controller, motor, drive)`。`rig` 需要 Task 8 的 `Controller`，所以本 task 的測試直接用 Session 組 Motor（fixture `bench`），Task 8 再加 `rig`。

- [ ] **Step 1: 寫 `tests/conftest.py`**

```python
import pytest

from dexmart.models import ModelSpec, load_params
from dexmart.motor import Motor
from dexmart.session import Session
from dexmart.transport.mock import MockDrive, MockTransport

FW = "OMS2MD1V100b 2026070210T11"


@pytest.fixture
def verified_model():
    """A model whose firmware list matches the mock drive, peak torque 10 Nm."""
    return ModelSpec(name="TEST106", peak_torque_nm=10.0, verified_firmware=(FW,))


@pytest.fixture
def bench(verified_model):
    """(motor, drive, transport, session) on an in-process mock bus."""
    drive = MockDrive(6, firmware_version=FW)
    transport = MockTransport([drive])
    session = Session(transport, sdo_timeout=0.2)
    motor = Motor(session, 6, verified_model, load_params())
    yield motor, drive, transport, session
    session.close()
```

- [ ] **Step 2: 寫失敗測試 `tests/test_motor.py`**

```python
import math
import time

import pytest

from dexmart import mit
from dexmart.errors import (
    ConfigError,
    MotorFaultError,
    ReadbackMismatchError,
    SafetyError,
    SdoTimeoutError,
    StaleStateError,
)
from dexmart.frame import Frame
from dexmart.models import get_model, load_params
from dexmart.motor import Motor


def test_identity(bench):
    motor, *_ = bench
    ident = motor.identity
    assert (ident.device_name, ident.hardware_version) == ("01-OMS2C-N015RE", "02")
    assert ident.firmware_version.startswith("OMS2MD1V100b")


def test_invalid_motor_id(bench):
    _, _, _, session = bench
    for node in (0x00, 0x10, 0x20, 0x70):
        with pytest.raises(ConfigError, match="motor_id"):
            Motor(session, node, get_model("PJI106"), load_params())


def test_unverified_firmware_is_read_only(bench):
    _, drive, _, session = bench
    motor = Motor(session, 6, get_model("PJI106"), load_params())  # empty verified_firmware
    assert motor.read_param("07-23") == 12.5
    with pytest.raises(SafetyError, match="verified_firmware"):
        motor.prepare()
    with pytest.raises(SafetyError, match="verified_firmware"):
        motor.write_param("07-23", 3.3)
    assert drive.ram[(7, 23)] == 0


def test_device_name_mismatch_is_refused(bench, verified_model):
    _, _, _, session = bench
    from dataclasses import replace

    model = replace(verified_model, device_names=("01-OMS1C-N010RE",))
    with pytest.raises(SafetyError, match="device"):
        Motor(session, 6, model, load_params()).prepare()


def test_read_param_and_raw(bench):
    motor, drive, *_ = bench
    drive.ram[(7, 25)] = 50
    assert motor.read_param("07-25") == pytest.approx(5.0)
    assert motor.read_param("01-11") == 6
    assert motor.read_raw("02-01") == 0  # undocumented ids: raw only
    with pytest.raises(ConfigError, match="params.json"):
        motor.read_param("02-01")


def test_write_ram_then_eep(bench):
    motor, drive, *_ = bench
    assert motor.write_param("07-23", 3.3) == 33
    assert (drive.ram[(7, 23)], drive.eep[(7, 23)]) == (33, 0)
    with pytest.raises(SafetyError, match="confirm"):
        motor.write_param("07-23", 3.3, "eep")
    motor.write_param("07-23", 3.3, "eep", confirm=True)
    assert drive.eep[(7, 23)] == 33


@pytest.mark.parametrize(
    "pid, value, error, match",
    [
        ("09-19", 7, SafetyError, "not writable"),
        ("07-23", 3.33, ConfigError, "multiple"),
        ("07-23", math.nan, ConfigError, "finite"),
        ("01-11", 3, ConfigError, "not in"),
        ("10-01", 1, ConfigError, "no CAN mapping"),
    ],
)
def test_write_rejections_send_nothing(bench, pid, value, error, match):
    motor, _, transport, _ = bench
    before = len(transport.sent)
    with pytest.raises(error, match=match):
        motor.write_param(pid, value)
    assert len(transport.sent) == before


def test_reserved_bits_are_protected(bench):
    motor, drive, *_ = bench
    drive.ram[(5, 30)] = 0b101  # bit2 reserved but set on the drive
    with pytest.raises(SafetyError, match="only bits"):
        motor.write_param("05-30", 0)
    motor.write_param("05-30", 0b100)
    assert drive.ram[(5, 30)] == 0b100


def test_readback_mismatch(bench):
    motor, drive, *_ = bench
    motor.identity  # cache identity first so the injection hits the write
    drive.inject = "readback_mismatch"
    with pytest.raises(ReadbackMismatchError):
        motor.write_param("07-23", 3.3)


def test_write_timeout_blocks_further_writes(bench):
    motor, drive, *_ = bench
    motor.identity
    drive.inject = "sdo_timeout"
    with pytest.raises(SdoTimeoutError, match="result unknown"):
        motor.write_param("07-23", 3.3)
    with pytest.raises(SafetyError, match="result unknown"):
        motor.write_param("07-24", 1.0)
    assert motor.read_param("07-23") == 12.5  # reads still allowed; the mock dropped the write


def test_prepare_reads_mode_and_ranges(bench):
    motor, drive, *_ = bench
    drive.ram[(7, 23)] = 33
    limits = motor.prepare()
    assert (limits.p_max, limits.v_max, limits.t_max) == (3.3, 65.0, 18.0)
    drive.ram[(1, 11)] = 2
    with pytest.raises(SafetyError, match="01-11"):
        motor.prepare()


def test_control_requires_prepare_and_write_resets_it(bench):
    motor, *_ = bench
    for call in (motor.enable, lambda: motor.send_mit(0, 0, 0, 0, 0), lambda: motor.set_zero(confirm=True)):
        with pytest.raises(SafetyError, match="prepare"):
            call()
    motor.prepare()
    motor.write_param("07-25", 5.0)
    with pytest.raises(SafetyError, match="prepare"):
        motor.send_mit(0, 0, 0, 0, 0)


def test_tau_limits_send_nothing(bench):
    motor, drive, *_ = bench
    motor.prepare()
    with pytest.raises(SafetyError, match="peak torque"):
        motor.send_mit(0, 0, 0, 0, 11.0)  # inside ±18 encoding range, above 10 Nm peak
    with pytest.raises(SafetyError, match="peak torque"):
        motor.send_mit(0, 0, 0, 0, -11.0)
    for bad in (math.nan, math.inf):
        with pytest.raises(ConfigError, match="tau"):
            motor.send_mit(0, 0, 0, 0, bad)
    with pytest.raises(ConfigError, match="pos"):
        motor.send_mit(13.0, 0, 0, 0, 0)
    assert drive.mit_frames == []
    assert not motor.enable_attempted


def test_enable_mit_feedback(bench):
    motor, drive, *_ = bench
    motor.prepare()
    motor.enable()
    assert drive.enabled and motor.enable_attempted
    seq = motor.wait_state(1.0).seq
    motor.send_mit(pos=1.0, vel=0.0, kp=20.0, kd=1.0, tau=0.5)
    state = motor.wait_state(1.0, after_seq=seq)
    assert abs(state.pos - 1.0) <= 25 / 65535
    assert abs(state.tau - 0.5) <= 36 / 4095
    assert state.age < 1.0
    assert motor.fresh_state(1.0) is state
    motor.disable()
    assert not drive.enabled


def test_set_zero_needs_confirm(bench):
    motor, drive, *_ = bench
    motor.prepare()
    with pytest.raises(SafetyError, match="confirm"):
        motor.set_zero()
    motor.set_zero(confirm=True)
    assert drive.mit_frames[-1] == mit.SET_ZERO


def test_fault_and_stale(bench):
    motor, drive, *_ = bench
    motor.prepare()
    drive.error_code = 0xA
    motor.send_mit(0, 0, 0, 0, 0)
    motor.wait_state(1.0)
    with pytest.raises(MotorFaultError, match="overcurrent"):
        motor.fresh_state(1.0)
    time.sleep(0.06)
    with pytest.raises(StaleStateError):
        motor.fresh_state(0.05)


def test_wait_state_timeout(bench):
    motor, drive, *_ = bench
    motor.prepare()
    drive.inject = "no_feedback"
    motor.send_mit(0, 0, 0, 0, 0)
    with pytest.raises(StaleStateError):
        motor.wait_state(0.1)


def test_feedback_ignored_before_prepare_and_after_write(bench):
    motor, _, transport, _ = bench
    frame = Frame(0x16, mit.encode_feedback(6, 0, 1.0, 0, 0, 30, 31, mit.MitLimits()))
    transport.inject_rx(frame)
    time.sleep(0.1)
    assert motor.state is None
    motor.prepare()
    motor.write_param("07-23", 3.3)  # ranges changed; decoding must stop until prepare()
    transport.inject_rx(frame)
    time.sleep(0.1)
    assert motor.state is None


def test_disable_works_after_rx_failure(bench):
    motor, drive, transport, session = bench
    transport.rx_broken = True
    deadline = time.monotonic() + 1
    while session.failure is None and time.monotonic() < deadline:
        time.sleep(0.005)
    motor.disable()
    assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE
```

- [ ] **Step 3: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_motor.py`
Expected: FAIL，`ModuleNotFoundError: No module named 'dexmart.motor'`

- [ ] **Step 4: 實作 `src/dexmart/motor.py`**

```python
"""One drive on the bus: identity, parameters, MIT control. All SDK safety rules live here."""

import threading
import time
from dataclasses import dataclass

from . import mit
from .errors import (
    ConfigError,
    MotorFaultError,
    ReadbackMismatchError,
    SafetyError,
    SdoTimeoutError,
    StaleStateError,
)
from .frame import Frame
from .models import ModelSpec
from .params import ParamId, ParamSpec
from .sdo import SdoClient

LIMIT_PARAMS = ("07-23", "07-24", "07-25")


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


class Motor:
    """Create through Controller.add_motor(). Each call sends at most one control frame; nothing repeats."""

    def __init__(self, session, node: int, model: ModelSpec, params: dict[str, ParamSpec]):
        if node not in mit.VALID_MOTOR_IDS:
            raise ConfigError(
                f"node 0x{node:02X} is not a valid MIT motor_id (0x01-0x0F, 0x21-0x2F, 0x41-0x4F, 0x61-0x6F)"
            )
        self.node = node
        self.model = model
        self.enable_attempted = False
        self._session = session
        self._params = params
        self._sdo = SdoClient(session.sdo_exchange, node)
        self._identity: Identity | None = None
        self._limits: mit.MitLimits | None = None
        self._write_blocked = False
        self._state: MotorState | None = None
        self._seq = 0
        self._cond = threading.Condition()
        session.subscribe(mit.feedback_id(node), self._on_feedback)

    # identity
    @property
    def identity(self) -> Identity:
        if self._identity is None:
            self._identity = Identity(*(self._sdo.read_string(index, 0) for index in (0x1008, 0x1009, 0x100A)))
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
    def _spec(self, pid: str) -> ParamSpec:
        ParamId.parse(pid)
        spec = self._params.get(pid)
        if spec is None:
            raise ConfigError(f"{pid} is not in params.json; use read_raw()")
        return spec

    def read_raw(self, pid: str, target: str = "ram") -> int:
        return self._sdo.read_u16(*ParamId.parse(pid).address(target))

    def read_param(self, pid: str, target: str = "ram") -> float | int:
        spec = self._spec(pid)
        return spec.to_value(self.read_raw(pid, target))

    def write_param(self, pid: str, value: float, target: str = "ram", *, confirm: bool = False) -> int:
        """Write one whitelisted parameter, then read it back. Returns the raw value written."""
        spec = self._spec(pid)
        index, sub = ParamId.parse(pid).address(target)
        if not spec.writable:
            raise SafetyError(f"{pid} ({spec.name}) is not writable")
        if target == "eep" and not confirm:
            raise SafetyError("EEPROM write needs confirm=True")
        if self._write_blocked:
            raise SafetyError(
                f"node {self.node}: an earlier write timed out (result unknown); "
                "create a new Controller and re-read before writing"
            )
        raw = spec.to_raw(value)
        self._require_verified()
        if spec.writable_mask != 0xFFFF:
            current = self._sdo.read_u16(index, sub)
            if (raw ^ current) & ~spec.writable_mask & 0xFFFF:
                raise SafetyError(
                    f"{pid}: only bits 0x{spec.writable_mask:04X} may change (current 0x{current:04X})"
                )
        with self._cond:
            self._limits = None  # a write may change the MIT ranges or the mode: prepare() again
        try:
            self._sdo.write_u16(index, sub, raw)
        except SdoTimeoutError as exc:
            self._write_blocked = True
            raise SdoTimeoutError(
                f"node {self.node}: write {pid}={raw} to {target} timed out, result unknown; "
                "do not retry. Reconnect and re-read."
            ) from exc
        back = self._sdo.read_u16(index, sub)
        if back != raw:
            raise ReadbackMismatchError(f"node {self.node} {pid} {target}: wrote {raw}, read back {back}")
        return raw

    # MIT control
    @property
    def limits(self) -> mit.MitLimits | None:
        return self._limits

    def prepare(self) -> mit.MitLimits:
        """Check identity and RAM control mode, then read the MIT ranges used for encoding."""
        self._require_verified()
        mode = self.read_raw("01-11")
        if mode != mit.MIT_CONTROL_MODE:
            raise SafetyError(f"node {self.node}: RAM 01-11 = {mode}; MIT control needs {mit.MIT_CONTROL_MODE}")
        limits = mit.MitLimits.from_raw(*(self.read_raw(pid) for pid in LIMIT_PARAMS))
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
        """Send Enter Motor Mode once. Acceptance by the drive is not confirmed."""
        self._require_prepared()
        self.enable_attempted = True  # set before sending: the outcome may be unknown
        self._session.send(Frame(self.node, mit.ENTER_MOTOR_MODE))

    def disable(self) -> None:
        """Send Exit Motor Mode once, even after an RX failure. Not a hardware stop; not acknowledged."""
        self._session.send_best_effort(Frame(self.node, mit.EXIT_MOTOR_MODE))

    def set_zero(self, *, confirm: bool = False) -> None:
        if not confirm:
            raise SafetyError("set_zero needs confirm=True")
        self._require_prepared()
        self._session.send(Frame(self.node, mit.SET_ZERO))

    def send_mit(self, pos: float, vel: float, kp: float, kd: float, tau: float) -> None:
        """Send one MIT frame. No repeat: the caller's loop sets the rate."""
        limits = self._require_prepared()
        data = mit.encode_command(pos, vel, kp, kd, tau, limits)  # rejects NaN, Inf, out of range
        if abs(tau) > self.model.peak_torque_nm:
            raise SafetyError(f"tau={tau} exceeds {self.model.name} peak torque {self.model.peak_torque_nm} Nm")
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
```

- [ ] **Step 5: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過

---

### Task 8: Controller 與公開 API

**Files:**
- Create: `src/dexmart/controller.py`, `tests/test_controller.py`
- Modify: `src/dexmart/__init__.py`, `tests/conftest.py`（加 `rig` fixture）

**Interfaces:**
- Consumes: `Session`、`Motor`、`get_model`、`load_params`、`MockTransport`、`SocketCanTransport`（Task 9；以延遲 import 引用）
- Produces:
  - `dexmart.Controller(transport, *, sdo_timeout=1.0)`；`Controller.socketcan(channel="can0", **kw)`；`Controller.mock(*drives, **kw)`；property `transport`、`session`、`motors -> dict[int, Motor]`；`add_motor(node, model: str | ModelSpec) -> Motor`；`close()`；context manager
  - `dexmart` 匯出：`Controller, Motor, MotorState, Identity, MitLimits, ModelSpec, MockDrive, errors`

- [ ] **Step 1: 在 `tests/conftest.py` 末尾加 `rig` fixture**

```python
@pytest.fixture
def rig(verified_model):
    """(controller, motor, drive) through the public Controller API."""
    from dexmart import Controller

    drive = MockDrive(6, firmware_version=FW)
    controller = Controller.mock(drive, sdo_timeout=0.2)
    motor = controller.add_motor(6, verified_model)
    yield controller, motor, drive
    controller.close()
```

- [ ] **Step 2: 寫失敗測試 `tests/test_controller.py`**

```python
import pytest

from dexmart import Controller, MockDrive, mit
from dexmart.errors import ConfigError, SessionClosedError


def test_public_api_round_trip(rig):
    controller, motor, drive = rig
    assert controller.motors == {6: motor}
    motor.prepare()
    motor.enable()
    motor.send_mit(pos=0.5, vel=0.0, kp=10.0, kd=1.0, tau=0.0)
    assert abs(motor.wait_state(1.0).pos - 0.5) < 0.001


def test_close_disables_motors_that_were_enabled(rig):
    controller, motor, drive = rig
    motor.prepare()
    motor.enable()
    controller.close()
    assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE
    assert controller.transport.closed


def test_close_sends_nothing_for_motors_never_enabled(rig):
    controller, motor, drive = rig
    motor.read_param("07-23")
    controller.close()
    assert drive.mit_frames == []


def test_close_survives_send_failure_and_is_idempotent(rig):
    controller, motor, _ = rig
    motor.prepare()
    motor.enable()
    controller.transport.fail_send = True
    controller.close()
    controller.close()
    assert controller.transport.closed
    with pytest.raises(SessionClosedError):
        controller.add_motor(7, "PJI78")


def test_user_exception_is_not_masked():
    drive = MockDrive(6)
    with pytest.raises(RuntimeError, match="user"):
        with Controller.mock(drive, sdo_timeout=0.2) as controller:
            controller.transport.fail_send = True
            controller.add_motor(6, "PJI106").enable_attempted = True
            raise RuntimeError("user")
    assert controller.transport.closed


def test_add_motor_errors():
    with Controller.mock() as controller:
        controller.add_motor(6, "PJI106")
        with pytest.raises(ConfigError, match="already"):
            controller.add_motor(6, "PJI106")
        with pytest.raises(ConfigError, match="unknown model"):
            controller.add_motor(7, "PJI999")
        with pytest.raises(ConfigError, match="motor_id"):
            controller.add_motor(0x10, "PJI106")


def test_two_motors_share_one_bus():
    with Controller.mock(MockDrive(6), MockDrive(7), sdo_timeout=0.2) as controller:
        a = controller.add_motor(6, "PJI106")
        b = controller.add_motor(7, "PJI78")
        assert a.read_raw("09-19", "eep") == 6
        assert b.read_raw("09-19", "eep") == 7
```

- [ ] **Step 3: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_controller.py`
Expected: FAIL，`ImportError: cannot import name 'Controller' from 'dexmart'`

- [ ] **Step 4: 實作 `src/dexmart/controller.py`**

```python
"""Entry point: one Session (transport + RX thread) and the motors on it."""

import logging

from .errors import ConfigError, DexmartError, SessionClosedError
from .models import ModelSpec, get_model, load_params
from .motor import Motor
from .session import Session

log = logging.getLogger(__name__)


class Controller:
    """Use as a context manager. close() sends one disable to every motor that was sent enable or MIT."""

    def __init__(self, transport, *, sdo_timeout: float = 1.0):
        self._session = Session(transport, sdo_timeout=sdo_timeout)
        self._params = load_params()
        self._motors: dict[int, Motor] = {}
        self._closed = False

    @classmethod
    def socketcan(cls, channel: str = "can0", **kwargs) -> "Controller":
        """Open a SocketCAN interface that is already up. The SDK never changes the bitrate."""
        from .transport.socketcan import SocketCanTransport

        return cls(SocketCanTransport(channel), **kwargs)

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

    def add_motor(self, node: int, model: str | ModelSpec) -> Motor:
        if self._closed:
            raise SessionClosedError("controller is closed")
        if node in self._motors:
            raise ConfigError(f"node {node} already added")
        spec = model if isinstance(model, ModelSpec) else get_model(model)
        motor = Motor(self._session, node, spec, self._params)
        self._motors[node] = motor
        return motor

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            for motor in self._motors.values():
                if motor.enable_attempted:
                    try:
                        motor.disable()
                    except DexmartError as exc:
                        log.warning("disable of node %d failed during close: %s", motor.node, exc)
        finally:
            self._session.close()

    def __enter__(self) -> "Controller":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
```

- [ ] **Step 5: 更新 `src/dexmart/__init__.py`**

```python
"""Dexmart motor SDK: OMX MIT control and CANopen SDO parameters."""

from . import errors, mit
from .controller import Controller
from .mit import MitLimits
from .models import ModelSpec
from .motor import Identity, Motor, MotorState
from .transport.mock import MockDrive

__version__ = "0.1.0"
__all__ = ["Controller", "Identity", "MitLimits", "MockDrive", "ModelSpec", "Motor", "MotorState", "errors", "mit"]
```

- [ ] **Step 6: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過

---

### Task 9: SocketCAN transport 與 vcan 測試

**Files:**
- Create: `src/dexmart/transport/socketcan.py`, `tests/test_vcan.py`, `scripts/check-vcan.sh`

**Interfaces:**
- Consumes: `Frame`、`Transport` Protocol、`MockDrive`、`serve`、`Controller`
- Produces: `dexmart.transport.socketcan.SocketCanTransport(channel="can0")`，實作 `send/recv/close`；擴充幀、RTR、error frame 一律忽略（`recv` 回傳 `None`）

- [ ] **Step 1: 寫測試 `tests/test_vcan.py`（無 `DEXMART_TEST_VCAN` 時 skip）**

```python
import os
import threading
import time

import pytest

from dexmart import Controller, mit
from dexmart.transport.mock import MockDrive, serve

CHANNEL = os.environ.get("DEXMART_TEST_VCAN")
pytestmark = pytest.mark.skipif(not CHANNEL, reason="run scripts/check-vcan.sh (sets DEXMART_TEST_VCAN)")


def test_identity_prepare_mit_and_close_over_vcan(verified_model):
    from dexmart.transport.socketcan import SocketCanTransport

    drive = MockDrive(6, firmware_version=verified_model.verified_firmware[0])
    server = SocketCanTransport(CHANNEL)
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(drive, server, stop), daemon=True)
    thread.start()
    try:
        with Controller.socketcan(CHANNEL, sdo_timeout=0.5) as controller:
            motor = controller.add_motor(6, verified_model)
            assert motor.identity.device_name == "01-OMS2C-N015RE"
            motor.prepare()
            motor.enable()
            motor.send_mit(0.5, 0.0, 10.0, 1.0, 0.0)
            assert abs(motor.wait_state(1.0).pos - 0.5) < 0.001
        deadline = time.monotonic() + 1.0
        while drive.enabled and time.monotonic() < deadline:
            time.sleep(0.01)
        assert drive.mit_frames[-1] == mit.EXIT_MOTOR_MODE and not drive.enabled
    finally:
        stop.set()
        thread.join(1.0)
        server.close()
```

- [ ] **Step 2: 執行，確認在一般環境 skip**

Run: `bash scripts/check.sh tests/test_vcan.py`
Expected: `1 skipped`

- [ ] **Step 3: 實作 `src/dexmart/transport/socketcan.py`**

```python
"""Linux SocketCAN transport using only the standard library (socket.AF_CAN)."""

import socket
import struct

from ..frame import Frame

_FORMAT = "=IB3x8s"  # struct can_frame
_SIZE = struct.calcsize(_FORMAT)
_IGNORED = socket.CAN_EFF_FLAG | socket.CAN_RTR_FLAG | socket.CAN_ERR_FLAG


class SocketCanTransport:
    """Raw CAN socket bound to `channel`. The interface must already be up; bitrate is never changed."""

    def __init__(self, channel: str = "can0"):
        self._sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
        try:
            self._sock.bind((channel,))
        except OSError:
            self._sock.close()
            raise

    def send(self, frame: Frame) -> None:
        self._sock.send(struct.pack(_FORMAT, frame.can_id, len(frame.data), frame.data))

    def recv(self, timeout: float) -> Frame | None:
        self._sock.settimeout(timeout)
        try:
            raw = self._sock.recv(_SIZE)
        except TimeoutError:
            return None
        can_id, dlc, data = struct.unpack(_FORMAT, raw)
        if can_id & _IGNORED or dlc > 8:
            return None  # this SDK uses classic 11-bit data frames only
        return Frame(can_id, data[:dlc])

    def close(self) -> None:
        self._sock.close()
```

- [ ] **Step 4: 寫 `scripts/check-vcan.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
# New user + network namespace: vcan0 exists only inside it. Host CAN interfaces are untouched.
exec unshare -Urn sh -c '
    set -eu
    ip link add vcan0 type vcan
    ip link set vcan0 up
    env -u PYTHONPATH DEXMART_TEST_VCAN=vcan0 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
        .venv/bin/python -m pytest -q tests/test_vcan.py
'
```
Run: `chmod +x scripts/check-vcan.sh`

- [ ] **Step 5: 執行 vcan 測試**

Run: `bash scripts/check-vcan.sh`
Expected: `1 passed`。若主機禁止 `unshare` 或沒有 vcan 模組，會出現 `unshare: ... Operation not permitted` 或 `RTNETLINK answers: Operation not supported`：把 vcan 標成**未執行**並記錄錯誤訊息，不可算通過，也不可改用 host 的實體介面。

- [ ] **Step 6: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過，vcan 測試 1 skipped

---

### Task 10: 文件（README、CLAUDE.md、實機驗收清單）

**Files:**
- Create: `README.md`, `docs/ACCEPTANCE.md`
- Modify: `CLAUDE.md`（全部重寫）

**Interfaces:**
- Consumes: Task 1–9 的公開 API 與指令
- Produces: 使用說明、給未來 Claude 的專案指引、實機驗收步驟

- [ ] **Step 1: 寫 `README.md`（繁體中文）**

```markdown
# dexmart：Dexmart 馬達 SDK

純 Python（只用標準函式庫）的 Dexmart 關節模組 SDK：OMX MIT 控制與 CANopen SDO 參數讀寫。支援 PJI57（CAN 版）、PJI78、PJI106。

## 快速開始（模擬，不需硬體）

    from dexmart import Controller, ModelSpec

    model = ModelSpec(name="SIM", peak_torque_nm=10.0, verified_firmware=("OMS2MD1V100b 2026070210T11",))
    with Controller.mock() as bus:
        m = bus.add_motor(6, model)
        print(m.identity)
        m.prepare()
        m.enable()
        m.send_mit(pos=0.5, vel=0.0, kp=10.0, kd=1.0, tau=0.0)
        print(m.wait_state(1.0))

## 接真實 CAN

介面要先由操作員設定好；SDK 不改 bitrate：

    sudo ip link set can0 type can bitrate 1000000
    sudo ip link set can0 up

    with Controller.socketcan("can0") as bus:
        m = bus.add_motor(6, "PJI106")
        print(m.identity, m.read_param("07-23"))

型號的 `verified_firmware` 尚未填入時只能讀取。在 `src/dexmart/data/models.json` 填入實機讀到的精確韌體字串後，才允許寫入與控制。實機步驟見 `docs/ACCEPTANCE.md`。

## 安全規則

| 動作 | 規則 |
|---|---|
| 讀參數、讀身分、聽回饋、disable | 直接允許 |
| enable、send_mit、set_zero | 先 `prepare()`：確認韌體、RAM 01-11 = 6，並讀 07-23～25 範圍 |
| 寫 RAM | 只限 params.json 白名單，寫後讀回核對 |
| 寫 EEP、set_zero | 需要 `confirm=True` |
| SDO 寫入逾時 | 結果未知，之後封鎖寫入，需建立新的 Controller 並重新讀取 |
| tau | 超過型號峰值轉矩直接拒絕 |

- 每次呼叫只送一個封包，SDK 不在背景重送；控制迴圈由呼叫端負責。
- `disable()` 不是硬體急停，也沒有確認回覆。
- `stale` 只代表主機沒有新回饋，不代表馬達已停。

## 擴充

- 新型號：在 `data/models.json` 加一筆。
- 新參數：在 `data/params.json` 加一筆（只限 01～09 組）。
- 新傳輸：實作 `dexmart.transport.Transport`（`send`、`recv`、`close`）。
- 新協定（PDO、CiA 402）：新增與 `mit.py`、`sdo.py` 同層的純編解碼模組，再由 Motor 使用。

## 測試

    bash scripts/check.sh          # ruff + pytest（mock）
    bash scripts/check-vcan.sh     # 真實 SocketCAN 路徑，在獨立 namespace 的 vcan0 上執行

mock 與 vcan 通過不代表實機驗證。
```

- [ ] **Step 2: 寫 `docs/ACCEPTANCE.md`（繁體中文）**

```markdown
# 實機驗收清單

依操作員政策（`中研院機器狗/docs/PROJECT_MEMORY.md`，2026-09-30）分成兩部分。A 部分只讀，Claude 可以執行；B 部分會讓馬達運轉或出力，只能由操作員在自己的終端機執行。每一步記錄日期、node、輸出，結果存到 `docs/evidence/`。

## A. 唯讀（Claude 可執行）

1. 確認 `can0` 已 up，bitrate 1 Mbps：`ip -details -statistics link show can0`。
2. 讀身分：`Controller.socketcan("can0")` 加 `add_motor(node, model)` 後呼叫 `motor.identity`。記下 1008h、1009h、100Ah 的精確字串。
3. 讀 RAM 與 EEP：01-11、01-29、01-30、01-31、03-05、05-30、07-23、07-24、07-25、09-19。
4. 以 `candump can0` 監聽，確認 SDO 回覆格式與 `tests/test_sdo.py` 的實機向量一致。
5. 由使用者決定是否把讀到的 device name 與 firmware 填入 `models.json`。PJI57 CAN 版目前為 UNKNOWN。

## B. 只由操作員執行

先確認馬達沒有承載負荷、周圍淨空，並準備硬體斷電手段。

1. `prepare()`，確認回傳的範圍與 A.3 讀到的值一致。
2. `enable()`，用 candump 記錄驅動器是否有回覆（文件未定義；mock 會回覆）。
3. `send_mit(pos=目前位置, vel=0, kp=小, kd=小, tau=0)` 一次，確認回饋的 pos、vel、tau、錯誤碼。
4. 驗證失能狀態下送 MIT 幀時，驅動器是否回覆、是否動作（文件未定義）。
5. `disable()`，確認回饋或 candump 顯示已退出。
6. 驗證 Kp、Kd 範圍是否固定為 0～500、0～5（MIT v7 §2.1 只列預設值）。
7. 驗證通訊逾時保護（錯誤碼 0xD）的觸發時間。SDK 不在背景重送，控制迴圈停止時會觸發。
8. 寫 RAM 參數（例如 07-23），再讀回；斷電重開後確認 RAM 回到 EEP 值。
9. `set_zero(confirm=True)` 與 EEP 寫入，只在確定需要時執行。

## 已知文件疑點

- MIT v7 §2.4 範例 2 的 Data 行與它自己的 uint 不符；SDK 以 uint 打包結果為準。
- CANopen v8 §4.5 範例的 segmented upload 回覆少一個 `00`；實機 capture 證實 size 在 byte 4～7。
- CANopen v8 §4.4 abort 範例的 mux 與請求不符；SDK 解析 abort 時不比對 mux。
```

- [ ] **Step 3: 重寫 `CLAUDE.md`**

```markdown
# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Scope

`mit_sdk/` holds `dexmart`, a pure-Python (stdlib only) SDK for Dexmart joint modules (PJI57 CAN variant, PJI78, PJI106): OMX MIT control and CANopen SDO parameter access. Company motors only; no multi-vendor layer. Separate work line from `中研院機器狗/` and `機器人手臂/`. Design: `docs/superpowers/specs/2026-10-02-dexmart-motor-sdk-design.md`.

This machine may have real CAN motors. Follow the operator policy in `../CLAUDE.md`: Claude runs only read-only checks (`docs/ACCEPTANCE.md` part A). Enable, MIT frames, set zero, and parameter writes on real hardware are operator-only. Mock or vcan success is never real-hardware verification.

## Commands

    bash scripts/check.sh                                  # ruff check + format check + pytest (mock)
    bash scripts/check.sh tests/test_motor.py::test_name   # one test
    bash scripts/check-vcan.sh                             # vcan0 inside a throwaway user/net namespace
    .venv/bin/ruff format src tests                        # format before check.sh

Always run tools through `.venv/bin` with `env -u PYTHONPATH` and `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` (scripts do this): the local ROS environment breaks pytest otherwise. Tests import from `src/` via pytest `pythonpath`; no install needed. If `check-vcan.sh` cannot `unshare`, record vcan as not run.

## Architecture

`Controller → Motor → mit.py / sdo.py → Session → Transport`

- `session.py` owns the transport and the only RX thread. It routes `0x580+node` to the single in-flight SDO call and other ids to subscribed handlers (MIT feedback `0x10+motor_id`). Nothing else calls `recv()`. RX failure wakes pending calls with `TransportError`; afterwards only `send_best_effort` (disable) works.
- `mit.py` and `sdo.py` are pure codecs. `motor.py` holds every safety rule: verified firmware gate, `prepare()` before control, whitelist and read-back on writes, `confirm=True` for EEP and set zero, write timeout blocks further writes, tau capped at model peak torque.
- MIT P/V/T ranges come from drive RAM `07-23/24/25` (raw 0.1 units, 0 = 12.5 / 65 / 18), read in `prepare()`. Any parameter write clears them; feedback is not decoded until `prepare()` runs again.
- Data, not code: `src/dexmart/data/models.json` (datasheet values, `device_names`, `verified_firmware`; empty firmware list = read-only) and `params.json` (documented parameters, writable whitelist, `writable_mask`).
- Parameter addresses: EEP `0x3000+group`, RAM `0x303C+group`, sub-index = item (groups 01–09 only). `0x300A` is a maintenance command and is unreachable by design.
- `transport/mock.py` (`MockDrive`, `MockTransport`, `serve`) speaks the same frames as a drive, with one-shot fault injection via `drive.inject`.

## Sources

Protocol facts come from `tech file/parsed/*.md` (CANopen v8, OMX MIT v7, PJI datasheets) and real captures in `../中研院機器狗/docs/evidence/*.jsonl`. Known doc errors are listed in `docs/ACCEPTANCE.md`. Do not invent drive behavior; mark it UNKNOWN and add it to the acceptance list.

README and docs are Traditional Chinese; code and comments English. `mit_sdk/` is untracked in git: do not commit unless asked.
```

- [ ] **Step 3b: 核對文件內容**

逐項對照 Task 1–9 的實際檔案，確認 README、CLAUDE.md 提到的指令、路徑、函式名都存在：
```bash
grep -n "def \|class " src/dexmart/*.py src/dexmart/transport/*.py | head -80
ls scripts docs src/dexmart/data
```

- [ ] **Step 4: 最終驗證**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh && bash scripts/check-vcan.sh`
Expected: mock 全部通過；vcan `1 passed` 或明確標記「未執行」並附錯誤訊息。

- [ ] **Step 5: 交由 `reviewer` agent（Opus）審查全部 `src/` 與 `tests/`，處理發現後再回報完成**

回報時分開列出：mock 結果、vcan 結果，以及實機項目（全部未驗證，見 `docs/ACCEPTANCE.md`）。
