# 進度（2026-11-12 更新）

## 版本

- 已發布：1.4.0（2026-11-11，tag `v1.4.0`）。
- 1.5.0（2026-11-12）：版本號已改、CHANGELOG 已整理，**尚未打 tag、尚未 push**（由操作員決定）。計畫：`docs/superpowers/plans/2026-11-11-release-1.5.0.md`。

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
- Windows：gs_usb 連線與讀值（人工觀察，2026-10-07、10-08）。

## 只在 mock

- HMI 的 Net IO 送出；外部 driverlist 資料夾；新版參數檔的 Monitor 分區與英文／簡體名稱。
- 2026-11-12 給內部與客戶使用前的整理（CHANGELOG「安全與錯誤處理」）：EEP 寫入確認、參數檔寫入前的備份與差異確認、控制中拒絕 Configure／寫參數／Set Zero、MIT 目標範圍檢查、停止沒有確認的警告、Net IO 的關窗與切換軸提醒、確認框與標題的 Node／型號、新的錯誤訊息。實機檢查項目：`docs/ACCEPTANCE.md` 步驟 32；步驟 31（05-23 在 CiA 402 下是否作用）也還沒跑。

## 未驗證或未解決

- 標準 PT（4）／CST（10）不出力的原因、Basic Joint Control 的 Kp／Ks 可用範圍（Ks = 300 振盪）；HMI 力矩模式的負方向、大於 100‰、帶負載未測；PP／PV 加減速 2000 不起步的原因（要問公司的問題整理在 `docs/COMPANY_QUESTIONS.md`）。
- PJI57；帶負載；同一條匯流排多顆同時運轉。
- Windows：Setup.exe 的 WinUSB 在實際電腦上自動綁定、程式碼簽章、100%／125%／150% 縮放版面、寫入與控制。
- 其他 UNKNOWN：`docs/ACCEPTANCE.md`「待查」與「已知限制」。

## 之後

- UART（USB 轉 RS-485、Modbus RTU）：1.5.0 之後，先寫 spec。參考 `tech file/A_HMI-main`（舊版 A_HMI 原始碼）。
- 存取等級（2026-11-12 完成，mock）：等級 0／3、密碼同 A_HMI、驅動器型號移到進階設定。A_HMI 的參數回復預設、IO 功能回復預設、清除警告紀錄與「把等級寫入驅動器」在 CANopen 文件沒有對應命令，已列入 `docs/COMPANY_QUESTIONS.md`。
- ERROR-PASSIVE 自動復原介面；多軸時降低參數頁重讀頻率。

## 紀錄位置

- 實機結果、待查、已知限制、文件疑點：`docs/ACCEPTANCE.md`；證據：`bench_evidence/`。
- 版本內容：`CHANGELOG.md`。開發與發布流程：`docs/DEVELOPMENT.md`。使用說明書：`docs/manual/`。
