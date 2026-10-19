# driverlist 自動辨識與連線診斷（1.1.0）實作計畫

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 加 A_HMI 設定檔到 exe 旁 `driverlist/` 就能讀寫該韌體；node 有回應就上線；每次掃描／連線寫日誌。

**Architecture:** `driverlist.py` 改為掃描外部＋內建資料夾、以檔頭比對韌體字串。`motor.py` 把 SDO 寫入閘門從 `verified_firmware` 改為「有 driverlist 檔或已驗證」，`verified_firmware` 只留給三個 `prepare()`。HMI 連線改用 1001h 判上線、識別字串容錯、依 device name 選型號，並以 stdlib `logging` 寫檔。

**Tech Stack:** Python 3.11+ stdlib only（SDK）、tkinter（HMI）、pytest、ruff、PyInstaller（Wine）。

**Spec:** `docs/superpowers/specs/2026-10-16-driverlist-auto-recognition-design.md`

## Global Constraints

- SDK 只用標準函式庫；程式與註解英文，使用者文件繁體中文。
- 測試指令：`bash scripts/check.sh`（ruff check + format check + pytest）；單一測試 `bash scripts/check.sh tests/test_x.py::test_y`。改完先 `.venv/bin/ruff format src tests`。
- 每個 HMI `T("...")` 新字串都要在 `src/dexmart_hmi/strings.py` 的 `TABLE` 加 (zh_CN, en) 列（`tests/test_hmi.py` 檢查）。
- 不新增外部依賴；`Motor` 的安全規則只在 `motor.py`。
- 不在實機上做任何寫入；mock 成功不是實機驗證，文件要標 UNKNOWN。
- Commit 只在全部任務、審查完成後由主模型做（spec #9）。

## Review Focus

1. 外部資料夾有壞檔（非 CSV、缺檔頭）時連線不得崩潰：跳過並記到 `problems`，日誌與資訊視窗看得到。→ Task 1 測試 `test_bad_external_file_is_skipped_and_reported`。
2. 已驗證韌體但沒有檔（`test_firmware_without_driver_file_is_raw_only`）行為不變：`prepare()` 可、`write_param` 丟 `ConfigError`。→ Task 2 保留該測試。
3. 1008h 讀失敗但 100Ah 成功：仍要找到 driverlist、型號用對話框選的、可寫參數。→ Task 2 `test_identity_partial_failure_keeps_firmware`。
4. 掃描時 node 回 SDO abort（例如 1001h 不存在）仍算存在。→ Task 3 `test_probe_node_counts_abort_as_alive`。
5. 日誌目錄不可寫（唯讀媒體）時 HMI 照常啟動。→ Task 5 `test_log_dir_unwritable_does_not_stop_app`。

---

### Task 1: driverlist 掃描資料夾、檔頭比對、ddi2 可選

**Files:**
- Modify: `src/dexmart/driverlist.py:13-14, 78-91, 185-207`
- Test: `tests/test_driverlist.py`

**Interfaces:**
- Produces:
  - `EXTERNAL_DIR: Path`（module 變數；frozen → `Path(sys.executable).parent / "driverlist"`，否則 `Path("driverlist")`；測試 monkeypatch）
  - `@dataclass(frozen=True) class FileSet: model: str; fw: str; version: int; mdi2: Path | Traversable; ddi2: Path | Traversable | None; origin: str`（origin = `"external"` 或 `"bundled"`）
  - `@dataclass class ScanResult: files: dict[tuple[str, str, int], FileSet]; problems: list[str]`
  - `scan_files(external: Path | None = None) -> ScanResult`：先掃 `external`（預設 `EXTERNAL_DIR`；不存在就略過）再掃內建，外部同 key 蓋內建；外部內同 key 兩次 → `ConfigError(f"duplicate driver file for {model}{fw} V{version:04d}: {a} and {b}")`；讀不了或檔頭缺 `Model`/`FW`/`Version` 的 `.mdi2` 記到 `problems`（`f"{path}: {reason}"`）並跳過。只看副檔名 `.mdi2`（不分大小寫）；同目錄同 stem 的 `.ddi2` 配對。
  - `firmware_matches(firmware: str, model: str, fw: str, version: int) -> bool`：`re.match(rf"{re.escape(model)}{re.escape(fw)}V0*{version}(?!\d)", firmware)`。
  - `driver_file_for(firmware: str, external: Path | None = None) -> DriverFile | None`（簽名擴充，舊呼叫相容）。
  - `load_driver_file(model, fw, version, external=None) -> DriverFile | None`（保留，改走 `scan_files`）。
  - `DriverFile` 新欄位：`origin: str = ""`、`source: str = ""`（mdi2 路徑或內建檔名）、`has_ddi2: bool = True`；`dynamic`／`monitor_user`／`monitor_engineer`／`alarm_history`／`com_error_history`／`diagnosis` 給空預設（`field(default_factory=...)`），缺 ddi2 時全空且 `has_ddi2=False`。
  - `parse_firmware` 保留不改（既有測試）。

