# driverlist 自動辨識與連線診斷（1.1.0）設計

日期：2026-10-16。決策者：使用者（grill 問答，本文件即共識紀錄）。起因：韌體工程師用公司 OMS 板（非 PJI106）測試 HMI 時「連線有問題」，症狀只有口述；Rich 提議「像 A_HMI 的 DRIVERLIST 資料夾，加韌體設定檔就認得」。

## 目標

1. 加一組 A_HMI 的 `.mdi2`（必要）／`.ddi2`（可選）到 exe 旁的 `driverlist/` 資料夾，不重建 exe 就能讀寫那個韌體的參數。
2. 連線成功率與可診斷性：node 有回應就上線；每次掃描與連線寫日誌，工程師帶檔案回來就能判。
3. 審查連線／辨識路徑上的缺陷並修正。

## 決策（已確認）

| # | 項目 | 決定 |
|---|------|------|
| 1 | 安全閘門分兩層 | **有 driverlist 檔＝SDO 寫入可用**：參數讀寫、`write_many`、Configure、Alarm Reset、EEP、Net IO、歷史清除、心跳時間、PDO mapping 寫入。**`verified_firmware`（models.json）只管會讓馬達出力的路徑**：MIT `prepare()`（因此 `enable`／`send_mit`／`set_zero`）、Multi-Drive `prepare()`、CiA 402 `prepare()`。已驗證韌體但沒有檔案時，SDO 寫入維持今天的行為（可寫，`write_param`／`write_raw` 因無 catalog 而拒絕）。 **修訂 2026-10-19（使用者決定，取代本列的 verified_firmware 規則）**：軟體目標是「同一型號的 .mdi2 與 .ddi2 都在就能完全控制，缺一不可」。會讓馬達出力的路徑（MIT／Multi-Drive／CiA 402 `prepare()`、Net IO X）改由 `Motor._require_control()` 把關：韌體在 `verified_firmware`，或（有含 `.ddi2` 的 driverlist 檔，且 1008h device name 在該型號的 `device_names`）。device name 對不到型號 → 不能控制（tau 上限取自型號），只能讀寫參數。只有 `.mdi2` → 只能讀寫參數。實機上未驗證韌體的 MIT 行為仍是 UNKNOWN，第一次控制由操作員執行。另：Net IO X（3014h，FWD／REV／SERVO-ON 可讓馬達啟動）改歸 `verified_firmware`：`write_net_io` 與映射含 3014h 的 `send_rpdo` 都要求已驗證韌體。 |
| 2 | 型號 | 連線後依 1008h device name 在 `models.json` 的 `device_names` 找型號，**每個 node 各自判**；對不到用連線設定選的型號。PJI57／PJI78 的 device name 目前 UNKNOWN（待韌體工程師提供）。 |
| 3 | 檔案來源 | 外部資料夾優先，再找內建。外部＝exe 旁的 `driverlist/`（frozen：`Path(sys.executable).parent / "driverlist"`；非 frozen：工作目錄下 `driverlist/`）。 |
| 4 | 比對方式 | 掃資料夾所有 `*.mdi2`，讀檔頭 `Model`／`FW`／`Version`，韌體字串 100Ah 以 `^{Model}{FW}V0*{Version}(?!\d)` 比對；檔名後綴不限（`_Note_CH`、`_Note_EN`、副本）。外部資料夾內同一 (Model, FW, Version) 出現兩次 → `ConfigError` 指名兩個檔。同一目錄檔頭（Model／FW／Version）相同的 `.ddi2` 為資料檔，同 stem 優先；同 stem 但檔頭不同的 `.ddi2` 不使用並記到 problems（修訂 2026-10-19）；缺 `.ddi2` 仍認，監視／診斷／動態頁空並提示。版本相近不回退（spec A §4 維持）。 |
| 5 | 連線 | node 回 1001h 就上線。1008h／1009h／100Ah 個別讀；SDO abort 或協定錯誤 → 該欄 `UNKNOWN`、記下原因；逾時仍視為離線。識別 UNKNOWN 時沒有韌體字串就沒有 driverlist，也不能 MIT；`write_raw` 仍拒絕（沒有檔就沒有 Max/Min）。 |
| 6 | 掃描 | node 1–32（09-19 Max 32），每個 node 讀 1001h 一次、不重試、0.1 s。 |
| 7 | 診斷 | HMI 寫日誌到 exe 旁 `logs/hmi-YYYYMMDD.log`（非 frozen：工作目錄）；內容：掃描（通道、找到的 node、錯誤）、連線（設定、每個 node 上線／離線、三個識別字串、選到的型號與原因、driverlist 檔與來源、識別讀取失敗原因、資料夾掃描問題、連線失敗例外）、斷線。資訊視窗顯示同樣的辨識結果。參數頁沒有檔時顯示訊息列而非空白。 |
| 8 | 版本與發布 | 1.1.0。重建 Windows exe（`scripts/build_windows_exe_wine.sh`），更新 `../Dexmart_cancontrol/`（舊 exe 備份到 `dist/release-1.0.0-backup/`），README.txt 說明 `driverlist/` 與 `logs/`。 |
| 9 | git | 測試與 `reviewer` 審查通過後 commit；不 push。 |

## 不在範圍

- 外部 `models.json`（新增型號仍要改內建檔重建）。
- 掃描移到工作執行緒（對話框仍會卡 ≤ 3.2 s／通道）。
- 實機驗證：本機只有 PJI106；其他韌體的行為在 `docs/ACCEPTANCE.md` 標 UNKNOWN。

## 已知事實（審查發現，2026-10-16）

- 連線時原本完全不檢查 `device_names`／`verified_firmware`，只在寫入／prepare 時擋；參數頁沒檔時空白無訊息。
- 原 regex `(OM[A-Z]\d)(MD\d)V0*(\d+)` 只認 OMx 系列；CANopen v8 文件中其他系列的 100Ah 形如 `M01VDU1V0200b 2023120610`、`I04VDU1V0201a 2021092210`。檔頭比對後此限制消失。
- SDO 讀取逾時重試 3 次：掃描 15 個 node 實際最長 4.5 s／通道，不是註解寫的 1.5 s。
- `../Dexmart_cancontrol/` 的 exe 是含 `dm_serial`、不含 `soulde_serial` 的第五版：若工程師用 SOULDE 板配這個 exe，必然連不上。
