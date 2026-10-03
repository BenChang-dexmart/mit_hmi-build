# 子專案 A：完整參數表與監控 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 讓 `dexmart` 經 CAN 做到 A_HMI 的參數與監控功能：完整參數表、依檔案 Max／Min 寫入、整批讀寫、PELB／JSON、300Ah 維修命令、監控／履歷／Dynamic／診斷、Net IO。

**Architecture:** 新增 `driverlist.py`（解析 A_HMI 參數檔、Modbus→CAN 換算）、`catalog.py`（參數檔＋MIT overlay 合併成有效定義）、`snapshot.py`（快照、diff、JSON、PELB）、`monitor.py`（依 ddi2 讀資料頁）。`Motor` 改以 catalog 讀寫參數，並包裝新功能。所有安全規則仍集中在 `Motor`。

**Tech Stack:** Python ≥ 3.11 標準函式庫（`csv`、`importlib.resources`）、pytest、ruff。

**Spec:** `docs/superpowers/specs/2026-10-02-dexmart-sdk-a-params-monitor-design.md`（上層：`2026-10-02-dexmart-motor-sdk-design.md`）

## Global Constraints

- 沿用第一版 plan 的全部 Global Constraints：stdlib only、`env -u PYTHONPATH`、`.venv/bin`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`、ruff line-length 110、程式碼與註解英文、文件繁體中文。不 commit、不 push，除非使用者要求。每個 task 以 `bash scripts/check.sh` 作為檢查點。
- 參數寫入權限完全跟 A_HMI 一樣：參數檔內所有參數都可寫，範圍依檔案 Max／Min。只有標「保留」且 Max = Min = 0 的列，改用 overlay 的 `raw_min`／`raw_max`。01-11 的列舉值以 MIT v7 為準。（spec §4）
- 選檔必須完全相符：型號、FW、版本都對上，不退而求其次使用相近版本。（spec §4.1）
- 讀寫一律指定 target，沒有預設值。寫入只能寫 `"ram"` 或 `"eep"`；讀取另可用 `"default"`、`"max"`、`"min"`。
- 保留的安全規則：
  - 韌體不在 verified_firmware 時，禁止所有寫入、300Ah 命令與 Net IO 寫入。
  - 寫 EEP、`configure`、清除履歷、寫 Net IO 都要 `confirm=True`。
  - 寫入後讀回核對。
  - 寫入結果未知時，封鎖後續寫入。
  - 參數寫入會清除 `prepare()`，但 Dynamic 選頁（09-17）例外。
- 實機上所有寫入、300Ah 命令、Net IO 寫入與 Dynamic 選頁，都只由操作員執行。
- 協定事實來源：`tech file/` 下的 PDF 與 DRIVERLIST 檔、`中研院機器狗/docs/evidence/`。不憑記憶發明數值。

## 已核對事實（補充第一版 plan 的表）

| 事實 | 來源 |
|---|---|
| 四份參數檔：OMS2MD1_V0100、OMS1MD1_V0100、OMS1MD1_V0101、OMJ1MD1_V0100。每份 288 列，表頭的 Model、FW、Version 與檔名一致；ddi2 都有 Dynamic（頁 0～10）、HWInfor、Monitor User／Engineer、History Alarm／COM_Error、Diagnosis 區段 | 本機以原型解析器跑過四份檔案 |
| 韌體字串 `OMS2MD1V100b 2026070210T11` 解析為 (`OMS2`, `MD1`, 100)，對應 OMS2MD1_V0100；`V0101` 解析為 101 | 同上 |
| Modbus→CAN：`3D0Ah` → 303Dh:0B；`4604h` → 3046h:05；`3300h` → 3033h:01；`0100h` → 3001h:01；`4200h` → 3042h:01（RAM 06-01，診斷 Diag16 的來源欄即「參數 06-01」）；`8100h`（HWInfor）沒有對應 | CANopen v8 §14.3，原型驗證 |
| 驅動器 Default 物件 300Bh～3013h、Max 物件 3015h～301Dh、Min 物件 301Fh～3027h（第 01～09 組） | CANopen v8 §8.2 |
| PELB：每組前有一行表頭 `\tvalue\t\tdef\t\tmax\t\tmin\t\tRam`；列格式為 `GG-II:\tv\t\td\t\tM\t\tm\t\tR`、CRLF；12 組 × 32 列 = 384 列。實例中 01-11 的 def／max 為 6，與 OMS2 參數檔的 Max 5 不同，表示 PELB 的 def／max／min 是從驅動器讀出的 | `中研院機器狗/docs/evidence/106.PELB` |
| OMS2、OMJ1 參數檔的 01-29～31、05-30、07-23～25 標「保留」，Max = Min = 0；OMS1 V0101 對這些列有真實定義（07-23～25 Max 65535、05-30 Max 1） | 原型輸出 |

## Review Focus

1. 寫入「保留」列（沒有 overlay，Max = Min = 0）時，只能寫 0，其他值拒絕且不送出（Task 2 測試）。
2. 韌體字串沒有相符的參數檔時：`read_raw` 與 `prepare()` 照常可用；`read_param`、寫入與監控功能拋 `ConfigError`（Task 2 測試）。
3. MIT 控制進行中呼叫 `read_dynamic()`：`prepare()` 不被清除，`send_mit` 照常可用（Task 7 測試）。
4. `write_many` 中途失敗：停在失敗項，之後的項目標為 `not_run`，回傳每項結果；值不合法時在送出任何封包前就拒絕（Task 4 測試）。
5. PELB 格式錯誤或有重複編號：拋 `ConfigError` 並指出行號；10～12 組只保留不寫入（Task 5 測試）。

## Rulings already made while planning

- **新增唯讀 target `default`／`max`／`min`**（讀驅動器 300Bh／3015h／301Fh）。原因：A_HMI 存的 PELB 中，def／max／min 來自驅動器而不是參數檔，要產生同格式的 PELB 就需要讀這三組。寫入範圍檢查仍依 spec 使用參數檔。若判斷錯誤，代價是多出三個唯讀 target。
- **05-30 這類有 bit mask 的參數，範圍檢查只看 `raw & mask`**。原因：spec 要求「0～1 且只能改 bit0」，同時又要保留驅動器上其他位元的現值，兩者只有這樣才能同時成立。若判斷錯誤，代價是遮罩外的位元不受範圍檢查，但仍受「不得改變」檢查。
- **EEP 寫入後也讀回核對**（spec §5 標為 UNKNOWN）。若實機上 EEP 讀回要等 Configure 或重新上電才反映，`ReadbackMismatchError` 會揭露這件事，屆時再依實機結果調整。

---

## 檔案結構

```
src/dexmart/
  driverlist.py      # 新：參數檔解析、Modbus→CAN、韌體→檔案
  catalog.py         # 新：Entry、build_catalog（spec §4 合併規則）
  snapshot.py        # 新：Snapshot、diff、JSON、PELB
  monitor.py         # 新：Reading、DiagReading、read_items、read_diagnosis
  params.py          # 改：唯讀 target、ParamSpec 改為純 overlay 資料
  motor.py           # 改：catalog、必填 target、write_raw、read_all、write_many、300Ah、Net IO、監控
  transport/mock.py  # 改：Default/Max/Min、3000h 分頁、3033h～304Ah、300Ah、3014h、301Eh
  data/params.json   # 改：移除 writable，加 raw_max
  data/driverlist/   # 新：四份參數檔的 mdi2/ddi2，原樣複製
  __init__.py        # 改：匯出 Snapshot、load_pelb、save_pelb
tests/
  test_driverlist.py test_catalog.py test_snapshot.py test_monitor_features.py   # 新
  test_params_models.py test_motor.py test_controller.py test_mock.py             # 改