- [x] **Step 1: 寫失敗測試**（加到 `tests/test_driverlist.py`）

```python
def _copy_bundled(tmp_path, stem_from, stem_to, ddi2=True):
    src = files("dexmart").joinpath("data", "driverlist")
    (tmp_path / f"{stem_to}.mdi2").write_text(src.joinpath(f"{stem_from}.mdi2").read_text(encoding="utf-8-sig"), encoding="utf-8")
    if ddi2:
        (tmp_path / f"{stem_to}.ddi2").write_text(src.joinpath(f"{stem_from}.ddi2").read_text(encoding="utf-8-sig"), encoding="utf-8")

def test_external_file_matches_by_header_not_name(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "whatever (1)")
    d = driver_file_for("OMS2MD1V100b 2026070210T11", external=tmp_path)
    assert (d.origin, d.has_ddi2) == ("external", True) and d.source.endswith("whatever (1).mdi2")

def test_external_overrides_bundled_and_mdi2_only_is_accepted(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "x", ddi2=False)
    d = driver_file_for("OMS2MD1V100b", external=tmp_path)
    assert d.origin == "external" and not d.has_ddi2 and d.dynamic == {} and d.diagnosis == []
    assert len(d.params) == 288

def test_duplicate_external_header_is_an_error(tmp_path):
    _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "a"); _copy_bundled(tmp_path, "OMS2MD1_V0100_Note_CH", "b")
    with pytest.raises(ConfigError, match="duplicate"):
        scan_files(tmp_path)

def test_bad_external_file_is_skipped_and_reported(tmp_path):
    (tmp_path / "junk.mdi2").write_text("not,a,header\n", encoding="utf-8")
    r = scan_files(tmp_path)
    assert ("OMS2", "MD1", 100) in r.files and r.problems and "junk.mdi2" in r.problems[0]

def test_other_series_firmware_matches_its_header(tmp_path):
    text = files("dexmart").joinpath("data", "driverlist", "OMS2MD1_V0100_Note_CH.mdi2").read_text(encoding="utf-8-sig")
    (tmp_path / "m01.mdi2").write_text(text.replace("OMS2", "M01", 1).replace("MD1", "VDU1", 1).replace("Version,100", "Version,200", 1), encoding="utf-8")
    assert driver_file_for("M01VDU1V0200b 2023120610 ", external=tmp_path) is not None
    assert driver_file_for("M01VDU1V02000", external=tmp_path) is None  # (?!\d)

def test_missing_external_dir_falls_back_to_bundled(tmp_path):
    assert driver_file_for("OMJ1MD1V0100", external=tmp_path / "none").origin == "bundled"
```

先用 `sed -n 1,12p` 確認 mdi2 檔頭列的實際寫法（`Model,OMS2` / `FW,MD1` / `Version,100`），依實際文字調整 `replace()`。

- [x] **Step 2: 跑測試確認失敗**

Run: `bash scripts/check.sh tests/test_driverlist.py`
Expected: FAIL（`ImportError: scan_files` 等）

- [x] **Step 3: 實作**：`_header()` 改成容錯版本回傳 `None`（缺鍵／非整數）；`_scan_dir(dir, origin) -> dict`；`scan_files`；`driver_file_for`／`load_driver_file` 改走它；`DriverFile` 欄位預設。內建目錄仍用 `files("dexmart").joinpath("data", "driverlist").iterdir()`。

- [x] **Step 4: 全部 driverlist 測試通過**

Run: `bash scripts/check.sh tests/test_driverlist.py tests/test_catalog.py tests/test_params_models.py`
Expected: PASS

---

### Task 2: 閘門分層、型號依 device name、識別容錯

