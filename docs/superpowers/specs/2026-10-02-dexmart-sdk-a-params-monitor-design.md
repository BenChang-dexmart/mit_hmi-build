# 子專案 A：完整參數表與監控（A_HMI 對等功能）設計 spec

日期：2026-10-02　狀態：待使用者審閱
上層：`2026-10-02-dexmart-motor-sdk-design.md`（第一版 MIT＋SDO，已完成）
後續子專案：B NMT／EMCY → C PDO → D Multi-Drive → E CiA 402（各自另寫 spec）

## 1. 目標

讓 `dexmart` SDK 經 CAN 做到 A_HMI 的參數與監控功能。這兩項功能涵蓋三塊驅動板：PJI106 → OMS2、PJI78 → OMS1、PJI57 → OMJ1（依三份 PJI 規格書的驅動器章節）。A_HMI 本身走 COM 埠（Init.txt：COM33、115200）；CANopen v8 §14.3 把它的 Modbus 位址一對一對應到 CAN 物件。

使用者決定（2026-10-02）：
- 參數寫入權限**完全跟 A_HMI 一樣**：參數檔內的參數都可寫，只依檔案 Max／Min 檢查。
- 300Ah 維修命令做成專用方法，不開放任意值寫入。
- 控制方式最終要做 MIT、Multi-Drive、CiA 402；PDO 要做 TPDO 與 RPDO。這些都在後續子專案，不在 A。

## 2. 依據與已核對事實

| 事實 | 來源 |
|---|---|
| 馬達與驅動板：PJI106 = OMS2（OMS2C-N015RE CAN／OMS2E EtherCAT）、PJI78 = OMS1（OMS1C-N010RE）、PJI57 = OMJ1（規格書只列 OMJ1E-N006RE EtherCAT 版） | `tech file/parsed/PJI*.md` 驅動器章節 |
| 參數描述檔：`OMS2MD1_V0100`、`OMS1MD1_V0100`、`OMS1MD1_V0101`、`OMJ1MD1_V0100`（`.mdi2` 參數、`.ddi2` 監控），CSV、UTF-8 | `tech file/UART&CAN(WINDOWS)/A_HMI_V0301/DRIVERLIST/` |
| mdi2 欄位：ID、Value、Def、Max、Min、Ram、Address、Lv、Type、Parameter、HMI Description、Apply、Version、Document Page；01～09 組各 32 項。Address 是 **EEP 的 Modbus 位址**（`0100h` → 3001h:01）；RAM 位址另為 `3Dxxh`～`45xxh` | 檔案本身、§14.3 |
| Modbus→CAN 規則：index = `0x3000 + (addr >> 8)`，sub = `(addr & 0xFF) + 1` | CANopen v8 §14.3，以三組資料核對：`3D0Ah`→303Dh:0B（RAM 01-11）、`4604h`→3046h:05（轉速，與 TPDO 預設 `30460510h` 一致）、`3300h`→3033h（Alarm 履歷） |
| 可對應的 Modbus 高位元組：00（Dynamic，3000h）、01～09（EEP）、33（Alarm 履歷）、3D～45（RAM）、46（Monitor M1）、47（Warning 履歷）、48（通訊錯誤履歷）、49（Monitor Data2）、4A（Monitor Data3） | CANopen v8 §8.2、§14.3 |
| ddi2 區段：Dynamic（10 頁，WatchPage 位址 `4510h` = RAM 09-17）、HWInfor（`81xxh`）、Monitor User（`46xxh`）、Monitor Engineer（`49xxh`）、History Alarm（`33xxh`）、History COM_Error（`48xxh`）、Diagnosis（Diag01–23）；各項標 Signed／Unsigned | 檔案本身 |
| 300Ah 寫入值：0000h Alarm Reset、0022h 清 Alarm 履歷、0026h 清通訊錯誤履歷、0027h Configuration | CANopen v8 §14.3 |
| A_HMI 改參數流程：改值 → Configure；整批「寫入驅動器」後驅動器重新上電 | A_HMI 使用說明 §3.2、§3.4.3 |
| PELB（A_HMI 參數存檔）：tab 分隔、CRLF，表頭 `value def max min Ram`，列為 `GG-II:` | `中研院機器狗/docs/evidence/106.PELB` |
| 驅動器與檔案對應：韌體字串 `OMS2MD1V100b …` → 型號 `OMS2`、FW `MD1`、Version `100`，與 mdi2 表頭相同 | node 6 實機 capture、mdi2 表頭 |

