# 實機驗收清單

依操作員政策（`中研院機器狗/docs/PROJECT_MEMORY.md`，2026-09-30）分成兩部分：

- **A 部分**只讀，Claude 可以執行。
- **B 部分**會讓馬達運轉或出力，只能由操作員在自己的終端機執行。

每一步都記錄日期、node 與輸出。

## A. 唯讀（Claude 可執行）

1. 確認 `can0` 已啟用、bitrate 為 1 Mbps：`ip -details -statistics link show can0`。
2. 讀身分：用 `Controller.socketcan("can0")` 建立連線，`add_motor(node, model)` 後讀 `motor.identity`。記下 1008h、1009h、100Ah 的精確字串。
3. 讀 RAM 與 EEP：01-11、01-29、01-30、01-31、03-05、05-30、07-23、07-24、07-25、09-19。
4. 用 `candump can0` 監聽，確認 SDO 回覆格式與 `tests/test_sdo.py` 的實機向量一致。
5. 由使用者決定是否把讀到的 device name 與 firmware 填入 `models.json`。PJI57 CAN 版的這兩項目前為 UNKNOWN。
6. `read_all("ram")`、`read_all("eep")`、`read_all("default")`、`read_all("max")`、`read_all("min")`，以及 `read_monitor()`、`read_monitor_engineer()`、`read_alarm_history()`、`read_com_error_history()`、`read_warning_history_raw()`、`read_diagnosis()`、`read_net_io()`。與 A_HMI 同時讀到的數值比對。
7. 用 `save_pelb()` 產生 PELB，再用 A_HMI 開啟，確認格式相容（只有 01～09 組）。
   - 注意：`106.PELB`（node 6）中 01-11 的 value 欄與 Ram 欄都是 0，但實機現值是 6。可能是 value／Ram 不是 EEP／RAM，也可能是存檔時還不是 MIT 模式。核對前**不要**把 PELB 的 value 欄整批寫回 EEP。

8. 讀 1001h（Error register）、1003h（錯誤歷史）、1017h（心跳時間）；被動監聽 2 秒，記錄是否收到 EMCY（`0x80+node`）或心跳（`0x700+node`）。1017h 的上電值取自參數 09-29（§14.1），0 代表不送心跳；實機值待讀（唯讀檢查會一併讀 09-29）。
9. `read_all_pdo()`：記錄 RPDO1～4、TPDO1～4 的 COB-ID、傳輸型態、Inhibit、Event timer、mapping，與 §16 的預設表比對。MIT 模式（01-11 = 6）下的預設 mapping 未定義。

## B. 只由操作員執行

開始前確認三件事：馬達沒有承載負荷、周圍淨空、已準備硬體斷電手段。

1. 執行 `prepare()`，確認回傳的範圍與 A.3 讀到的值一致。
2. 執行 `enable()`，用 candump 記錄驅動器是否回覆（文件未定義；mock 會回覆）。
3. 送一次 `send_mit(pos=目前位置, vel=0, kp=小, kd=小, tau=0)`，確認回饋的 pos、vel、tau 與錯誤碼。
4. 驗證失能狀態下送 MIT 幀時，驅動器是否回覆、是否動作（文件未定義）。
5. 執行 `disable()`，用回饋或 candump 確認已退出。
6. 驗證 Kp、Kd 範圍是否固定為 0～500、0～5（MIT v7 §2.1 只列預設值）。
7. 驗證通訊逾時保護（錯誤碼 0xD）的觸發時間。SDK 不會在背景重送，所以控制迴圈停止時就會觸發。
8. 寫一個 RAM 參數（例如 07-23）並讀回；斷電重開後，確認 RAM 回到 EEP 的值。
9. `set_zero(confirm=True)` 與 EEP 寫入只在確定需要時執行。
10. 寫一個 Apply = C 的參數到 RAM，觀察不按 Configure 是否已生效；接著執行 `configure(confirm=True)`，再讀 RAM 與 EEP，確認 Configure 是存 EEP、套用 RAM，還是兩者都做。
11. 寫一個 Apply = D 的參數，確認是否立即生效。
12. 寫 EEP 後立即讀回，確認是否反映；若不反映，記錄需要 Configure 或重新上電。
13. `read_dynamic(0..3)`：確認選頁是否需要 Configure（09-17 的 Apply 為 C）。
14. `alarm_reset()`：製造一個可恢復的 alarm 後執行，確認已清除。
15. `write_net_io()`：只在確認 09-01～15 沒有設成會讓馬達動作的功能時執行。
16. `nmt-cycle`：開啟 100 ms 心跳，NMT pre-op → start → pre-op，確認心跳狀態依序為 7Fh → 05h → 7Fh。另外觀察 MIT 封包在各 NMT 狀態下是否仍有效（UNKNOWN）。
17. `reset-node`：驅動器重開機，馬達失去出力；確認是否送出上線報文（00h）。
18. （選做，01-11 ∈ {0, 1, 2}）`pdo-echo`：RPDO1 送 NULL，確認 TPDO1 echo 的內容與 §16.1 mapping 相符。
19. （選做，01-11 ∈ {0, 2}）`multidrive-jog`：確認 SVON、JG、ISTOP、FREE 的 echo 內容，以及作動條件不滿足時驅動器在 CAN 上如何回應（UNKNOWN）。
20. （選做，01-11 = 5）`cia402-velocity`：確認狀態機轉換、PV 實際速度、Disable voltage；記錄 Factor group 的預設值。

## 已知文件疑點

- MIT v7 §2.4 範例 2 的 Data 行，與文件自己算出的 uint 不符。SDK 以 uint 打包結果為準。
- CANopen v8 §4.5 範例的 segmented upload 回覆少一個 `00`。實機 capture 證實 size 位於 byte 4～7（`中研院機器狗/docs/evidence/2026-09-29_preflight_id6.jsonl`）。
- CANopen v8 §4.4 的 abort 範例中，mux 與請求不符。SDK 解析 abort 時不比對 mux。
- OMS2 與 OMJ1 的參數檔早於 MIT 韌體：01-29～31、05-30、07-23～25 標「保留」，01-11 Max 為 5，與實機不符。
- 09-19 Node ID：參數檔 Max 為 32，MIT v7 的 motor_id 可到 0x6F。
- 09-17 頁數：mdi2 Max 為 3，ddi2 有 11 頁。
- EMCY byte 6、7 在 OMS 系列是否為 M1、M2 Alarm Code：§6 只以 DEV 系列說明（UNKNOWN）。
- PDO Inhibit time 的單位：§5.1 為 0.1 ms，§14.2.1 為 0.1 µs。
- 模式 0、1、2 下，MIT 的 FD 能否停止 Multi-Drive 經 RPDO 下令的運轉（UNKNOWN）。SDK 的 `close()` 會另外送 Multi-Drive FREE。
- PDO mapping 項的位元數：§5.4 寫只支援 8 或 16 bits，§16 寫支援 8、16、32 bits。OMSX 是否接受 32-bit 項目待實機確認。
- 在 NMT Operational 下修改 PDO mapping 是否允許（§16 只說 EtherCAT 要在 Pre-OP 下修改）。
- 6071h（Target torque）型別：§17.9 寫 u16，§17.10 寫 i16，SDK 採 i16。