**Files:**
- Modify: `src/dexmart/models.py`（加函式）、`src/dexmart/motor.py:56-60, 198-245, 276-287`、`src/dexmart/transport/mock.py`（若缺字串索引不回 abort 則補）
- Test: `tests/test_motor.py`、`tests/test_params_models.py`

**Interfaces:**
- Consumes: Task 1 `driver_file_for(firmware)`、`DriverFile.has_ddi2`。
- Produces:
  - `models.model_for_device(device_name: str) -> ModelSpec | None`：第一個 `device_names` 含該字串的型號。
  - `Identity` 不變；新常數 `motor.UNKNOWN = "UNKNOWN"`。
  - `Motor.identity`：三個索引各自讀；`SdoAbortError`／`SdoProtocolError` → 該欄 `UNKNOWN`，原因存 `Motor.identity_errors: dict[str, str]`（鍵 `"1008h"`／`"1009h"`／`"100Ah"`）；`SdoTimeoutError` 照舊往上丟且不快取。
  - `Motor.verified -> bool`：device_names（非空時）與 verified_firmware 都符合；不丟例外。`_require_verified()` 內容不變。
  - `Motor.driver`：100Ah 為 `UNKNOWN` 時直接 `None`（不掃檔）。
  - `Motor._check_writable()`：session／blocked 檢查後改為 `if self.driver is None and not self.verified: raise ConfigError(f"node {n}: no DRIVERLIST file for firmware {fw!r} and firmware not verified; SDO writes are refused")`。不再呼叫 `_require_verified()`。
  - `prepare()`（motor）、`multidrive.py:99`、`cia402.py:217` 維持 `_require_verified()`。
  - `monitor`／`diagnosis` 讀取在 `has_ddi2=False` 時丟 `ConfigError("... no .ddi2 data file")`（`_require_driver` 之後加一個 `_require_data_file()`，用於 `read_monitor*`、`read_*_history`、`read_diagnosis`、`read_dynamic`）。

- [x] **Step 1: 寫失敗測試**

```python
# tests/test_params_models.py
def test_model_for_device():
    from dexmart.models import model_for_device
    assert model_for_device("01-OMS2C-N015RE").name == "PJI106"
    assert model_for_device("nope") is None

# tests/test_motor.py — 改寫既有 test_unverified_firmware_is_read_only
def test_unverified_firmware_with_driver_file_can_write_but_not_control(bench):
    _, drive, _, session = bench
    motor = Motor(session, 6, replace(get_model("PJI106"), verified_firmware=()), load_params())
    assert not motor.verified
    assert motor.write_raw("01-04", 4000, "ram") == 4000 and drive.ram[(1, 4)] == 4000
    motor.configure(confirm=True)
    with pytest.raises(SafetyError, match="verified_firmware"):
        motor.prepare()

def test_unknown_firmware_without_file_refuses_every_write(bench, verified_model):
    _, _, _, session = bench
    from dexmart.transport.mock import MockDrive
    session.transport.drives[7] = MockDrive(7, firmware_version="ZZZ9MD1V999")
    motor = Motor(session, 7, replace(verified_model, verified_firmware=()), load_params())
    assert motor.driver is None and motor.read_raw("01-04", "ram") == motor.read_raw("01-04", "ram")
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.write_net_io(0, confirm=True)
    with pytest.raises(ConfigError, match="no DRIVERLIST file"):
        motor.configure(confirm=True)

def test_identity_partial_failure_keeps_firmware(bench, verified_model):
    _, drive, _, session = bench
    del drive.strings[0x1008]          # mock answers SDO abort for a missing string object (check mock.py; add if not)
    motor = Motor(session, 6, verified_model, load_params())
    ident = motor.identity
    assert ident.device_name == "UNKNOWN" and ident.firmware_version.startswith("OMS2MD1V100b")
    assert "1008h" in motor.identity_errors and motor.driver is not None
    assert motor.write_raw("01-04", 4000, "ram") == 4000

def test_identity_timeout_still_raises(bench, verified_model):
    _, _, transport, session = bench
    del transport.drives[6]
    with pytest.raises(SdoTimeoutError):
        Motor(session, 6, verified_model, load_params()).identity

def test_mdi2_only_driver_refuses_monitor(bench, verified_model, tmp_path, monkeypatch):
    # copy only the mdi2 to tmp_path (helper from test_driverlist), monkeypatch dexmart.driverlist.EXTERNAL_DIR
    ...
    with pytest.raises(ConfigError, match="ddi2"):
        motor.read_monitor()
    assert motor.read_param("01-04", "ram") is not None
```