## 3. 範圍

**做**
1. 隨套件附上四份參數檔（原樣複製），依讀到的韌體字串自動選檔。
2. 完整參數表：01～09 組全部參數，可依編號讀取。內容包含名稱、說明、Def／Max／Min、Apply、Lv、Modbus 位址。
3. 參數寫入：參數檔內任一參數，依 Max／Min 檢查。MIT 相關參數改用 MIT v7 定義（見 §4）。
4. 整批作業：讀取全部（RAM、EEP）成快照、快照比對、依序整批寫入、PELB 與 JSON 匯入匯出。
5. 300Ah 專用方法：`alarm_reset()`、`configure(confirm=True)`、`clear_alarm_history(confirm=True)`、`clear_com_error_history(confirm=True)`。
6. 監控：Monitor User（3046h）、Monitor Engineer（3049h）、Dynamic Data 分頁（寫 RAM 09-17 選頁，再讀 3000h）、Alarm 履歷（3033h）、通訊錯誤履歷（3048h）、Warning 履歷（3047h，ddi2 沒有定義，只提供 raw 值）、診斷頁（Diag 中能對應到 CAN 的項目）。依 Signed／Unsigned 解碼。
7. Net IO：讀 3014h（Xin）、301Eh（Yout）；寫 3014h。

**不做（A 範圍外）**
- HWInfor（`81xxh`）：CAN 文件沒有對應，不提供。診斷項的位址（`3Dxxh`、`42xxh`、`46xxh`）都能對應；`42xxh` 是 RAM 06 組的 IO 功能設定，不是 IO 即時狀態。
- 從說明文字自動推算工程單位：只有 MIT overlay 的參數做換算，其他一律回傳 raw 值，說明文字原樣附上。

## 4. 參數定義的合併規則

1. **選檔**：韌體字串的型號、FW、版本三者都要與 mdi2 表頭完全相符。沒有相符的檔案時，該馬達只能用 raw 讀取，不退而求其次使用相近版本，與第一版「精確韌體」原則一致。
2. **基底**：選中的 mdi2 提供名稱、說明、Def、Max、Min、Apply、Lv。
3. **MIT overlay**（`params.json`，沿用第一版）：只提供換算比例、列舉值、bit mask，**不改 Max／Min**。
4. **Max／Min**：一律取自檔案。只有檔案中標「保留」且 Max = Min = 0 的列，才改用 overlay 的範圍。
   - 會觸發這條規則的：OMS2 V0100 與 OMJ1 V0100 的 01-29～31、05-30、07-23～25。這兩個檔早於 MIT 韌體，實機上這些參數有作用，例如 node 6 讀到 01-29 = 9。
   - overlay 範圍：01-29～31 與 07-23～25 為 0～65535；05-30 為 0～1，只能改 bit0。這是參照 OMS1 V0101 檔（已是 MIT 版）同一列的數值。
   - OMS1 V0101 檔本身已列出這些參數的真實 Max／Min，不觸發此規則。
5. **01-11 例外**：列舉值以 MIT v7 為準（0、1、2、4、5、6）。OMS2 V0100 與 OMJ1 V0100 檔的 Max 為 5，但實機執行中的值是 6。這是唯一用 overlay 放寬檔案 Max 的參數，並記錄為文件衝突。
6. **寫入檢查**：`Min ≤ raw ≤ Max`。其他「保留」列 Max = Min = 0，只能寫 0，與 A_HMI 一致。03-05 依檔案為 0～1000，09-19 依檔案為 0～32。
7. 第一版白名單與「03-05 唯讀」由本 spec 取代（使用者決定：完全跟 A_HMI 一樣）。實作時第一個 task 要明確改寫相關測試、README 與 CLAUDE.md，並記錄成 ruling。

## 5. 保留的安全規則