```

---

### Task 1: driverlist.py 與參數檔

**Files:**
- Create: `src/dexmart/data/driverlist/`（8 個檔案，原樣複製）、`src/dexmart/driverlist.py`、`tests/test_driverlist.py`
- Modify: `pyproject.toml`（package-data 加 `data/driverlist/*`）

**Interfaces:**
- Consumes: `ConfigError`
- Produces（`dexmart.driverlist`）:
  - `modbus_to_sdo(address: int) -> tuple[int, int]`
  - `FileParam(id, name, description, default, max, min, eep_modbus, lv, apply, category)`，property `reserved`
  - `DataItem(key, name, description, signed, modbus)`，method `decode(raw) -> int`
  - `DiagItem(key, name, group, data_type, modbus, description, source)`，property `signed`
  - `DriverFile(model, fw, version, params: dict[str, FileParam], dynamic: dict[int, list[DataItem]], monitor_user, monitor_engineer, alarm_history, com_error_history: list[DataItem], diagnosis: list[DiagItem])`
  - `parse_firmware(firmware) -> (model, fw, version) | None`、`parse_mdi2(text)`、`parse_ddi2(text)`、`load_driver_file(model, fw, version) -> DriverFile | None`、`driver_file_for(firmware) -> DriverFile | None`

- [ ] **Step 1: 複製參數檔**

```bash
cd '/home/ben.chang@dexmart.local/桌面/Dexmart/mit_sdk'
mkdir -p src/dexmart/data/driverlist
cp 'tech file/UART&CAN(WINDOWS)/A_HMI_V0301/DRIVERLIST/'{OMS2MD1_V0100,OMS1MD1_V0100,OMS1MD1_V0101,OMJ1MD1_V0100}_Note_CH.{mdi2,ddi2} src/dexmart/data/driverlist/
ls src/dexmart/data/driverlist | wc -l
```
Expected: `8`

在 `pyproject.toml` 把 `dexmart = ["data/*.json"]` 改為 `dexmart = ["data/*.json", "data/driverlist/*"]`。

- [ ] **Step 2: 寫失敗測試 `tests/test_driverlist.py`**

```python
import pytest

from dexmart.driverlist import (
    driver_file_for,
    load_driver_file,
    modbus_to_sdo,
    parse_firmware,
)
from dexmart.errors import ConfigError


@pytest.mark.parametrize(
    "address, expected",
    [
        (0x3D0A, (0x303D, 0x0B)),  # RAM 01-11 (CANopen v8 §14.3)
        (0x4604, (0x3046, 0x05)),  # monitor speed; TPDO default mapping 30460510h
        (0x3300, (0x3033, 0x01)),  # alarm history
        (0x0100, (0x3001, 0x01)),  # EEP 01-01
        (0x0000, (0x3000, 0x01)),  # dynamic data
        (0x4A1F, (0x304A, 0x20)),
    ],
)
def test_modbus_to_sdo(address, expected):
    assert modbus_to_sdo(address) == expected


@pytest.mark.parametrize("address", [0x4200, 0x8100, 0x0A00, 0x4620, 0x3200])
def test_modbus_without_mapping(address):
    with pytest.raises(ConfigError, match="no CANopen mapping"):
        modbus_to_sdo(address)


@pytest.mark.parametrize(
    "firmware, expected",
    [
        ("OMS2MD1V100b 2026070210T11", ("OMS2", "MD1", 100)),  # node 6 capture
        ("OMS1MD1V0100b 2025081910 ", ("OMS1", "MD1", 100)),  # CANopen v8 OMSX example
        ("OMS1MD1V0101b", ("OMS1", "MD1", 101)),
        ("OMJ1MD1V0100", ("OMJ1", "MD1", 100)),
        ("M01VDU1_V0301b", None),
    ],
)
def test_parse_firmware(firmware, expected):
    assert parse_firmware(firmware) == expected


@pytest.mark.parametrize(
    "model, version, n_diag",
    [("OMS2", 100, 23), ("OMS1", 100, 23), ("OMS1", 101, 23), ("OMJ1", 100, 29)],
)
def test_all_bundled_files_parse(model, version, n_diag):
    d = load_driver_file(model, "MD1", version)
    assert (d.model, d.version, len(d.params)) == (model, version, 288)
    assert sorted(d.dynamic) == list(range(11))
    assert all(len(items) == 32 for items in d.dynamic.values())
    for table in (d.monitor_user, d.monitor_engineer, d.alarm_history, d.com_error_history):
        assert len(table) == 32
    assert len(d.diagnosis) == n_diag


def test_oms2_contents():
    d = driver_file_for("OMS2MD1V100b 2026070210T11")
    p = d.params["01-04"]
    assert (p.name, p.default, p.max, p.min, p.eep_modbus, p.apply) == ("M1: 無載全轉速", 4188, 65535, 0, 0x0103, "C")
    assert d.params["07-23"].reserved and not d.params["01-11"].reserved
    assert d.params["09-19"].max == 32
    speed = d.monitor_user[4]
    assert (speed.key, speed.modbus, speed.signed) == ("Data05", 0x4604, True)
    assert speed.decode(0xFFF6) == -10 and d.monitor_user[0].decode(0xFFF6) == 0xFFF6
    assert d.dynamic[3] is d.dynamic[6]  # header groups pages "3 4 5 6"
    assert d.diagnosis[0].key == "Diag01" and d.diagnosis[0].modbus == 0x4600


def test_oms1_v0101_has_mit_rows():
    d = load_driver_file("OMS1", "MD1", 101)
    assert not d.params["07-23"].reserved and d.params["07-23"].max == 65535
    assert d.params["05-30"].max == 1


def test_no_fallback_to_other_versions():
    assert driver_file_for("OMS2MD1V0200b") is None
    assert driver_file_for("OMS3MD1V0100") is None
    assert driver_file_for("garbage") is None
```

- [ ] **Step 3: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_driverlist.py`
Expected: FAIL，`ModuleNotFoundError: No module named 'dexmart.driverlist'`

- [ ] **Step 4: 實作 `src/dexmart/driverlist.py`**

```python
"""A_HMI DRIVERLIST files (.mdi2 parameters, .ddi2 data pages) and the Modbus -> CANopen address rule."""

import csv
import io
import re
from dataclasses import dataclass
from importlib.resources import files

from .errors import ConfigError

# CANopen v8 §8.2 and §14.3: Modbus register 0xHHLL is object 0x3000+HH, sub-index LL+1, for these HH only.
_MAPPED_HIGH = frozenset([0x00, *range(0x01, 0x0A), 0x33, *range(0x3D, 0x4B)])
_FIRMWARE = re.compile(r"(OM[A-Z]\d)(MD\d)V0*(\d+)")
_PARAM_ROW = re.compile(r"(\d\d-\d\d):")


def modbus_to_sdo(address: int) -> tuple[int, int]:
    """(index, sub-index) for a Modbus register. Raises ConfigError if CANopen has no mapping for it."""
    high, low = address >> 8, address & 0xFF
    if high not in _MAPPED_HIGH or low > 0x1F:
        raise ConfigError(f"Modbus register {address:04X}h has no CANopen mapping")
    return 0x3000 + high, low + 1


def _hex(text: str) -> int:
    return int(text.rstrip("h"), 16)


@dataclass(frozen=True)
class FileParam:
    """One .mdi2 row. `eep_modbus` is the EEP register; RAM lives at a separate register range."""

    id: str
    name: str
    description: str
    default: int
    max: int
    min: int
    eep_modbus: int
    lv: str
    apply: str
    category: str

    @property
    def reserved(self) -> bool:
        return self.description == "保留" and self.max == 0 and self.min == 0


@dataclass(frozen=True)
class DataItem:
    """One 16-bit data register described by a .ddi2 file."""

    key: str
    name: str
    description: str
    signed: bool
    modbus: int

    def decode(self, raw: int) -> int:
        return raw - 0x10000 if self.signed and raw & 0x8000 else raw


@dataclass(frozen=True)
class DiagItem:
    key: str
    name: str
    group: str
    data_type: str
    modbus: int
    description: str
    source: str

    @property
    def signed(self) -> bool:
        return self.data_type == "Signed"


@dataclass(frozen=True)
class DriverFile:
    model: str
    fw: str
    version: int
    params: dict[str, FileParam]
    dynamic: dict[int, list[DataItem]]
    monitor_user: list[DataItem]
    monitor_engineer: list[DataItem]
    alarm_history: list[DataItem]
    com_error_history: list[DataItem]
    diagnosis: list[DiagItem]


def parse_firmware(firmware: str) -> tuple[str, str, int] | None:
    """('OMS2', 'MD1', 100) from 'OMS2MD1V100b 2026070210T11'; None if the string has another form."""
    m = _FIRMWARE.match(firmware)
    return (m[1], m[2], int(m[3])) if m else None


def _header(rows: list[list[str]]) -> tuple[str, str, int]:
    head = {r[0]: r[1] for r in rows[:8] if len(r) > 1}
    return head["Model"], head["FW"], int(head["Version"])


def parse_mdi2(text: str) -> tuple[tuple[str, str, int], dict[str, FileParam]]:
    rows = list(csv.reader(io.StringIO(text)))
    params = {}
    for r in rows:
        m = _PARAM_ROW.fullmatch(r[0]) if r else None
        if m:
            params[m[1]] = FileParam(
                id=m[1],
                name=r[9],
                description=r[10],
                default=int(r[2]),
                max=int(r[3]),
                min=int(r[4]),
                eep_modbus=_hex(r[6]),
                lv=r[7],
                apply=r[11],
                category=r[8],
            )
    return _header(rows), params


def _sections(rows: list[list[str]]):
    """Yield (kind, subkind, header_row, data_rows) for each DataType ... DataEnd block."""
    i = 0
    while i < len(rows):
        r = rows[i]
        if r and r[0] == "DataType":
            j = i + 2
            while not (rows[j] and rows[j][0] == "DataEnd"):
                j += 1
            yield r[1], r[2], rows[i + 1], rows[i + 2 : j]
            i = j
        i += 1


def _item(key: str, name: str, description: str, kind: str, modbus: int) -> DataItem:
    return DataItem(key, name, description, kind == "Signed", modbus)


def parse_ddi2(text: str) -> dict:
    rows = list(csv.reader(io.StringIO(text)))
    out = {
        "dynamic": {},
        "monitor_user": [],
        "monitor_engineer": [],
        "alarm_history": [],
        "com_error_history": [],
        "diagnosis": [],
    }
    for kind, sub, header, data in _sections(rows):
        if kind == "Dynamic":
            # header: Reg, Index, then (Page, "<page numbers>", Type) per column group
            for g in range((len(header) - 2) // 3):
                pages = [int(p) for p in header[3 + 3 * g].split()]
                items = [_item(r[1], r[2 + 3 * g], r[3 + 3 * g], r[4 + 3 * g], _hex(r[0])) for r in data]
                for page in pages:
                    out["dynamic"][page] = items
        elif kind == "Monitor":
            key = {"User": "monitor_user", "Engineer": "monitor_engineer"}[sub]
            out[key] = [_item(r[1], r[2], r[3], r[4], _hex(r[0])) for r in data]
        elif kind == "History":
            key = {"Alarm": "alarm_history", "COM_Error": "com_error_history"}[sub]
            out[key] = [_item(r[1], r[2], r[3], "Unsigned", _hex(r[0])) for r in data]
        elif kind == "Diagnosis":
            out["diagnosis"] = [
                DiagItem(r[0], r[1], r[2], r[3], _hex(r[4]), r[5], r[6])
                for r in data
                if re.fullmatch(r"Diag\d+", r[0])
            ]
    return out


def _read(name: str) -> str | None:
    path = files("dexmart").joinpath("data", "driverlist", name)
    return path.read_text(encoding="utf-8-sig") if path.is_file() else None


def load_driver_file(model: str, fw: str, version: int) -> DriverFile | None:
    """The bundled files for this exact model, FW and version, or None."""
    stem = f"{model}{fw}_V{version:04d}_Note_CH"
    mdi2, ddi2 = _read(stem + ".mdi2"), _read(stem + ".ddi2")
    if mdi2 is None or ddi2 is None:
        return None
    header, params = parse_mdi2(mdi2)
    if header != (model, fw, version):
        raise ConfigError(f"{stem}.mdi2 header {header} does not match its file name")
    return DriverFile(model, fw, version, params, **parse_ddi2(ddi2))


def driver_file_for(firmware: str) -> DriverFile | None:
    """Exact match only: no fallback to a nearby version (spec A §4)."""
    parsed = parse_firmware(firmware)
    return load_driver_file(*parsed) if parsed else None
```

- [ ] **Step 5: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過（106 個舊測試＋本 task 新測試，1 skipped）

---

### Task 2: catalog、參數讀寫改用參數檔、target 必填

**Files:**
- Create: `src/dexmart/catalog.py`, `tests/test_catalog.py`
- Modify: `src/dexmart/params.py`, `src/dexmart/models.py`（`load_params` 不變，僅 ParamSpec 欄位改變）, `src/dexmart/data/params.json`, `src/dexmart/motor.py`, `tests/test_params_models.py`, `tests/test_motor.py`, `tests/test_controller.py`, `README.md` 中的範例呼叫

**Interfaces:**
- Consumes: `DriverFile`, `FileParam`, `driver_file_for`
- Produces:
  - `dexmart.params`: `DEFAULT_BASE = 0x300A`, `MAX_BASE = 0x3014`, `MIN_BASE = 0x301E`, `READ_TARGETS = ("ram", "eep", "default", "max", "min")`, `WRITE_TARGETS = ("ram", "eep")`; `ParamId.address(target)` 支援全部五種 target; `ParamSpec(id, name, unit=None, scale=1.0, zero_means=None, writable_mask=0xFFFF, enum=None, raw_min=0, raw_max=None, source="")`，只放資料，沒有方法
  - `dexmart.catalog`: `Entry(id, name, description, default, raw_min, raw_max, apply, lv, eep_modbus, unit=None, scale=1.0, zero_means=None, enum=None, writable_mask=0xFFFF, note="")`，method `to_value(raw)`、`check_raw(raw) -> int`、`to_raw(value) -> int`; `build_catalog(driver, overlay) -> dict[str, Entry]`
  - `Motor`: property `driver -> DriverFile | None`、`catalog -> dict[str, Entry] | None`; `param_info(pid) -> Entry`; `read_raw(pid, target)`、`read_param(pid, target)`、`write_param(pid, value, target, *, confirm=False) -> int`、`write_raw(pid, raw, target, *, confirm=False) -> int`; 內部方法 `_write(pid, raw, target, *, confirm, invalidate=True)`

- [ ] **Step 1: 改 `src/dexmart/data/params.json`**（移除 `writable`，加 `raw_max` 作為「保留」列的範圍）

```json
{
  "params": [
    {"id": "01-11", "name": "Control mode",
     "enum": {"0": "Speed", "1": "Duty", "2": "Position", "4": "CIA402_ECat", "5": "CIA402_CAN", "6": "MIT_Mode"},
     "source": "OMX MIT Mode v7 §6"},
    {"id": "01-29", "name": "Gear ratio numerator", "raw_max": 65535,
     "source": "OMX MIT Mode v7 §6 (0 with 01-30 means ratio 1)"},
    {"id": "01-30", "name": "Gear ratio denominator", "raw_max": 65535, "source": "OMX MIT Mode v7 §6"},
    {"id": "01-31", "name": "KT constant (after gearbox)", "unit": "Nm/A", "scale": 0.001, "zero_means": 1.0,
     "raw_max": 65535, "source": "OMX MIT Mode v7 §6"},
    {"id": "03-05", "name": "M1 digital duty segment 0", "unit": "%", "scale": 0.1,
     "source": "OMX MIT Mode v7 §6 (limits output duty in MIT mode)"},
    {"id": "05-30", "name": "MIT mode protection", "writable_mask": 1, "raw_max": 1,
     "source": "OMX MIT Mode v7 §6 (bit0 = PMax position protection; other bits reserved)"},
    {"id": "07-23", "name": "MIT_PMax", "unit": "rad", "scale": 0.1, "zero_means": 12.5, "raw_max": 65535,
     "source": "OMX MIT Mode v7 §6"},
    {"id": "07-24", "name": "MIT_VMax", "unit": "rad/s", "scale": 0.1, "zero_means": 65.0, "raw_max": 65535,
     "source": "OMX MIT Mode v7 §6"},
    {"id": "07-25", "name": "MIT_TMax", "unit": "Nm", "scale": 0.1, "zero_means": 18.0, "raw_max": 65535,
     "source": "OMX MIT Mode v7 §6 (encoding range only, not an output torque limit)"},
    {"id": "09-19", "name": "RS485/CAN node id", "source": "OMX MIT Mode v7 §1.4"}
  ]
}
```

- [ ] **Step 2: 寫失敗測試 `tests/test_catalog.py`**

```python
import pytest

from dexmart.catalog import build_catalog
from dexmart.driverlist import load_driver_file
from dexmart.errors import ConfigError
from dexmart.models import load_params

OVERLAY = load_params()


@pytest.fixture(scope="module")
def oms2():
    return build_catalog(load_driver_file("OMS2", "MD1", 100), OVERLAY)


def test_every_parameter_has_an_entry(oms2):
    assert len(oms2) == 288 and "02-01" in oms2


def test_reserved_mit_rows_use_overlay_range(oms2):
    e = oms2["07-23"]
    assert (e.name, e.raw_min, e.raw_max, e.scale, e.zero_means) == ("MIT_PMax", 0, 65535, 0.1, 12.5)
    assert "reserved" in e.note
    assert e.to_raw(3.3) == 33 and e.to_value(0) == 12.5


def test_reserved_row_without_overlay_accepts_only_zero(oms2):
    pid = next(p for p, e in oms2.items() if e.description == "保留" and e.raw_max == 0)
    assert oms2[pid].check_raw(0) == 0
    with pytest.raises(ConfigError, match="outside 0..0"):
        oms2[pid].check_raw(1)


def test_file_ranges_apply(oms2):
    assert oms2["09-19"].check_raw(32) == 32
    with pytest.raises(ConfigError, match="outside 0..32"):
        oms2["09-19"].check_raw(33)
    assert oms2["03-05"].to_raw(100.0) == 1000
    with pytest.raises(ConfigError, match="outside 0..1000"):
        oms2["03-05"].to_raw(100.1)


def test_control_mode_enum_overrides_stale_file_max(oms2):
    assert oms2["01-11"].raw_max == 5  # OMS2 V0100 file predates MIT
    assert oms2["01-11"].check_raw(6) == 6
    with pytest.raises(ConfigError, match="not in"):
        oms2["01-11"].check_raw(3)


def test_masked_parameter_checks_only_masked_bits(oms2):
    e = oms2["05-30"]
    assert e.check_raw(0b101) == 0b101  # bit2 is outside the mask; the motor checks it is unchanged
    assert e.check_raw(0) == 0


def test_conversion_rejections(oms2):
    e = oms2["07-23"]
    for bad in (3.33, float("nan"), float("inf"), True, "3.3"):
        with pytest.raises(ConfigError):
            e.to_raw(bad)
    with pytest.raises(ConfigError, match="int"):
        e.check_raw(3.0)
    with pytest.raises(ConfigError):
        oms2["02-01"].check_raw(-1)


def test_oms1_v0101_uses_file_rows():
    cat = build_catalog(load_driver_file("OMS1", "MD1", 101), OVERLAY)
    assert (cat["07-23"].raw_max, cat["07-23"].note, cat["07-23"].scale) == (65535, "", 0.1)
    assert cat["05-30"].raw_max == 1
```

- [ ] **Step 3: 改寫 `tests/test_params_models.py`**（取代第一版的白名單與 ParamSpec 換算測試，換算改由 test_catalog 涵蓋）

```python
import pytest

from dexmart.errors import ConfigError
from dexmart.models import get_model, load_models, load_params
from dexmart.params import ParamId


def test_param_id_addresses():
    pid = ParamId.parse("07-23")
    assert str(pid) == "07-23"
    assert pid.address("ram") == (0x3043, 23)  # 303Dh = group 01
    assert pid.address("eep") == (0x3007, 23)
    assert pid.address("default") == (0x3011, 23)  # 300Bh = group 01 (CANopen v8 §8.2)
    assert pid.address("max") == (0x301B, 23)  # 3015h = group 01
    assert pid.address("min") == (0x3025, 23)  # 301Fh = group 01
    assert ParamId.parse("01-01").address("ram") == (0x303D, 1)
    assert ParamId.parse("09-32").address("eep") == (0x3009, 32)


@pytest.mark.parametrize(
    "text, match",
    [
        ("10-01", "no CAN mapping"),
        ("00-01", "no CAN mapping"),
        ("07-33", "01..32"),
        ("07-00", "01..32"),
        ("7-23", "07-23"),
        ("07_23", "07-23"),
    ],
)
def test_param_id_rejects(text, match):
    with pytest.raises(ConfigError, match=match):
        ParamId.parse(text)


def test_param_id_rejects_bad_target():
    with pytest.raises(ConfigError, match="target"):
        ParamId.parse("07-23").address("flash")


def test_maintenance_and_net_io_indices_are_unreachable():
    every = {
        ParamId(g, i).address(t)[0]
        for g in range(1, 10)
        for i in (1, 32)
        for t in ("ram", "eep", "default", "max", "min")
    }
    assert not {0x300A, 0x3014, 0x301E} & every


def test_models_match_datasheets():
    models = load_models()
    assert sorted(models) == ["PJI106", "PJI57", "PJI78"]
    assert (models["PJI57"].peak_torque_nm, models["PJI57"].gear_ratio) == (14, 10)
    assert (models["PJI78"].peak_torque_nm, models["PJI78"].gear_ratio) == (18, 7.75)
    assert (models["PJI106"].peak_torque_nm, models["PJI106"].gear_ratio) == (60, None)
    for spec in models.values():
        assert spec.verified_firmware == ()  # nothing commissioned yet: read-only until filled in


def test_get_model_unknown():
    with pytest.raises(ConfigError, match="PJI106"):
        get_model("PJI999")


def test_overlay_json():
    params = load_params()
    assert params["07-23"].zero_means == 12.5 and params["07-23"].raw_max == 65535
    assert params["01-11"].enum[6] == "MIT_Mode"
    assert (params["05-30"].writable_mask, params["05-30"].raw_max) == (1, 1)
    assert params["09-19"].raw_max is None  # file range applies
```

- [ ] **Step 4: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_catalog.py tests/test_params_models.py`
Expected: FAIL（`No module named 'dexmart.catalog'`；`ParamSpec.__init__() got an unexpected keyword argument 'raw_max'`）

- [ ] **Step 5: 改 `src/dexmart/params.py`**（全檔取代）

```python
"""Drive parameter addressing (CANopen v8 §8.2, §14.3) and the MIT overlay record."""

import re
from dataclasses import dataclass

from .errors import ConfigError

EEP_BASE = 0x3000  # 3001h..3009h = EEP groups 01..09
DEFAULT_BASE = 0x300A  # 300Bh..3013h = default values (read-only here)
MAX_BASE = 0x3014  # 3015h..301Dh = maximum values (read-only here)
MIN_BASE = 0x301E  # 301Fh..3027h = minimum values (read-only here)
RAM_BASE = 0x303C  # 303Dh..3045h = RAM groups 01..09
_BASES = {"ram": RAM_BASE, "eep": EEP_BASE, "default": DEFAULT_BASE, "max": MAX_BASE, "min": MIN_BASE}
READ_TARGETS = tuple(_BASES)
WRITE_TARGETS = ("ram", "eep")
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
        """(index, sub-index) for a target in READ_TARGETS. Sub-index equals the item number."""
        if target not in _BASES:
            raise ConfigError(f"target must be one of {', '.join(READ_TARGETS)}, not {target!r}")
        return _BASES[target] + self.group, self.item


@dataclass(frozen=True)
class ParamSpec:
    """MIT overlay row from params.json: conversion data plus the range used when the file says reserved."""

    id: str
    name: str
    unit: str | None = None
    scale: float = 1.0
    zero_means: float | None = None
    writable_mask: int = 0xFFFF  # bits the SDK may change; other bits must keep their current value
    enum: dict[int, str] | None = None
    raw_min: int = 0
    raw_max: int | None = None  # used only for rows the DRIVERLIST file marks reserved
    source: str = ""
```

- [ ] **Step 6: 實作 `src/dexmart/catalog.py`**

```python
"""Effective parameter definitions: a DRIVERLIST file merged with the MIT overlay (spec A §4)."""

import math
from dataclasses import dataclass

from .driverlist import DriverFile
from .errors import ConfigError
from .params import ParamSpec


@dataclass(frozen=True)
class Entry:
    """What the SDK enforces for one parameter. Engineering value = raw * scale."""

    id: str
    name: str
    description: str
    default: int
    raw_min: int
    raw_max: int
    apply: str
    lv: str
    eep_modbus: int
    unit: str | None = None
    scale: float = 1.0
    zero_means: float | None = None
    enum: dict[int, str] | None = None
    writable_mask: int = 0xFFFF
    note: str = ""

    def to_value(self, raw: int) -> float | int:
        if raw == 0 and self.zero_means is not None:
            return self.zero_means
        return raw if self.scale == 1 else raw * self.scale

    def check_raw(self, raw: int) -> int:
        """Validate a raw register value. With a partial mask only the masked bits are range-checked."""
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ConfigError(f"{self.id}: raw value must be an int, got {raw!r}")
        if not 0 <= raw <= 0xFFFF:
            raise ConfigError(f"{self.id}: raw {raw} outside 0..65535")
        if self.enum is not None:
            if raw not in self.enum:
                raise ConfigError(f"{self.id}: {raw} not in {sorted(self.enum)}")
            return raw
        checked = raw & self.writable_mask
        if not self.raw_min <= checked <= self.raw_max:
            raise ConfigError(f"{self.id}: raw {checked} outside {self.raw_min}..{self.raw_max}")
        return raw

    def to_raw(self, value: float) -> int:
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            raise ConfigError(f"{self.id}: {value!r} is not a finite number")
        raw = round(value / self.scale)
        if not math.isclose(raw * self.scale, value, rel_tol=0, abs_tol=self.scale * 1e-6):
            raise ConfigError(f"{self.id}: {value} is not a multiple of {self.scale} {self.unit or ''}".rstrip())
        return self.check_raw(raw)


def build_catalog(driver: DriverFile, overlay: dict[str, ParamSpec]) -> dict[str, Entry]:
    catalog = {}
    for pid, p in driver.params.items():
        o = overlay.get(pid)
        name, description, raw_min, raw_max, note = p.name, p.description, p.min, p.max, ""
        if o is not None and p.reserved and o.raw_max is not None:
            name, description, raw_min, raw_max = o.name, o.source, o.raw_min, o.raw_max
            note = f"{driver.model} V{driver.version:04d} file marks {pid} reserved; range from params.json"
        catalog[pid] = Entry(
            id=pid,
            name=name,
            description=description,
            default=p.default,
            raw_min=raw_min,
            raw_max=raw_max,
            apply=p.apply,
            lv=p.lv,
            eep_modbus=p.eep_modbus,
            unit=o.unit if o else None,
            scale=o.scale if o else 1.0,
            zero_means=o.zero_means if o else None,
            enum=o.enum if o else None,
            writable_mask=o.writable_mask if o else 0xFFFF,
            note=note,
        )
    return catalog
```

- [ ] **Step 7: 改 `src/dexmart/motor.py` 的參數區段**

在 imports 加入：
```python
from .catalog import Entry, build_catalog
from .driverlist import DriverFile, driver_file_for
```
並把 `from .params import ParamId, ParamSpec` 改為 `from .params import WRITE_TARGETS, ParamId, ParamSpec`。在 `LIMIT_PARAMS` 下一行加入 `_UNSET = object()`。

在 `__init__` 中 `self._identity: Identity | None = None` 的下一行加入：
```python
        self._driver = _UNSET  # DriverFile | None once the identity is known
        self._catalog: dict[str, Entry] | None = None
```

把 `# parameters` 區段（從 `def _spec` 到 `_write_locked` 結束）整段換成：
```python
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

    def _write_locked(
        self, pid: str, mask: int, index: int, sub: int, raw: int, target: str, invalidate: bool
    ) -> int:
        if self._write_blocked:
            raise SafetyError(
                f"node {self.node}: an earlier write ended with its result unknown; "
                "create a new Controller and re-read before writing"
            )
        self._require_verified()
        if mask != 0xFFFF:
            current = self._sdo.read_u16(index, sub)
            if (raw ^ current) & ~mask & 0xFFFF:
                raise SafetyError(f"{pid}: only bits 0x{mask:04X} may change (current 0x{current:04X})")
        if invalidate:
            with self._cond:
                self._limits = None  # a write may change the MIT ranges or the mode: prepare() again
        try:
            self._sdo.write_u16(index, sub, raw)
        except SdoAbortError:
            raise  # the drive refused the write: nothing was written
        except SdoTimeoutError as exc:
            self._write_blocked = True
            raise SdoTimeoutError(
                f"node {self.node}: write {pid}={raw} to {target} timed out, result unknown; "
                "do not retry. Reconnect and re-read."
            ) from exc
        except BaseException:
            self._write_blocked = True  # any other failure also leaves the write result unknown
            raise
        back = self._sdo.read_u16(index, sub)
        if back != raw:
            raise ReadbackMismatchError(f"node {self.node} {pid} {target}: wrote {raw}, read back {back}")
        return raw
```

在 `_prepare_locked` 中，把 `self.read_raw("01-11")` 改為 `self.read_raw("01-11", "ram")`，把 `self.read_raw(pid) for pid in LIMIT_PARAMS` 改為 `self.read_raw(pid, "ram") for pid in LIMIT_PARAMS`。

- [ ] **Step 8: 依新規則更新既有測試**（每一處都記成 ruling）

`tests/test_motor.py`：
- 所有 `read_param(x)`、`read_raw(x)`、`write_param(x, v)` 補上 target `"ram"`（`write_param(..., "eep", confirm=True)` 不變）。
- `test_read_param_and_raw`：`02-01` 改為可依名稱讀取。最後兩行換成：
```python
    assert motor.read_raw("02-01", "ram") == 0
    assert motor.read_param("02-01", "ram") == 0  # every DRIVERLIST row is readable by id
    assert motor.param_info("01-04").name == "M1: 無載全轉速"
```
- `test_write_rejections_send_nothing`：參數改成
```python
@pytest.mark.parametrize(
    "pid, value, target, error, match",
    [
        ("09-19", 33, "ram", ConfigError, "outside 0..32"),
        ("03-05", 100.1, "ram", ConfigError, "outside 0..1000"),
        ("07-23", 3.33, "ram", ConfigError, "multiple"),
        ("07-23", math.nan, "ram", ConfigError, "finite"),
        ("01-11", 3, "ram", ConfigError, "not in"),
        ("10-01", 1, "ram", ConfigError, "no CAN mapping"),
        ("07-23", 3.3, "eep", SafetyError, "confirm"),
        ("07-23", 3.3, "max", ConfigError, "writes go to"),
    ],
)
def test_write_rejections_send_nothing(bench, pid, value, target, error, match):
    motor, drive, transport, _ = bench
    with pytest.raises(error, match=match):
        motor.write_param(pid, value, target)
    assert not [f for f in transport.sent if f.data[:1] == b"\x2b"]  # no SDO download was sent
    assert drive.ram[(7, 23)] == 0
```
- 新增：
```python
def test_reserved_row_accepts_only_zero(bench):
    motor, drive, transport, _ = bench
    pid = next(p for p, e in motor.catalog.items() if e.description == "保留" and e.raw_max == 0)
    with pytest.raises(ConfigError, match="outside 0..0"):
        motor.write_raw(pid, 1, "ram")
    assert motor.write_raw(pid, 0, "ram") == 0


def test_any_file_parameter_is_writable_within_range(bench):
    motor, drive, *_ = bench
    assert motor.write_raw("01-04", 4000, "ram") == 4000
    assert drive.ram[(1, 4)] == 4000


def test_firmware_without_driver_file_is_raw_only(bench, verified_model):
    _, _, _, session = bench
    from dexmart.transport.mock import MockDrive

    other = MockDrive(7, firmware_version="OMS2MD1V0200b")
    session.transport.drives[7] = other
    motor = Motor(session, 7, replace(verified_model, verified_firmware=("OMS2MD1V0200b",)), load_params())
    assert motor.driver is None and motor.catalog is None
    assert motor.read_raw("07-23", "ram") == 0
    assert motor.prepare().p_max == 12.5  # MIT control does not need the file
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.read_param("07-23", "ram")
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.write_param("07-23", 3.3, "ram")
```

`tests/test_controller.py`：`motor.read_param("07-23")` 改為 `motor.read_param("07-23", "ram")`；`a.read_raw("09-19", "eep")` 與 `b.read_raw(...)` 已有 target，不必改。

`README.md`：範例 `m.read_param("07-23")` 改為 `m.read_param("07-23", "ram")`。

- [ ] **Step 9: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過。在 ledger 記錄：「Task 2: Ruling: 第一版白名單、03-05 唯讀、target 預設 ram 的測試，依 spec A 改寫——使用者決定完全跟 A_HMI 一樣——代價：無（行為依 spec 變更）」。

---

### Task 3: Mock 擴充

**Files:**
- Modify: `src/dexmart/transport/mock.py`, `tests/test_mock.py`

**Interfaces:**
- Consumes: `params` 的 `DEFAULT_BASE`、`MAX_BASE`、`MIN_BASE`
- Produces（`MockDrive` 新屬性）：`default`、`max`、`min`（dict `(group, item) -> int`）；`dynamic_pages: dict[int, list[int]]`（讀 3000h 時依 `ram[(9, 17)]` 選頁）；`od: dict[(index, sub), int]`（3033h、3046h～304Ah 各 sub 1～32，3014h:00、301Eh:00）；`maintenance: list[int]`（寫入 300Ah 的值）。寫入規則：RAM、EEP、300Ah:00、3014h:00 可寫；Default/Max/Min 與監控物件寫入回 abort `0x06010002`；未知物件回 `0x06020000`。300Ah 效果：`0x0000` 把 `error_code` 歸 0、`0x0022` 清 3033h、`0x0026` 清 3048h、`0x0027` 只記錄（實機效果 UNKNOWN）。

- [ ] **Step 1: 在 `tests/test_mock.py` 末尾加失敗測試**

```python
def test_mock_limits_dynamic_monitor_and_net_io():
    drive = MockDrive(6)
    c = client(drive)
    assert c.read_u16(0x301B, 23) == 65535  # max 07-23
    assert c.read_u16(0x3025, 23) == 0  # min 07-23
    assert c.read_u16(0x300B, 11) == 6  # default 01-11 (300Bh = group 01) = EEP default
    drive.dynamic_pages[2] = list(range(100, 132))
    drive.ram[(9, 17)] = 2
    assert c.read_u16(0x3000, 3) == 102
    drive.od[(0x3046, 5)] = 0xFFF6
    assert c.read_u16(0x3046, 5) == 0xFFF6
    drive.od[(0x301E, 0)] = 5
    assert c.read_u16(0x301E, 0) == 5
    c.write_u16(0x3014, 0, 3)
    assert drive.od[(0x3014, 0)] == 3


def test_mock_read_only_objects_abort_writes():
    drive = MockDrive(6)
    for index, sub in ((0x301B, 23), (0x3046, 1), (0x301E, 0)):
        (reply,) = drive.handle(Frame(0x606, bytes([0x2B, index & 0xFF, index >> 8, sub, 1, 0, 0, 0])))
        assert reply.data[0] == 0x80 and reply.data[4:] == (0x06010002).to_bytes(4, "little")


def test_mock_maintenance_commands():
    drive = MockDrive(6)
    c = client(drive)
    drive.error_code = 0xA
    drive.od[(0x3033, 1)] = 4
    drive.od[(0x3048, 1)] = 0x85
    for code in (0x0000, 0x0022, 0x0026, 0x0027):
        c.write_u16(0x300A, 0, code)
    assert drive.maintenance == [0x0000, 0x0022, 0x0026, 0x0027]
    assert (drive.error_code, drive.od[(0x3033, 1)], drive.od[(0x3048, 1)]) == (0, 0, 0)
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_mock.py`
Expected: FAIL（`AttributeError: 'MockDrive' object has no attribute 'dynamic_pages'` 或 abort 斷言失敗）

- [ ] **Step 3: 改 `src/dexmart/transport/mock.py`**

import 改為：
```python
from ..params import DEFAULT_BASE, EEP_BASE, MAX_BASE, MIN_BASE, RAM_BASE
```
在模組常數加入：
```python
_DATA_OBJECTS = (0x3033, 0x3046, 0x3047, 0x3048, 0x3049, 0x304A)  # history and monitor pages, sub 1..32
_MAINTENANCE = 0x300A
_NET_IO_X, _NET_IO_Y = 0x3014, 0x301E
```
在 `__init__` 中 `self.ram = dict(self.eep)` 的下一行加入：
```python
        self.default = dict(self.eep)
        self.max = {key: 0xFFFF for key in self.eep}
        self.min = {key: 0 for key in self.eep}
        self.dynamic_pages: dict[int, list[int]] = {}
        self.od = {(index, sub): 0 for index in _DATA_OBJECTS for sub in range(1, 33)}
        self.od[(_NET_IO_X, 0)] = 0
        self.od[(_NET_IO_Y, 0)] = 0
        self.maintenance: list[int] = []
```
把 `_param` 換成 `_object`：
```python
    def _object(self, index: int, sub: int):
        """(store, key, writable) for an object this drive has, or None."""
        tables = (
            (RAM_BASE, self.ram, True),
            (EEP_BASE, self.eep, True),
            (DEFAULT_BASE, self.default, False),
            (MAX_BASE, self.max, False),
            (MIN_BASE, self.min, False),
        )
        for base, store, writable in tables:
            if base + 1 <= index <= base + 9 and 1 <= sub <= 32:
                return store, (index - base, sub), writable
        if index == 0x3000 and 1 <= sub <= 32:
            page = self.dynamic_pages.setdefault(self.ram[(9, 17)], [0] * 32)
            return page, sub - 1, False
        if (index, sub) in self.od:
            return self.od, (index, sub), index == _NET_IO_X
        return None
```
`_upload_initiate` 中，`found = self._param(index, sub)` 改為 `found = self._object(index, sub)`，並把 `store, key = found` 改為 `store, key, _ = found`。

`_download` 整段換成：
```python
    def _download(self, req: bytes, index: int, sub: int) -> bytes:
        if req[0] != 0x2B:
            return self._abort(index, sub, 0x06070010)
        value = req[4] | req[5] << 8
        if index == _MAINTENANCE and sub == 0:
            self._maintenance(value)
            return b"\x60" + req[1:4] + bytes(4)
        found = self._object(index, sub)
        if found is None:
            return self._abort(index, sub, 0x06020000)
        store, key, writable = found
        if not writable:
            return self._abort(index, sub, 0x06010002)
        if not self._take("readback_mismatch"):
            store[key] = value
        return b"\x60" + req[1:4] + bytes(4)

    def _maintenance(self, code: int) -> None:
        """300Ah effects as documented in CANopen v8 §14.3; Configure (0027h) is only recorded."""
        self.maintenance.append(code)
        if code == 0x0000:
            self.error_code = 0
        elif code == 0x0022:
            for sub in range(1, 33):
                self.od[(0x3033, sub)] = 0
        elif code == 0x0026:
            for sub in range(1, 33):
                self.od[(0x3048, sub)] = 0
```

- [ ] **Step 4: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過

---

### Task 4: 快照、read_all、write_many、JSON

**Files:**
- Create: `src/dexmart/snapshot.py`（本 task 只放 Snapshot 與 JSON；PELB 在 Task 5）、`tests/test_snapshot.py`
- Modify: `src/dexmart/motor.py`、`src/dexmart/__init__.py`

**Interfaces:**
- Consumes: `READ_TARGETS`、`Motor._write`、`Motor.param_info`
- Produces:
  - `dexmart.snapshot.Snapshot(target, values: dict[str, int], firmware="", taken_at="")`；`diff(other) -> list[tuple[str, int | None, int | None]]`、`writable_values() -> dict[str, int]`、`save_json(path)`、`Snapshot.load_json(path)`
  - `dexmart.motor.WriteResult(id, status, raw, error="")`，status 為 `"written"`、`"unchanged"`、`"failed"`、`"not_run"` 之一
  - `Motor.read_all(target) -> Snapshot`、`Motor.write_many(values: dict[str, int], target, *, confirm=False, skip_unchanged=True) -> list[WriteResult]`

- [ ] **Step 1: 寫失敗測試 `tests/test_snapshot.py`**

```python
import pytest

from dexmart.errors import ConfigError, SafetyError
from dexmart.snapshot import Snapshot


def test_snapshot_diff_and_writable_values():
    a = Snapshot("ram", {"01-04": 4188, "07-23": 0, "10-01": 4})
    b = Snapshot("ram", {"01-04": 4000, "07-23": 0})
    assert a.diff(b) == [("01-04", 4188, 4000), ("10-01", 4, None)]
    assert a.writable_values() == {"01-04": 4188, "07-23": 0}


def test_snapshot_json_roundtrip(tmp_path):
    snap = Snapshot("eep", {"01-04": 4188}, firmware="OMS2MD1V100b", taken_at="2026-10-02T00:00:00Z")
    snap.save_json(tmp_path / "s.json")
    assert Snapshot.load_json(tmp_path / "s.json") == snap


def test_read_all_every_target(bench):
    motor, drive, *_ = bench
    drive.ram[(1, 4)] = 4000
    ram = motor.read_all("ram")
    assert len(ram.values) == 288 and ram.values["01-04"] == 4000 and ram.target == "ram"
    assert ram.firmware == motor.identity.firmware_version and ram.taken_at
    assert motor.read_all("max").values["07-23"] == 65535
    assert motor.read_all("eep").diff(ram) == [("01-04", 0, 4000)]  # mock EEP starts at 0, not the file default


def test_write_many_writes_and_skips_unchanged(bench):
    motor, drive, *_ = bench
    results = motor.write_many({"07-23": 33, "01-04": 4000}, "ram")
    assert [(r.id, r.status) for r in results] == [("01-04", "written"), ("07-23", "written")]
    assert (drive.ram[(1, 4)], drive.ram[(7, 23)]) == (4000, 33)
    again = motor.write_many({"07-23": 33}, "ram")
    assert [r.status for r in again] == ["unchanged"]


def test_write_many_validates_everything_before_sending(bench):
    motor, drive, transport, _ = bench
    motor.identity
    for values, target, error in (
        ({"01-04": 4000, "09-19": 99}, "ram", ConfigError),
        ({"01-04": 4000, "10-01": 1}, "ram", ConfigError),
        ({"01-04": 4000}, "eep", SafetyError),
    ):
        with pytest.raises(error):
            motor.write_many(values, target)
    assert not [f for f in transport.sent if f.data[:1] == b"\x2b"]
    assert drive.ram[(1, 4)] == 0


def test_write_many_stops_at_first_failure(bench):
    motor, drive, *_ = bench
    motor.identity
    drive.inject = "sdo_abort"  # hits the first read of the current value
    results = motor.write_many({"01-04": 4000, "07-23": 33}, "ram")
    assert [(r.id, r.status) for r in results] == [("01-04", "failed"), ("07-23", "not_run")]
    assert "abort" in results[0].error
    assert drive.ram[(7, 23)] == 0
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_snapshot.py`
Expected: FAIL，`ModuleNotFoundError: No module named 'dexmart.snapshot'`

- [ ] **Step 3: 實作 `src/dexmart/snapshot.py`**

```python
"""Parameter snapshots: diff and JSON (A_HMI .PELB files are added in Task 5)."""

import json
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass
class Snapshot:
    """Raw register values of one storage target, keyed 'GG-II'."""

    target: str
    values: dict[str, int]
    firmware: str = ""
    taken_at: str = ""

    def diff(self, other: "Snapshot") -> list[tuple[str, int | None, int | None]]:
        keys = sorted(self.values.keys() | other.values.keys())
        return [(k, self.values.get(k), other.values.get(k)) for k in keys if self.values.get(k) != other.values.get(k)]

    def writable_values(self) -> dict[str, int]:
        """Groups 01..09 only: groups 10..12 have no CAN mapping and are never written."""
        return {k: v for k, v in self.values.items() if 1 <= int(k[:2]) <= 9}

    def save_json(self, path) -> None:
        text = json.dumps(asdict(self), ensure_ascii=False, indent=2, sort_keys=True)
        Path(path).write_text(text + "\n", encoding="utf-8")

    @classmethod
    def load_json(cls, path) -> "Snapshot":
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))
```

- [ ] **Step 4: 在 `src/dexmart/motor.py` 加入 `WriteResult`、`read_all`、`write_many`**

imports 加入 `from datetime import datetime, timezone`、`from .errors import DexmartError`（併入既有 errors import）、`from .params import READ_TARGETS`（併入既有 params import）、`from .snapshot import Snapshot`。

在 `MotorState` 之後加入：
```python
@dataclass(frozen=True)
class WriteResult:
    id: str
    status: str  # "written" | "unchanged" | "failed" | "not_run"
    raw: int
    error: str = ""
```

在 `_write_locked` 之後加入：
```python
    def read_all(self, target: str) -> Snapshot:
        """All 288 registers of groups 01..09 from one target ('ram', 'eep', 'default', 'max', 'min')."""
        if target not in READ_TARGETS:
            raise ConfigError(f"target must be one of {', '.join(READ_TARGETS)}, not {target!r}")
        values = {
            f"{g:02d}-{i:02d}": self.read_raw(f"{g:02d}-{i:02d}", target) for g in range(1, 10) for i in range(1, 33)
        }
        taken_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        return Snapshot(target, values, self.identity.firmware_version, taken_at)

    def write_many(
        self, values: dict[str, int], target: str, *, confirm: bool = False, skip_unchanged: bool = True
    ) -> list[WriteResult]:
        """Write raw values in id order. Everything is validated before the first frame; stops at the first failure."""
        if target not in WRITE_TARGETS:
            raise ConfigError(f"writes go to 'ram' or 'eep', not {target!r}")
        if target == "eep" and not confirm:
            raise SafetyError("EEPROM write needs confirm=True")
        plan = [(pid, self.param_info(pid).check_raw(raw)) for pid, raw in sorted(values.items())]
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
```

在 `src/dexmart/__init__.py` 加入 `from .motor import WriteResult`（併入既有 import）與 `from .snapshot import Snapshot`，並把 `"Snapshot"`、`"WriteResult"` 加入 `__all__`。

- [ ] **Step 5: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過

---

### Task 5: PELB 匯入匯出

**Files:**
- Modify: `src/dexmart/snapshot.py`, `src/dexmart/motor.py`, `src/dexmart/__init__.py`, `tests/test_snapshot.py`

**Interfaces:**
- Produces:
  - `dexmart.snapshot.PELB_COLUMNS = ("eep", "default", "max", "min", "ram")`（對應檔案欄 value、def、max、min、Ram）
  - `load_pelb(path) -> dict[str, Snapshot]`：保留全部列，含 10～12 組
  - `save_pelb(path, snapshots: dict[str, Snapshot]) -> None`：只寫 01～09 組
  - `Motor.read_pelb_columns() -> dict[str, Snapshot]`：五個 target 各讀一次

- [ ] **Step 1: 在 `tests/test_snapshot.py` 末尾加失敗測試**

```python
from pathlib import Path

from dexmart.snapshot import PELB_COLUMNS, load_pelb, save_pelb

PELB_SAMPLE = (
    "\tvalue\t\tdef\t\tmax\t\tmin\t\tRam\r\n"
    "01-01:\t28\t\t28\t\t65535\t\t0\t\t28\r\n"
    "01-11:\t0\t\t6\t\t6\t\t0\t\t0\r\n"
    "\tvalue\t\tdef\t\tmax\t\tmin\t\tRam\r\n"
    "10-01:\t4\t\t0\t\t0\t\t0\t\t0\r\n"
)  # rows copied from 中研院機器狗/docs/evidence/106.PELB
REAL_PELB = Path("/home/ben.chang@dexmart.local/桌面/Dexmart/中研院機器狗/docs/evidence/106.PELB")


def test_load_pelb_sample(tmp_path):
    path = tmp_path / "a.PELB"
    path.write_bytes(PELB_SAMPLE.encode("ascii"))
    snaps = load_pelb(path)
    assert set(snaps) == set(PELB_COLUMNS)
    assert snaps["eep"].values == {"01-01": 28, "01-11": 0, "10-01": 4}
    assert (snaps["default"].values["01-11"], snaps["max"].values["01-11"]) == (6, 6)
    assert snaps["ram"].writable_values() == {"01-01": 28, "01-11": 0}


@pytest.mark.parametrize(
    "bad, match",
    [
        ("01-01:\t28\t\t28\r\n01-01:\t1\t\t1\t\t1\t\t1\t\t1\r\n", ":1:"),
        ("01-01:\t28\t\t28\t\t65535\t\t0\t\t28\r\n01-01:\t28\t\t28\t\t65535\t\t0\t\t28\r\n", "duplicate"),
        ("hello\r\n", ":1:"),
        ("01-01:\t-1\t\t28\t\t65535\t\t0\t\t28\r\n", ":1:"),
    ],
)
def test_load_pelb_rejects_bad_files(tmp_path, bad, match):
    path = tmp_path / "bad.PELB"
    path.write_bytes(bad.encode("ascii"))
    with pytest.raises(ConfigError, match=match):
        load_pelb(path)


@pytest.mark.skipif(not REAL_PELB.is_file(), reason="evidence file not on this machine")
def test_load_real_106_pelb():
    snaps = load_pelb(REAL_PELB)
    assert len(snaps["eep"].values) == 384
    assert snaps["eep"].values["09-19"] == 6 and snaps["ram"].values["07-23"] == 32
    assert len(snaps["eep"].writable_values()) == 288


def test_pelb_roundtrip_from_drive(bench, tmp_path):
    motor, drive, *_ = bench
    drive.ram[(1, 4)] = 4000
    columns = motor.read_pelb_columns()
    save_pelb(tmp_path / "out.PELB", columns)
    raw = (tmp_path / "out.PELB").read_bytes()
    assert raw.count(b"\tvalue\t\tdef\t\tmax\t\tmin\t\tRam\r\n") == 9 and raw.endswith(b"\r\n")
    back = load_pelb(tmp_path / "out.PELB")
    assert all(back[c].values == columns[c].values for c in PELB_COLUMNS)
    assert back["ram"].values["01-04"] == 4000


def test_save_pelb_needs_every_column(tmp_path):
    with pytest.raises(ConfigError, match="missing"):
        save_pelb(tmp_path / "x.PELB", {"eep": Snapshot("eep", {})})
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_snapshot.py`
Expected: FAIL，`ImportError: cannot import name 'PELB_COLUMNS'`

- [ ] **Step 3: 在 `src/dexmart/snapshot.py` 加入 PELB**

imports 加入 `import re` 與 `from .errors import ConfigError`；module docstring 改為 `"""Parameter snapshots: diff, JSON, and A_HMI .PELB files."""`。在檔尾加入：
```python
# File columns value/def/max/min/Ram. 'value' is taken as EEP and 'Ram' as RAM (spec A §6; UNKNOWN until checked).
PELB_COLUMNS = ("eep", "default", "max", "min", "ram")
_PELB_HEADER = "\tvalue\t\tdef\t\tmax\t\tmin\t\tRam"
_PELB_ROW = re.compile(r"(\d\d)-(\d\d):")


def load_pelb(path) -> dict[str, Snapshot]:
    """Read an A_HMI .PELB file into one Snapshot per column. Rows of groups 10..12 are kept."""
    columns: dict[str, dict[str, int]] = {name: {} for name in PELB_COLUMNS}
    text = Path(path).read_bytes().decode("ascii")
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.split() == ["value", "def", "max", "min", "Ram"]:
            continue
        parts = line.split("\t")
        m = _PELB_ROW.fullmatch(parts[0])
        fields = [p for p in parts[1:] if p != ""]
        if not m or len(fields) != len(PELB_COLUMNS) or not all(f.isdigit() for f in fields):
            raise ConfigError(f"{path}:{number}: not a PELB row: {line!r}")
        pid = f"{m[1]}-{m[2]}"
        if pid in columns["eep"]:
            raise ConfigError(f"{path}:{number}: duplicate {pid}")
        for name, field in zip(PELB_COLUMNS, fields):
            columns[name][pid] = int(field)
    return {name: Snapshot(name, values) for name, values in columns.items()}


def save_pelb(path, snapshots: dict[str, Snapshot]) -> None:
    """Write groups 01..09 in A_HMI layout: a header line before each group, CRLF line ends."""
    missing = [name for name in PELB_COLUMNS if name not in snapshots]
    if missing:
        raise ConfigError(f"PELB needs every column; missing {missing}")
    lines = []
    for group in range(1, 10):
        lines.append(_PELB_HEADER)
        for item in range(1, 33):
            pid = f"{group:02d}-{item:02d}"
            try:
                row = [snapshots[name].values[pid] for name in PELB_COLUMNS]
            except KeyError:
                raise ConfigError(f"snapshots have no value for {pid}") from None
            lines.append(f"{pid}:\t" + "\t\t".join(str(v) for v in row))
    Path(path).write_bytes(("\r\n".join(lines) + "\r\n").encode("ascii"))
```

在 `src/dexmart/motor.py` 的 `read_all` 之後加入：
```python
    def read_pelb_columns(self) -> dict[str, Snapshot]:
        """eep, default, max, min and ram snapshots, as save_pelb() needs them."""
        from .snapshot import PELB_COLUMNS

        return {target: self.read_all(target) for target in PELB_COLUMNS}
```

在 `src/dexmart/__init__.py` 把 snapshot import 改為 `from .snapshot import Snapshot, load_pelb, save_pelb`，並把 `"load_pelb"`、`"save_pelb"` 加入 `__all__`。

- [ ] **Step 4: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過（本機有 106.PELB，`test_load_real_106_pelb` 會實際執行）

---

### Task 6: 300Ah 維修命令與 Net IO

**Files:**
- Modify: `src/dexmart/motor.py`
- Create: `tests/test_monitor_features.py`

**Interfaces:**
- Produces:
  - `Motor.alarm_reset()`、`Motor.configure(*, confirm=False)`、`Motor.clear_alarm_history(*, confirm=False)`、`Motor.clear_com_error_history(*, confirm=False)`
  - `Motor.read_net_io() -> tuple[int, int]`、`Motor.write_net_io(x: int, *, confirm=False)`
  - 模組常數 `MAINTENANCE_INDEX = 0x300A`、`ALARM_RESET = 0x0000`、`CLEAR_ALARM_HISTORY = 0x0022`、`CLEAR_COM_ERROR_HISTORY = 0x0026`、`CONFIGURE = 0x0027`、`NET_IO_X = 0x3014`、`NET_IO_Y = 0x301E`

- [ ] **Step 1: 寫失敗測試 `tests/test_monitor_features.py`**

```python
import pytest

from dexmart.errors import ConfigError, SafetyError
from dexmart.models import get_model, load_params
from dexmart.motor import Motor


def test_alarm_reset_and_history_clears(bench):
    motor, drive, *_ = bench
    drive.error_code = 0xA
    motor.alarm_reset()
    assert drive.maintenance == [0x0000] and drive.error_code == 0
    for call in (motor.clear_alarm_history, motor.clear_com_error_history, motor.configure):
        with pytest.raises(SafetyError, match="confirm"):
            call()
    motor.clear_alarm_history(confirm=True)
    motor.clear_com_error_history(confirm=True)
    assert drive.maintenance == [0x0000, 0x0022, 0x0026]


def test_configure_clears_prepare(bench):
    motor, drive, *_ = bench
    motor.prepare()
    motor.configure(confirm=True)
    assert drive.maintenance == [0x0027] and motor.limits is None


def test_maintenance_needs_verified_firmware(bench):
    _, drive, transport, session = bench
    motor = Motor(session, 6, get_model("PJI106"), load_params())
    with pytest.raises(SafetyError, match="verified_firmware"):
        motor.alarm_reset()
    with pytest.raises(SafetyError, match="verified_firmware"):
        motor.write_net_io(1, confirm=True)
    assert drive.maintenance == [] and drive.od[(0x3014, 0)] == 0


def test_net_io(bench):
    motor, drive, *_ = bench
    drive.od[(0x301E, 0)] = 5
    assert motor.read_net_io() == (0, 5)
    with pytest.raises(SafetyError, match="confirm"):
        motor.write_net_io(3)
    with pytest.raises(ConfigError):
        motor.write_net_io(0x10000, confirm=True)
    motor.write_net_io(3, confirm=True)
    assert drive.od[(0x3014, 0)] == 3
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_monitor_features.py`
Expected: FAIL，`AttributeError: 'Motor' object has no attribute 'alarm_reset'`

- [ ] **Step 3: 在 `src/dexmart/motor.py` 加入**

模組常數（放在 `LIMIT_PARAMS` 下方）：
```python
MAINTENANCE_INDEX = 0x300A  # CANopen v8 §14.3, write-only, sub 00h
ALARM_RESET, CLEAR_ALARM_HISTORY, CLEAR_COM_ERROR_HISTORY, CONFIGURE = 0x0000, 0x0022, 0x0026, 0x0027
NET_IO_X, NET_IO_Y = 0x3014, 0x301E  # VAR objects, sub 00h
```
在 `read_pelb_columns` 之後加入：
```python
    # maintenance (300Ah) and Net IO
    def _maintenance(self, code: int, *, invalidate: bool = False) -> None:
        with self._op_lock:
            self._require_verified()
            if invalidate:
                with self._cond:
                    self._limits = None
            self._sdo.write_u16(MAINTENANCE_INDEX, 0, code)

    def alarm_reset(self) -> None:
        self._maintenance(ALARM_RESET)

    def configure(self, *, confirm: bool = False) -> None:
        """Send Configure (0027h). Its exact effect on RAM/EEP is UNKNOWN; prepare() is cleared."""
        if not confirm:
            raise SafetyError("configure needs confirm=True")
        self._maintenance(CONFIGURE, invalidate=True)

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
            self._require_verified()
            self._sdo.write_u16(NET_IO_X, 0, x)
```

- [ ] **Step 4: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh`
Expected: 全部通過

---

### Task 7: 監控、履歷、Dynamic、診斷

**Files:**
- Create: `src/dexmart/monitor.py`
- Modify: `src/dexmart/motor.py`, `src/dexmart/__init__.py`, `tests/test_monitor_features.py`

**Interfaces:**
- Consumes: `DataItem`、`DiagItem`、`modbus_to_sdo`、`SdoClient.read_u16`
- Produces:
  - `dexmart.monitor.Reading(key, name, raw, value, description)`、`DiagReading(key, name, group, raw: int | None, value: int | None, description, source)`
  - `read_items(sdo, items) -> dict[str, Reading]`（略過 name 為 `"-"` 的項目）、`read_diagnosis(sdo, items) -> list[DiagReading]`
  - `Motor.read_monitor()`、`read_monitor_engineer()`、`read_alarm_history()`、`read_com_error_history()` 回傳 `dict[str, Reading]`；`read_warning_history_raw() -> list[int]`；`read_diagnosis() -> list[DiagReading]`；`read_dynamic(page) -> dict[str, Reading]`

- [ ] **Step 1: 在 `tests/test_monitor_features.py` 末尾加失敗測試**

```python
def test_monitor_user_and_engineer(bench):
    motor, drive, *_ = bench
    drive.od[(0x3046, 5)] = 0xFFF6  # Data05 M1 current speed, Signed in the OMS2 file
    drive.od[(0x3046, 1)] = 2
    monitor = motor.read_monitor()
    assert len(monitor) == 32
    assert (monitor["Data05"].name, monitor["Data05"].raw, monitor["Data05"].value) == ("M1: 當前轉速", 0xFFF6, -10)
    assert monitor["Data01"].value == 2
    drive.od[(0x3049, 1)] = 7
    assert motor.read_monitor_engineer()["Data01"].value == 7


def test_histories(bench):
    motor, drive, *_ = bench
    drive.od[(0x3033, 1)] = 4
    drive.od[(0x3048, 2)] = 0x85
    drive.od[(0x3047, 3)] = 9
    assert motor.read_alarm_history()["Data01"].value == 4
    assert motor.read_com_error_history()["Data02"].value == 0x85
    assert motor.read_warning_history_raw()[2] == 9


def test_dynamic_page_select_keeps_mit_prepared(bench):
    motor, drive, *_ = bench
    motor.prepare()
    drive.dynamic_pages[2] = list(range(100, 132))
    page = motor.read_dynamic(2)
    assert drive.ram[(9, 17)] == 2
    assert all(r.raw == 100 + int(k[4:]) - 1 for k, r in page.items())
    assert motor.limits is not None  # page select does not clear prepare()
    motor.send_mit(0, 0, 0, 0, 0)


def test_dynamic_page_limits(bench):
    motor, *_ = bench
    with pytest.raises(ConfigError, match="outside 0..3"):
        motor.read_dynamic(4)  # file allows 09-17 = 0..3
    with pytest.raises(ConfigError, match="page"):
        motor.read_dynamic(11)


def test_diagnosis_marks_unmapped_registers(bench):
    motor, drive, *_ = bench
    drive.od[(0x3046, 5)] = 0xFFF6
    diag = {d.key: d for d in motor.read_diagnosis()}
    assert diag["Diag05"].value == -10  # 4604h, Signed
    assert diag["Diag07"].raw == drive.ram[(1, 11)]  # 3D0Ah = RAM 01-11
    assert diag["Diag16"].raw is None and diag["Diag16"].value is None  # 4200h: no CANopen mapping
```

- [ ] **Step 2: 執行，確認失敗**

Run: `env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_monitor_features.py`
Expected: FAIL，`AttributeError: 'Motor' object has no attribute 'read_monitor'`

- [ ] **Step 3: 實作 `src/dexmart/monitor.py`**

```python
"""Read data registers described by a DRIVERLIST .ddi2 file: monitor, history, dynamic pages, diagnosis."""

from dataclasses import dataclass

from .driverlist import DataItem, DiagItem, modbus_to_sdo
from .errors import ConfigError


@dataclass(frozen=True)
class Reading:
    key: str
    name: str
    raw: int
    value: int  # raw decoded as signed or unsigned per the .ddi2 file; units are in `description`
    description: str


@dataclass(frozen=True)
class DiagReading:
    key: str
    name: str
    group: str
    raw: int | None  # None when the register has no CANopen mapping
    value: int | None
    description: str
    source: str


def read_items(sdo, items: list[DataItem]) -> dict[str, Reading]:
    out = {}
    for item in items:
        if item.name == "-":  # not present on this page
            continue
        raw = sdo.read_u16(*modbus_to_sdo(item.modbus))
        out[item.key] = Reading(item.key, item.name, raw, item.decode(raw), item.description)
    return out


def read_diagnosis(sdo, items: list[DiagItem]) -> list[DiagReading]:
    out = []
    for d in items:
        try:
            address = modbus_to_sdo(d.modbus)
        except ConfigError:
            out.append(DiagReading(d.key, d.name, d.group, None, None, d.description, d.source))
            continue
        raw = sdo.read_u16(*address)
        value = raw - 0x10000 if d.signed and raw & 0x8000 else raw
        out.append(DiagReading(d.key, d.name, d.group, raw, value, d.description, d.source))
    return out
```

- [ ] **Step 4: 在 `src/dexmart/motor.py` 加入監控方法**

imports 加入 `from . import monitor as _monitor`。在 `write_net_io` 之後加入：
```python
    # monitoring (.ddi2 pages)
    def read_monitor(self) -> dict[str, "_monitor.Reading"]:
        return _monitor.read_items(self._sdo, self._require_driver().monitor_user)

    def read_monitor_engineer(self) -> dict[str, "_monitor.Reading"]:
        return _monitor.read_items(self._sdo, self._require_driver().monitor_engineer)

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
        if self.read_raw("09-17", "ram") != page:
            self._write("09-17", page, "ram", confirm=False, invalidate=False)
        return _monitor.read_items(self._sdo, driver.dynamic[page])
```

在 `src/dexmart/__init__.py` 加入 `from .monitor import DiagReading, Reading`，並把兩者加入 `__all__`。

- [ ] **Step 5: 執行檢查點**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh && bash scripts/check-vcan.sh`
Expected: mock 全部通過；vcan `1 passed`

---

### Task 8: 文件與最終驗證

**Files:**
- Modify: `README.md`, `CLAUDE.md`, `docs/ACCEPTANCE.md`, `docs/superpowers/specs/2026-10-02-dexmart-sdk-a-params-monitor-design.md`

- [ ] **Step 1: spec A 補記規劃時的 rulings**

在 spec A §6 的「API 規則」末尾加入：
```markdown
- 讀取另有唯讀 target `default`、`max`、`min`（300Bh、3015h、301Fh，CANopen v8 §8.2），用來產生與 A_HMI 相同的 PELB；寫入範圍檢查仍用參數檔（plan A ruling）。
- 有 bit mask 的參數（05-30），範圍只檢查 `raw & mask`，遮罩外的位元必須維持驅動器現值（plan A ruling）。
```

- [ ] **Step 2: README 新增「A_HMI 對等功能」一節**（繁體中文，放在「安全規則」之前），內容：

````markdown
## 參數與監控（A_HMI 對等功能）

SDK 依驅動器韌體自動選用 A_HMI 參數檔（OMS2 → PJI106、OMS1 → PJI78、OMJ1 → PJI57），讀寫時一律指定 `"ram"` 或 `"eep"`。

```python
m.param_info("01-04")                 # 名稱、說明、Max/Min、Apply、Lv
m.read_param("01-04", "ram")
m.write_raw("01-04", 4000, "ram")     # 依參數檔 Max/Min 檢查，寫後讀回
snap = m.read_all("eep")              # 01～09 組 288 項
m.write_many(snap.writable_values(), "eep", confirm=True)
save_pelb("backup.PELB", m.read_pelb_columns())
m.read_monitor(); m.read_alarm_history(); m.read_dynamic(0); m.read_diagnosis()
m.alarm_reset(); m.configure(confirm=True)
```

- 參數檔內的參數都可寫，範圍依檔案 Max／Min，與 A_HMI 相同；標「保留」的列只能寫 0。MIT 相關參數（07-23～25 等）以 MIT v7 為準。
- 韌體沒有相符的參數檔時，只能用 `read_raw()` 讀取，但 MIT 控制照常可用。
- `read_dynamic()` 會寫 RAM 09-17 選頁，但不會清除 `prepare()`。
````

同時把 README「安全規則」表中的「寫 RAM：只限 `params.json` 白名單…」這一列改為「寫 RAM：依參數檔 Max／Min，寫後讀回核對」，並在表中加一列「Configure、清除履歷、寫 Net IO：需要 `confirm=True`」。

- [ ] **Step 3: CLAUDE.md 的 Architecture 加三行**

```markdown
- `driverlist.py` parses the bundled A_HMI files (`data/driverlist/*.mdi2|ddi2`) and maps Modbus registers to CANopen (`0x3000+high`, sub `low+1`). The file is chosen by exact firmware match (`OMS2MD1V100b…` → `OMS2MD1_V0100`); no match means raw access only.
- `catalog.py` merges a file with `params.json`. File Max/Min apply. Only rows the file marks reserved take the overlay range, and the 01-11 enum overrides the stale OMS2/OMJ1 max. Every parameter in the file is writable, the same as A_HMI.
- `snapshot.py` (JSON, PELB) and `monitor.py` (monitor, history, dynamic, diagnosis) are thin; `Motor` keeps all safety checks, including `confirm=True` for EEP, configure, history clears and Net IO writes.
```
並把 Architecture 中「whitelist plus read-back on writes」改為「DRIVERLIST range plus read-back on writes」。

- [ ] **Step 4: ACCEPTANCE.md 補上子專案 A 的項目**

A 部分（唯讀）加入：
```markdown
6. `read_all("ram")`、`read_all("eep")`、`read_all("default")`、`read_all("max")`、`read_all("min")`，以及 `read_monitor()`、`read_monitor_engineer()`、`read_alarm_history()`、`read_com_error_history()`、`read_warning_history_raw()`、`read_diagnosis()`、`read_net_io()`。與 A_HMI 同時讀到的數值比對。
7. 用 `save_pelb()` 產生 PELB，再用 A_HMI 開啟，確認格式相容（只有 01～09 組）。
```
B 部分（操作員）加入：
```markdown
10. 寫一個 Apply = C 的參數到 RAM，觀察不按 Configure 是否已生效；接著執行 `configure(confirm=True)`，再讀 RAM 與 EEP，確認 Configure 是存 EEP、套用 RAM，還是兩者都做。
11. 寫一個 Apply = D 的參數，確認是否立即生效。
12. 寫 EEP 後立即讀回，確認是否反映；若不反映，記錄需要 Configure 或重新上電。
13. `read_dynamic(0..3)`：確認選頁是否需要 Configure（09-17 的 Apply 為 C）。
14. `alarm_reset()`：製造一個可恢復的 alarm 後執行，確認已清除。
15. `write_net_io()`：只在確認 09-01～15 沒有設成會讓馬達動作的功能時執行。
```
已知文件疑點加入：
```markdown
- OMS2 與 OMJ1 的參數檔早於 MIT 韌體：01-29～31、05-30、07-23～25 標「保留」，01-11 Max 為 5，與實機不符。
- 09-19 Node ID：參數檔 Max 為 32，MIT v7 的 motor_id 可到 0x6F。
- 09-17 頁數：mdi2 Max 為 3，ddi2 有 11 頁。
```

- [ ] **Step 5: 最終驗證**

Run: `.venv/bin/ruff format src tests && bash scripts/check.sh && bash scripts/check-vcan.sh`
Expected: mock 全部通過；vcan `1 passed`。

- [ ] **Step 6: 交 `reviewer` agent（Opus）審查子專案 A 的全部變更**

審查時附上本 plan 的 Review Focus，以及 ledger 中的 rulings。審查結果經重新分級後處理：Critical／Important 以 RED→GREEN 修正，Minor 記入 ledger。回報時分開列出 mock、vcan 與實機項目；實機項目全部未驗證。