既有 `test_firmware_without_driver_file_is_raw_only`（已驗證、無檔）必須維持通過。

- [x] **Step 2: 跑測試確認失敗**

Run: `bash scripts/check.sh tests/test_motor.py tests/test_params_models.py`
Expected: 新測試 FAIL

- [x] **Step 3: 實作**（上方介面）。`mock.py`：確認缺 `strings[index]` 時 SDO upload 回 abort `0x06020000`（object does not exist）；若回逾時或 KeyError，改為 abort。

- [x] **Step 4: 全套測試通過**

Run: `bash scripts/check.sh`
Expected: PASS（`test_monitor_features.py:30`、`test_hmi.py:550` 等依賴舊閘門的測試若失敗，依新規則調整斷言，並在測試註解寫原因）

---

### Task 3: Controller.probe_node 與掃描 1–32

**Files:**
- Modify: `src/dexmart/controller.py`（`add_motor` 之後加方法）、`src/dexmart_hmi/app.py:177-196`
- Test: `tests/test_controller.py`（若無此檔則 `tests/test_motor.py` 的 `rig` fixture）、`tests/test_hmi.py`

**Interfaces:**
- Produces: `Controller.probe_node(node: int) -> bool`：用 `SdoClient(self._session.sdo_exchange, node, self._session.node_lock(node), send=self._session.sdo_send, upload_retries=0).read_u8(0x1001, 0)`；`SdoAbortError`／`SdoProtocolError` → `True`（node 有回）、`SdoTimeoutError` → `False`。不建立 Motor、不訂閱。
- `app.SCAN_NODES = list(range(1, 33))`；`scan_nodes` 改用 `controller.probe_node(n)`，不再 `add_motor`。docstring 與 `_scan` 的 ponytail 註解改成實際上限（32 × 0.1 s ≈ 3.2 s／通道）。

- [x] **Step 1: 失敗測試**

```python
def test_probe_node_counts_abort_as_alive(rig):
    controller, _, drive = rig
    assert controller.probe_node(6) is True
    drive.od.pop((0x1001, 0), None)  # check MockDrive: how 1001h is served; make it abort if removable
    assert controller.probe_node(6) is True
    assert controller.probe_node(9) is False

def test_scan_finds_nodes_above_15(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod
    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [MockDrive(6), MockDrive(20)])
    assert app_mod.scan_nodes({**app.settings, "sdo_timeout": 0.1}) == [6, 20]
```

- [x] **Step 2: 確認失敗** — Run: `bash scripts/check.sh tests/test_hmi.py -k scan`
- [x] **Step 3: 實作**
- [x] **Step 4: 通過** — Run: `bash scripts/check.sh tests/test_hmi.py tests/test_motor.py`

---

### Task 4: HMI 連線：1001h 判上線、型號自動、頁面訊息、資訊視窗

**Files:**
- Modify: `src/dexmart_hmi/app.py:628-690, 803-832`（connect、`_show_connection`、`show_info`）、`src/dexmart_hmi/pages.py:266-270, 616-620, 644-656, 893-900`、`src/dexmart_hmi/strings.py`
- Test: `tests/test_hmi.py`

**Interfaces:**
- Consumes: Task 2 `model_for_device`、`Motor.verified`、`Motor.identity_errors`、`DriverFile.origin/source/has_ddi2`；Task 1 `scan_files().problems`。
- Produces:
  - `connect().open_bus`：每個 node：`controller.probe_node(n)` False → 離線；True → `add_motor(n, fallback)`，`ident = motor.identity`（`SdoTimeoutError` → 離線），`spec = model_for_device(ident.device_name)`，若有且 `spec.name != fallback.name` → `motor.model = spec`，記 `self.model_source[n] = "device_name" | "dialog"`。
  - `_show_connection` 文字：`backend:channel   Node n   model   device   firmware` ＋ 狀態標記：無檔 → `T("（無參數檔：只能原始讀取）")`；有檔未驗證 → `T("（韌體未驗證：可讀寫參數，不可 MIT）")`；兩者皆可 → 無標記。
  - `show_info` 增列：`T("型號來源：{s}")`（`device name` / `連線設定`）、`T("參數檔來源：{p}")`（`driver.source` ＋ origin）、`T("外部參數檔資料夾：{d}")`（`EXTERNAL_DIR` 絕對路徑，存在與否）、識別讀取失敗列 `T("識別讀取失敗：{e}")`（有才顯示）、資料夾問題列。
  - 參數頁 `_fill`：catalog None → 插入一列 tags `("section",)`，name 欄 `T("此韌體（{fw}）沒有對應的參數檔；把 A_HMI 的 .mdi2／.ddi2 放到 {d} 後重新連線")`。
  - 監視頁 `_source_changed`／診斷頁 `refresh`：`driver is None or not driver.has_ddi2` → 一列 `T("沒有 .ddi2 資料檔：監視／診斷不可用")`；不送任何讀取。
  - 連線設定對話框「型號」標籤改 `T("型號（device name 對不到時使用）")`。
  - `strings.py` 補所有新 T() 列。