- **verified_firmware**：韌體不在名單時，所有寫入與 300Ah 命令都拒絕，只能讀取。
- **寫 EEP**：需要 `confirm=True`。
- **寫入後讀回核對**：RAM 寫入一定讀回。EEP 讀回可能要等 Configure 或重新上電才反映，依實機結果調整，目前標 UNKNOWN。
- **寫入結果未知**：除了 SDO abort 以外的寫入失敗，都封鎖後續寫入。
- **任何寫入都清除 `prepare()`**：寫入後必須重新 `prepare()` 才能送 MIT 指令。
- **Net IO 寫入**：需要 `confirm=True`，因為 X 輸入可設成 FWD、REV、SERVO-ON 等會讓馬達動作的功能（mdi2 09-01～15 說明）。
- **整批寫入**：依序執行，遇到第一個失敗就停止，回傳每項結果。不自動重試，也不回滾。
- **硬體權限**：實機上所有寫入、Configure、Alarm Reset、Net IO 寫入只由操作員執行。讀取類（含監控、履歷、Dynamic 讀取）中，Dynamic 選頁會寫 RAM 09-17，所以也屬於操作員專屬。

## 6. API（新增部分）

```python
m.param_info("01-04")                    # 名稱、說明、Def/Max/Min、Apply、Lv、EEP Modbus 位址
m.read_all("ram") -> Snapshot             # 01..09 全部；target 必填
snap.diff(other) -> list[Difference]
m.write_many({"01-04": 4000, ...}, target) -> list[WriteResult]   # target 必填，無預設值
Snapshot.load_pelb(path) / snap.save_pelb(path) / load_json / save_json
m.alarm_reset(); m.configure(confirm=True)
m.clear_alarm_history(confirm=True); m.clear_com_error_history(confirm=True)
m.read_monitor() / m.read_monitor_engineer() -> dict[name, value]
m.read_dynamic(page) -> dict[name, value]
m.read_alarm_history() / m.read_com_error_history() / m.read_warning_history_raw()
m.read_diagnosis() -> list[DiagItem]
m.read_net_io() -> (xin, yout); m.write_net_io(x, confirm=True)
```

API 規則：
- **`target` 必填**：讀寫一律指定 `"ram"` 或 `"eep"`，沒有預設值。A_HMI 的「寫入驅動器 → 重新上電」流程看起來是寫 EEP，但尚未證實，所以不讓預設值替使用者決定。
- **`read_dynamic(page)` 不清除 `prepare()`**：選頁會寫 RAM 09-17，但 09-17 不影響 MIT 範圍或控制模式，所以是唯一不清除 `prepare()` 的寫入。控制迴圈中讀監控不會中斷 MIT。
- **PELB**：`value` 欄對應 EEP、`Ram` 欄對應 RAM（依欄名推定，待實機核對）。10～12 組的列保留顯示，但永遠不寫入。從 PELB 整批寫入時，跳過與驅動器現值相同的項目。
- 讀取另有唯讀 target `default`、`max`、`min`（300Bh、3015h、301Fh，CANopen v8 §8.2），用來產生與 A_HMI 相同的 PELB；寫入範圍檢查仍用參數檔（plan A ruling）。
- 有 bit mask 的參數（05-30），範圍只檢查 `raw & mask`，遮罩外的位元必須維持驅動器現值（plan A ruling）。

## 7. 驗證

- **Mock**：擴充 MockDrive，模擬 3000h、3033h、3046h～3049h、300Ah、3014h、301Eh。測試直接讀取真實參數檔。
- **文件向量**：Modbus→CAN 換算的三組核對值、PELB 解析（`106.PELB` 範例內容）。
- **實機**：
  - A 部分唯讀，Claude 可執行：`read_all`、監控、履歷、診斷。
  - B 部分操作員執行：寫入、Configure、Alarm Reset、Dynamic 選頁、Net IO。

## 8. 待實機確認（UNKNOWN）

- **最優先**：Configure（0027h）是否把 EEP 複製到 RAM，或把 RAM 存入 EEP。這決定「寫 RAM」是否就是 A_HMI 的同等路徑。
- `Apply`（C、D、A）與 `Lv`（0、1）的意義。目前推測 C = 需要 Configure 才生效，D = 直接生效。09-17 的 Apply 為 C，選頁是否也要 Configure，待確認。
- 寫 EEP 後讀回是否立即反映。
- 09-17 頁數上限：mdi2 Max 為 3，ddi2 寫 TotalPages 10。
- 09-19 Node ID 上限：mdi2 為 32，MIT v7 的 motor_id 可到 0x6F。
- PJI57 CAN 版（OMJ1 CAN 版）的韌體字串，以及它是否對應 `OMJ1MD1_V0100`。
