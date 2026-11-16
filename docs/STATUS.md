# 進度（2026-11-16 更新）

## 版本

- 已發布：1.5.1（tag `v1.5.1`，分支 `release-1.5` = 1.5.0 加上 Windows gs_usb `Access denied` 修正，2026-11-16 公開，Release 頁面的 Latest；只有 CAN，沒有 UART；Windows 實機確認可以連線）。1.5.0（tag `v1.5.0` = `4f9f79f`，2026-11-12 建置）。計畫：`docs/superpowers/plans/2026-11-11-release-1.5.0.md`。
- master（`ef246ff`，2026-11-15 push）：1.5.0 之後加上 UART 與 2026-11-13 全專案審查的修正，CHANGELOG「未發布」；兩者都只在模擬下測過，未打 tag。

## 1.5.0 實機驗收（`docs/ACCEPTANCE.md` 步驟 23～27）

| 步驟 | 內容 | 結果 |
|---|---|---|
| 23 | CiA 402 視窗七種模式（PJI106 node 3，空載，2026-11-11） | PP、PV、CSV、Homing（method 37）、CSP 通過；標準 PT（4）、CST（10）不出力。2026-11-12 PT／CST 面板改用 Basic Joint Control（6060h = −1）後通過（步驟 30：50‰、空載） |
| 24 | Multi-Drive／Multi-Drive Lite 視窗（PJI106 node 3，2026-11-12） | 通過。單軸（node 3）：SVON、JG、ISTOP、FREE、全部 ISTOP、關窗 FREE、兩視窗互斥、Lite。兩軸（node 3、6）：兩個視窗的 SVON、JG、全部 ISTOP、FREE、關窗 FREE。要先寫 EEP 01-11 = 2 再重置驅動器 |
| 25 | Mini-Master（PJI78 node 3，2026-11-11） | 通過 |
| 26 | 自訂馬達 | 功能已移除（使用者 2026-11-11） |
| 27 | 新版參數檔的驅動板 | 未執行（手邊沒有新板子） |

## 已驗證（實機）

- PJI106（`OMS2MD1V100b`）：MIT、參數讀寫、監控、Configure、Alarm Reset、NMT、通訊逾時、PDO echo、看門狗、set zero、維護功能；SDK 的 Multi-Drive JG／位置／Net IO／Lite（2026-10-05～06）；HMI CiA 402 視窗五種模式（2026-11-11）；HMI Multi-Drive／Lite 視窗單軸與兩軸、兩顆轉動中急停（Multi-Drive）、CiA 402 轉動中急停、參數複製到第二顆（2026-11-12）。
- PJI78（`OMS1MD1V101b`）：參數寫入、單顆 MIT、CiA 402 Homing（method 37）與 PP（SDK 腳本，2026-10-19）；Mini-Master（2026-11-11）。
- HMI 唯讀：單顆與三顆（node 10～12）的掃描、連線、總覽、單軸視窗、斷電偵測與恢復（2026-10-06～08）。
- Windows：gs_usb 連線與讀值（人工觀察，2026-10-07、10-08）；1.5.1 安裝檔連線（2026-11-16）。

## 只在 mock

- HMI 的 Net IO 送出；外部 driverlist 資料夾；新版參數檔的 Monitor 分區與英文／簡體名稱。
- UART（USB 轉 RS-485、Modbus RTU／ASCII，2026-11-13）：實機步驟 35。
- 2026-11-13 全專案審查的修正（CHANGELOG「未發布」→「修正」）：Multi-Drive 等待期間的停止、Basic Joint Control 增益檢查與 Enable 的鎖、6060h RPDO 要先 `prepare()`、Net IO 全部取消、`params.json` 只套用在關節模組的參數檔、參數複製在控制中拒絕。
- 存取等級、驅動器型號、進階工具：步驟 33、34。
- 2026-11-12 給內部與客戶使用前的整理（CHANGELOG「安全與錯誤處理」）：EEP 寫入確認、參數檔寫入前的備份與差異確認、控制中拒絕 Configure／寫參數／Set Zero、MIT 目標範圍檢查、停止沒有確認的警告、Net IO 的關窗與切換軸提醒、確認框與標題的 Node／型號、新的錯誤訊息。實機檢查項目：`docs/ACCEPTANCE.md` 步驟 32；步驟 31（05-23 在 CiA 402 下是否作用）也還沒跑。

## 未驗證或未解決

- 標準 PT（4）／CST（10）不出力的原因、Basic Joint Control 的 Kp／Ks 可用範圍（Ks = 300 振盪）；HMI 力矩模式的負方向、大於 100‰、帶負載未測；PP／PV 加減速 2000 不起步的原因（要問公司的問題整理在 `docs/COMPANY_QUESTIONS.md`）。
- PJI57；帶負載；同一條匯流排多顆同時運轉。
- Windows：Setup.exe 的 WinUSB 在實際電腦上自動綁定、程式碼簽章、100%／125%／150% 縮放版面、寫入與控制。
- 其他 UNKNOWN：`docs/ACCEPTANCE.md`「待查」與「已知限制」。

## 之後

- 實機驗收順序建議：步驟 35（UART）、32（客戶用前的保護）、33～34、31；通過後發含 UART 的新版本。
- UART：照 A_HMI V3.02 原始碼（`tech file/A_HMI-main`）；待問公司的見 `docs/COMPANY_QUESTIONS.md`。
- `tests/test_hmi.py::test_cia402_pt_ramps_the_torque` 在全套測試時失敗過一次（`assert 61 <= 60`），單獨跑三次都通過；疑似負載下的計時誤差，未查。
- 存取等級與進階設定（2026-11-12 完成，mock）：進階設定與 A_HMI 相同（驅動器型號 = DRIVERLIST 的型號與版本、存取等級 0／3、密碼同 A_HMI、五個進階工具）；介面上不再選馬達型號（只剩命令列 `--model`）。參數回復預設、IO功能回復預設、清除警告紀錄用 A_HMI 的命令碼送到 300Ah（0020h／0021h／0025h），文件沒有記載，待實機（`docs/ACCEPTANCE.md` 步驟 34）與公司回覆（`docs/COMPANY_QUESTIONS.md`）；進階工具與驅動器型號不分等級、強制的檔案當成驅動器自己的檔案（可控制）、按 Ok 把等級寫入驅動器（3064h sub 7Bh；實機只做過唯讀探測，確認是只能寫入的物件），三項都照 A_HMI（使用者 2026-11-12）。
- ERROR-PASSIVE 自動復原介面；多軸時降低參數頁重讀頻率。

## 紀錄位置

- 實機結果、待查、已知限制、文件疑點：`docs/ACCEPTANCE.md`；證據：`bench_evidence/`。
- 版本內容：`CHANGELOG.md`。開發與發布流程：`docs/DEVELOPMENT.md`。使用說明書：`docs/manual/`。