- [x] **Step 1: 失敗測試**

```python
def test_connect_picks_model_from_device_name(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod
    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [MockDrive(6)])
    app.settings["model"] = "PJI78"       # dialog says PJI78; the drive says 01-OMS2C-N015RE
    _connect(app)
    assert app.motor.model.name == "PJI106" and app.model_source[6] == "device_name"

def test_connect_with_identity_abort_is_online_and_raw(app, monkeypatch):
    from dexmart import MockDrive
    from dexmart_hmi import app as app_mod
    d = MockDrive(6); del d.strings[0x100A]
    monkeypatch.setattr(app_mod, "_mock_drives", lambda nodes: [d])
    _connect(app)
    assert 6 in app.online and "UNKNOWN" in app.conn_text.cget("text") and "原始" in app.conn_text.cget("text")
    params = app.pages["params"]; _pump(app, 0.5)
    assert len(params.tree.get_children()) == 1 and "參數檔" in str(params.tree.item(params.tree.get_children()[0], "values"))

def test_unverified_with_file_shows_write_ok_no_mit(app, monkeypatch):
    # MockDrive(6, firmware_version="OMS2MD1V100b 2099010100X") -> file found, not in verified_firmware
    ...
    assert "不可 MIT" in app.conn_text.cget("text")
```

- [x] **Step 2: 確認失敗** — Run: `bash scripts/check.sh tests/test_hmi.py -k "device_name or identity_abort or unverified"`
- [x] **Step 3: 實作**
- [x] **Step 4: 通過，含字串表測試** — Run: `bash scripts/check.sh tests/test_hmi.py`

---

### Task 5: 連線日誌

**Files:**
- Create: `src/dexmart_hmi/log.py`
- Modify: `src/dexmart_hmi/app.py`（scan、connect、disconnect 呼叫點）、`src/dexmart_hmi/__main__.py`（啟動時 `log.setup()`）
- Test: `tests/test_hmi.py`

**Interfaces:**
- Produces:
  - `log.app_dir() -> Path`：frozen → `Path(sys.executable).parent`；否則 `Path.cwd()`。
  - `log.setup(directory: Path | None = None) -> Path | None`：`logging.getLogger("dexmart_hmi")`，`FileHandler(directory / f"hmi-{date:%Y%m%d}.log", encoding="utf-8")`，格式 `%(asctime)s %(levelname)s %(message)s`，level INFO；`OSError` → 回 `None`、不加 handler（Review Focus 5）。`directory` 預設 `app_dir() / "logs"`。重複呼叫不重複加 handler。
  - `log.info(msg: str, **fields)`：`fields` 以 `k=v` 空白分隔附在訊息後（值用 `repr`）。
  - 記錄點：`detect_nodes`（每通道：`scan channel=... nodes=[...]` 或錯誤字串）、`connect` 成功（每 node 一行：`node=6 online model=PJI106 model_source=device_name device='01-OMS2C-N015RE' hw='02' fw='OMS2MD1V100b ...' driver='OMS2MD1 V0100 bundled' verified=True identity_errors={}`；離線一行）、連線失敗（例外型別與訊息）、`driverlist` 掃描 problems、disconnect。
  - 測試環境：`app` fixture 加 `monkeypatch.chdir(tmp_path)`，日誌落在 `tmp_path/logs/`。

- [ ] **Step 1: 失敗測試**

```python
def test_connect_writes_log_with_identity(app, tmp_path):
    _connect(app)
    text = next((tmp_path / "logs").glob("hmi-*.log")).read_text(encoding="utf-8")
    assert "node=6 online" in text and "OMS2MD1V100b" in text and "model=PJI106" in text

def test_log_dir_unwritable_does_not_stop_app(tmp_path):
    from dexmart_hmi import log
    assert log.setup(tmp_path / "f.txt" / "logs") is None   # a file in the path: mkdir fails
```

- [ ] **Step 2: 確認失敗** — Run: `bash scripts/check.sh tests/test_hmi.py -k log`
- [ ] **Step 3: 實作**
- [ ] **Step 4: 通過** — Run: `bash scripts/check.sh`

---

### Task 6: 版號 1.1.0 與文件

**Files:**
- Modify: `pyproject.toml:7`、`src/dexmart/__init__.py:13`、`CHANGELOG.md`、`README.md:8, 89, 133, 149`、`CLAUDE.md`（Architecture 的 driverlist／閘門句）、`docs/ACCEPTANCE.md`（「待查」加項）、`docs/STATUS.md`、`scripts/build_linux_smoke.sh`（driverlist 檔數檢查維持 8）、`../Dexmart_cancontrol/README.txt`（說明 `driverlist/`、`logs/`）
- 無程式測試；`bash scripts/check.sh` 仍須通過。

- [ ] **Step 1:** 版號兩處改 `1.1.0`。
- [ ] **Step 2:** CHANGELOG：把「未發布」改為 `## 1.1.0 — 2026-10-16`，加三條：driverlist 外部資料夾＋檔頭比對＋ddi2 可選；閘門分層；連線（1001h 判上線、識別 UNKNOWN、型號依 device name、掃描 1–32、日誌 `logs/`）。每條標「只在 mock 驗證；實機 UNKNOWN」。
- [ ] **Step 3:** README 第 8、89、133、149 行改寫為新規則（可讀寫＝有檔；MIT＝verified；外部資料夾路徑）。
- [ ] **Step 4:** CLAUDE.md Architecture：`driverlist.py` 句與 `motor.py` 「verified-firmware gate」句改為新規則；加 `dexmart_hmi/log.py` 一句。
- [ ] **Step 5:** ACCEPTANCE.md 「待查」加：識別 UNKNOWN 路徑、其他韌體的 driverlist 寫入、掃描 16–32、`probe_node` abort 判定，全部實機 UNKNOWN。STATUS.md 版本改 1.1.0、「未驗證」補上述。
- [ ] **Step 6:** `../Dexmart_cancontrol/README.txt`：加「參數檔資料夾 `driverlist/`（放 A_HMI 的 .mdi2／.ddi2，重新連線）」與「日誌 `logs/`（回報問題時附上）」。
- [ ] **Step 7:** Run `bash scripts/check.sh` → PASS。

---

### Task 7: 重建 exe 與更新發布資料夾（主模型執行）

- [ ] `bash scripts/build_linux_smoke.sh`：預期 `driverlist files bundled: 8`、`help: ok`。
- [ ] `bash scripts/build_windows_exe_wine.sh 3.13.16`：預期 `dist/windows/DexmartHMI-py313.exe` 為 PE32+。
- [ ] 備份：`cp ../Dexmart_cancontrol/Dexmart-cancontrol_windows.exe dist/release-1.0.0-backup/Dexmart-cancontrol_windows-exe5-dm_serial.exe`；再 `cp dist/windows/DexmartHMI-py313.exe ../Dexmart_cancontrol/Dexmart-cancontrol_windows.exe`；`mkdir -p ../Dexmart_cancontrol/driverlist` 並放 `README.txt` 一行說明；`sha256sum` 記到 STATUS.md。
- [ ] Wine 下 `--backend mock` 啟動 8 秒不崩（同 smoke 腳本做法）。Windows 實測留給使用者。

### Task 8: 審查與 commit（主模型執行）

- [ ] `reviewer` agent 審整個 diff（目標、spec 路徑、改動檔案）。有阻擋問題 → 回 `haiku-worker` 修，複審只驗原清單。
- [ ] `git add` 明確路徑（src、tests、docs、CHANGELOG、README、CLAUDE.md、pyproject、scripts）；不含 `bench_evidence/`、`.playwright-mcp/`。Commit 訊息英文，`feat: driverlist folder auto-recognition, connect diagnostics, 1.1.0`。
