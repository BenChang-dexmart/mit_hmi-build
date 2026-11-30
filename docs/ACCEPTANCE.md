# 實機驗收清單

依操作員政策（`robot_dog/docs/PROJECT_MEMORY.md`，2026-09-30）分成兩部分：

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

### A 部分實機結果（2026-10-05，PJI106，node 6，can0 1 Mbps）

證據：`bench_evidence/20261005-160446-node6/`（`readonly.json`、`current.PELB`）與同時間的 `*-readonly-candump.log`。

- 身分：1008h `01-OMS2C-N015RE`、1009h `02`、100Ah `OMS2MD1V100b 2026070210T11`；對應檔 `OMS2MD1_V0100`。已依使用者授權登記到 `models.json`。
- 1000h = `0x00020192`。
- 01-11 RAM/EEP = 6；07-23/24/25 = 0（用預設 12.5 / 65 / 18）；09-29 = 0，2 秒監聽沒有心跳也沒有 EMCY。
- 22 段中 21 段 ok。`read_monitor_engineer()` 失敗：讀 3049h:01h 回 SDO abort `0x06020000`（物件不存在）。工程監控的 Modbus 對應在 CAN 上不存在，或對應方式不同：UNKNOWN，待查。
- 監控 Data01（馬達狀態）= 6（Servo Off）、Data02（報警）= 0。Alarm 履歷第 1 筆 = 4（過電壓）。
- 未做：與 A_HMI 同時讀值比對、A_HMI 開啟 PELB。

## B. 只由操作員執行

開始前確認三件事：馬達沒有承載負荷、周圍淨空、已準備硬體斷電手段。

SDK 的 MIT 看門狗預設 0.1 秒（2026-10-05 加入）：手動逐行執行 2、3 步時，兩步之間超過 0.1 秒就會被 SDK 送 FD，`send_mit` 也會被拒絕。手動操作請用 `add_motor(node, model, watchdog=None)` 或較大的值；`scripts/bench_operator.py` 預設 `--watchdog 1.0`，通訊逾時步驟會自動關閉看門狗。

1. 執行 `prepare()`，確認回傳的範圍與 A.3 讀到的值一致。
2. 執行 `enable()`，用 candump 記錄驅動器是否回覆（文件未定義；mock 會回覆）。
3. 送一次 `send_mit(pos=目前位置, vel=0, kp=小, kd=小, tau=0)`，確認回饋的 pos、vel、tau 與錯誤碼。
4. 驗證失能狀態下送 MIT 幀時，驅動器是否回覆、是否動作（文件未定義）。
5. 執行 `disable()`，用回饋或 candump 確認已退出。
6. 驗證 Kp、Kd 範圍是否固定為 0～500、0～5（MIT v7 §2.1 只列預設值）。
7. 驗證通訊逾時保護（錯誤碼 0xD）的觸發時間。SDK 不會在背景重送控制命令；但看門狗預設會先送 FD，測驅動器自己的逾時時要關閉看門狗（`timeout-chain`／`timeout-poll` 已處理）。
8. 寫一個 RAM 參數（例如 07-23）並讀回；斷電重開後，確認 RAM 回到 EEP 的值。
9. `set_zero(confirm=True)` 與 EEP 寫入只在確定需要時執行。
10. 寫一個 Apply = C 的參數到 RAM，觀察不按 Configure 是否已生效；接著執行 `configure(confirm=True)`，再讀 RAM 與 EEP，確認 Configure 是存 EEP、套用 RAM，還是兩者都做。
11. 寫一個 Apply = D 的參數，確認是否立即生效。
12. 寫 EEP 後立即讀回，確認是否反映；若不反映，記錄需要 Configure 或重新上電。
13. `read_dynamic(0..3)`：確認選頁是否需要 Configure（09-17 的 Apply 為 C）。
14. `alarm_reset(confirm=True)`：製造一個可恢復的 alarm 後執行，確認已清除。
15. `write_net_io()`：只在確認 09-01～15 沒有設成會讓馬達動作的功能時執行。
16. `nmt-cycle`：開啟 100 ms 心跳，NMT pre-op → start → pre-op，確認心跳狀態依序為 7Fh → 05h → 7Fh。另外觀察 MIT 封包在各 NMT 狀態下是否仍有效（UNKNOWN）。
17. `reset-node`：驅動器重開機，馬達失去出力；確認是否送出上線報文（00h）。
18. （選做，01-11 ∈ {0, 1, 2}）`pdo-echo`：RPDO1 送 NULL，確認 TPDO1 echo 的內容與 §16.1 mapping 相符。
19. （選做，01-11 ∈ {0, 2}）`multidrive-jog`：確認 SVON、JG、ISTOP、FREE 的 echo 內容，以及作動條件不滿足時驅動器在 CAN 上如何回應（UNKNOWN）。
20. （選做，01-11 = 5）`cia402-velocity`：確認狀態機轉換、PV 實際速度、Disable voltage；記錄 Factor group 的預設值。
21. （1.3.0，驅動名稱放行）1008h 不在任何型號清單的馬達（例如「test」）：HMI 連線設定選對型號，確認狀態列標「型號取自連線設定」、MIT Enable 確認框寫出型號與峰值力矩；Enable、小幅移動、Disable。UNKNOWN：實機上名稱對不到時的行為只有 mock 測過。
22. （Homing 33／34）`cia402-homing --method 33`、`--method 34`（01-11 = 5，空載）：確認 homing attained、轉動不超過約一圈、6064h 歸原後的值；UNKNOWN：PJI 的編碼器 Z 相位置與 33／34 實際方向。→ 2026-11-16 通過（PJI106），見「步驟 22 Homing 33／34 實機」。
23. （1.5.0，HMI，空載）CiA 402 視窗（01-11 = 5）：PV、CSV 各送一次小速度再歸零；Homing method 37；CSP 在安全窗口內移動 +200 inc；PT、CST 送小力矩（例如 50‰）0.5 s 再歸零。每個模式之後按 Disable Voltage。記錄 6064h、6041h 與是否轉動。通過後才拿掉該模式的「僅模擬測試，未實機驗收」。UNKNOWN：6071h 換算基準；CSP 不送 SYNC 時是否跟 607Ah。（2026-11-25：HMI 的 CiA 402 視窗已拿掉 CSP、CSV、CST；這一步不再需要這三個模式，下面的結果是它們當時的紀錄。）
24. （1.5.0，HMI，01-11 ∈ {0, 2}）工具 → Multi-Drive、Multi-Drive Lite：單軸與兩軸各一次 SVON、JG（填速度上限）、ISTOP、FREE；關閉視窗確認送 FREE；兩個視窗都開時，確認另一個視窗被拒絕。 位置指令（CS、CMR、CMA、IMR）：2026-11-16 單軸通過，見「HMI Multi-Drive 視窗的位置指令」。
25. （1.5.0，HMI）工具 → Mini-Master：監聽時操作其他頁面，確認收發幀都列出；送 `60X#4018100100000000`（1018h:01，X = node）看回覆；存檔後用 `canplayer -I 檔案 vcan0=can0` 或 `cat` 確認格式。
26. （已移除）自訂馬達：功能在 2026-11-11 依使用者決定拿掉。
27. （1.5.0，有新驅動板時）新 DRIVERLIST 的驅動板（OMS1 V0102、OMS2 V0101、OMJ1 V0101、OM11、OM21、RMS1 或其他系列）：連線、讀參數、Monitor 各分區、英文介面的參數名稱；有 MIT 的韌體確認 01-11 可設 6。
28. （空載，馬達可能加速）`cia402-torque-probe --torque N`：找出 PT／CST 出力的條件。最多 7 次嘗試，各 1.5 s：CST、CST＋SYNC、PT、PT＋SYNC，再加 60C9h／60C8h = ±60000 inc/s 重做。每次取樣 6041h、6064h、606Ch、6071h、6074h、6077h、6078h、60CCh，歸零後 Disable Voltage；第一次量到電流或位移就停。超過 100000 inc/s 送 Quick stop。結束時寫回 60C8h／60C9h。執行前先讓 HMI 中斷連線。
29. （空載，馬達會轉）`cia402-bjc-damping --torque 100`：Basic Joint Control（6060h = −1）在 Kp = 0、60FFh = 0 時，RAM 07-22（Ks）= 3、10、30、100（由弱到強）各 1.5 s 的終端速度；最後 Ks = 0、RAM 03-05（Duty 上限）= 50。Enable 後先空等 0.5 s 再給力矩；6078h 超過 300‰（增益造成振盪）就立刻 Disable Voltage，之後較強的 Ks 跳過；由 6064h 算出的速度超過 100000 inc/s 就歸零並 Quick stop。結束時寫回 07-21、07-22、03-05。2026-11-12 第一版由強到弱（1000、300）：兩個都振盪，見下方紀錄；HMI 的力矩模式不需要這一步（Kp = Ks = 0）。
30. （空載，馬達會轉）HMI CiA 402 視窗的 PT 與 CST 面板（兩者都以 Basic Joint Control 6060h = −1、Kp = Ks = 0 送 6071h）：Prepare、Enable（確認框列出力矩上限、力矩模式速度上限、Kp = Ks = 0）、目標力矩 50、送出。預期：馬達加速，速度接近「力矩模式速度上限」時力矩自動減小並維持在上限附近，**不會自己停**（2026-11-12 下午拿掉 3 秒自動歸零）；狀態欄的力矩列持續更新；運轉中送新的目標力矩直接生效；按「歸零」、Halt 或其他停止後不再出力，馬達滑行停下，沒有錯誤框；Halt 之後再送力矩會被拒絕（要先 Disable Voltage 再 Enable）；速度超過上限 1.5 倍時歸零並 Quick stop。PT 以 1000‰/s 斜坡加力矩，CST 直接寫入。紀錄在 `~/.local/state/dexmart/hmi_cia402.csv`（事件 `torque`、`torque_run`）。14:10 的通過紀錄是有自動歸零的版本；拿掉之後 14:49 重做通過（見「1.5.0 HMI 實機驗收」）。（2026-11-25：HMI 的 CiA 402 視窗已拿掉 CSP、CSV、CST；這一步不再需要這三個模式，下面的結果是它們當時的紀錄。）
31. （空載，馬達慢速轉；先關 HMI）`cia402-comm-timeout --timeout-ms 500 --velocity 2000 --max-velocity 2000`：驅動器的 CAN 逾時（05-23）在 CiA 402 下是否作用。RAM 05-23 = 500 加 Configure，PV 模式 2000 inc/s；先只用 SDO 輪詢 1 s（看 SDO 流量是否維持不觸發），再完全不送任何 frame 1.5 s；記錄 EMCY、6041h、警報字與馬達是否還在轉。結束時 Disable Voltage、05-23 寫回並 Configure，驅動器留在警報時 NMT reset node。不寫 EEP。目的：HMI 力矩模式的限速在程式裡，程式當掉或 CAN 斷線時驅動器保持最後的 6071h；如果 05-23 在 CiA 402 會讓驅動器停下，HMI 就能在力矩模式 Enable 時要求它非 0。2026-10-05 實機只知道 05-23 在 MIT enable 時作用、disable 時不作用；**實機 2026-11-16 通過：05-23 在 CiA 402（PV）下作用，見「步驟 31 實機」。** 力矩模式（6060h = −1）下也會觸發（同日，HMI 強制結束）。
32. （HMI，空載；2026-11-12 新增的保護，寫好時只在 mock 測過）逐項在實機看一次：(a) 小算盤寫 EEP 03-01：確認框寫出 Node、舊值、新值，按「否」不寫入；(b) 參數檔視窗「寫入驅動器」：先出現備份檔（設定資料夾 `backups/eep-node<n>-*.json`），確認框的不同參數數量與「比較」一致，按「否」不寫入；(c) MIT Enable 後在位置欄輸入 99：不送出，視窗出現紅字，馬達不動；(d) MIT 連續送出中按 C、Set Zero、雙擊參數寫入：都被拒絕，訊息寫出 MIT 在控制；(e) CiA 402 Enable 中按 C：被拒絕；(f) MIT、CiA 402、Net IO 視窗的標題與每個確認框第一行是正確的 Node 與型號，切換目前軸後跟著變；(g) 拔掉馬達電源後按 Enable：錯誤框第一行是「沒有回應」與檢查事項，下一行是原始訊息。未列入（需要故障才看得到）：停止沒有確認的警告、FD／FREE 送不出去的警告。 **實機 2026-11-16 通過（(f) 的切換軸除外），見「步驟 32 實機」。**
33. （HMI；2026-11-12 存取等級與驅動器型號，寫好時只在 mock 測過）(a) 開程式後參數頁的工程級參數（例如 01-01、01-23）參數欄是「-」，雙擊跳出「需要存取等級 3」，數值照常更新；(b) 進階 → 進階設定輸入錯的密碼按 Ok：等級仍是 0，詢問是否關閉；輸入正確密碼：等級 3，標題出現「存取等級 3」，01-01 出現名稱並可開小算盤；密碼留空按 Ok 回到 0；(c) 等級 0 按「清除異常紀錄」：確認後 Alarm 歷史清空（不分等級，與 A_HMI 相同；先確認紀錄可以清）；(d) 連 PJI106／PJI78：右下角馬達型號正確，可以控制；(e) 有 device name 對不到型號的驅動器時：標示「馬達型號未辨識：不可控制」且 MIT／CiA 402 的 Prepare 被拒絕；以 `--model 型號` 啟動並連線後，標示「型號由 --model 指定」，確認框寫出型號與峰值力矩。UNKNOWN：驅動器自己是否有存取等級（A_HMI 經 Modbus 寫 100-123）、等級 0 時驅動器是否拒絕工程級參數的 SDO 寫入。 **實機 2026-11-16：(a)～(d) 通過，(e) 沒有這種驅動器。**
34. （HMI；2026-11-12 進階設定照 A_HMI：驅動器型號與進階工具，寫好時只在 mock 測過；(c)-(e) 是 SDO 寫入，只由操作員執行）(a) 連線後開進階設定：驅動器型號顯示 Auto 與目前軸的參數檔版本（PJI106：V0100）；(b) 選 OMS2MD1 再選 V0101（不分等級）：出現「強制使用不同的說明顯示檔有風險」，參數頁改用該檔，右下角標示「指定參數檔 OMS2MD1 V0101」，控制照常可用（使用者 2026-11-12：照 A_HMI，所選的檔案當成驅動器自己的檔案）；選回 Auto；中斷再連線後是 Auto；(c) 清除警告紀錄（300Ah = 0025h）：記下 SDO 結果（成功或 abort code）與警告紀錄是否清空；(d) IO功能回復預設（300Ah = 0021h）：先另存參數檔，記下 SDO 結果與哪些參數變了；(e) 參數回復預設（300Ah = 0020h）：只在已另存參數檔、可以重新校正的驅動器上做；記下 SDO 結果、與備份比對哪些參數變了（特別是 09-19 Node ID、01-23／01-24 位置校正值）、是立刻生效還是 Reset Drive 後才生效，做完把備份寫回。(f) 存取等級寫入驅動器（3064h sub 7Bh，SDO 寫入）：按 Ok（等級 3，再按一次空白回到 0），看 log 的「存取等級」那一行有沒有 refused，並記下驅動器在等級 0／3 時對工程級參數（例如 01-01）的 SDO 寫入有沒有不同。已知（2026-11-12 唯讀探測，node 6 PJI106 `OMS2MD1V100b`，`bench_evidence/20261112-node6-3064h-read-probe.log`）：3064h sub 7Bh 讀取回 06010001（write only），sub 00h 與 7Ch 回 06020000；3062h／3063h sub 00h 可讀（28 bytes 的字串，未讀完）。UNKNOWN：驅動器是否接受 16-bit 寫入、等級在驅動器裡改變什麼。UNKNOWN：這三個命令碼取自 A_HMI（32、33、37），CANopen 說明 v8 §14.3 只記載 0000h／0022h／0026h／0027h；驅動器是否接受、效果與生效時機都未知。mock 只記錄收到的命令碼，不模擬效果。 **實機 2026-11-16：(a)～(f) 都做過：0020h、0021h、0025h 與存取等級寫入都被接受；0020h 把 01-11、01-24、09-19 改回預設值。**
35. （HMI，UART；2026-11-13 寫好時只在 mock 測過；(a)(b) 只讀，(c)-(e) 是寫入，只由操作員執行）USB 轉 RS-485 接上驅動器的 UART 埠，連線設定選 UART、選 RS-485、序列埠、115200、站號 255（不通再試 17 與 09-19 的值）。(a) 連線：右下角 device name、韌體與 CAN 連線時相同（6300h／6200h 與 1008h／100Ah 是否相同 UNKNOWN），Node 等於 09-19，參數頁、監視資料、診斷有值；記錄日誌裡的 COM 碼（`COM code` 行，8000h 的第一個值）；(b) 監視資料與 A_HMI 同時間讀到的值一致；動態資料頁（09-17）切換後讀到該頁；(c) 寫 RAM 09-17 0 → 1 → 0，讀回一致；寫超出範圍的值被拒絕（Modbus 例外 3 → 介面顯示驅動器拒絕）；(d) Configure（0A27h）、Net IO 勾一個非運轉的輸入再全部取消；(e) 進階設定按 Ok：存取等級寫到 647Bh 是否被接受；(f) 改用 Modbus ASCII（驅動器也要設成 ASCII）重做 (a)；改選 RS-232（站號固定 17）重做 (a)；(g)（只由操作員，空載）Multi-Drive 視窗送 SVON 再 FREE、Lite 送 JG 小速度再 ISTOP，記錄接收區的位元組；關閉視窗確認送出 FREE；(h) Mini-Master 送 `FF 03 80 00 00 05`（勾加檢查碼）看回覆；(i) Reset Drive（DTR）有沒有讓驅動器重開。UNKNOWN：Multi-Drive／Lite 的 SubID 是不是 09-19、回覆格式、Lite Echo 位元；JGF／JGR／JGS／JG0／MR／MA 的 Data 意義（速度上限只檢查 JG；JGS 若是改速度，不受上限檢查）；Data 不為 0 的 FREE／ISTOP 會不會被拒（UART 下 Data 照輸入送出）；驅動器的 ASCII 接收遇到中途的 `:` 是否重新開始一幀；ASCII 模式字串讀取的格式（照 A_HMI：字元直接放在資料欄）；DTR 是否接到驅動器；驅動器 UART 的站號規則（255／17／09-19）、COM 碼與區塊大小、一次讀 32 個暫存器是否被接受（不接受時程式改逐個讀）、兩個請求之間要多少間隔（目前 2 ms）、逾時 0.3 s 是否夠、USB 轉 RS-485 轉接器是否回音、8000h 第 4 個值是否就是 1009h 的硬體版本、647Bh 是否可讀、UART 有沒有通訊逾時的停止動作、寫入回例外 4（slave device failure）時是否保證沒寫入（程式當成結果不明並停止後續寫入）、超出範圍的寫入回哪個例外碼、逾時後才到的舊回覆會不會被當成下一筆同長度 FC3 的答案、RS-485 收發切換的雜訊位元組、驅動器會不會回比要求少的暫存器（程式會一直逾時，不會改逐個讀）。
36. （HMI；2026-11-16 依兩軸實機結果修改；兩顆馬達，(d) 會出力，只由操作員執行。**實機 2026-11-16 17:56～18:04 通過，見「步驟 36 實機」。**）(a) 不開多軸總覽，連線兩顆，拔掉非目前軸那顆的電源：約 10 秒內軸選單標「離線」、左下角顯示「Node n 沒有回應，標為離線」、連線狀態仍是連線正常，切換到它被拒絕；(b) 電源接回：約 15 秒內自己變回連線，可以切換；(c) 小算盤選 Ram 寫一次，再開小算盤：寫入對象仍是 Ram；重開程式後回到「數值」；(d) CiA 402 的 PT（2026-11-25 起視窗沒有 CST；2026-11-16 實測的是 CST，現在改測 PT）：05-23 = 0 時 Enable 被拒絕並說明原因；RAM 05-23 = 500 加 Configure 後可以 Enable；(e) MIT Enable 中拔掉另一顆的電源：不會被標成離線（控制中暫停確認），Disable 後才標。
37. （HMI，CiA 402 Homing method 1／2／3，Net IO 當開關；空載，馬達會轉，只由操作員執行）RD：method 1、2、3 可以用 Net IO 模擬。RAM 09-07／08／09 = 25／26／27（X6 CW-LIMIT、X7 CCW-LIMIT、X8 HOME），01-11 = 5 加 Configure；CiA 402 視窗 Homing、vmax 4000；開始 Homing 後在 Net IO 視窗送出對應的 X，再按「全部取消」。確認方向、反轉、停在 Z 相、6041h = 1737h。→ 2026-11-17 通過（PJI106），見「步驟 37 Homing method 1／2／3 實機」。
38. （HMI，CiA 402 Homing 的逾時與行程上限；2026-11-17 寫好時只在 mock 測過；空載，馬達會轉，只由操作員執行）01-11 = 5、Homing、vmax 4000。(a) 行程：行程上限填 20000，method 1，不送開關訊號：約 5 秒後程式送出 Quick stop、跳出「走了超過 20000 inc」，馬達停下，記錄停下時的位置；(b) 逾時：行程上限填回 200000，逾時填 10，method 1，不送開關訊號：10 秒後 Quick stop、跳出「超過 10 秒」；(c) 正常完成不受影響：預設值下跑 method 34 與 method 1（Net IO 送開關），都完成、沒有訊息；(d) method 37 的確認框沒有逾時那一行。UNKNOWN：Homing 中 Quick stop 之後驅動器的狀態（6041h）與是否要 Fault reset。
39. （HMI，Homing 補測；2026-11-17 列出，未做；空載，馬達會轉，只由操作員執行）前提同步驟 37：01-11 = 5 加 Configure，RAM 09-07／08／09 = 25／26／27（斷電後要重寫），CiA 402 視窗 vmax 4000。(a) 限位與一般運轉：PV Enable、目標 +2000 inc/s，轉動中 Net IO 送出 X6（正限位）：記錄馬達停不停、6041h（bit 11）、EMCY；全部取消後會不會自己恢復；X6 開著時送 −2000 能不能走。再用 −2000 與 X7（負限位）做一次。(b) 〔2026-11-17 已答：要 Configure，見步驟 38 補測〕改 09-xx 要不要 Configure：寫 RAM 09-10 = 27，不按 Configure，Net IO 重新讀取後只送 X9，Mini-Master 讀 60FDh（`606#40FD600000000000`）：bit 2 有沒有變 1；沒有就按 Configure 再讀一次。(c) method 3 開始時開關已 ON：先送出 X8，再開始 method 3：v8 §17.6.5.3 Case 2 是直接往負；全部取消後停在第一個 Z 相。(d) 抽測 method 4、5、7、17、18、19：照 v8 §17.6.5 對照，記錄起始方向、開關 ON／OFF 時的動作、停下的位置（舊座標是不是 20000 的倍數）。(e) 歸原完成後斷電重開，讀 6064h：零點有沒有保留。
40. （HMI，Net IO 其他功能代碼；2026-11-17 列出，未做；空載，馬達會轉，只由操作員執行）01-11 = 0（Speed）加 Configure，RAM 03-01 = 60，同 2026-11-16 的 Net IO 測試；X0 = S/S/FWD 讓馬達轉。把 RAM 09-07（X6）依序設成下列代碼（每次改完按 Configure、Net IO 重新讀取），馬達轉動中送出 X6，記錄 Data01、Data02、轉速、EMCY，再全部取消：17 STOP、13 EBRAKE、7 EBRAKE/ALM-RST、14 SERVO-ON（先在馬達停止時試）、21 EXT-ERROR。EXT-ERROR 如果產生警報：依序試 Net IO 的 ALM-RST（X3，代碼 8）、工具列 R（Alarm Reset），記錄哪一個清得掉（實機一直沒有警報可測 Alarm Reset）。10／11（D0／D1，X4／X5）：送出後看 Data03（運轉段數）與轉速。UNKNOWN：這些代碼在 OMS2 上有沒有作用（`docs/COMPANY_QUESTIONS.md` C-5）。
41. （HMI，Mini-Master 指令清單；2026-11-17 寫好時只在 mock 測過；只送讀取，馬達不轉）(a) CAN：存一個 `.CL` 檔，內容 `CMD 606#4041600000000000`、`DELAY 500` 兩行；Mini-Master 按「執行指令清單…」選它：畫面出現一次 606h 的 TX 與 586h 的 RX，「停止執行」變回不能按；(b) 勾「循環」再執行：約每 0.5 秒一次，按「停止執行」後不再送；(c) 檔案加一行 `CMD 606#2B40600006000000`：跳出「第 3 行」的訊息，一幀都沒送；(d) 把 Node 改成不存在的 607：清單停在第 1 行並說明沒有回覆；(e) 循環執行中按中斷連線：停止，沒有錯誤框；(f) UART（USB 轉 RS-485）：`CMD FF 03 80 00 00 05`、`DELAY 500`，RTU 與 ASCII 各一次。
42. （HMI，MIT 多軸控制視窗；2026-11-18 寫好時只在 mock 測過；兩顆 PJI106（node 3、6），空載，會出力，只由操作員執行；另開 `candump -l can0` 只聽）工具 → MIT 多軸控制（送出頻率用 MIT 控制視窗的 Hz 欄）。(a) 兩軸都勾，Kp 5、Kd 0.5、tau 0，Enable：確認框列出兩軸與增益；兩列出現 ●、位置欄填入各自目前位置，兩顆都保持不動、用手推有回彈；(b) 兩列位置各加 0.5，按「送出目標」：兩顆同時轉到新位置；(c) Disable：兩顆都放鬆；candump 每顆一筆 FD；(d) 再 Enable，按 Esc：兩顆都放鬆，視窗沒有 ●；(e) Enable 中：MIT 控制視窗對 node 3 按 Enable 被拒絕；Multi-Drive 視窗對 node 3 送 SVON／JG 被拒絕；切換目前軸、Configure 被拒絕；在 MIT 控制視窗對 node 3 按 Disable：兩顆都放鬆；(f) Enable 後拔掉 node 6 的電源：約 0.1 秒內兩顆都 Disable，跳出「全部軸已 Disable」並寫明 Node 6；node 3 放鬆；(g) Enable 後關掉視窗：兩顆都放鬆；(h) 1 Mbps 下兩軸 × 500 Hz 可以 Enable（負載上限的拒絕只在 mock 測）。candump：FC／MIT 只出現在勾選的 node，每顆約設定的 Hz，介面全程 ERROR-ACTIVE。(i) Hz 設 20 時兩軸 Enable 保持 30 秒：不應因回授逾時而全部 Disable（20 Hz 時門檻 0.15 秒）；(j) 送出中把 node 6 的 Kp 打成 150 按「送出目標」：沒有對話框、視窗內與狀態列顯示超出範圍、急停可按；(k) 只勾 node 3 Enable，目前軸是 node 6：進階設定換驅動器型號被拒絕，node 3 沒有放鬆；(l) 單軸 MIT 視窗 Enable 中按 Configure：拒絕訊息在狀態列，不是對話框（步驟 32 原本是對話框）。(m) 多軸視窗按 Enable，確認框開著時按 Esc，再按「是」：兩顆都不激磁，candump 沒有 FC；單軸 MIT 視窗做一次同樣的操作。(o) 拉桿（2026-11-18 加入，mock 測過）：兩軸 Enable 後點 Node 6，拉桿標題變成「拉桿：Node 6　PJI106」、位置拉桿停在 node 6 目前位置；慢慢拖位置拉桿 ±0.3 rad：只有 node 6 跟著轉，node 3 不動；點 Node 3 再拖一次：只有 node 3 轉。Kp 拉桿從 5 拖到 20：手推 node 3 變硬。表格裡把 node 6 的位置改成目前位置 +0.2 按 Enter：只有 node 6 動；不按 Enter 只打字：不動。(n) 開始前在 bench 機上 `ip -details link show can0`：有沒有 `bitrate`（讀不到時程式當成 100 kbps（最慢的驅動器速率），2 軸 × 200 Hz 就會被拒絕）。**2026-11-18 實機讀取路徑已驗**：bench 機 gs_usb can0 讀到 `bitrate 1000000`，`detect.can_bitrate('can0')` 回 1000000（`bench_evidence/20261118-can0-bitrate.txt`）；負載上限的拒絕仍只在 mock 測。UNKNOWN：兩軸同時 500 Hz 的掉幀與回授延遲；驅動器是否每收到一筆 MIT 就回一筆回授（負載估算的 ×2 靠這個）；每幀約 125 bit 的估計；兩顆同時送出時回授逾時門檻 0.1 秒夠不夠（會不會誤跳脫）；逐軸 Enable 時下一軸的 FC 排在跳脫的 FD 之後，最多約 0.3 秒後才收到全組 FD，這段時間驅動器是否出力；正常送出時 MIT 回授的錯誤欄是否一直為 0（不是 0 會讓整組 Disable）；Multi-Drive 指令在 01-11 = 6 時是否會被執行（若會，群組的 FD 停不住 Multi-Drive 的運轉）。 (p) **2026-11-19 實機（操作員，Linux，gs_usb can0 1 Mbps，兩顆 PJI106 空載：node 1 韌體 `OMS2MD1V101b 2026082110`（這版韌體第一次上機）、node 6 韌體 `OMS2MD1V100b 2026070210T11`；HMI 1.7.0；另開 listen-only candump：`bench_evidence/20261119-step42-operator-candump.log`，對照 HMI 日誌 `hmi-20261119.log`）**。操作員回報「沒什麼問題」；以下只列日誌與 candump 佐證得到的項目。**通過**：(a) 兩軸 Enable（Kp 5、Kd 0.5、tau 0，11:32:23）：FC 相隔 2 ms，兩顆都在 FC 後 0.3～0.6 ms 回第一筆回授，之後各 200 Hz，52 秒內命令與回授的最大間隔 8 ms，沒有誤跳脫；(b) 兩列位置各加 0.1（不是 0.5）按「送出目標」：兩顆的目標在 3 ms 內一起改變，回授位置跟到；(c) Disable：每顆一筆 FD；(d) Enable 後按 Esc：兩顆同時收到 FD；(m) 多軸視窗的確認框開著時按 Esc（11:33:45）：確認框以「否」關閉，兩顆收到 FD，之後到下一次操作員自己按 Enable（11:34:09）之間沒有 FC；(o) 拉桿：拖 node 6 時只有 node 6 的目標改變（−0.33～+0.47），拖 node 1 時只有 node 1 改變；表格把 node 6 改成 +0.206 按 Enter：只有 node 6 動；(j) Kp 打成 150 按「送出目標」：日誌 `mit group refused`，candump 裡 Kp 一直是 5，沒有送出。全程四段 Enable 共 55,800 多筆 MIT 命令，回授錯誤欄一直是 0，FC／MIT 只出現在勾選的 node，沒有 FD 之後才到的 MIT 幀。**沒有佐證（日誌裡沒有對應紀錄，視為未做）**：(e) Enable 中的各項拒絕、(f) 拔掉一顆的電源、(g) 關視窗（11:33:40 的 Disable 可能是這一步，日誌分不出來）、(h) 500 Hz 與介面全程 ERROR-ACTIVE（can0 全程 ERROR-PASSIVE，原因 UNKNOWN，見步驟 43 (o)）、(i) 20 Hz 保持 30 秒、(o) 的 Kp 拉桿、(m) 的單軸 MIT 視窗、(l)、(k)。**觀察**：拉桿把 node 1 的目標拖到 −8.3～+5.1 rad 時，回授速度最高約 1.13 rad/s（node 6 約 0.97），原因 UNKNOWN（驅動器的速度限制或 Kp 5 下的結果）。**新發現（軟體缺口）**：11:26 操作員把兩顆的 01-11 寫入 **EEP** = 6（node 6 原本 5，node 1 原本 0），沒有重新上電。candump：EEP 下載之後 RAM 01-11（303Dh sub 0Bh）立刻讀到 6，沒有任何 RAM 寫入。11:27:51 多軸 Enable 對 node 1 送 FC，node 1 除了 SDO 回覆沒有送出任何幀，0.1 秒後看門狗送 FD，0.3 秒後整組 Disable，錯誤訊息是「發生未預期的錯誤（node 1: no MIT feedback within 0.3s）」。重新上電（11:31:49 兩顆 boot-up；node 6 原本每 10 ms 一筆的 TPDO 186h 從此消失）後同樣的操作正常。所以這兩版韌體上，寫 EEP 的 01-11 會同時改 RAM 的讀值，但運作中的模式要重新上電才換（Configure 能不能套用：UNKNOWN）；`Motor` 只在寫 RAM 的 01-11 之後擋 `prepare()`，寫 EEP 之後沒有擋。同日修正（只在 mock 測過，不在 1.7.0 的安裝檔裡）：`Motor` 對寫 RAM 或 EEP 的 01-11 一樣擋到 Configure／重置／重新上電為止；沒有 MIT 回授的訊息改成「驅動器沒有回傳 MIT 回授」並提示重新上電。**待操作員實機確認 (r)**：把一顆的 01-11 寫入 EEP = 5 並重新上電（驅動器在模式 5 運作），再寫入 EEP = 6、不重新上電，按 MIT Enable：應被拒絕（狀態列，訊息提到 01-11）；按 Configure 後再 Enable：記錄驅動器有沒有回授（Configure 在寫 EEP 之後能不能讓模式生效：UNKNOWN；沒有回授時訊息應是「驅動器沒有回傳 MIT 回授」並提到重新上電）；重新上電後 Enable 應正常。 **(r) 結果，2026-11-19 12:44～12:47（操作員，node 6 韌體 V100b，空載，執行的是修正分支 `fix/eep-mode-pending`；這次沒有另錄 candump，佐證只有 HMI 日誌 `bench_evidence/20261119-step42r-operator-hmi.log` 與操作員的回報「都如預期，沒按 C 拒絕，按了以後可以 Enable」）**：12:46:15 寫入 EEP = 5（操作員另外按了一次 Configure），中斷連線 26 秒後重新連線（操作員照步驟重新上電；日誌看不到 boot-up）；12:46:57 寫入 EEP = 6；12:47:03 按 MIT Enable：**被拒絕**，日誌 `mit enable failed … 01-11 was written but not applied`，沒有送出 FC 的紀錄；12:47:08 按 Configure；12:47:14 Enable：FC 送出後 0.3 秒內有回授（沒有 `no MIT feedback` 的錯誤），12:47:18 Disable。所以寫 EEP 之後按 Configure，這顆驅動器會回應 Enter Motor Mode。**限制**：Enable 時 Kp 0、Kd 0，沒有出力可以用手確認；「Configure 把模式從 5 換成 6」是從回授推得的，前提是模式 5 下驅動器不回應 FC，這一點沒有直接量過（上午只看到模式 0 不回應）；步驟最後的「重新上電後再 Enable」這次沒有做（上午 (p) 已看過重新上電後正常）；V101b 沒有測。第一輪（12:45:19 寫入 EEP = 6 後先按了 Configure 才 Enable）沒有出現拒絕，符合設計。HMI 日誌節錄（兩輪，11:22～11:57）：`bench_evidence/20261119-step42-operator-hmi.log`；操作員匯出的診斷包在本機 `parameter/dexmart-hmi-diag-20261119-112812.zip`（沒有進 git）。 (q) **2026-11-19 同一天第二輪（操作員回報 (e)～(i)、(m) 單軸、(o) Kp 拉桿、(g)「都過」；同一份 candump，已壓成 `bench_evidence/20261119-step42-operator-candump.log.gz`，逐段統計在 `bench_evidence/20261119-step42-operator-analysis.txt`）**。日誌與 candump 佐證：(i) 20 Hz 兩軸 Enable 135 秒（11:46:14 起），命令與回授最大間隔 54 ms，沒有跳脫；(h) 500 Hz 兩軸 Enable 三段共 227 秒（11:48:31、11:49:27、11:50:05），可以 Enable，沒有跳脫，命令與回授最大間隔 12 ms（設定週期 2 ms，是 PC 的排程抖動）；每顆約 113,400 筆命令裡有 35～40 筆沒有對應的回授（約 0.03%；200 Hz 的各段是 0～2 筆），原因 UNKNOWN（驅動器沒回或轉接器掉幀），介面仍是 ERROR-PASSIVE，所以「全程 ERROR-ACTIVE」這一條**不成立**；(o) Kp 拉桿：node 1 的 Kp 從 0 一路拖到 19.9，node 6 的 Kp 不變（操作員這段開始時 Kp 是 0，不是 5）；(e) Enable 中 Multi-Drive 視窗對 node 1 的指令被拒絕（日誌 `Multi-Drive refused: Node 1 由 MIT 控制中`）、Configure 被拒絕（日誌 `refused while controlled what='Configure' holder='MIT'`，沒有對話框），這段期間 candump 沒有多出任何 FC；單軸視窗按 Enable 與切換目前軸的拒絕日誌不記錄，只有操作員的回報；(m) 單軸 MIT 視窗：11:52:28 到 11:55:11 之間 node 1 沒有收到任何 FC，日誌沒有 `mit enable`，11:53:54 有一次 Esc；(f) Enable 中切斷一顆的電源：操作員切的是 **node 1**（不是 node 6）；node 1 最後一筆回授 11:55:53.455，兩顆的 FD 在 11:55:53.579 送出（124 ms 後），訊息寫明 Node 1，node 6 同時收到 FD；node 1 在 11:56:05.921 重新 boot-up，重新連線後兩顆在線。**限制**：(g)、(i)、(f) 與 (h) 的前兩段是在 Kp 0、Kd 0 下 Enable 的（重開視窗後的預設值），這時馬達本來就不出力，所以「放鬆」只能從 candump 的 FD 確認，不能用手感確認；(g) 的關視窗在日誌上和按 Disable 分不出來（11:43:49、11:45:00 各一次整組 FD）。跳脫訊息同樣是「發生未預期的錯誤（node 1: no MIT feedback in the last 0.1s）」，待改。仍 UNKNOWN：(k)、(l)；帶負載；三顆以上；逐軸 Enable 途中跳脫的 0.3 秒內驅動器是否出力；Multi-Drive 指令在 01-11 = 6 時是否會被執行。
43. （HMI，連線設定的「自動搜尋」；2026-11-18 寫好時只在 mock 測過；只送 SDO 讀取，馬達不轉；UART 的 RTU 115200 已在實機量過，見 `bench_evidence/20261118-uart-probe-baud-protocol.jsonl`）(a) UART（PJI106，USB 轉 RS-485）：驅動器改成 RTU 9600（09-18 = 0、09-20 = 0），再改 ASCII 57600（09-18 = 1、09-20 = 3）（寫 EEP 後重新上電，由操作員做），每次在連線設定按「自動搜尋」：找到的鮑率與協議是否正確、站號是否 255、搜尋要多久（等待時間見 (i)，慢鮑率會不會被誤判成沒回應是 UNKNOWN）；(b) Windows gs_usb：驅動器 CAN 速率設 500K 與 100K 各一次，搜尋是否找到、是否找得到 Node；搜尋時在錯誤速率下送出的 SDO 讀取，對同一條匯流排上其他節點的影響是 UNKNOWN（會產生錯誤幀），不要在另一個主站正在驅動馬達的匯流排上搜尋；驅動器在錯誤速率下收到幀之後是否照常答覆也是 UNKNOWN；(c) Linux SocketCAN：`can0` 啟用時搜尋只試一次，找不到時的說明是否正確（位元率由系統設定、列出 `ip link` 指令）；介面未啟用時的指令；(d) 搜尋途中按「停止」：下一次嘗試前停止，視窗不關；(e) 兩個通道都有驅動器時跳出選擇視窗；(f) 找到後一律跳出選擇視窗，只有一組也一樣：按 OK 或 Enter 才連線，按「取消」不連線。2026-11-19 擴大搜尋範圍（站號、資料格式、Node 1～127；全部只在 mock 測過）：(g) UART 站號：把驅動器 09-19 改成 1～32 中的值、站號 255 是否仍回應是 UNKNOWN（台上的 PJI106 兩個都回應；其他系列與 RS-232 的 17 沒量過）；搜尋在第 2 階段用 09-19 的值找到時，表單的站號是否填成該值、之後能否連線；(h) UART 資料格式：支援 09-18 Bit1～4 的系列（F01MDS2、F02MDA、I01MDS1 等）設成 8E1、7E1 之類後，搜尋是否在第 3 階段找到、表單的資料位元／同位檢查／停止位元是否正確（台上沒有這些系列；PJI106 的 ASCII 只回 8N1）；(i) 每個站號等 0.06 s 加上請求的傳輸時間：依 PJI106 在 115200 整個回覆 18 ms 內到達而定，其他轉接器（FTDI 預設延遲 16 ms、Windows）與慢鮑率下會不會漏掉回覆是 UNKNOWN，漏掉時把 `modbus_serial.PROBE_WAIT_S` 加大；遲到的回覆會在下一個站號的等待中被認出（mock 測過）；(j) 四個階段都沒找到時的詢問框：按「是」繼續站號 33～254、進度文字與預估分鐘數、按「停止」能否中止；(k) CAN Node 1～127 一次送出（每幀間隔一個幀時間）：SocketCAN 的 txqueuelen 10 會不會塞滿（No buffer space available）、gs_usb 的送出佇列在正確與錯誤速率下的行為都是 UNKNOWN；Node 設成 33 以上的驅動器是否找得到；(l) 搜尋時序列埠全程開著：搜尋結束後按 OK 連線時埠是否已釋放（Windows 一個埠只能開一次）；(m) 2026-11-19 對抗測試後的修正（全部只在 mock 與假序列埠測過）：回覆損壞時同一站號多問一次、Modbus exception 與不在 1～127 的暫存器值只列為候選、CAN 只計 1001h 的 SDO 回覆或 abort、序列埠寫入逾時 1 秒。真實轉接器的雜訊多寡、寫入卡住時 `write_timeout` 是否生效、關閉序列埠會不會也卡住、PJI 驅動器在錯誤設定下會不會回 exception、gs_usb 在錯誤速率下送出失敗要多久（127 幀全部逾時時，按「停止」最多約 13 秒才生效），都是 UNKNOWN；(n) 2026-11-19 審查提出、待實機確認：收到候選回覆後立刻問下一站，沒有 3.5 字元間隔，驅動器會不會漏接下一個請求；搜尋對每個序列埠送出 Modbus 位元組，非 RS-485 裝置（例如 cdc_acm 的 USB-CAN 轉接器）的反應；序列埠開啟或關閉卡住時連線設定視窗能否關閉；`ip -details` 回報的 bitrate 不在表單選項內（例如 999999）時，找到的驅動器能否連線；SocketCAN 速率錯誤且出現 ENOBUFS 時，是否仍看得到 `ip link` 指令。以上都是 UNKNOWN。(o) 2026-11-19 實機（PJI106 node 6，Linux，can0 1M，CH343 USB 轉 RS-485，只送讀取，用產品的搜尋程式但不經視窗）：表單存錯設定（ASCII 9600、站號 99）時，CAN 找到 1M Node 6，UART 找到 RTU 115200 8N1 站號 255 Node 6，連跑 3 次結果相同，每次約 4.3 秒；搜尋結束後立刻用找到的設定開埠讀 09-19，兩個介面 3 次都讀到 6，序列埠有釋放（Linux）；停止在下一次嘗試前生效（0.04 秒）。CAN 每輪 127 幀一次送出，共 1019 幀全是 SDO 讀取請求，TX 錯誤 0，txqueuelen 10 沒有塞滿（步驟 (k) 的 SocketCAN 部分）。can0 在測試前後都是 ERROR-PASSIVE，原因 UNKNOWN。證據：`bench_evidence/20261119-auto-search-real.jsonl`、`bench_evidence/20261119-auto-search-reopen.jsonl` 與同名 `-candump.log`。(p) 2026-11-19 操作員實機驗收（PJI106，Linux，HMI 視窗，09-18、09-19、09-20 由操作員寫 EEP 後重新上電）：RTU 9600（09-18 = 0、09-20 = 0）找到 UART RTU 9600；ASCII 57600（09-18 = 1、09-20 = 3）找到 UART ASCII 57600 8N1；09-19 = 7 時 UART RTU 115200 與 CAN 1M 都找到 Node 7，並用 UART 連上。09-19 同時是 RS-485 站號與 CAN Node ID。操作員確認：選擇視窗按「取消」與焦點在「取消」時按 Enter 都不連線；按 OK 或 Enter 才連線；搜尋途中按「停止」會列出已找到的結果，按 OK 只填入表單；UART 那行完整顯示鮑率、站號與 ID；參數搜尋的標示與上下鍵正常。測完 09-18 = 0、09-19 = 6、09-20 = 4，重新上電後讀回 RAM 與 EEP 相同，CAN 回到 Node 6。證據：`bench_evidence/20261119-step43-operator-candump.log.gz`、`bench_evidence/20261119-final-link-params.json`。仍未驗：Windows（含 gs_usb 跨速率）、CAN 錯誤速率、8N1 以外的資料格式、站號 33 以上的深度搜尋。
44. （HMI，參數頁的搜尋；2026-11-18 寫好時只在 mock 測過；只讀，馬達不動）(a) 未連線的離線檢視：搜尋「減速比」：01-29、01-30 兩列標成橘色、選到 01-29、說明欄顯示它的說明、計數 1／2；▼ 到 01-30，再 ▼ 回 01-29；(b) 連線 PJI106 後搜尋「0129」與「011C」：都找到 01-29；搜尋「KT」找到 01-31；(c) 搜尋中等兩秒（參數頁每 2 秒更新數值）：選取不會跳走；(d) **在搜尋欄按 Esc**（可先讓一軸 MIT Enable、空載）：馬達放鬆、狀態列寫急停，搜尋文字清空；(e) Windows 上（Release 版）：斑馬紋的列被搜尋到時仍是橘色（顏色蓋過條紋只在 Linux 的 Tk 8.6.17 量過）；(f) 存取等級 0：被隱藏（顯示「-」）的參數只能用編號找到，名稱與說明不會出現在說明欄。
45. （HMI，MIT 控制中雙擊參數列（#14）；2026-11-26 寫好時只在 mock 測過；空載，MIT Enable 只由操作員執行）(a) node 6 在 MIT 控制視窗 Enable 並連續送出：在參數頁雙擊 09-17：不開小算盤，狀態列顯示「參數：MIT 控制執行中，請先停止再修改參數。」，MIT 視窗的 Disable 與 ■ 仍可按；在診斷頁雙擊一列「參數 …」也一樣；(b) MIT 多軸控制只勾另一顆（不是目前軸的那一顆）並 Enable：在參數頁雙擊 09-17：同 (a)；(c) 全部 Disable 後雙擊 09-17：小算盤照常開出；在小算盤裡按 Esc：小算盤關閉、狀態列寫「已送出停止（FD）」，另一個終端機的 candump（只聽）看到送給每一個 Node 的 `FFFFFFFFFFFFFFFD`。
46. （HMI，診斷頁 OP Data 的 Table03 列；2026-11-25 寫好時只在 mock 測過；來源欄只讀，馬達不動。(c) 的小算盤只開不按確定；要寫參數才是寫入，另按步驟的規定由操作員做）規則照 A_HMI V3.02 `tmDiagOPTableLookUpCode85`；表格取自 `.ddi2`。(a) PJI106（V100b）在 MIT 模式（01-11 = 6）：OMS2MD1 V0100 檔沒有 MIT 的表，五列來源欄維持「Table03」、雙擊提示 03-xx／04-xx（A_HMI 同一個檔顯示「?」，請用 A_HMI 對照）；(b) 01-11 = 0 加 Configure、01-12 = 1（數位設定）：目標速度列顯示參數，對應 Digital Num.（Diag09 = 0～3 是 03-01～03-04，藍色；4～7 是 03-17～03-20，參數檔標為保留，不是藍色、雙擊提示 03-xx），Duty 列顯示 NA；01-12 = 0 時顯示 Analog X；改變 IO 輸入使 Digital Num. 改變，來源欄跟著變；(c) 雙擊藍色的列：開出來的小算盤標題是畫面上顯示的那一個參數，數值與參數頁相同；(d) 加速度時間、減速度時間、轉矩限制三列對照 A_HMI（同一顆驅動器、同樣的設定）：來源欄文字相同；(e) 01-11 = 1（Duty）加 Configure、01-12 = 1：Duty 列有參數、速度列 NA；(f) 寫 EEP 01-11 或 01-12 後不按 Configure：記錄來源欄顯示的是新設定還是驅動器正在跑的模式（步驟 42(p) 量過：EEP 寫 01-11 後 RAM 01-11（Diag07）立刻讀到新值，模式要 Configure 或重新上電才換）。UNKNOWN：這五個暫存器（4603h、4608h、460Ah～460Ch）的值是否就是規則指到的參數的值（診斷頁只讀值，沒有比對）；Digital Num.（4602h，M1 × 2 + M0）由哪些輸入形成；OMS2MD1 V0100 在 MIT 模式的顯示（A_HMI 顯示「?」，我們維持提示）；C05IDA1 V0300 與 F02MDB V0203／V0300／V0400 的 `.ddi2` 每列多一個逗號，A_HMI 的 CSV 讀法把它併進最後一欄（引數 `Speed,`），A_HMI 會顯示「Digit」或「NA」，我們刻意不解讀、維持提示；I04VDU1 V0503 與 J06VDU1 V0204 的表格有空的儲存格，規則的答案是空字串，我們不顯示；Digital Num. 超出 Digital* 清單長度時 A_HMI 讀到清單外（未定義），我們不解讀；A_HMI 只解析 Code 85 與 91 的 `.ddi2`，其他 Code 不解讀；其他系列（來源為 Table01、Table02、Table06 等）的列在規則沒有答案時維持原來的「量測值」提示，這些系列的值是否同樣由 03／04 組參數決定未確認；規則指到 `.mdi2` 標為保留的參數（OMS2MD1 V0100 的 03-17～03-28、04-17～04-28 等）時不開小算盤，這些參數在實機上是否決定這個值未確認；01-12 = 7（A0X／Digital 切換模式）在 OMS2MD1 V0100／V0101 的 Table03 沒有對應欄，五列維持提示，這個設定下驅動器實際用哪個來源未確認；寫了 01-11／01-12 還沒套用時，規則用的是新值（A_HMI 相同），來源欄可能不是驅動器正在用的參數；有些非關節模組的檔案 `.ddi2` 的 Digital* 清單指到 `.mdi2` 裡名稱對不上的參數（H05MDS1 V0301／V0302 的加速度列指到 04-01～04-03「Indexing Speed 17～19」；LC1MDS1 V0300～V0302 指到 Cafe 參數；F01MDS2／3／4 V0300、J06VDU1 也有），A_HMI 一樣顯示並開啟，我們照做（小算盤標題顯示參數的真正名稱），哪一邊的檔案正確未確認。
47. （HMI，`driverlist/` 依系列分資料夾；2026-11-26 寫好時只在 mock 測過；只連線與讀取，馬達不動；Windows 與 Linux 各做一次，用發布的 app 資料夾，不是原始碼）以 PJI106（韌體 `OMS2MD1V100b`，檔案 `OMS2MD1_V0100_Note_*`）為例。(a) 照發布的樣子連線，檢視 → 驅動器資料：「參數檔來源」是 `…/driverlist/OMS2MD1/OMS2MD1_V0100_Note_CH.mdi2 (external)`，沒有「參數檔資料夾問題」；進階設定的驅動器型號是 OMS2MD1、V0100。(b) 斷線，把 `driverlist/OMS2MD1/` 裡全部 `OMS2MD1_V0100_Note_*` 檔**移**到 `driverlist/` 最上層（不是複製），重新連線：來源變成 `…/driverlist/OMS2MD1_V0100_Note_CH.mdi2 (external)`，驅動器型號仍是 OMS2MD1、V0100，Monitor 頁有資料（.ddi2 有配到）。(c) 斷線，再從 (b) 的檔案**複製**一份 `OMS2MD1_V0100_Note_CH.mdi2` 回 `driverlist/OMS2MD1/`，重新連線：驅動器資料的「參數說明檔」是「無」，「參數檔資料夾問題」寫 duplicate 並列出 `OMS2MD1/OMS2MD1_V0100_Note_CH.mdi2` 與 `OMS2MD1_V0100_Note_CH.mdi2` 兩個路徑；刪掉這份複製的檔。(d) 在 `driverlist/OMS2MD1/` 裡建一個資料夾 `old/`，重新連線：問題列出 `OMS2MD1/old: a folder two levels down is not read`，其他照常；刪掉 `old/`，檔案移回 `OMS2MD1/`。(e) Windows Setup.exe 安裝在舊版（`driverlist/` 是平的）之上：安裝後 `C:\Program Files\Dexmart HMI\driverlist\` 只有系列資料夾、最上層沒有 `.mdi2`／`.ddi2`，(a) 的結果相同。`.deb` 升級同樣檢查 `/opt/dexmart-hmi/driverlist/`。Inno Setup 的 `recursesubdirs createallsubdirs` 與 `filesandordirs` 在這台機器上沒有跑過（CI 的 Setup.exe 工作會跑），結果 UNKNOWN。
48. （HMI，OD 分頁；2026-11-26 寫好時只在 mock 測過；(a)～(f) 只送 SDO 讀取，馬達不動；(g) 是參數寫入、(j) 寫入 3014h，只由操作員執行；另開 `candump -l can0` 只聽）PJI106（OMS2MD1V100b），CAN。檢視 → OD（物件字典）。(a) 診斷分頁旁出現 OD 分頁，上方 EDS 顯示 OMS2MD1 V0100，樹狀清單 156 個物件；(b) **逐一展開每個有「+」的物件，並點選每個沒有子索引的物件**（或全部展開後按「重新讀取」），記錄：哪些列的數值欄是 abort（記下 abort 碼）、哪些逾時（狀態列顯示逾時，該次讀取到此為止）、子索引 0（NrOfObjects）在 3001h 等參數表上回什麼。EDS 列出的物件驅動器是否全部實作是 UNKNOWN；mock 對它沒有的物件一律回 06020000h，不代表實機；(c) 60E3h：EDS 列為單一數值（UNSIGNED32），驅動器實際有子索引（CANopen v8 §17.6.6.2 與步驟 22 的實機讀取：sub 0 是個數，sub 1 起是 method）。記錄 OD 分頁這一列顯示的值（預期是個數 31）；(d) 展開 3001h 與 303Dh：數值與參數分頁的「數值」「Ram」欄相同；(e) 雙擊 6040h、60FFh、300Ah、1017h、300Bh:01 各一次：狀態列顯示「…在 OD 分頁是唯讀。」，candump 這段時間沒有任何 SDO 下載幀（ID `600h + node`、第一個位元組是 23、27、2B、2F 或 21 的幀）；(f) 資料長度：記錄整數型別卻只顯示 16 進位位元組（例如 `1F 00 00`）的列，表示驅動器回覆的長度與 EDS 的資料型別不同；(g) 雙擊 RAM 表的 09-17（3045h:11）：candump 先有一筆對 3045h sub 11h 的讀取，接著開出小算盤、寫入對象是 Ram、顯示的是剛讀到的值；輸入 99：拒絕、沒有送出；輸入 2 再寫回原值：candump 各只有一筆對 3045h sub 11h 的下載與讀回；(h) MIT 控制視窗 Enable 並連續送出時（空載，只由操作員執行）展開 303Eh：數值照常讀出，MIT 沒有因看門狗 Disable，candump 的 MIT 幀間隔沒有拉長；再把參數表全部展開後按「重新讀取」（約 1900 筆讀取）：同樣記錄 MIT 幀間隔有沒有拉長（mock 量不到實機的匯流排負載）；這時雙擊參數列：不開小算盤，狀態列顯示「參數：MIT 控制執行中，請先停止再修改參數。」；最後再按一次「重新讀取」，讀取途中按 ■（MIT 也跟著停止）：candump 的 SDO 讀取隨即停止；(i) UART 連線：檢視選單的 OD 項目不能按，分頁不顯示；(j)（寫入 3014h = 0，只由操作員執行；在 Net IO 的 X 全部關閉、馬達沒有運轉時做）走工作佇列的停止不能排在整輪 OD 讀取後面：Net IO 視窗先讀取一次；OD 分頁把參數表全部展開，按「重新讀取」後立刻到 Net IO 視窗按「全部取消」並確認（整輪約 1900 筆；實機讀完一輪要多久是 UNKNOWN，先記錄這一輪的時間，來不及就重做）。candump 裡 3014h 的下載（它前面有程式自己對 3045h sub 01h～10h 的 16 筆讀取）要出現在 OD 讀取的中間，不是整輪讀完之後；記錄按下確認到 3014h 下載之間隔了多久。下載之後 OD 讀取接著做完，展開的列都有數值。Multi-Drive 視窗用「傳送指令」送的 ISTOP／FREE／SVOFF／BRAKE 列、CiA 402 視窗的歸零目標、✖ 中斷連線走同一個佇列（mock 只測了「全部取消」）。參數分頁的輪詢仍是一個工作讀 576 筆，這類停止排在它後面要等它讀完（2026-11-26 mock 量到 576 筆；另案處理）。2026-11-27 實機（PJI106 node 6，只讀；`bench_evidence/20261127-132915-od-readonly-node6.json`、`bench_evidence/20261127-132915-od-readonly-candump.log`）：驅動器 100Ah 是 `OMS2MD1V101b 2026112010T2`（V0101，不是上面寫的 V100b），內建 EDS 只有 OMS2MD1 V0100，分頁只顯示「此型號沒有 EDS 檔」，(b)～(f) 沒有東西可測。使用者決定 EDS 只認型號、不鎖版本：現在沒有同版本的檔案時改用同一型號最接近的版本（先找較舊的），這顆驅動器會用 `OMS2MD1_V0100_20260506_R10_CIA402CAN.eds`（mock 測過）。(a) 上方 EDS 預期顯示 OMS2MD1 V0100、檔名列是 V0100 的檔案；可修改的列仍依驅動器的 V0101 參數檔。(a)～(f) 等操作員用新版重跑；V0100 的 EDS 列出的物件 V0101 韌體是否都有、資料型別是否相同：UNKNOWN，由 (b)、(f) 記錄。
49. （HMI，參數複製視窗重做；2026-11-26 寫好時只在 mock 測過；(a)～(c) 只讀，(d) 起的寫入與 (h) 的 MIT Enable 只由操作員執行；空載；兩顆 PJI106，來源 node 3、目標 node 6，或反過來。2026-11-28 的 bench 只有一顆 PJI106：(c)～(h)、(k)、(l) 需要兩顆，只有一顆時記為「跳過（一顆馬達）」，(a)、(b)、(i)、(j)、(m) 一顆就能做）另一個終端機開只聽的 `candump can0`。(a) 工具 → 參數複製到多顆馬達…：標題與來源列是目前軸；「不複製」有 01～09 九個按鈕，存取等級 0、OMS2MD1 V0100 參數檔時括號裡應是 16、14、17、24、16、8、26、30、32（由參數檔算出，含保留列與工程級參數，模擬用的是同一個檔）；改成存取等級 3 再開一次視窗：應是 12、7、17、16、3、8、14、18、32（偏移、校正類、09 群組與保留列；工程級參數等級 3 時預設會複製，保留列預設不複製，使用者 2026-11-27）；(b) 用滑鼠與鍵盤各操作一次群組清單：點按鈕開清單，連點兩列都打勾、清單不關；Tab 到按鈕按空白鍵開清單，↓ 移動、空白鍵勾選、Enter 關閉後鍵盤仍在按鈕上；09 的清單裡 09-19 是灰色、點了不變；「清除」後 09 只剩 10（09-19、保留的 09-23～09-25、存取等級 0 的工程級 09-26～09-31）；再「全選」回到 32；存取等級 3 時「清除」後 09 只剩 4（09-19、保留的 09-23～09-25）；06 群組的保留列（名稱「-」）預設打勾，「清除」後仍打勾，點它可以取消，「全選」又打勾；(c) 勾 node 6，按「比較」：candump 上對兩顆都只有讀取（`40` 開頭的 SDO 請求），沒有寫入；差異表的列與兩顆 EEP 實際的差異一致（2026-11-12 量到這兩顆只差 01-23／01-24、03-01、03-05、09-19；01-23／01-24 是工程級、09-19 一律不複製，所以表裡最多是 03-01、03-05，統計列的「不複製但不同」應包含 01-23／01-24）；改一下目標或「不複製」：差異表清空、「開始複製」變灰；(d) 重新比較，取消其中一列的勾選，按「開始複製」：確認框寫 Node 6 的列數；candump 上對 node 6 的寫入筆數等於那個列數，沒有被取消的那一列；結果表 node 6「讀回與來源相同」；`backups/` 的備份檔留有寫入前的值；(e) 再按「比較」：只剩剛才取消的那一列；(f) 驅動器重新上電後，參數頁讀 node 6 的那幾列與來源相同；(g) 兩顆都勾（三顆時）或把來源換成另一顆再做一次，確認每顆目標一列結果；(h) 一顆在 MIT 控制視窗 Enable 並連續送出時按「開始複製」：不跳確認框，狀態列顯示「參數複製：MIT 控制執行中，請先停止再複製參數。」，MIT 的 Disable 仍可按；對正在被控制的那顆按「比較」：狀態列拒絕；(i) 視窗開著時按 Esc：狀態列寫急停，candump 看到送給每一個 Node 的 `FFFFFFFFFFFFFFFD`；(j) Windows（Release 版）：群組清單開關、鍵盤焦點、☑／☐／✕／→ 字元顯示；(k) 比較之後，到主視窗參數頁把來源的一個要複製的參數（例如 03-05）的 EEP 改成別的值，回到複製視窗按「開始複製」並確認：candump 上對目標沒有寫入，狀態列寫「來源的參數在比較之後改變了，未寫入，請重新比較。」，`backups/` 沒有新檔；(l) 一顆在 MIT 連續送出時對另一顆按「比較」（只讀，每顆約 288 筆 SDO 讀取）：記錄 MIT 那一軸的回授與看門狗有沒有受影響；(m)（2026-11-27，規則改在 SDK 寫入時檢查）存取等級 0：參數頁小算盤寫 RAM 01-23（工程級）、參數頁或參數檔視窗雙擊 06-27（保留）各試一次：都跳出「需要存取等級 3」、不開小算盤，candump 上沒有任何 `2x` 開頭的寫入；進階設定改成等級 3 後（2026-11-27 起等級 3 全部開放）：01-23 的 RAM 寫入照常（寫回原值）；06-27 在 V0100 參數檔下也可寫入：參數頁小算盤寫 RAM 06-27，只寫它目前的值（bench 的 PJI106 是 50，先讀出確認），candump 上對該 node 一筆 `2x` 開頭、位址 3042h sub 1Bh 的寫入（`2B 42 30 1B` 開頭），讀回不變，馬達沒有任何動作。等級 3 時參數檔視窗按「寫入驅動器」：確認框寫「參數檔標為保留的參數 N 個不會寫入。」，candump 上沒有對 06-27 的寫入；雙擊 06-27 那一列單筆寫入（同一個值）才會寫。(n)（2026-11-28，參數檔「寫入驅動器」略過驅動器不接受的列；只在模擬下測過；寫入只由操作員執行；一顆 PJI106 即可，韌體 `OMS2MD1V100b`，07-23～07-25 的 Max／Min 是 0..0）存取等級 0，開啟 A_HMI 存的參數檔 `tests/data/106.PELB`（07-23 = 32），按「寫入驅動器」：確認框除了不同參數的個數與備份檔，另寫「驅動器或參數檔不接受的參數 N 個不會寫入：」並逐行列出編號與原因，至少有 07-23（32）與 07-25（600），原因是 `the drive's own range is 0..0`（模擬器只有 07-23～07-25 是 0..0、其他列的 Max 都是 FFFFh，所以模擬時 N = 2；實機若還列出別的列，記下編號與驅動器的 Max／Min）；不同參數的個數或內容不是預期時按「否」並記錄；按「是」：沒有錯誤框，結果是「完成」，狀態列沒有「寫入失敗」；candump 上沒有對 07-23 的 EEP 寫入（`2B 07 30 17` 開頭），其餘的列照常寫入；之後用備份檔（`backups/`）寫回原值。另做一次只差 07-23 的情形（例如把剛寫入後的 EEP 存成參數檔，用文字編輯器把 07-23 改成 32，再開啟寫入）：不出確認框，提示框寫「沒有要寫入的參數。」與同一行 07-23 的原因，candump 上沒有寫入。UNKNOWN：差異表的 ✕（目標參數檔拒絕）在兩顆同檔案的實機上不會出現，只在模擬下看過；驅動器自己拒絕某一列（SDO abort）時結果會是「停在 xx-xx：原因」、該顆剩下的列不寫，這條路徑只在模擬下測過；不同型號或韌體之間複製，驅動器是否接受每一列未驗證；參數檔標為保留（名稱「-」）的列只在存取等級 3 寫入（2026-11-27 起，與 A_HMI 相同），這些列在驅動器裡的意義未知，寫入其他值後驅動器的反應未驗證（例如 06-27 在 V0101 參數檔是 MBrake Start Duty）；`Motor.check_many` 與 `write_many` 用同一組檢查（參數檔的範圍與遮罩；範圍取自 `params.json` 或參數檔標為保留的列另外讀驅動器自己的 Max／Min 表），它預先標出的拒絕與實機真正寫入時驅動器的反應是否一致未驗證。
50. （HMI，MIT 連續送出時不開對話框；2026-11-30 移到 1.8.0 上，只在 mock 測過；MIT Enable 只由操作員執行；空載，一顆 PJI106 即可，另一個終端機開只聽的 `candump can0`）MIT 控制視窗先開好、還沒 Enable。(a) 讀取途中才開始 MIT：參數頁按「參數另存為」選好檔名，讀取一開始就到 MIT 視窗 Enable（kp 0）並連續送出；讀完後狀態列寫「參數另存為：完成 …」，沒有跳出對話框。(b) 同樣做法：開啟剛存的檔，MIT 停止時在參數檔視窗按「比較」，讀取途中 Enable MIT：讀完後狀態列寫「完成：總共有 n 處不一樣」，沒有對話框。(c) MIT 連續送出中，在參數檔視窗按「比較」：狀態列寫「跟驅動器參數比較：MIT 控制執行中，請先停止再比較參數。」，沒有讀取；按「寫入驅動器」：狀態列寫「將參數檔寫入驅動器：MIT 控制執行中，請先停止再寫入參數。」，沒有確認框，candump 上沒有 `2x` 開頭的下載。(d) 以上每一步之後 MIT 視窗的停止鈕都按得到，最後按停止，candump 有 FD。MIT 停止後在參數檔視窗按「寫入驅動器」：對話框照常出現。檔案是 (a) 剛從同一顆驅動器存的，數值相同，所以出現的是寫著「參數檔與驅動器相同，沒有要寫入的參數。」或「沒有要寫入的參數。」的提示框，不是確認框；candump 上沒有下載。UNKNOWN：MIT 連續送出時開檔案選擇視窗（另存為、開啟檔案）會不會擋住停止鈕或 Esc，Linux 與 Windows 都沒量過，這一步不在 MIT 中開檔案選擇視窗；確認框開著時才 Enable MIT 的情形只在 mock 測過。
51. （HMI，未驗證的外部參數檔；2026-11-30 寫好時只在 mock 測過；(a)～(c) 只讀，(d) 是參數寫入、只由操作員執行；一顆 PJI106，另一個終端機開只聽的 `candump can0`）把 `driverlist/OMS2MD1/OMS2MD1_V0100_Note_CH.mdi2` 複製一份到別處備份，再用文字編輯器把原檔某個參數的說明改一個字（數值不改）。(a) 未連線時參數頁的離線檢視清單出現「OMS2MD1 V0100（外部，未驗證）」；把原檔換回備份後重開程式，變回「（外部）」。再換成改過的檔。(b) 連線 node 6，檢視 → 驅動器資料的「參數檔來源」標「外部，未驗證」；參數、監視、診斷照常讀得到。(c) 存取等級 0 時雙擊任一參數改值：錯誤寫「not a published file; writes from it need access level 3」，candump 上沒有 `2x` 開頭的下載。(d) 操作員切到存取等級 3 後寫同一個 RAM 參數：照常寫入並讀回。台上的驅動器韌體在已驗證清單上，所以 MIT 照常可用；「韌體未驗證時不給控制」只在 mock 測過。做完把原檔換回備份。
54. （HMI，OD 分頁存取等級 3 寫入任何物件；2026-11-30 寫好時只在 mock 測過；(a) 只讀，(b) 起是寫入、只由操作員執行；空載，一顆 PJI106，另一個終端機開只聽的 `candump can0`）檢視 → OD（物件字典）。(a) 存取等級 0：存取欄是文字（6040h「讀寫（可對應 RPDO）」、6041h「唯讀」、300Ah「唯寫」）；雙擊 6040h、1017h、300Ah：狀態列寫「…：存取等級 3 才能寫入。」，300Bh:01 仍是「…在 OD 分頁是唯讀。」，candump 上沒有下載（步驟 48(e) 的唯讀提示現在只剩唯讀的列）。(b) 切到存取等級 3：可寫的列變青綠色。雙擊 1017h（heartbeat），寫入目前的值：確認框以 Node 6 開頭；candump 上一筆對 1017h sub 00h 的下載與一筆讀回，數值欄顯示讀回的值。再輸入 70000：錯誤框寫超出 UNSIGNED16 範圍，沒有下載。(c)（RAM 01-11 = 5、CiA 402 尚未啟用、馬達沒有運轉時做）雙擊 6060h，寫入目前的值（先讀出確認）：確認框多一行「此物件可能讓馬達運轉或出力。」；寫入後先試切換語言：被拒絕（CiA 402 控制中）；按 ■：candump 有 6040h = 0（`2B 40 60 00 00 00`），之後切換語言可以了。記錄驅動器對這個 6060h 寫入的反應（6061h 是否跟著變）：UNKNOWN。(d) 不要從 OD 分頁寫 6040h 的啟動序列（06、07、0F）；只記錄雙擊 6040h、寫入 0（Disable Voltage）時 candump 上的下載與讀回，以及讀回的值是否等於 0（驅動器是否把 Controlword 原樣讀回：UNKNOWN，不同時程式會顯示讀回不符）。(e) Net IO X 全部關閉、馬達沒有運轉時，雙擊 3014h 寫 0：candump 上一筆 3014h 下載；之後按 ■ 再一筆 3014h = 0 的下載（這個連線寫過 X，停止就清 X，寫的是 0 也一樣）。(f) MIT 控制視窗 Enable 並連續送出時雙擊 1017h：不開視窗，狀態列寫「MIT 控制執行中，請先停止。」，停止鈕按得到。(g) 雙擊 300Ah 寫 0x27（Configure）：確認框有「此物件可能讓馬達運轉或出力。」；candump 上一筆 300Ah 下載、沒有讀回。UNKNOWN（模擬器無法回答）：驅動器對 OD 寫入的 6040h、6060h、607Ah、60FFh、6071h、PDO 通訊與映射設定（1400h～1BFFh）、1005h（SYNC COB-ID，設 bit 30 會讓驅動器自己送 SYNC）的實際反應；寫 rww 物件後讀回是否等於寫入值；第二軸（68xxh）與 SDO 寫 3051h 的效果（程式拒絕，沒有測）。2026-11-30 審查補充（只在 mock 測過）：(h) 程式拒絕能讓驅動器 Enable Operation 的 6040h（bit 0～3 全為 1，例如 0x0F、0x1F、0x10F）在下列情況寫入：6060h 或 6061h 是 CSV／CST／PV／PT 而對應的目標（60FFh 或 6071h）不是 0；CSP 或 Basic Joint 時 607Ah 不等於 6064h；Basic Joint 時 6071h、60B2h、60FFh 不是 0 或 RAM 07-21／07-22 不是 0（同 CiA 402 視窗的 Enable，但只拒絕、不代為清除）。CSP 比對 607Ah 與 6064h 要完全相等：馬達不出力時 6064h 會不會跳動幾個 inc、讓這條比對永遠不成立：UNKNOWN。(i) 寫入會 Enable Operation 的 6040h（bit 0～3 全為 1）或 3014h 的過程中任何時刻按 ■：不是擋下這次下載，就是在下載之後再送一次 Disable Voltage／X = 0（mock 逐點測過；實機的時序 UNKNOWN）。其他 CiA 402 物件只會被擋下，下載之後不補送，見 (n)。(j) CiA 402 物件照 CiA 402 視窗同一功能的規則拒絕（mock 測過）：PP 以 6040h 0x06、0x07、0x0F 進入 operation enabled 後寫 6060h = 3：被拒絕，candump 沒有 6060h 的下載；寫 6040h = 0x07 後再寫 6060h = 3：送出。沒在 CiA 402 視窗 Enable 過（沒有速度上限）時寫 60FFh = 100：被拒絕，寫 0：送出。PP operation enabled 時寫 6040h = 0x1F 而 6081h 超過 CiA 402 視窗的 vmax：被拒絕。Homing 模式寫 6040h = 0x1F：被拒絕。CSP 在 CiA 402 視窗 Enable 後，OD 寫 607Ah 每次最多離上一個目標 vmax × 10 ms，寫 0 也一樣（「寫 0 一律允許」只適用 60FFh 與 6071h；607Ah 的 0 是位置）；從 OD 寫 6040h 進入 CSP operation enabled 時沒有上一個目標，OD 寫 607Ah 任何值都被拒絕（同 `set_position`）。OD 寫了會 Enable Operation 的 6040h（bit 0～3 全為 1）之後，即使 6041h 還沒顯示 operation enabled，寫 6060h（OD 或 CiA 402 視窗）也被拒絕，直到送出不會 Enable 的控制字（例如 0x07、Disable Voltage）為止。沒有比照的（理由見 CHANGELOG 該條）：6060h 的值不在 SDK 的模式表、6083h／6084h 與 6098h（只有 HMI 視窗檢查：加減速上限、60E3h 支援的 method）、`prepare()`（RAM 01-11 = 5）與停止後要重新 Enable 的限制（OD 寫入照設計不需要）。仍 UNKNOWN（硬體）：RPDO 通訊參數 1400h～15FFh 的 COB-ID（sub 01h）改成與另一軸相同的 PDO COB-ID 時，這顆驅動器會跟著那一軸的幀動作，而這一軸的停止涵蓋不到。TPDO 1800h～19FFh 的 COB-ID 改成另一軸的 PDO COB-ID 時，這顆送出的幀會變成那一軸的命令或蓋掉它的回授，同樣涵蓋不到。程式只拒絕 RPDO 與 TPDO COB-ID 設成「其他 node 的預設 PDO COB-ID」（180h～57Fh 中 node 號不是自己的，node 1～127 都算，不只連線中的軸）：另一軸改過的 COB-ID 程式不知道（SDK 的 `Motor` 不知道同一條匯流排上其他軸的設定，要逐軸讀取才知道），所以沒有擋；映射參數 1600h～17FFh 只決定收到的幀放進哪個物件，單獨改映射不會讓驅動器去接另一軸的幀；OMSX 的 COB-ID 依 v8 §14.2.1 是唯讀，驅動器可能直接拒絕這類寫入。605Ah（quick stop option）、605Dh（halt option）、6085h（quick stop deceleration）當一般物件寫入後，會改變程式重送的停止字（Quick Stop、Halt）實際讓驅動器怎麼停：UNKNOWN。1005h 設 bit 30 且 RPDO 為同步傳輸時，停止之後的下一個 SYNC 是否會套用先前緩衝的設定值：UNKNOWN。60B0h～60B2h（位置、速度、力矩偏移）在 OD 寫入沒有上限：CSP／CSV／CST 時驅動器是否把偏移加到目標上（等於繞過 607Ah 步距、60FFh 速度上限與 6071h 力矩上限）：UNKNOWN。驅動器收到 6040h = 0x0F 之後 6041h 要多久才顯示 operation enabled（程式不論有沒有延遲，都以「最後送出的控制字會 Enable」拒絕 6060h，CSP 時也據此檢查 607Ah 步距）：UNKNOWN。經 RPDO 映射送出的 6040h 不計入這條規則（`send_rpdo` 不檢查映射內的值）。2026-11-30 第二個模型審查補充（只在 mock 測過）：(k) 雙擊 1600h:00：寫入視窗的範圍是 0～8（EDS 的 HighLimit），輸入 9：錯誤框，candump 沒有下載；雙擊 1005h 輸入 0、雙擊 1400h:01 輸入 0：同樣被拒絕（EDS 的 LowLimit 是 1）。驅動器自己對這些值的反應沒有測：UNKNOWN。(l) RAM 09-16 不是 0 時雙擊 3014h 寫 1 或 0：錯誤框寫 09-16 反向、沒有寫入，candump 上有 RAM 09-16 的讀取（3045h sub 10h）、沒有 3014h 的下載。(m) 寫會 Enable Operation 的 6040h 或 3014h 的當下，對同一軸按 MIT 控制視窗的 Disable（不是 ■）：下載之後多一筆 6040h = 0（Disable Voltage）或 3014h = 0（mock 逐點測過；實機的時序 UNKNOWN）。補送失敗時（mock 以送不出幀模擬），跳出錯誤框「停止命令沒有送出，馬達可能仍在運轉。請立即切斷馬達電源！」（MIT 連續送出中也跳出），CiA 402／Net IO 維持「控制中」，下一次停止會再送；下載本身逾時（結果不明）時一樣補送，補送也失敗時錯誤框同時寫出寫入的逾時。2026-11-30 第八輪審查補充（只在 mock 測過）：(n) 停止只算針對被寫入那一軸的：■、Esc、中斷連線、關閉程式每一軸都算；CiA 402 視窗的停止鍵與 MIT 控制視窗的 Disable 只算按下時的目前軸。mock 測過：6040h = 0x0F 正在送往 node 6 時，目前軸已換成 node 7 再按 MIT Disable，node 6 沒有多收到任何 6040h。不會 Enable 的 CiA 402 物件（6060h、60FFh、607Ah、6071h、6040h = 0x06／0x07）寫入當下有停止時，下載之後不補送停止字；CiA 402 視窗已經 Enable 的軸，被停止擋下的寫入也不送 Disable Voltage（之前的版本會送，運轉中的軸會掉力）。操作員可做的步驟（兩個時間點人手按不出來，改成先停再寫；空載，會出力）：CiA 402 視窗 PV 模式 Enable、送出速度讓馬達轉 → 按 Halt，馬達停住 → OD 分頁雙擊 60FFh 寫入上限內的另一個非 0 速度 → 記錄 candump（預期只有 60FFh 的下載與讀回，沒有多出的 6040h）與馬達有沒有再轉。同樣以 Quick stop 做一次。UNKNOWN（硬體）：Halt 或 Quick stop 之後才收到的 60FFh、607Ah、6071h，驅動器是否維持停止（CiA 402 的定義是維持；這顆驅動器沒有量過。Basic Joint 的 6071h 力矩項在 Halt／Quick stop 下是否仍作用，CiA 402 視窗的 `zero_torque` 也列為 UNKNOWN）。若驅動器會照新目標動作，這些物件在停止之後的 OD 寫入就要改成拒絕（目前照「OD 寫入不因先前的停止而拒絕」的決定放行）。仍然存在、這個分支沒有改的缺口（基底就有，見 `.audit/feat-od-write-level3.report.md` 第七輪）：Net IO 視窗在 09-16 只反向「未指定功能的輸入」時仍可送出 X，之後停止不清 X（`_net_io_off` 只要 09-16 不是 0 就不清，並跳出切斷電源的提示）；X 打開後從參數分頁把 RAM 09-16 改成非 0，停止同樣不清 X；Alarm Reset（工具列 R 或 OD 寫 300Ah = 0）不註冊任何停止，警報解除後繼續的運轉若不是這個連線開始的（實體 IO、上一個連線留下的 X），程式沒有停止方式（是否會繼續：UNKNOWN）；關閉程式時停止失敗只寫進 log，視窗已關、沒有提示。2026-11-30 第九輪審查補充（只在 mock 測過）：(o) 從 OD 寫入會 Enable Operation 的 6040h 等同一次 Enable。操作員步驟（空載，會出力；PV 模式、RAM 01-11 = 5）：CiA 402 視窗 Enable → 按 Quick stop → OD 分頁依序寫 6040h = 0x06、0x07、0x0F（60FFh 先確認是 0）→ CiA 402 視窗按 Halt：candump 預期一筆 6040h = 0x10F（`2B 40 60 00 0F 01`），之前的版本這一步沒有任何幀卻顯示已送出。再做一次不經 OD Enable 的：Quick stop 之後直接按 Halt，candump 預期 6040h = 0x02（Quick stop 再送一次，不送 0x10F）。UNKNOWN（硬體）：Quick stop 之後驅動器停在哪個狀態、6040h = 0x06 是否被接受（mock 的 quick stop active 不接受 0x06，也沒有 transition 16）；已在 Switch on disabled 的驅動器再收到 0x02 的反應。(p) 其他視窗送給這一軸的停止（Multi-Drive「全部 ISTOP」、關閉 Multi-Drive 視窗的 FREE、MIT 多軸控制視窗的 Disable、Mini-Master 的 FD／FREE／ISTOP、MIT 看門狗的 FD）與 3014h 或會 Enable 的 6040h 寫入重疊時，寫入被擋下或之後補送 X = 0／Disable Voltage；送給別的軸的不影響這一軸（mock 逐點測過；兩個時間點人手按不出來，實機只能確認不重疊時各視窗的停止照常送出）。(q) CiA 402 物件的 OD 寫入排隊或送出中，MIT 多軸控制視窗的 Enable 與切換軸被拒絕（mock 測過）。這一輪沒有改、基底就有的：MIT 控制視窗（單軸）的 Enable 不檢查其他控制是否進行中；Net IO 有輸入打開時 `control_holder` 不列 Net IO，MIT 多軸 Enable 不因它拒絕；從 OD 分頁寫的 X 在 Net IO 視窗重讀前不顯示，切換軸與語言不因它等待（停止仍會清 X）。(r) 本身就是停止的寫入不被重疊的停止擋下（mock 測過）：Net IO 視窗讓 FWD 運轉，OD 分頁寫 3014h = 0，確認框開著時按 ■，再按「是」：X 送出 0、馬達停下，沒有「未寫入」提示；同樣做 6040h = 2（Quick stop）與 6040h = 0（Disable Voltage）：控制字照送，candump 看到 6040h 的下載；Net IO 視窗的「全部取消」在 ■ 之後排隊時也照送。6040h = 6、7、0x10F 在確認框開著時按 ■：關閉並提示未寫入，沒有下載。UNKNOWN：6040h 其他會被解讀成 Disable Voltage 或 Quick stop 的值（例如 0x04、0x0D）驅動器是否同樣處理，程式不把它們當停止。

### B 部分實機結果（2026-10-05，PJI106，node 6，操作員執行）

證據：`bench_evidence/20261005-1611*-op-*-node6.json`、`20261005-161224-op-hold-node6.json`、`20261005-161047-operator-candump.log`。

- B1 `prepare`：範圍 12.5 / 65 / 18，kp 500、kd 5，與 A 部分一致。
- `disabled-mit`：沒有 enable 時送零增益 MIT 幀，驅動器仍然回覆 `0x16` 回饋，error 0。
- B2：FC（enable）與 FD（disable）都會回覆一筆回饋。腳本的 disable 會送兩次 FD，兩次都有回覆。
- 零增益時回饋的 tau 是 0.5～0.87 Nm（原始值約 0x839～0x862，中點為 0x800），不是 0。是感測偏移還是真的有力矩：UNKNOWN。
- `enable-zero` 的 `after_disable` 記到的是 MIT 的舊回覆（seq 2）；candump 顯示 FD 確實有回覆。腳本已修正為等待新的 seq（mock 驗證：seq 1/2/3）。
- `hold`（kp 5、kd 0.5、2 秒、100 Hz）：193 筆，error 全為 0。位置從 2.16049 漂到 2.16773 rad 後停住，最大偏差 0.0072 rad（約 0.41°）。tau −0.004～0.87 Nm。MIT 幀編碼 kp raw 0x028、kd raw 0x199，與預期相符。操作員手感：有保持力。
- `comm-timeout`（2 秒，`20261005-161653-op-comm-timeout-node6.json`）：Data02 一直是 0，沒有觸發 0xD。原因：參數 05-23「CAN 通訊逾時」的 RAM 與 EEP 都是 0（不作動）。另外，這一步在等待期間用 SDO 輪詢監控，SDO 流量是否也會重置逾時計時：UNKNOWN。要測逾時保護，需要先把 05-23 設成非 0（Apply 為 C），並改成只被動監聽回饋與 EMCY。
- `ram-write`（`20261005-161944-op-ram-write-node6.json`）：寫 RAM 07-23 = 1 被驅動器拒絕，SDO abort `0x06090030`（數值無效）。驅動器自己的 Max/Min 表中，07-23/24/25 的 max 與 min 都是 0，與 A_HMI 檔標為「保留」一致。所以這版韌體（`OMS2MD1V100b 2026070210T11`）不能改 MIT 範圍，固定為 12.5 / 65 / 18。這與 MIT v7 §6 的說明不符。沒有任何值被改到。SDK 的 overlay 範圍（0～65535）對這版韌體不適用：待決定是否改成以驅動器的 Max/Min 為準。
- `configure`（`20261005-162059-op-configure-node6.json`）：RAM 與 EEP 原本沒有差異。RAM 09-17 寫 1 後讀回 1（RAM 寫入與讀回成立），EEP 仍為 0。Configure 後 0.5 秒：RAM 1、EEP 0，也就是 Configure **不會**把 RAM 存進 EEP。RAM 已還原為 0。Configure 是否讓 Apply C 的 RAM 值生效：這一步看不出來，UNKNOWN。
- `eep-readback`（`20261005-162132-op-eep-readback-node6.json`）：EEP 09-17 寫 1，驅動器約 21 ms 後回 download 確認（`586#60…`），立即讀回即為 1，0.5 秒後仍為 1。還原寫 0，candump 顯示讀回 0。EEP 寫入後立即讀回會反映新值。
- `dynamic`（`20261005-162244-op-dynamic-node6.json`）：分頁 0～3 都讀到（32／17／18／32 項），沒有錯誤。例：驅動電壓 47.57 V、馬達狀態 6（Servo Off）、報警 0。RAM 09-17 已還原為 0，candump 讀回 0。與 A_HMI 同時比對數值：未做。
- `alarm-reset`（`20261005-162334-op-alarm-reset-node6.json`）：送 `606#2B0A300000000000`，驅動器回 `586#600A3000…` 接受。前後 Data02 都是 0：當時沒有 alarm，所以 Alarm Reset 能否清除 alarm 未驗證。
- `nmt-cycle`（`20261005-162430-op-nmt-cycle-node6.json`）：1017h 原為 0。設 100 ms 後，心跳間隔實測 100 ms。第一筆心跳是 `05`（operational）：驅動器在沒收到 NMT start 的情況下就已是 operational。pre-op（`000#8006`）→ `7F`、start（`000#0106`）→ `05`、pre-op → `7F`，每次在下一筆心跳就反映。還原 1017h = 0 後不再有心跳。步驟結束時驅動器停在 pre-operational；pre-op 下 MIT 是否可用：UNKNOWN（第 12 步 reset-node 會讓它重開）。
- `reset-node`（`20261005-162807-op-reset-node-node6.json`）：送 `000#8106`，約 1.84 秒後收到上線報文 `706#00`。之後沒有心跳（09-29 = 0，1017h 回到 0）。
- 追加唯讀探測（Claude，2026-10-05 16:33，cansend SDO 讀取與 FD）：
  - 3049h:00h、3049h:01h、304Ah:00h 都回 abort `0x06020000`（物件不存在）；3046h:00h = 0x20。CANopen v8 表中列有 3049h「Monitor Data2」，但這版韌體沒有。工程監控（Modbus 49xxh，AL1）在 CAN 上讀不到。
  - 1F80h（NMT startup）回 abort `0x06020000`。上電直接進 operational 是韌體固定行為。
  - Servo Off 時連送 3 次 FD，回饋 tau 原始值 0x828／0x831／0x820（0.36／0.44／0.29 Nm）；同時讀 3046h:0Ah（4609h 輸出電流）= 0.41／0.30／0.43 A。停機時電流量測就不是 0，tau 偏移可能來自電流量測：假設，未證實。
- `timeout-chain --timeout-ms 500`（`20261005-165324-op-timeout-chain-node6.json`，RAM 05-23 = 500，EEP 不動）：
  - 只寫 RAM、不 Configure：1.5 秒靜默**沒有**觸發（Data01 維持 7）。Apply C 參數只寫 RAM 不會生效。
  - Configure 後（RAM 500、EEP 0，Configure 不寫 EEP）：最後一筆 MIT 後 0.563 秒收到 EMCY `086#0081100000001500`（error code 8100h、M1 alarm 21「指令」）。Data01 = 5（Fault）、Data02 = 21；之後的 MIT 回饋 error = 0xD（通訊逾時），回饋第 0 byte 由 `06` 變 `D6`。
  - Enable 中 Data01 = 7（Moving），停用時 6（Servo Off）。
  - Alarm Reset（`606#2B0A3000…`，驅動器回 `586#600A…` 接受）**沒有**清除：0.2 秒後仍是 0xD、alarm 21。當時 05-23 = 500 仍有效。SDO 輪詢測試因此略過。
  - 還原：RAM 05-23 = 0、再 Configure、讀回 RAM 0 / EEP 0。但還原後驅動器仍在 alarm 21 / 0xD。
  - 清除方法：UNKNOWN，待測（05-23 = 0 生效後的 Alarm Reset、NMT reset node、斷電重開）。
  - 清除測試 1：05-23 = 0 已生效後再做 Alarm Reset（`alarm-reset` 步驟）：before 21、after 21，**沒有清除**。之後 FD 回饋仍為 `D6…`（0xD）、Data01 = 6、Data02 = 21。
  - 清除測試 2：NMT reset node（`reset-node` 步驟，收到上線報文）後**已清除**：FD 回饋 `06…`（error 0）、Data01 = 6、Data02 = 0；RAM／EEP 05-23 = 0。結論：這版韌體的通訊逾時 alarm（21／0xD）Alarm Reset 清不掉，要 NMT reset node（或斷電）。SDO 輪詢是否會重置逾時計時：見下一項 `timeout-poll`。
- `timeout-poll --timeout-ms 500`（`20261005-170213-op-timeout-poll-node6.json`，RAM 05-23 = 500 + Configure，EEP 不動）：
  - SDO 輪詢（約每 85 ms 讀一次監控）、1.6 秒不送 MIT：**沒有**觸發，Data02 全程 0，最後 MIT 回饋 error 0。
  - 對照組（完全靜默）：觸發。EMCY 8100h／alarm 21 在最後一筆 MIT 後 0.556 秒、最後一筆 SDO（0.034 秒）後約 0.522 秒；之後 MIT 回饋 0xD。
  - 結論：**SDO 流量會重置 CAN 通訊逾時計時**。計時是從該 node 最後一筆 CAN 通訊算起，不只算 MIT。控制迴圈停了但還有 SDO 監控在跑時，這個保護不會觸發。
  - 還原：RAM 05-23 = 0 + Configure，讀回 0/0；驅動器停在 alarm 21，自動 NMT reset node 後清除（error 0、Data02 0）。

- tau 偏移追加量測（Claude，2026-10-05 17:3x，canplayer：FD 與 3046h:0Ah 讀取交替各 50 次，馬達已 disable、無負載）：回饋 tau 平均 0.338 Nm（SD 0.133，0.145～0.655）；輸出電流平均 0.347 A（SD 0.078）。逐筆相關係數 −0.15。馬達 disable 時不可能出力，所以這是量測偏移，不是實際力矩。`hold`（kp 5）時 tau 約 0～0.2 Nm。偏移來源（電流感測零點？）：UNKNOWN。使用回饋 tau 時要考慮約 ±0.5 Nm 的誤差。
- EMCY byte 6：`timeout-chain`／`timeout-poll` 的 EMCY `00 81 10 00 00 00 15 00` 第 6 byte = 0x15 = 21，與同時讀到的 Data02（M1 報警）= 21 相同。OMS2 的 EMCY byte 6 = M1 alarm code 成立（byte 7 未觀察到非 0 值）。

- 第二輪（操作員 17:56，鏈式執行；證據 `bench_evidence/20261005-1756*-op-*.json` 與 candump）：
  - `preop-mit`：起始 operational，切 pre-op 後心跳 7F。pre-op 下 disabled MIT、FC、MIT、FD 都有回饋（error 0），Data01 enable 後 7、disable 後 6。**MIT 在 pre-operational 下可用**。結束回到 operational、1017h 還原 0。
  - `mode-set --mode 0`：RAM 01-11 = 0、EEP 6；Configure 後 Data01 由 6 變 0。**Configure 讓 01-11 的 RAM 值生效**，不寫 EEP。
  - `pdo-echo`（模式 0）：NMT start 後 0.3 秒內沒有 TPDO1（event timer 10 ms 但不週期送）。RPDO1 NULL 後收到 TPDO1 echo `186#0000000002007153`。RPDO→TPDO echo 成立。
  - `multidrive-jog`（模式 0）：NULL、SVON、JG +60（`206#0A00003C00`）、JG −60、ISTOP 都有 echo，但 Data01 一直 0、目標與實際轉速 0：**馬達沒有轉**。FREE／SVOFF 後 Data01 仍 0，步驟依設計判定未 servo-off 而失敗，鏈在此停止（CiA 402 未執行）。
    - 原因（文件）：CANopen v8 §15.1 指令表的作動條件欄寫「位置控制模式」，§10.3「Encoder 馬達 1 速度控制」範例要求 01-11 = 2。模式 0 對 Encoder 馬達不執行 Multi-Drive 運轉指令，且不回例外應答（FC 67h）。下次用模式 2 重測。
  - `reset-node`：上線報文後 Claude 讀取 RAM／EEP 01-11 = 6／6、Data01 = 6、Data02 = 0。

- 第三輪（操作員 18:00；證據 `bench_evidence/20261005-1800*-op-*.json`）：
  - `mode-set --mode 2`：RAM 2、EEP 6；Configure 後 Data01 = 7。
  - `multidrive-jog`（模式 2）：**馬達有轉**。JG +60 時 Data04 目標 60、Data05 實際 58→60 rpm；JG −60 時 −51→−59 rpm。ISTOP 後 FREE，Data01 = 4（Freeing），一次就停。TPDO 不週期送。
    - echo 反映的是**處理指令前**的狀態：JG +60 的 echo 轉速 0，JG −60 的 echo 才是 +60（`3c 00`），ISTOP 的 echo 是 −59（`c5 ff`）。用 echo 判斷指令效果要看下一筆。
    - 結論：Encoder 馬達的 Multi-Drive JG 要 01-11 = 2；模式 0 會回 echo 但不執行。
  - `mode-set --mode 5`：Data01 4 → 6，RAM 5、EEP 6。
  - `cia402-velocity --velocity 10`：6061h = 3、60FFh = 0、6083h／6084h = 500000。enable_operation 到 operation_enabled，+10／−10 各 1 秒：6064h 變化 0 與 +3、606Ch = 0、Data04 = 0 rpm。最後 disable voltage → switch_on_disabled。CiA 402 PV 狀態機在實機可用；速度單位比 1 rpm 小很多（10 單位 < 1 rpm），與 inc/s 一致但未確定。
  - `reset-node` 後 Claude 讀取：RAM／EEP 01-11 = 6／6、Data01 = 6、Data02 = 0。

- 第四輪（操作員 18:02，`mode-set --mode 5`、`cia402-velocity --velocity 2000`、`reset-node`；證據 `20261005-1801*`／`1802*`）：
  - +2000：Data04 目標 6 rpm、Data05 實際 5 rpm、606Ch = 1666（仍在加速）、6064h 1 秒內 +1721。−2000：目標 −6、實際 −6 rpm、606Ch = −2000、6064h −1411。
  - **PV 速度單位 = inc/s**，`608Fh` = 20000 inc/rev、`6096h` = 1/1：2000 inc/s = 0.1 rev/s = 6 rpm，與 Data04 完全一致。1 rpm ≈ 333 單位。6064h 單位為 inc（20000/rev）。Data04／Data05 的 rpm 與 Multi-Drive JG 同一軸側。
  - 結束 switch_on_disabled；reset 後 Claude 讀取 01-11 = 6／6、Data01 = 6、Data02 = 0。

### 第五輪實機結果（2026-10-06，PJI106，node 6，can0 1 Mbps）

唯讀由 Claude 執行，其餘由操作員執行。candump：`bench_evidence/20261006-operator-candump.log`。

- 唯讀（`20261006-092537-node6/readonly.json`）：605Ah = 2（quick stop 完成後走 transition 12 斷電，不停在 quick_stop_active）；6075h = 15000 mA（datasheet 額定 5.2 A）；RPDO1～4 transmission type 都是 FEh（非同步）；01-11 RAM／EEP = 6，無 alarm。工程監控 3049h 仍 abort（同第一輪）。
- `mode-set --mode 2`（`093134`）：Data01 6 → 7。`multidrive-jog`（`093140`）：FREE 後 Data01 = 4、SVON 後 = 7（新檢查成立）；JG +60 實測 57～59、-60 實測 -54～-60 r/min；ISTOP、FREE 後 Data01 = 4，無 alarm。
- `mode-set --mode 5`（`093150`）：Data01 = 6。`cia402-velocity --velocity 2000 --max-velocity 2000`（`093155`）：enable 前 60FFh = 0；±2000 inc/s 實測 ±6 r/min；結束 switch_on_disabled。
- `mode-set --mode 1`（`093204`）：Configure 後 Data01 = 0（原本 UNKNOWN）。腳本當時只接受 4／6 而報錯，已改為接受 0。
- `reset-node`（`093144`、`093200`、`093208`）：每次都看到 boot-up，回到 MIT。
- `watchdog-trip`（`093955`）：enable 中 Data01 = 7；停送 MIT 後 SDK 看門狗在最後一筆 MIT 之後 100.6 ms 送出 FD（candump），Data01 = 6，`watchdog_tripped` = true。

### 第六輪實機結果（2026-10-06 10:16，PJI106，node 6，操作員執行）

證據：`bench_evidence/20261006-1016*`／`1017*-op-*.json`、`20261006-round6-candump.log`。操作員核准的幅度：位置 0.5 rad（kp 20、kd 1）、速度 1 rad/s（kd 1）、力矩 1 Nm（kd 1）、不測 set zero。

- `mit-move`：起點 2.436 rad，+0.5／回原位／−0.5／回原位各 1.5 s（200 Hz）。最終誤差 0.005～0.012 rad（≤ 0.7°），超越量 0.014～0.019 rad，error 全 0。**MIT 位置控制成立**。
- `mit-velocity`：kp 0、kd 1、目標 ±1 rad/s，實測約 +0.78／−0.82 rad/s（只有 kd 時摩擦留下穩態誤差）。同時 Data05 = +69／−70 rpm，MIT 速度換算 7.4／7.8 rpm：比值 8.95～9.32。**MIT pos／vel 是輸出軸側，Data05（以及 Multi-Drive JG 的 rpm）是馬達側**，減速比約 9（型號 T10R9；精確值 UNKNOWN）。這一步最後報錯 Data01 = 7：candump 顯示監控讀取在 FD 後 0.2 ms 送出，驅動器先回了 SDO 才處理 FD；腳本已改成 0.5 s 內輪詢，下一步 enable 前狀態正常。
- `mit-torque`：tau ±1 Nm、kd 1，各 0.5 s：速度 +0.75／−0.82 rad/s，方向正確。回饋 tau 兩個方向都約 +0.2 Nm：符合「tau − kd·v」加上已知約 +0.3 Nm 的量測偏移。**MIT 力矩前饋成立**。
- `mit-rate`（kp 5、kd 0.5 保持）：200 Hz 400／400、500 Hz 1000／1000 回覆；1000 Hz 目標時 Python 迴圈只達 846 Hz，1692／1692 回覆。回覆延遲中位數約 1 ms、p99 約 1.4 ms、最大 2.5 ms；error 0、dropped 0。
- `nmt-stopped`：NMT Stopped 下 disabled MIT、FC、MIT、FD **都有回覆**；SDO **沒有回覆**（逾時）。NMT start 後 Data01 = 6。
- `timeout-disabled --timeout-ms 500`：05-23 = 500 生效、MIT disable、完全靜默 1.5 s：**沒有觸發**（無 EMCY、alarm 0）。逾時計時只在 MIT enable 時作用。已還原 05-23 = 0。
- `resetcomm-mode`：RAM 01-11 = 0（不 Configure）後 NMT reset communication，看到 boot-up；RAM 仍為 0，但 Data01 = 6：**reset communication 不讓 01-11 生效**（SDK 的假設成立）。reset node 後 01-11 = 6／6。
- `md-fd-stop`（模式 2）：JG 60 r/min 中送 MIT FD，之後 1 s 仍是 59～60 rpm：**FD 停不了 Multi-Drive 運轉**。FREE 一次停住（Data01 4、0 rpm）。`close()` 另外送 FREE 是必要的。
- `md-preop-rpdo`（模式 2）：NMT pre-op 下送 SVON，Data01 維持 4：**pre-op 下不處理 RPDO**。所以 Multi-Drive 在 pre-op／stop 下也收不到 FREE；SDK 在 NMT 指令前先送 FREE 是必要的。

### 第七輪實機結果（2026-10-06 10:56～11:48，PJI106，node 6，操作員執行）

證據：`bench_evidence/20261006-1056*`～`1148*-op-*.json`、`20261006-round7-candump.log`。幅度依操作員選的「中等」：輸出軸 5 rad/s、tau 5 Nm、kp 100／kd 3、一圈；set zero 可測（不與四足共用）；無負載、單顆馬達。

- **單位**（`mit-turn`，`114015`）：MIT 位置走 2π（−3.52 → +2.76），操作員看到輸出軸轉約 360°。**MIT pos／vel 是輸出軸 rad**；Data05、Multi-Drive JG rpm、CiA 402 inc（20000／馬達圈）是馬達側，比值約 9。CiA 402 180000 inc = 輸出軸一圈。
- **MIT 速度上限**：目標 4 或 5 rad/s（kd 3）時實際只到 1.73～1.79 rad/s（輸出軸約 17 rpm、馬達側約 157 rpm），回饋 tau 約 0.3 Nm：驅動器在限速，不是出力不足。型錄無載 200 rpm、01-04 = 4188 r/min 對不上，原因 UNKNOWN。
- **MIT 位置範圍**（`mit-range`，`105645`、`113352`）：到 +12.5 rad 時回饋位置停在 12.5、速度 0、error 6（位置超出 ±PMax，05-30 = 1 啟用），驅動器擋住不再前進，不會繞回。之後 RAM 07-22 自己從 0 變成 2457（EEP 0，SDK 不寫 07-22），alarm 紀錄出現 23；reset node 後 RAM 07-22 回到 0、位置重新計算（回到 0 附近）。之後（`115953`、`120023`、`124841`）：停在限制時反向速度命令不動（back_moved 0），FD + FC 後 error 仍是 6、反向仍不動：**error 6 會鎖住，只有 NMT reset node 能解除**。**MIT 不能連續轉超過 ±12.5 rad，應用程式要自己把位置控制在範圍內**。
- `mit-fc-only`（`105633`）：只送 FC、不送 MIT 0.5 s，位置變化 0.0004 rad：**FC 不會重新套用上一筆 MIT 命令**。
- `mit-large`（`114703`）：一圈位置斜坡（1.5 rad/s、kp 100、kd 3）追蹤誤差 ≤ 0.022 rad、最終誤差 ≤ 0.002 rad。速度 ±5 rad/s 實際 ±1.79 rad/s（上限）。之前同步驟以 3 rad/s 斜坡跑時追蹤誤差到 2.6 rad（超過速度上限）。
- `set-zero`（`114325`）：**FE 在 disable 時就生效**（2.762 → −0.0002 rad）；**零點在 NMT reset node 後保留**（0.0002 rad）。腳本移回舊零點再 FE，誤差 0.0004 rad，零點已還原。
- `md-position`（模式 2，`114735`）：CS 0 → 3；CMR +20000 → 20004、CMA 0 → 32（峰值馬達側 164～168 rpm，速度來自運轉資料）；JG 60 中 IMR +20000 後減速停止。SVOFF 送出後 Data01 仍 7（未 servo off，原因 UNKNOWN）；BRAKE 後 3（Breaking）；無 alarm 時 ALM-RST 無變化；FREE 停住。
- `md-netio`（模式 2，`114744`）：SDO `write_net_io` X2（09-03 = 5 FREE）與 Multi-Drive NET-IO X2 都讓 Data01 7 → 4。
- `md-lite-duty`（模式 1，01-12 暫設 4，`113432`）：Duty ±5% → 馬達側約 ±70 rpm；FREE 停住；01-12 還原 1。
- `cia402-pp`（`113456`）：+180000 inc 到 271509、回到 91524（誤差 5 inc）；halt 中途停住；quick stop 後直接 switch_on_disabled（605Ah = 2）；無 fault 時 fault reset 無副作用。
- `cia402-homing`（`113459`）：method 37 attained，6064h 109424 → −2。6099h = 400000／40000 inc/s。
- `cia402-cyclic`（`113510`）：CSV 不送 SYNC 也會跟 60FFh（20000 inc/s → 59 rpm）；CSP 每步 600 inc 跟上，無 following error；CST 30‰ 不足以轉動。
- `cia402-pt`：30‰ 0.3 s（`113504`）、100‰ 0.2 s（`120036`）、100‰ 0.6 s（`124854`）都只動了 30～90 inc 就停住，0 rpm。6072h／60E0h／60E1h = 3000、6087h = 1000‰/s、6080h = 620000。同一顆馬達 MIT 1 Nm 就會轉，所以 **PT 的 6071h 實際換算或 PT 是否真的出力：UNKNOWN**，不要依賴 PT。
- `pdo-write`（`113521`）：TPDO2 改成 3046h:05h、type 1 後，5 次 SYNC 收到 5 筆（幀長 8 byte，值 0，與 mapping 長度 2 不符）；Configure 後 mapping 仍在；**reset node 後 mapping 消失**（不保存）。
- `maintenance`（`113524`）：alarm／通訊錯誤／1003h 歷史清除成功（清除前的內容在 log）；`write_many` 寫回相同值後不變（含保留列 06-27、09-25；腳本以存取等級 3 執行，2026-11-27 起保留列只在等級 3 寫入）。
- 這輪中 can0 曾斷線一次（USB 轉接器重新列舉，介面 DOWN），Claude 重設 1 Mbit/s 後恢復。`mit-turn` 第一次跑時 Python 端 50 ms 沒收到回饋（candump 顯示回覆都在 0.6 ms 內，當時背景在跑測試）：bench 腳本已改成等 0.2 s。

### 待查（2026-10-05 SDK 修改後）

- CiA 402 6071h（目標力矩，‰）的基準電流：2026-10-06 實機 6075h = 15000 mA，datasheet 額定 5.2 A。SDK 以 峰值／max(型錄額定, 6075h) 當上限（PJI106 為 3000‰），哪個基準都不會超過峰值電流。驅動器實際換算基準（v8 §17.12.5 另寫 0.1% Rated Torque）：UNKNOWN。可讀 6075h 比對。

- 05-30 這類有遮罩的保留列，驅動器檢查 Max／Min 時是比較整個 word 還是只比較有效位元：UNKNOWN。SDK 目前比較整個 word（fail-closed）。
- Multi-Drive CMD（3051h:01h，signed16）只映射 8 bit：NoEcho SO（130）與 NULL（199）放不進有號 8 bit，驅動器會不會把 8 bit 值符號延伸：UNKNOWN。SDK 目前拒送這兩個碼（fail-closed）。
- 驅動器開機直接進 operational；PDO 對應在 operational 下能否修改（CiA 301 規定不行）：UNKNOWN。mock 依 CiA 301 回 08000022，但 mock 開機在 pre-op。
- SDO 讀取逾時後才到的遲到回覆：實機是否會出現 UNKNOWN。2026-10-05 審查後 SDK 比對 abort 的 mux（實機 6 筆 abort 都原樣帶回請求 mux），不符時當成協定錯誤並封鎖寫入。
- 以下為 2026-10-05 全面審查後新增的 UNKNOWN（SDK 目前都採 fail-closed）：
  - ~~模式 1、5 在 Configure 後的 Data01 值~~：2026-10-06 實機模式 1 = 0、模式 5 = 6。
  - ~~05-23 計時在 MIT disable 時是否也在跑~~：2026-10-06 實機 disable 中靜默 1.5 s 不觸發。
  - switched_on 狀態下寫 60FFh／6071h = 0 是否被接受（SDK 在 PV／PT `enable_operation` 前會寫 0；被 abort 時 enable 失敗）。
  - ~~NMT reset communication 是否讓 RAM 01-11 生效~~：2026-10-06 實機不生效（Data01 維持 6），與 SDK 假設一致。
  - ~~Configure 是否重建 PDO mapping~~：2026-11-12 實機不重建（EEP 01-11 = 5 時，RAM 2 + Configure 後仍是 CiA 402 CAN 對應）。
  - ~~NMT pre-op 後是否仍處理 RPDO~~：2026-10-06 實機 pre-op 下 SVON 無效，不處理。stop 狀態未測（CiA 301 也不處理）。
  - ~~605Ah 的值~~：2026-10-06 實機讀到 2（quick stop 完成後斷電，transition 12）。quick_stop_active 的實際停留時間未量測；SDK 對 halt／disable operation 的競態重送用 quick stop，對 PJI106 不會停在保持激磁的狀態。
  - Alarm Reset／ALM_RST 後，Net IO 或 Multi-Drive 運轉指令是否恢復（SDK：ALM_RST 要 confirm）。
  - CSP／CSV／CST 模式的舊目標值（607Ah／60FFh／6071h）在 enable 時是否生效（SDK 在 CSV／CST 清零、CSP 設成目前位置）。
  - ~~NMT Stopped 下 SDO 與 MIT FD 是否仍被處理~~：2026-10-06 實機 SDO 不回、MIT／FC／FD 都回。
  - ~~模式 2 下 SVON 後 Data01 是否一定由 4 變 7~~：2026-10-06 實機 FREE 後 4、SVON 後 7。
- 多馬達唯讀實機（2026-10-07，can1 1 Mbps，PJI106 × 3：node 10、11、12，同韌體，有連桿相連，全程不運轉）：
  - 掃描 1～15 只有 10、11、12 回應（`bench_evidence/20261007-multi-scan-candump.log`）。
  - HMI 連 `10-12`：三顆在線；總覽每顆約 1.5 s 更新一次；單軸視窗（11、12）約 0.45 s；切換目前軸後參數頁跟著換、單軸視窗不變；只送 SDO 讀取與中斷時各一筆 FD（`20261007-multi-hmi-readonly.json`、`20261007-multi-hmi-candump.log`）。目前軸的參數頁占大部分 SDO（node 10 讀 9068 次，11、12 為 2249、722）。
  - node 12 斷電：約 3 s 標成離線。**找到 bug**：離線重試讀的是快取的 identity，斷電中也被標回在線（之後又標離線），已改成重試時實際讀 1001h（mock 測試 `test_offline_retry_does_a_real_read_not_the_cached_identity`）；修正後實機重測（11:38）：斷電約 3 s 標離線，斷電 36 s 期間不再誤標在線，boot-up 後約 9 s（10 s 重試週期內）恢復在線（`20261007-multi-offline2.jsonl`、`20261007-multi-offline2-candump.log`）。從最後一筆回覆到 boot-up（`70C#00`）約 33 s（含斷電時間），boot-up 後恢復在線（`20261007-multi-offline.jsonl`、`20261007-multi-offline-candump.log`）。
  - 斷電／上電過程 can1 進過一次 ERROR-PASSIVE（error-pass 計數 1），down／up 後恢復 ERROR-ACTIVE。
  - 未測：運轉（`send_mit_many`、多軸急停）——連桿相連，操作員決定不轉。
- 多馬達（2026-10-07 實作，mock 驗證）：兩顆不同 Node ID 同時連線、總覽、單軸視窗、急停全部 FD；`send_mit_many` 2 顆 × 200 Hz 的掉幀與延遲；一顆斷電時其他顆的監控延遲；匯流排實際負載與估算（每幀 125 bit）比較；出廠 Node ID 是否都是 6；驅動器是否接受大於 32 的 Node ID。需要第二顆馬達（2026-10-07 掃描 node 1～15 只有 node 6 回應）。
- FD 是否能停住 Net IO X（3014h）啟動的 FWD／REV／SERVO-ON（模式 0／1／2）：**不能**（2026-11-16，模式 0 的 FWD；見「HMI Net IO 視窗（CAN）與緊急停止」）。急停與 close 現在另外把 X 寫成 0。
- Net IO 視窗（2026-10-07 簡化，mock 驗證）：3014h 是否依 09-16 反向（HMI 遇到反向設定直接拒送）；ALM-RST／EBRAKE/ALM-RST 在 FWD 已開啟時解除 alarm 會不會恢復運轉；FREE、EBRAKE 是否放掉保持力；取消 STOP／STOP-MODE／CW-LIMIT／CCW-LIMIT 時若 FWD／REV 仍開啟會不會開始轉。HMI 只把 FWD、REV、SERVO-ON、HOME 和說明裡沒列的代碼標紅。
- 零增益時回饋 tau 有約 +0.3 Nm 的量測偏移（停用時也有）：確定是量測偏移，來源 UNKNOWN（原記於 STATUS.md）。
- PJI78（`01-OMS1C-N010RE`／`OMS1MD1V101b 2026080210T3`，node 3，2026-10-19 只讀檢查）依 2026-10-19 規則（同一型號的 `.mdi2` 與 `.ddi2`（檔頭 Model／FW／Version 相同）都在、且 1008h device name 列在該型號的 `device_names`，或韌體在 `verified_firmware`）已可寫入與控制。操作員實機（2026-10-19，SOULDE `/dev/ttyACM0@1`，無負載）：`prepare` 讀到 MIT 範圍 12.5／65／18（07-23..25 為 0 時的預設）；`ram-write` RAM 09-17 0→1 讀回 1、EEP 不變、改回 0；`enable-zero` 與 `mit-move`（±0.5 rad 步階，kp 20／kd 1）completed，最終誤差 ≤ 0.018 rad、超越 ≤ 0.06 rad、每段約 266 幀／1.5 s，Disable 後 Data01 = 6。證據：`bench_evidence/20261019-1617*-op-*-node3.json`、`20261019-161801-op-mit-move-node3.json`。CiA 402（01-11 = 5，2026-10-19 16:26，無負載）：`cia402-homing` method 37 attained（6064h 199193 → 9，不轉）；`cia402-pp` 往 +180000 inc 到 180009、回 6，halt 停在 18114，quick stop 後 switch_on_disabled（605Ah = 2），fault reset 無副作用，completed（證據 `20261019-1626*-op-cia402-*-node3.json`）。`eep-readback` 被拒、沒送任何東西：檔案保留列 RAM 07-21 = 163、07-22 = 819，EEP 都是 0（驅動器自己寫的 RAM 值）；`reset-node` 收到 boot-up 後 RAM 07-21／07-22 回 0，再跑 `eep-readback` completed：EEP 09-17 0 → 1、0.5 s 後讀回 1、改回 0（只讀確認 EEP 09-17 = 0）（證據 `20261019-1629*-op-*-node3.json`）。仍 UNKNOWN：Net IO X；Multi-Drive、有負載、多顆同時暫時無法測試（使用者 2026-10-19），維持 UNKNOWN。1008h 是驅動器名稱：別的馬達是否回同一字串 UNKNOWN（會被當成 PJI78，tau 上限 18 Nm）。同版號不同 build 的行為差異 UNKNOWN（比對不看版本字母與 build stamp）。PJI57 CAN 版 device name 與精確型號未知。
- vcan 測試只在 2026-10-05 跑過一次（主機 vcan0，1 passed）；之後的修改沒有再跑 vcan。
- OMJ1／OMS1 驅動器自己的 Max／Min 表未讀過（只有 OMS2 讀過）。
- A_HMI 能否開啟 SDK 產生的 PELB：未試。

### dm_serial（已移除，2026-10-12）

`f7d0ec7` 加入的達妙 `55 AA` 格式傳輸層只有離線測試，從未在實機通過；台架上的板子是 SOULDE 格式（見下一節），操作員決定刪除。板上元件（照片判讀，10-08 那塊）：STM32G0B1CBT6、兩顆 TJA1042/3、兩個 CAN 端子各有終端電阻撥碼、4-pin 排針、USB-C 旁 2 位撥碼（廠商說明書：用來選 USB PID 1110～1113）。實機前仍要確認：ModemManager 不會對新的 ttyACM 送 AT 指令（這塊板的介面宣告為 AT 指令型，`ID_MM_CANDIDATE=1`；2026-10-12 沒有觀察到影響）、使用者在 `dialout` 群組。

### SOULDE／DingLAB USB2CAN 序列格式（已移除，2026-11-11）

`soulde_serial` 傳輸層、它的自動 NMT Pre-operational、HMI 的介面選項與 udev 規則已於 2026-11-11 移除（使用者決定：這塊板子是達妙馬達用的，不是公司馬達用的）；最後的程式在 `807f433`。以下是移除前的實機紀錄，保留作參考。

#### 原紀錄（2026-10-12，實機唯讀，PJI106 node 6）

10-08 與這次接上的板子都列舉成 `SOULDE Studio USB2CAN`（VID:PID `1483:1110`，cdc_acm），用的不是達妙 `55 AA` 格式；SDK 的 `soulde_serial` 傳輸層（`transport/soulde_serial.py`，通道寫成 `<序列埠>@<1|2>`）對應這個格式。來源：廠商說明書 v2.5 與 `libusb_can.so`／`libusb_fdcan.so` 反組譯（`~/Downloads/DingLab`），加上這次的實機探測（板子序號 `397E35543035`，只送 SDO 讀取 1000h；沒有第二支轉接器的 candump 佐證）。證據：`bench_evidence/20261012-soulde-query-acm0.json`、`-sdo-probe-acm0.json`、`-characterise-acm0.json`。

- 幀（DLC 8 時 17 bytes）：`A8`（主機→板）或 `A9`（板→主機）、通道 1／2、CAN ID u32 小端、類型（0 標準／1 擴展）、長度、資料 8 bytes、CRC8（反射 0x8C、初值 0xFF，涵蓋前 16 bytes）。
- 實機：通道 2 送 `a8 02 06 06 00 00 00 08 40 00 10 00 00 00 00 00 e0`，收到 `a9 02 86 05 00 00 00 08 43 00 10 00 92 01 02 00 5a`（586h，與 10-08 gs_usb 讀到的相同）。通道 1 與其他 node 無回應（那裡沒接東西）。
- 板子會檢查 CRC（CRC 錯的幀不上匯流排、之後的幀正常）；回傳幀的 CRC 正確；不回送自己送出的幀；匯流排 1 Mbps（node 6 的速率）。
- **一次 write 只能放一幀**：兩幀合併成一次 write、或前面多一個 byte，整包被丟掉；分開 write 的雜訊（單一 byte、半幀、達妙 30 bytes 幀）不影響下一幀，關閉再開啟也正常。
- 往返時間（送出到收到第一個 byte）0.5～4 ms（16 次）。
- 不回應 FD 版 SDK 的查詢命令（版本 `A4`、讀設定 `A6`）。
- **連續送幀會掉**：不留間隔連送 8 幀（每幀一次 write），第 1～4 幀每次都送出，第 5 幀起會被板子丟掉且不回報（25 次中第 5～8 幀各到 20／8／18／8 次）；每幀間隔 0.2 ms 以上 40/40。`soulde_serial` 因此強制幀距（`_MIN_GAP`，當時 0.3 ms，同日因下面的回覆掉幀改為 1 ms）；經這個傳輸層以 0.3 ms 連送 800 組 8 幀，800/800（`bench_evidence/20261012-soulde-burst-position-acm0.json`、`-transport-soak-acm0.json`）。
- HMI 唯讀檢查（`scripts/hmi_readonly_check.py --backend soulde_serial --channel …@2 --node 6`）：連線、參數 288 列、監視 32 列、診斷 28 列、三種語言、中斷；送出 SDO 讀取 8219 筆、分段讀取、FD 1 筆，沒有被拒絕的幀（`bench_evidence/20261012-soulde-hmi-readonly-node6.json`）。寫入、MIT、Multi-Drive、CiA 402、NMT 沒在這條路徑上跑過。
- node 2 一開始在這塊板上沒有回應（`-sdo-scan127-node2-only.json`、`-sdo-scan127-node2-swapped.json`），操作員換了一條 CAN 線並拔插 USB 後才回應 `a9 02 82 05 … ea`（`-sdo-scan15-node2-swapped-replug.json`）。換線與拔插 USB 同時發生，所以原因是線還是板子狀態，沒有分開驗證。「板子在匯流排錯誤後卡住、要拔插 USB 才恢復」只是假設，UNKNOWN。
- 操作員說接了兩顆馬達，但兩個通道掃 node 1～127 只有通道 2 的 node 6 回應（`bench_evidence/20261012-soulde-sdo-scan127-acm0.json`）；第二顆的 node ID、接線與上電狀態待操作員確認。
- **MIT 控制（操作員執行，`scripts/bench_operator.py --channel /dev/ttyACM0@1 --node 6`，無連桿，2026-10-12 14:27）**：`prepare`（範圍 12.5／65／18）、`enable-zero`（FC、零增益 MIT、FD 各有回饋，status 回到 6）、`mit-move`（kp 20、kd 1：+0.5 rad、回原位、−0.5 rad、回原位）都 completed。`mit-move` 1090 筆回饋 error code 全為 0；各段終點誤差 −0.008／+0.001／−0.020／0.000 rad；回饋間隔平均 5.5 ms、最大 9.2 ms。證據：`bench_evidence/20261012-142718-op-prepare-node6.json`、`-142730-op-enable-zero-node6.json`、`-142745-op-mit-move-node6.json`（這條路徑沒有 candump）。板子的 CAN1 埠同日也掃到 node 6（`-sdo-scan15-two-motors.json`）。參數寫入、Multi-Drive、CiA 402、NMT、看門狗觸發沒在這條路徑上跑過。
- **CAN2 單顆 MIT（操作員，`--channel /dev/ttyACM0@2 --node 5`，無連桿，14:40）**：`prepare`、`enable-zero`、`mit-move` 都 completed；`mit-move` 1072 筆回饋 error code 全為 0，各段終點誤差 +0.012／−0.002／−0.020／−0.004 rad，放鬆後 status 6。韌體與 node 6 相同（`OMS2MD1V100b 2026070210T11`）。證據：`bench_evidence/20261012-144051-op-prepare-node5.json`、`-144053-op-enable-zero-node5.json`、`-144101-op-mit-move-node5.json`。
- **雙埠模式（通道寫成 `<序列埠>@1+2`，一個 Controller 同時用 CAN1、CAN2）**：node 走哪個埠由 SDO 回覆學到（`route_channels`）；還沒回覆過的 node 只放行 SDO 讀取／中止與 FD（兩個埠都送）；同一個 node 在兩個埠都回覆時視為衝突，只放行 FD。因此同一塊板兩條匯流排的 node ID 不能重複。HMI 唯讀檢查（`--channel …@1+2`，node 6 在 CAN1、node 5 在 CAN2）：兩顆都連線正常，送出 SDO 讀取 8361／7753 筆、FD 各 1 筆，沒有被拒絕的幀（`bench_evidence/20261012-soulde-hmi-readonly-both-node6.json`、`-both-node5.json`）。
- **兩個埠同時收到幀時板子會掉一幀**（實機，只送 SDO 讀取 1000h）：對 node 5（CAN2）與 node 6（CAN1）相隔 0.3 ms 各送一筆讀取，4000 個週期少 19 筆回覆（原始位元組裡就沒有那一幀，不是解碼問題）；兩個埠都送、但只有一個埠有回覆時 12000 個週期 0 筆；兩筆讀取多隔 0.3 ms 以上時 9000 個週期 0 筆（`bench_evidence/20261012-soulde-dual-read-probe.json`、`-probe2.json`）。`soulde_serial` 因此在連續兩次 write 送往不同埠時改用 1 ms 間隔（`_CROSS_GAP`）；改完後同樣的量測 4000 個週期 0 筆（`-probe3-cross-gap.json`，檔內沒有記錄當時的間隔值）。這只錯開由命令觸發的回覆；heartbeat、EMCY、TPDO 這類馬達主動送的幀，以及兩顆馬達回覆延遲差很多的情況，仍可能同時到達，上層要能容忍偶爾少一筆回饋。
- **同一個埠上兩筆回覆太接近也會掉一筆**（實機，只送 SDO 讀取 1000h；node 5、node 6 串接在 CAN1）：兩筆讀取相隔 0.3 ms 送出時 7000 個週期少 14 筆回覆，少的都是後送那顆的回覆，原始位元組裡沒有那一幀；兩次送出之間多 sleep 0.4 ms 以上時 11000 個週期 0 筆（`bench_evidence/20261012-soulde-same-bus-read-probe.json`、`-probe2-gap-sweep.json`）。`_MIN_GAP` 因此改為 1 ms；改完後預設間隔 4000 個週期 0 筆（`-probe3-gap-1ms.json`）。三個檔內沒有記錄當時的 `_MIN_GAP`，前兩個是 0.3 ms、第三個是 1 ms（依修改時間）；`first_lost_cycles` 欄列的是該週期有回覆的 node。板子丟的是後一筆請求還是後一筆回覆，這個量測分不出來。影響：一個埠約 1000 幀／秒，6 顆 `send_mit_many` 一輪約 6 ms。同一個埠多顆 MIT 回饋還沒量。
- **串接時第二顆不回應的原因是線**（實機唯讀）：node 5、node 6 串接時只有靠轉接器的那顆回應，對調順序、把 SOULDE 板換成 gs_usb 都一樣（`-sdo-scan15-chain-1.json`、`-chain-3.json`、`-chain-4-swapped.json`、`20261012-gsusb-can0-chain-5-6-candump-2.log`）；只換馬達之間那條線後兩顆都回應（`20261012-gsusb-can0-chain-5-6-candump-3.log`、`-sdo-scan15-chain-5-newcable.json`）。
- **機器狗上的串接（實機唯讀，只送 SDO 讀取 1000h）**：兩種 CAN 線不能互換（操作員判斷，掃描結果吻合）：黑線接板子到第一顆馬達，馬達之間要用紅線；黑線接在兩顆馬達之間時後面那顆不回應（板子 ─黑─ node 1 ─紅─ node 2 ─黑─ node 3：只有 1、2 回應；2–3 換成紅線後 1、2、3 都回應，`bench_evidence/20261012-soulde-sdo-scan15-dog-rear-per-channel-3.json`、`-4.json`）。另有一條 7→8 的紅線是壞的（操作員回報）。第二塊板（序號 `397E354C3035`）的 CAN1、CAN2 都掃得到馬達（`-sdo-scan15-dog-board-397E354C3035-1.json`）。node 10、11、12 串在 CAN1 時連續讀取三顆各 3000 個週期：間隔 1 ms 時板子送上來 9000／9000 幀；間隔 0.3 ms 時少 20 幀（node 11 少 6、node 12 少 14）（`-3node-read-probe-gap1ms.json`、`-gap0.3ms.json`）。6 顆同時在線、機器狗上的 MIT 都還沒做。
- **兩顆同時 MIT（操作員，`bench_operator.py --channel /dev/ttyACM0@1+2 --nodes 5,6 multi-mit-move`，兩顆無連桿）**：第一次（15:19，間隔還是 0.3 ms）第 9 個週期 node 5 沒有回饋，程式中止並對兩顆送 FD，兩顆 status 6（`bench_evidence/20261012-151943-op-multi-mit-move-node5.json`）。加上 `_CROSS_GAP` 後（15:42）completed：兩顆各 903 筆回饋、沒有漏、error code 全為 0；終點誤差 node 5 −0.005／+0.004／−0.015／+0.002 rad，node 6 +0.004／−0.015／−0.005／+0.015 rad；回饋間隔平均 6.6 ms、最大 9.9 ms；放鬆後兩顆 status 6（`bench_evidence/20261012-154243-op-multi-mit-move-node5.json`）。`multi-mit-move` 在任一顆 0.2 s 內沒有回饋時中止並放鬆全部。
- UNKNOWN：DLC < 8 時（收、送兩個方向）是固定 17 bytes 還是 9+DLC（說明書範例與 FD 版函式庫是 9+DLC，USB2CAN 版函式庫固定 17；`soulde_serial` 送出固定 17、接收兩種都接受）。若板子要 9+DLC，NMT、SYNC、Multi-Drive RPDO、Lite 會無聲丟失；SDO、FC、FD、MIT 都是 8 bytes。可把板子的 CAN1、CAN2 對接（不接馬達）來量；匯流排沒有 ACK 或忙碌時板內佇列的行為；長時間、多顆馬達 MIT 速率下的掉幀率；擴展幀；匯流排錯誤狀態；沒有 ACK 時的行為；Windows（usbser 是否會把連續的 write 併成一包）；10-08 那塊板（序號 `397D35583035`）兩個方向都不轉發的原因；同一個埠上多顆馬達連續回覆時會不會掉幀（一條匯流排串 3 顆的接法）；雙埠模式下往沒有節點 ACK 的埠送廣播幀（未知 node 的 SDO 讀取、NMT、SYNC、FD）時板子的行為；雙埠衝突或換線後，FD 以外的停止命令（Multi-Drive FREE、CiA 402 停止字）會被擋或送到舊的埠；兩塊板同時使用。

### 1.5.0 HMI 實機驗收（2026-11-11，PJI78，node 3，韌體 OMS1MD1V101b，can0 1 Mbps，操作員執行）

- 步驟 25 Mini-Master：通過。監聽 127 s 記錄 65402 幀（603h／583h SDO 各約 28667、TPDO1 183h 每 10 ms 一幀 8069）。`603#4018100100000000` 回覆 `583#431810015A050000`（1018h:01 廠商 ID = 0000055Ah）。SDO 寫入 `603#2300100000000000` 與 `203#0100000000000000` 被拒，紀錄中沒有這兩幀。存檔 `bench_evidence/20261111-minimaster-node3.log`，`log2asc -I` 解析 65402 行全數通過。
- 步驟 26 自訂馬達：未執行；功能已依使用者決定移除（2026-11-11）。這顆的 1008h `01-OMS1C-N010RE` 對得到 PJI78，自訂數值本來就不會生效；自訂路徑只有 mock 測試。
- 步驟 23 CiA 402 PV（PJI78 node 3，RAM 01-11 = 5，HMI 加減速 2000）：未通過，原因 UNKNOWN。Enable 到 operation_enabled、6061h = 3；60FFh = 200 與 2000 inc/s 都被接受，但 6064h 在 30～90 s 內只變化 9～15 inc，6041h 一直是 1737h（PV 的 bit 10 目標到達、bit 12 速度為 0 都是 1）。對照 PJI106 2026-10-05 在 6083h／6084h = 500000 時 2000 inc/s 實轉 6 rpm。懷疑 HMI 寫入的 6083h／6084h = 2000 太小或單位不同，未讀回確認（馬達被借去展覽）。證據：`bench_evidence/20261111-hmi-cia402-pv-node3.csv`（HMI CiA 402 紀錄）。
- 步驟 23 CiA 402 PV（PJI106 node 3，OMS2，RAM 01-11 = 5，HMI 加減速 2000，2026-11-11 16:49～16:53）：同樣不轉。60FFh = 2000 送出後讀 606Bh（速度命令）= 0、6083h = 2000、606Ch = 0：驅動器的速度斜坡沒有起步，目標到達位元因命令 = 實際 = 0 而亮。2026-10-05 同型號在 6083h／6084h = 500000 時 2000 inc/s 實轉 6 rpm。HMI 預設加減速改為 200000（上限 1000000），待操作員重測。為何 2000 不起步（單位或每週期取整）：UNKNOWN。Mini-Master 只在視窗開著時記錄，這次的存檔沒有錄到送出 60FFh 與第二次 Enable。證據：`bench_evidence/20261111-minimaster-pv-node6.log`（檔名寫 node6，實際是 node 3）。
- 步驟 23 PV 重測（PJI106 node 3，加減速 200000，17:18～17:20）：轉了。2000 inc/s 實測每 2.4 s 約 4870 inc（2000 inc/s），按歸零後 1 s 內停在 224008。歸零正常。操作員要的是送出後不用手動也會停：PV 的目標速度會一直維持到歸零或停止（CiA 402 本來如此）。修正：PV／CSV／PT／CST 送出 3 秒後自動歸零（使用者要求固定，不給欄位）；提示框內容寫入日誌。
- 步驟 23 PV 自動歸零（PJI106 node 3，17:36）：通過。17:36:21 送 2000 inc/s，17:36:24.5 HMI 自動送 0（3.2 s），操作員確認馬達自己停下。PV 在本視窗實機驗收通過。PP：17:17 只 Enable 一次後 Disable，沒有 Move，尚未驗收。
- 步驟 23 PP（PJI106 node 3，vmax 1000、加減速 200000、安全窗口 ±25000，17:48～17:52）：通過。Enable 記中心 230055；Move 到 250055（+20000 inc）約 23 s 走完，停在 250055，6041h 由 0337h 回到 0737h（目標到達）。目標填成相對量 20000 時被安全窗口擋下、沒送出（提示寫入日誌）。2026-10-15 PP 只走 191 inc、不亮目標到達，與當時加減速 2000 一致（推測）。
- 步驟 23 CSV（PJI106 node 3，vmax 2000，17:54）：通過。60FFh = 2000 inc/s，3.0 s 後自動歸零；6064h 250005 → 255790（5785 inc，平均約 1930 inc/s），之後停住。觀察：PP 後 Disable Voltage 時位置由 250055 退到 250005；CSV Enable 瞬間位置先到 249984 再回 250005（約 20 inc 跳動，原因 UNKNOWN）。
- 步驟 23 Homing（PJI106 node 3，method 37，vmax 1000，17:56）：通過。Enable 後 6041h = 0737h；開始 Homing 後 0.3 s 內 6041h = 1737h（bit 12 attained、bit 10 target reached、bit 13 = 0），6064h 由 255788 變 0（以目前位置為原點），馬達不轉。之後 Disable Voltage 正常。
- 步驟 23 CSP（PJI106 node 3，N 20000，vmax 10000，17:58）：通過。HMI 每 10 ms 送 607Ah（每步 100 inc）加 SYNC，0 → 20000 共 2.63 s（200 步，實際每步約 13 ms）；之後 6064h 停在 19999~20003，6041h 一直 1737h。Disable Voltage 後停在 19999。第一次 Enable 誤用 vmax 1000，Disable 後改 10000 重新 Enable。
- 步驟 23 PT（PJI106 node 3，力矩上限 100‰，17:59）：未通過，馬達不轉。HMI 送出與 3 s 自動歸零都正常（6071h 寫入沒有 abort）。20‰：6064h 19999 → 20074（+75 inc）後停住；50‰：20074 → 20071（−3 inc）。6041h 一直 0737h。與 2026-10-06 SDK 實機結果相同（只動 30～90 inc 就停）。PT 是否真的出力、6071h 換算、是否另有力矩模式速度限制參數：UNKNOWN，要問原廠。PT 維持「未實機驗收」。
- 步驟 23 CST（PJI106 node 3，力矩上限 100‰，18:02）：未通過，完全不動。50‰ 送出（沒有 abort），3 s 後自動歸零；6064h 一直 20074，6041h 一直 1737h。HMI 沒送 SYNC（CSV 不送 SYNC 也會動）；CST 是否需要 SYNC、是否真的出力：UNKNOWN，與 PT 一起問原廠。CST 維持「未實機驗收」。
- 步驟 24 Multi-Drive 第一次（PJI106 node 3，2026-11-12 10:22）：送出前被 SDK 擋下，`no RPDO carries the Multi-Drive mapping`。EEP 01-11 = 5；操作員把 RAM 01-11 寫成 2 並 Configure（RAM 讀回 2），之後讀 1600h～1603h 仍是 CiA 402 CAN 的對應（RPDO1 = 6040h/16、6060h/8、607Ah/32；RPDO2 = 60FFh、6081h；RPDO3 = 6083h、6084h；RPDO4 空），09-26 = 0、09-27 = 1110h。**Configure 不重建 PDO mapping**（待查項目解決）：對應在上電時依 EEP 01-11 決定（v8 §9.2.2、§16），所以從 CiA 402 換到 Multi-Drive 要寫 EEP 01-11 再重置驅動器。2026-10-06 `mode-set --mode 2` 能用是因為當時 EEP 01-11 = 6，上電的對應就是 MultiCMD。SDK 的錯誤訊息改成說明這件事。
- 步驟 24 Multi-Drive 單軸（PJI106 node 3，EEP 01-11 = 2 後 NMT reset node，10:26～10:30）：通過。reset 後 1.8 s boot-up，RPDO1 = 3051h:01/8、:02/16、:03/16。SVON `203#0600000000`、JG 60 `203#0A00003C00`、ISTOP `203#0000000000`、FREE `203#0500000000`，echo 都在 0.5～0.8 ms 內由 183h 回來，內容是指令前的狀態（JG 的 echo Data01 = 7、轉速 0；ISTOP 的 echo Data01 = 2、轉速 60）。JG 期間監視 Data01 = 2、Data05 = 59～60 r/min，共 19.2 s；ISTOP 後 Data01 = 7、轉速 0；FREE 後 Data01 = 4。echo 的位置（3046h:16h／17h 合成）由 95867 變 476170：19.2 s × 60 r/min 走 380303，約 19850／圈，與 608Fh = 20000 inc 一致，所以 **20000 inc 是馬達一圈**（JG 的 r/min 是馬達側，2026-10-06）。
- 步驟 24 其餘單軸項目（PJI106 node 3，10:34～10:39，操作員回報都如預期，以下為匯流排紀錄）：
  - 全部 ISTOP：JG 60 轉動中送出 `203#0000000000`，echo Data01 = 2、轉速 59，之後停住。通過。
  - 關窗送 FREE：JG 60 轉動中關閉視窗，`203#0500000000` 送出（echo 轉速 60），馬達滑行停下。兩次都通過。
  - 兩個視窗互斥：Multi-Drive 送 SVON 後、關窗（FREE）之前，匯流排上沒有 Lite 的幀（503h）；關窗後 Lite 的 SVON 才送出。拒絕訊息沒有寫入日誌（只有操作員回報）。通過。
  - Multi-Drive Lite：指令走 RPDO4（503h，長度 3）。SVON `503#060000` 後 Data01 = 7；JG 60 `503#013C00` 後 Data01 = 2、Data05 = 59～60 r/min，5.5 s；ISTOP `503#000000` 後 Data01 = 7、轉速 0；FREE `503#050000` 後 Data01 = 4；關窗再送一次 FREE。通過。**Lite 沒有 echo**：整段紀錄沒有 483h（TPDO4）；09-27 = 1110h，TPDO4 的觸發是 1（收到 1 個 SYNC 才送）。HMI 每個 Lite 指令等 0.3 s 後顯示無回應。送 SYNC 或改 09-27 後是否有 echo：UNKNOWN。
  - 中斷連線（10:36:54）：對兩種指令集都送 FREE（`203#05…`、`503#05…`）。
  - 兩軸：未執行（只有一顆馬達）。
  - 證據：`bench_evidence/20261112-hmi-multidrive-node3-candump.log`（去掉 SDO 讀取）。
  - 還原（約 10:50）：操作員把 EEP 01-11 寫回 5 並 Reset Drive；讀回 EEP 01-11 = 5、RAM 01-11 = 5、1600h:01 = 60400010h（CiA 402 CAN 對應）。
- 步驟 24 兩軸（PJI106 × 2，node 3 與 node 6，同韌體 OMS2MD1V100b，軸無負載、無連桿，10:54～10:59，操作員回報都如預期，以下為匯流排紀錄）：
  - 準備：兩顆各寫 EEP 01-11 = 2 再 NMT reset node，各 1.8 s 後 boot-up。
  - Multi-Drive：SVON 兩列（`203#06…`、`206#06…`，相隔 0.8 ms，各有 echo）；JG 60 兩列；轉動中按「全部 ISTOP」，兩幀相隔 0.2 ms，echo 兩顆都是 Data01 = 2、59 r/min，之後停住；再 JG 60，轉動中關窗，FREE 兩幀相隔 0.01 ms，echo 兩顆都是 60 r/min。通過。列上的 ISTOP 只在靜止時送過（轉動中的列 ISTOP 見單軸）。
  - Multi-Drive Lite：JG 60（`503#013C00`、`506#013C00`）、ISTOP、FREE 兩顆都送出；node 6 的監視值 JG 時 Data01 = 2、59～60 r/min，ISTOP 後 7、0，FREE 後 4（HMI 目前軸是 6，node 3 沒有監視讀值，依操作員回報）。通過。
  - 觀察 1：Lite 的 SVON 那一輪，node 3 收到 SVON（`503#060000`），node 6 收到的是 SVOFF（`506#070000`）：第二列選到 SVOFF（選單上緊鄰 SVON；當時的 HMI 還沒有送出紀錄，無法從日誌確認）。node 6 維持 Data01 = 4，之後 **JG 仍讓它轉動**：模式 2 下 JG 不需要先 SVON。
  - 觀察 2：Lite 沒有 echo，每列等 0.3 s 才送下一列，所以兩顆的 JG 相隔 0.3 s 起動（Multi-Drive 有 echo，相隔不到 1 ms）。
  - Lite 重測（11:05～11:06，重開 HMI 後有送出紀錄，目前軸 3）：SVON 兩顆（`503#060000`、`506#060000`），node 3 Data01 4 → 7；JG 60 兩顆，node 3 Data01 = 2、60 r/min；「全部 ISTOP」兩幀相隔 0.3 ms，node 3 回到 7、0；FREE 兩顆，node 3 = 4；關窗再送 FREE。日誌逐列記下送出與「no TPDO4 within 0.3s」。FREE 第一次因 Data 欄還留著 60 被擋（`Driver 1：FREE 的 Data 要是 0`，沒送出，日誌有記）。通過。上一輪 node 6 收到 SVOFF 是選單選錯，不是程式問題。
  - 緊急停止（CiA 402，node 3，11:13）：PV 2000 inc/s 送出 3 s 後已自動歸零，操作員在 11:13:15 才按 Esc，所以是在**靜止、仍 operation enabled** 時急停：FD 送給 node 3 與 6（`003#FF…FD`、`006#FF…FD`），之後 6040h = 0（Disable Voltage），狀態 switch_on_disabled，沒有錯誤框。轉動中的急停未驗到。
  - 參數比對（唯讀，`檔案 → 參數另存為` 兩顆的 EEP，288 列）：只有 01-23／01-24（外加定位 Encoder 位置校正值 H／L：65534／60549 對 0／21）、03-01（1500 對 1000）、03-05（1000 對 100）、09-19（3 對 6）不同。01-23／01-24 是每顆各自的校正值，名稱不含 Offset，原本的預設排除沒有涵蓋；已加入預設排除。
  - 參數複製到多顆馬達（node 3 → node 6，11:30，預設排除加「另外排除 03-05」）：通過。排除清單 01-07、01-16、01-23、01-24、02-11、02-12、03-05、08-14 與 09-xx；匯流排上對 node 6 只有一筆寫入 `606#2B033001DC050000`（EEP 03-01 = 1500），結果「寫入 1、相同 247、未執行 0，讀回與來源相同」。寫入前的備份 `backups/eep-node6-20261112-113035.json` 留有原值（03-01 = 1000、01-23／01-24 = 0／21）。node 6 的 03-01 現在是 1500（原本 1000）。
  - 緊急停止第二次（CiA 402 PV，11:28）：又是在自動歸零之後才按（送出後 6.7 s），仍是靜止時急停；FD 兩顆加 Disable Voltage 正常。
  - 緊急停止第三次（CiA 402 PP，11:33）：Move +20000 inc 在 11:33:54 走完，操作員 11:34:11 才按 Esc：仍是靜止時急停。**CiA 402 轉動中的急停還沒驗到。**
  - 兩顆轉動中急停（Multi-Drive，兩顆 EEP 01-11 = 2，11:37）：通過。JG 60 兩顆（`203#0A00003C00`、`206#0A00003C00`，相隔 0.14 ms：各列先全部送出再等 echo 的修改生效，之前 0.8 ms）；2.6 s 後按 Esc：FD 兩顆（`003#…FD`、`006#…FD`），0.5 ms 後 FREE 兩顆（`203#05…`、`206#05…`），echo 兩顆都是 Data01 = 2、59 r/min，之後 Data01 = 4。HMI 日誌逐列記下送出與兩次拒絕（`SVON 的 Data 要是 0`：Data 欄填了 60 但那一列的指令還是 SVON）。
  - NMT reset node 前，Controller 先對送過運轉指令的 Multi-Drive 物件送 FREE（`206#05…` 緊接 `000#8106`），與設計一致。
  - Lite 的「各列先送出再等回傳」與「換指令 Data 清零」：這一輪沒有用 Lite 視窗（匯流排上沒有 503h／506h），Lite 上未重測；同一段程式在 Multi-Drive 視窗已見效。
  - CiA 402 轉動中急停（PP，node 3，11:40，目前模式 5）：通過。Move +20000 inc（vmax 1000）送出 6.8 s 後按 Esc：FD 兩顆加 Disable Voltage，6064h 停在 71342（走了 6670／20000 inc），狀態 switch_on_disabled，之後位置不變。操作員回報確認框現在開在操作中的視窗上面。
  - 介面問題（操作員截圖）：PV 在 Enable 後「歸零」按鈕被切掉（右邊狀態欄的估算角度文字變長，把中間欄擠窄）。已修：狀態文字變寬時視窗跟著放大（mock 截圖確認）。
  - PT／CST 唯讀調查（node 3，switch_on_disabled，約 12:10，Claude 送 SDO 讀取）：6502h = 000003ADh（位元 0、2、3、5、7、8、9：pp、pv、tq、hm、csp、csv、cst，驅動器宣告支援 PT 與 CST）；6076h = 1000（額定力矩，單位 UNKNOWN：若是 mNm 為馬達側 1 Nm，乘減速比 9 約等於型錄額定 10 Nm）；6073h = 3000；60C8h = 60C9h = 0；60CAh = 0（文件：0 = 無速度或加速度限制）；60CCh = 0；6080h = 620000；60C5h = 5000000；60B2h = 0。參數檔 01-11 的 3 = Torque(Reserved)。推測（未驗證）：6071h 的基準是 6076h（v8 §17.12.5 寫 0.1% Rated Torque），100‰ 約輸出軸 0.9 Nm，之前都沒送超過 100‰；與 MIT 1 Nm 會轉不完全相符。HMI 已加 6074h／6077h／6078h／60CCh 的讀值，待操作員以 150～500‰ 重測。
  - PT 重測（node 3，力矩上限 500‰，12:55～12:56，HMI 每 0.2 s 讀 6074h／6077h／6078h／60CCh）：**仍不轉，而且驅動器的力矩命令一直是 0**。6071h = 150、200、300、400、500‰ 各維持 3 s（寫入都沒有 abort，6061h = 4，6041h = 0737h）：6074h（torque demand）全程 0；6077h（實際力矩）與 6078h（實際電流）平均 −4～+4‰（雜訊範圍 ±30），與目標值無關；60CCh = 0；6064h 只在 71315～71333 之間。同時 6087h = 1000‰/s、6072h = 60E0h = 60E1h = 3000、6088h 不存在（abort 06020000h）。「力矩太小」的推測不成立：500‰ 也沒有電流。結論：6071h 經 SDO 寫入後沒有進到驅動器的力矩命令；是韌體沒有實作、需要其他條件、還是只接受 PDO 的 6071h：UNKNOWN，要問公司。證據：`bench_evidence/20261112-hmi-cia402-pt-node3.csv`。第一次重測（12:47）因 HMI 把 60CCh 當 1 byte 讀而輪詢全失敗（連線燈紅綠跳），已修。
  - `cia402-torque-probe --torque 150`（node 3，13:07，操作員執行，`bench_evidence/20261112-130759-op-cia402-torque-probe-node3.json`）：7 種組合都沒有出力。CST、CST＋SYNC、PT、PT＋SYNC、再加 60C9h／60C8h = ±60000（寫入被接受）重做：每一種 6071h 讀回都是 150，6074h 全程 0，6077h／6078h 在 ±45‰ 以內（雜訊），606Ch = 0，位移 0～3 inc；6041h 在 CST 是 1737h、PT 是 0737h；60CCh = 0。SYNC 與速度上下限都不是原因。60C8h／60C9h 已寫回 0。下一步：v8 §17.12 的 Basic Joint Control（6060h = −1；架構圖：6071h＋60B2h＋Kp×位置誤差＋Ks×速度誤差 → Torque control → Duty Limit（RAM 03-05））。參數檔有 07-21／07-22「Basic Joint Ctrl Kp／Ks」（預設 0）。腳本已加這個組合。
  - **Basic Joint Control 有出力**（`cia402-torque-probe --torque 150`，node 3，13:13，`bench_evidence/20261112-131320-op-cia402-torque-probe-node3.json`）：RAM 07-21／07-22（Kp／Ks）= 0、RAM 03-05 = 1000；6060h = −1 寫入被接受，6061h 讀回 −1；Enable 後 6041h = 1737h。6071h = 150 後 6064h 由 71157 加速到 101420（0.24 s，由位置差算出的速度到 250000 inc/s，加速度約 1.1×10⁶ inc/s²，等速率上升），腳本的速度保護送 Quick stop，結束 switch_on_disabled。期間 6077h 平均 40、6078h 平均 41（‰），6074h 仍是 0（這個模式不用它）。換算：6078h 41‰ × 15 A（6075h）= 0.62 A × 2.36 Nm/A = 1.46 Nm，與 150 × 0.1% × 額定力矩 10 Nm = 1.5 Nm 相符，所以**這個模式的 6071h 單位是 0.1% 額定力矩（輸出軸 10 Nm）**，與 §17.12.5 一致。606Ch 更新很慢（0 → 3666 → 90333 → 206000，約 0.1 s 一階），不能拿來當即時速度保護。目標 0 時軸也會慢慢漂（Enable 後 0.3 s 內 −134 inc）：沒有阻尼。標準 PT（4）／CST（10）在同一顆上 6071h 不進力矩控制。
  - `cia402-bjc-damping --torque 100`（node 3，13:20，操作員執行，`bench_evidence/20261112-132029-op-cia402-bjc-damping-node3.json`）：**Ks = 1000 與 300 都讓驅動器的速度迴路振盪**，操作員因為噪音按 Ctrl-C 結束。Ks = 1000：Enable 後 27 ms、目標力矩還是 0 時，6078h 就在約 ±600‰ 之間逐筆變號（取樣間隔約 3 ms），平均絕對值 456‰（空等 0.5 s）、485‰（力矩 100 的 1.5 s）、483‰（歸零後 0.7 s）；位置只在 149703～150095 之間，力矩 100 沒有可辨識的效果。Ks = 300：同樣的振盪（平均絕對值 451‰、415‰），第 1.32 s 被 Ctrl-C 中斷。當時腳本的電流保護是 1500‰，沒有被觸發（腳本缺陷：由強到弱、保護值太高、空等期間不看保護；已改，見步驟 29）。Ks = 100、30 與 Duty 上限 = 50 沒有執行。結束時 07-21 = 0、07-22 = 0、03-05 = 1000 已寫回，13:23 由 Claude 以 SDO 讀取確認（3043h:15h = 0、3043h:16h = 0、303Fh:05h = 1000），6041h = 1540h（switch_on_disabled）。結論：Ks 的可用範圍在 300 以下，確切值 UNKNOWN；HMI 的力矩模式不用驅動器的 Ks，改由視窗自己限速。
  - HMI 的 PT／CST 面板改走 Basic Joint Control（2026-11-12 下午）：SDK `enable_operation()` 在 6061h = −1 時要求 RAM 07-21、07-22 都是 0，並先把 6071h、60B2h、60FFh 寫 0、607Ah 寫成 6064h；`set_torque` 的上限是峰值力矩／額定力矩（PJI106：6000）。視窗每約 5 ms 由 6064h 算速度：速度到上限的一半開始減力矩，到上限時為 0，超過 1.5 倍歸零並 Quick stop；3 秒後歸零。寫好時只在 mock 測過（mock 不模擬力矩）；實機結果見下一項。審查（2026-11-12，一輪）後補上：力矩運轉不論怎麼結束（滿 3 秒、歸零、Halt 等停止、讀寫失敗）都再寫一次 6071h = 0（`Cia402.zero_torque()`，停止後仍可寫）；CiA 402 啟用期間拒絕把 07-21／07-22 寫成非 0；Enable 時 6060h 或 6061h 任一個是 −1 就檢查增益。UNKNOWN，步驟 30 一併看：6060h = −1 時 Halt 與 Quick stop 對力矩項的作用；力矩上限調大（例如 1000‰）時，視窗約 5～15 ms 的取樣能否在超過 1.5 倍前把力矩減下來；運轉結束後空載滑行多久。
  - **步驟 30：HMI PT／CST 面板通過**（node 3，14:10～14:12，操作員執行；力矩上限 100、力矩模式速度上限 100000、目標力矩 50；`bench_evidence/20261112-hmi-cia402-bjc-torque-node3.csv`）。Enable 後 6061h = −1、6041h = 1737h。CST 50：0.2 s 到 56000 inc/s，之後穩在 86000～95000 inc/s（平均約 89000），這段視窗送出的 6071h 在 4～16 之間（力矩隨速度減小，與設計一致）；3 秒後歸零，再滑行約 61000 inc（約 1.5 s）停下。中途按「歸零」（1.1 s）：運轉結束，6071h = 0。中途按 Halt（2.0 s）：不再出力，滑行約 63000 inc 停下，與單純歸零相同：**Halt 在 6060h = −1 沒有額外的煞車**，停下靠的是 6071h = 0 與摩擦。當時 Halt 落在迴圈檢查與下一筆力矩寫入之間，SDK 拒絕那筆寫入，視窗跳出錯誤框（`SafetyError: a stop was sent`），框關掉前狀態讀取停了 19 s；6071h = 0 仍有寫出。已修：停止後被拒絕的寫入視為正常結束，不跳錯誤框（**這個修正只在 mock 測過**）。PT 50（斜坡 1000‰/s）：同樣加速到約 90000 inc/s，3 秒後歸零。6074h 全程 0（這個模式不用它），6077h／6078h 在 −20～58‰。沒有觸發 1.5 倍跳脫。未測：負方向、力矩上限大於 100、帶負載、node 6、1.5 倍跳脫後的 Quick stop、運轉中 Esc。
  - 之後的改動（2026-11-12 下午，使用者決定，寫好時只在 mock 測過；步驟 30 於 14:49 重做，見下一項）：拿掉 PV／CSV／PT／CST 的 3 秒自動歸零（那是測試用的），目標維持到歸零或停止。PT／CST 的限速因此改成視窗自己的背景執行緒，力矩在的時候一直跑，運轉中可改目標；結束時寫 6071h = 0，寫不進去就送 Disable Voltage；停止之後拒絕再送力矩。審查一輪後修正：Halt 後歸零失敗沒有送停止、執行緒結束旗標的競態、停止後送力矩仍顯示成功。已知限制：限速在 HMI 裡，HMI 當掉或 CAN 斷線時驅動器保持最後一筆 6071h（05-23 CAN 逾時在 CiA 402 下的行為 UNKNOWN）。同時簡化 CiA 402 視窗（一行用法、只顯示該模式的限制欄位、其餘說明移到「說明」按鈕）。
  - **步驟 30 重做通過（沒有自動歸零的版本）**（node 3，14:49～14:53，操作員執行，空載；力矩上限 100、力矩模式速度上限 100000；`bench_evidence/20261112-hmi-cia402-bjc-torque-noautozero-node3.csv`）。CST 50：維持 27 s，速度在 88000～95000 inc/s，沒有自己停。運轉中改目標直接生效：30 時約 83000 inc/s，10 時約 50000 inc/s。按「歸零」結束（紀錄 `ended, 6071h = 0`）。CST 60 運轉中按 Halt：結束並寫 6071h = 0，沒有錯誤框（14:10 那個錯誤框的修正在實機確認）。停止之後再送力矩被拒絕（14:51:33）。運轉中按 Disable Voltage：結束。PT 50（斜坡 1000‰/s）正常。PV 1000 inc/s 維持 9 s 到按「歸零」為止。全程最高速度 97202 inc/s，沒有觸發 1.5 倍跳脫。操作員回報：運轉與停止都正常；「說明」訊息框太擠、拉動視窗不會重排。已改成可縮放的視窗（標題、實機紀錄、注意事項分段，文字隨視窗寬度換行；只在 mock 看過）。仍未測：負方向、力矩上限大於 100、帶負載、node 6、1.5 倍跳脫與它的 Quick stop、歸零失敗時的 Disable Voltage、力矩在的時候 HMI 當掉或拔 CAN 線。
  - 還原（11:37）：兩顆 EEP 01-11 = 5 再 NMT reset node，讀回兩顆 EEP 01-11 = 5。證據：`bench_evidence/20261112-hmi-2axis-estop-copy-candump.log`（去掉 SDO 讀取與 CiA 402 模式的 TPDO1）。
  - 還原（11:07）：兩顆各寫 EEP 01-11 = 5 再 NMT reset node；讀回兩顆 EEP 01-11 = 5、1600h:01 = 60400010h。
  - 證據：`bench_evidence/20261112-hmi-multidrive-2axis-candump.log`（去掉 SDO 讀取與 CiA 402 模式下每 10 ms 的 TPDO1）。

### 步驟 35 UART 實機（2026-11-16，PJI106，node 6，韌體 OMS2MD1V100b，USB 轉 RS-485 `1a86` `/dev/ttyACM0`，Modbus RTU 115200 8N1）

唯讀部分由 Claude 執行（只送 FC3 讀取），證據 `bench_evidence/20261116-uart-rtu-8000h-read-probe.log`、`bench_evidence/20261116-uart-rtu-sdk-readonly.log`。

- 站號：255 與 6（= 09-19）都回覆；17、1、3 不回覆。轉接器沒有回音（收到的只有驅動器的回覆）。
- 8000h 五個值：86、86、82、85、83；COM 碼 86。第 4 個值 85 不是 CAN 1009h 讀到的 `"02"`：UART 下的硬體版本和 CAN 不同（介面顯示 85）。
- SDK（`Controller.uart`）：`read_node()` = 6；1008h `01-OMS2C-N015RE`、100Ah `OMS2MD1V100b 2026070210T11`，與 CAN 相同。01-11、09-19、09-17、09-27、03-01、05-23 的 EEP／RAM 讀取都有值（03-01 = 1500，與 2026-11-12 CAN 參數複製寫入的值一致）。Monitor User 32 項 0.19 s 讀完，值合理（Data08 驅動電壓 23.96 V）。
- (a) HMI 介面連線（操作員，Linux，`--backend uart --channel /dev/ttyACM0 --slave 255`）：通過。
- (b) 監視資料比對：Ubuntu 不能跑 A_HMI，改成同一顆驅動器同時用 CAN（can0）與 UART 唯讀（`bench_evidence/20261116-uart-vs-can-monitor-readonly.log`）。Monitor User 32 項中 30 項相同；不同的只有 Data08 驅動電壓（UART 2396、CAN 2393，0.01 V）與 Data10 輸出平均電流（46 對 48／38，0.01 A），屬於量測變動。01-11、03-01、05-23、09-17、09-19、09-27 的 EEP 兩邊相同；1008h、100Ah 相同，硬體版本 UART 85、CAN `"02"`。UART 第二輪 0.01 s：0.2 s 內的重讀用快取（`CACHE_S`），所以監視更新間隔小於 200 ms 時，有一半的更新是同一份資料。動態資料頁切換（寫 RAM 09-17）未做。
- 全面唯讀比對（11:19～11:22，`bench_evidence/20261116-uart-vs-can-full-readonly.log`，CAN 與 UART 同時接著）：
  - 01～09 群組 288 個暫存器 × RAM、EEP、Default、Max、Min：五項都 288/288 相同。UART 每項 0.14～0.17 s，CAN 0.27～0.31 s。
  - 異常紀錄 11/11、通訊異常紀錄 10/10、警告紀錄 32 個值相同；Net IO 相同（0, 16658）。診斷 23 項、Monitor User 32 項、動態資料第 0 頁（09-17 本來就是 0，沒有切換）只有電壓、電流這類即時值差幾個單位。
  - Monitor Engineer（Modbus 4900h～491Fh = CAN 3049h）：UART 讀得到 32 個值，CAN 每一項都回 SDO abort 0x06020000（物件不存在）。這一區只有 UART 讀得到。
  - UART 穩定度：不用快取連續讀 300 次 01-11，錯誤 0，每次中位數 13.8 ms、p95 14.5 ms、最大 18.1 ms（逾時 0.3 s 足夠）。
  - Modbus 原始讀取：一次 32 個暫存器被接受；站號 6 也回覆；7F00h（不是參數區）照樣回值，不回例外；FFF0h 回例外 2（illegal data address），程式轉成 SDO abort。
- (h) Mini-Master（操作員，11:28）：送 `FF 03 80 00 00 05` 勾加檢查碼，回覆 COM 86、86、82、85、83，CRC 正確：通過。當時接收區以十進位顯示（`255 03 128 …`），之後改成十六進位（使用者 2026-11-16）。
- (g) Multi-Drive／Lite（操作員，空載，11:37～11:42，HMI 日誌 `hmi-20261116.log`）：通過（操作員）。逐筆（送出 → 回覆，十六進位，含 CRC）：
  - 01-11 = 6：Multi-Drive SVON `00 65 01 06 06 00 00 00 00 54 41` → `06 66 00 01 13 EA D5 0A`；JG0 Data2 60 → `06 66 00 01 12 30 55 01`；JG 沒填速度上限時被拒；JG 60（上限填好）`00 65 01 06 0A 00 00 00 3C 44 51` → `06 66 00 01 12 31 94 C1`；FREE → 同上；緊急停止與關窗送 FREE（`FREE SubID [6]`）。
  - RAM 01-11 改 2 加 Configure（11:40:44），Lite：SVON（Echo 127）`00 41 01 06 06 00 00 00 7F 16 4A` → `06 42 00 7F 00 07 12 38 00 00 00 00 11 FF 09 5C 00 09 CC 3B`（20 位元組：SubID、42h、Echo、7 個值、CRC）；JG 60 → 同格式；全部 ISTOP；FREE 帶著 Data1 60、Data2 127 送出也有回覆（Data 不為 0 的 FREE 沒有被拒）；緊急停止送 FREE。11:42:10 寫回 01-11 加 Configure。
  - 回覆格式：Multi-Drive = SubID、66h、2 個 16 位元值、CRC；Lite = SubID、42h、Echo、7 個 16 位元值、CRC。各值的意義仍是 UNKNOWN。
- (c) RAM 09-17 寫入三次並讀回、超出範圍被拒；(d) Configure、Net IO 寫入再全部取消；(e) 存取等級 0 與 3 寫到 node 6（3064h sub 7Bh = Modbus 647Bh），沒有被拒（`refused={} failed={}`）：操作員確認都通過（11:34～11:36）。結束時 01-11 已寫回 6（操作員確認）。01-11 = 6 時 JG 是否轉動未記錄。
- (b) 動態資料頁切換：內容跟著頁面切換（操作員確認）。
- (i) Reset Drive（DTR）：沒有作用。操作員先寫 RAM 09-17 = 1（EEP 0），按 Reset Drive，RAM 仍是 1、連線沒有中斷：驅動器沒有重開。這個 USB 轉 RS-485 轉接器（`1a86`，只有 A／B 兩線）沒有把 DTR 接到驅動器。CANopen v8 的維修命令（300Ah）也沒有重開機的命令碼，所以 UART 上要重開只能斷電。之後 11:45～11:46 站號 255、17、225 連線「no answer」，11:46:29 站號 255 再連上。
- (f) Modbus ASCII（11:49～11:56，`bench_evidence/20261116-uart-ascii-probe.log`）：09-18 EEP 寫 1（Bit0 = ASCII）加 Configure 後，驅動器仍只回 RTU，ASCII 沒有回應；斷電重開後改成只回 ASCII（RTU 不回）。所以 09-18（生效方式 D）要重新上電才生效。驅動器的 ASCII 是 8N1（7E1、7N2、7O1、8E1、7N1 都不回，標準 Modbus ASCII 常用的 7 位元不通）；回覆 `:FF030A005600560052005500534E`。SDK 與 HMI 用 ASCII 8N1、站號 255 連線：Node 6、型號、韌體、參數、監視、診斷都有值，(a) 通過（操作員確認）。
- (f) 收尾：操作員把 09-18 EEP 寫回 0、斷電重開，回到 RTU 8N1 連線（操作員確認）。
- 唯讀壓力測試（12:25～12:38，`bench_evidence/20261116-uart-stress-short.log`、`20261116-uart-stress-10min.log`，只送 FC3）：
  - 請求間隔 0／0.5／2 ms 各 200 次區塊讀取（不重試）：錯誤 0；中位數 11.8／12.2／13.8 ms。驅動器不需要額外間隔。
  - 四個執行緒加 Monitor 同時讀（模擬 HMI 各頁同時更新）：430 次，值錯 0、錯誤 0。
  - 各群組頭尾、1／16／32 個、跨群組讀取：45 次都回要求的數量（驅動器沒有少回）。
  - 647Bh（存取等級）用 FC3 讀得到（值 0；CAN 的 3064h sub 7Bh 是只能寫入）；0A00h 讀得到 0。
  - 鮑率錯（57600）或站號錯（7）：0.6 s 後「Modbus slave n: no answer」。介面原本顯示「轉接器或 CAN 介面出錯」，已改成提示檢查 RS-485 線、站號、鮑率與通訊協議。
  - **延遲到的舊回覆**：在下一個請求前 1～5 ms 才到的前一筆回覆（同長度 FC3）被當成答案，50 次中 17 次讀到錯的值。已修正：一筆請求沒有收到完整回覆後，下一筆先等線路安靜 50 ms（最多 0.5 s）並清掉收到的位元組（`ModbusSerialTransport._drain`）。只在模擬下驗證修正（`test_a_late_reply_is_not_taken_for_the_next_answer`）；正常情況驅動器 18 ms 內回覆，比逾時 0.3 s 短很多。
  - 10 分鐘連續讀 Monitor 加 4 個參數（不用快取）：10400 輪，錯誤 0，中位數 57 ms，最大 269 ms（同時在跑全套測試）。
- 未做：RS232（站號 17，要 USB 轉 RS-232 轉接器接驅動器的 RS-232 埠）。
- 拔線與斷電（操作員，12:40～12:42，HMI 監視頁）：拔 RS-485 A／B 線約 5 s 再插回、驅動器斷電約 5 s 再上電：如預期，插回或上電後自己恢復。拔 USB 約 5 s 再插回：不會自己恢復，要 ✖ 再 ✔；插回後 Linux 把裝置改名成 `/dev/ttyACM1`（舊的 ttyACM0 還被 HMI 開著），存好的 `/dev/ttyACM0` 連不上。已改：序列埠清單改用 `/dev/serial/by-id/` 的固定名稱；連線狀態改變（逾時、轉接器錯誤、恢復）寫入日誌（之前這三項測試日誌都沒有紀錄）。兩項只在自動測試驗證。

### 步驟 22 Homing 33／34 實機（2026-11-16 14:15～14:25，PJI106，node 6，韌體 OMS2MD1V100b，can0 1 Mbps，空載，操作員執行）

證據：`bench_evidence/20261116-14*-op-cia402-homing-node6.json`、`20261116-1424*-op-cia402-pp-node6.json`、`20261116-homing-33-34-candump.log`、`20261116-homing-33-34-round2-candump.log`、`20261116-node6-homing-readonly-probe.log`（唯讀，Claude）。RAM 01-11 = 5 由 HMI 寫入加 Configure（EEP 01-11 = 1，`mode-set` 在 EEP 不是 6 時拒絕）。歸原速度 6099h = 10000／10000 inc/s，609Ah = 400000，607Ch = 0。

- 60E3h（PJI106）：31 種，1～14、17～30、33、34、37，與 PJI78 相同。
- method 37（14:15:31）：6064h 7905 → 0，馬達不轉，attained。
- method 33（14:15:48）：從 0 往**負方向**，10000 inc/s（馬達側 30 rpm），到 −8460 找到 Z 相後回頭，位置改成從 Z 相算，停在 −2；1.6 s。6041h：搜尋中 0337h，看到 Z 相 1337h（attained、target 未到；此時 6064h 還是舊座標），回到定位 1737h。沒有 EMCY。
- method 34（14:16:04）：起點 −14（就在 Z 相前），0.2 s 內 attained，只動 6 inc：方向看不出來。
- method 33（14:20:43，6064h 起點 179964）：往負方向 20520 inc（約一圈馬達）找到 Z 相、位置歸零（−102）。**腳本的行程保護誤判**：拿歸零後的 −102 與起點 179964 相減得 180066 > 30000，送了 Quick stop。已修：先讀位置再讀狀態，驅動器已回報 attained（含 target 未到）時不比行程（`test_cia402_homing_travel_guard_ignores_the_new_count_after_the_home`）。起點為什麼是 179964（之前停在 −8）沒有記錄到原因：UNKNOWN。
- 用 `cia402-pp` 把馬達帶離 Z 相（結束在起點 +17598／+17942）後：
  - method 34（14:24:35）：從 17598 往**正方向**到 19767，找到 Z 相後位置歸零，停在 −5；1.0 s，attained。
  - method 33（14:24:59）：從 17942 往**負方向**到 0 附近，停在 +8；3.45 s，attained。
- 結論：33 = 負方向、34 = 正方向（與 CiA 402 相同）；Z 相每圈馬達一個（約 20000 inc）；兩個方向找到的原點相差約 13 inc；找到後驅動器自己回到 Z 相並把 6064h 歸零。
- HMI CiA 402 視窗（14:35～14:37，vmax 1000 → 6099h = 1000／250，`~/.local/state/dexmart/hmi_cia402.csv`、HMI 日誌）：
  - method 35：不送出，提示「驅動器不支援」並列出 60E3h 的清單。
  - method 33（14:36:14，起點 23）：0337h 2.2 s → 1337h → 1737h（14:36:18.7），位置在 −2～35 之間，停在 8：完成（Z 相就在旁邊，行程很短）。
  - method 34（14:36:46，起點 5，沒有先 Disable Voltage）：6041h 由 1737h 變 1337h（bit 12 沒有清掉：**連續第二次 Homing 時搜尋途中就顯示 attained、target 未到**），馬達以約 240 inc/s 往正方向走（= 6099h sub 2 的 250：33／34 用「找零點」的速度；推論自這一次），9.8 s 後操作員按 Disable Voltage，停在 2350。**沒有跑完**（這個速度一圈要 80 s）。
  - 之後 HMI 的確認框對 33／34 寫出找 Z 相的速度與最長時間。
  - method 34 重跑（14:39:30，先 Disable Voltage 再 Prepare、Enable，vmax 1000，起點 2349）：搜尋中 0337h（重新 Enable 後 bit 12 是清掉的），往正方向以 248 inc/s（5400 → 8591 用 12.9 s，= 6099h sub 2 的 250，第二次量到）走到 20026，14:40:43 變 1337h，14:40:44.9 變 1737h，停在 10：**完成，72.7 s**。
- 未測：其他歸原速度；帶負載；607Ch 不是 0；需要開關的 method 1～30；PJI78 的 33／34；歸原後的零點斷電後是否保留。

### 步驟 31 CiA 402 通訊逾時實機（2026-11-16 14:52，PJI106，node 6，韌體 OMS2MD1V100b，can0 1 Mbps，空載，操作員執行）

`cia402-comm-timeout --timeout-ms 500 --velocity 2000 --max-velocity 2000`，`bench_evidence/20261116-145253-op-cia402-comm-timeout-node6.json`。開始時 RAM 01-11 = 5（已生效）、EEP 01-11 = 1；05-23 原值 0。

- RAM 05-23 = 500 加 Configure：RAM 500、EEP 0（Configure 不寫 EEP，與 2026-10-05 相同）。
- PV 2000 inc/s，只用 SDO 輪詢（約每 50 ms）0.95 s：6041h 0337h，位置 3 → 1594，沒有觸發（**SDO 流量會重置逾時計時，CiA 402 下也一樣**）。輪詢結束時 198 inc／0.1 s。
- 之後 1.5 s 不送任何 frame：**觸發**。EMCY `00 81 10 00 00 00 15 00`（8100h、M1 alarm 21，與 MIT 下相同）；6041h 為 fault，Data01 = 5、Data02 = 21；馬達停止（0 inc／0.1 s）。
- 收尾：Disable Voltage、RAM 05-23 寫回 0、Configure，警報仍在（fault、21）；NMT reset node 後 boot-up，警報清掉。RAM 01-11 回到 EEP 的 1，此時 6041h = 0000h、6061h = 0、Data01 = 0（唯讀確認 14:53:50，`bench_evidence/20261116-node6-after-step31-readonly.log`）。
- 腳本最後回報 RuntimeError 是收尾檢查的誤判（它等 switch_on_disabled，EEP 模式不是 5 時 reset 後 6041h 是 0）；已改成這種情況只看警報字（`_cia_clean`）。腳本也改成接受「RAM 01-11 = 5、EEP 是別的模式」。
- 未測：從最後一筆 frame 到觸發的實際時間（只知道在 1.5 s 內）；觸發後馬達是煞停還是滑行；Alarm Reset（6040h bit 7）能不能清掉這個警報（腳本直接 reset node；MIT 下不能）；PP／CSP／CSV；其他逾時值；帶負載。

### HMI PT／CST 負方向與力矩模式的通訊逾時（2026-11-16 15:01～15:06，PJI106，node 6，韌體 OMS2MD1V100b，can0 1 Mbps，空載，操作員執行）

HMI 1.6.0 之後的原始碼。RAM 01-11 = 5、RAM 05-23 = 500 加 Configure（EEP 01-11 = 1、05-23 = 0）；力矩上限 100、力矩模式速度上限 100000。紀錄：`bench_evidence/20261116-hmi-cia402-torque-negative-and-kill-node6.csv`、HMI 日誌、唯讀 `bench_evidence/20261116-node6-after-torque-kill-readonly.log`。

- **PT −50 通過**（15:02:35～15:02:52，17 s）：往負方向，速度穩在約 −25400 inc/s（−23000～−31000），送出的 6071h 一直是 −50（沒到上限的一半，限速沒有介入）；歸零後 6071h = 0，約 440 inc 內停下。走了 −432336 inc。
- **CST −50 通過**（15:03:40～15:03:56，16 s）：約 −25100 inc/s，歸零後約 360 inc 內停下。走了 −420351 inc。
- 這一台（node 6）50‰ 只到約 25000 inc/s，正方向也是（下一項）；2026-11-12 的 node 3 是約 90000 inc/s、歸零後滑行約 60000 inc。同型號的兩台差很多（摩擦不同），介面與說明書的參考值改成 25000～90000。
- **力矩模式下 05-23 會觸發**：PT +50（15:04:28 起，約 +25400 inc/s），HMI 的輪詢與限速執行緒在跑的 11 s 內沒有觸發；操作員以 `pkill -9` 強制結束 HMI（紀錄最後一筆 15:04:39.745，位置 −551886）。之後唯讀（15:05:02、15:06:10、15:06:55）：6041h = 1308h（fault）、603Fh = 8100h、1001h = 10h、Data01 = 5、Data02 = 21、6061h = −1；位置停在 −537863 不再動。最後一筆紀錄後走了 14023 inc，以 25400 inc/s 算約 0.55 s：與 05-23 = 500 ms 相符（由行程推算，沒有抓封包）。
- 觸發後 **6071h 仍是 50**（驅動器不清掉目標力矩；SDK 的 `enable_operation()` 會先寫 0）。
- 重開 HMI 連線（15:13:46）：CiA 402 視窗顯示 fault、1308h。
- 「Fault reset」（15:13:56，沒有先 Prepare）：SDK 拒絕，`SafetyError: call prepare() first`，沒有送出。已改：沒 Prepare 時按鈕提示「請先 Prepare」。
- 工具列 R（Alarm Reset，300Ah，15:14:18）：送出成功，18 s 後仍是 fault、1308h：**清不掉 alarm 21**（與 2026-10-05 MIT 下相同；確認框原本就這樣寫）。
- **Prepare 後「Fault reset」（6040h bit 7，15:20:09）清掉 CiA 402 的 fault**：6041h 1308h → 0340h（switch_on_disabled），Data01 5 → 6。再按兩次沒有變化。但 **Data02 仍是 21**（警報字不清；只聽 HMI 的輪詢，15:21，`bench_evidence/20261116-node6-after-fault-reset-listen.log`），RAM 05-23 仍是 500。
- Fault reset 之後不重置驅動器直接再用（15:22～15:23，PV，速度上限 2000）：
  - 加減速 2000：Enable 成功（1737h），目標 2000 送出後 25 s 位置不變（−537856），6041h 一直是 1737h：**不起步**（與 2026-11-11／12 node 3 相同，這是第二台）。
  - 加減速 200000：目標 2000 後以約 2000 inc/s 轉 8 s（−537857 → −522209），歸零、Disable Voltage 正常。**警報字留著 21 不妨礙再 Enable 運轉。**
- HMI 正常關閉（15:23:29）後 20 s 唯讀（`bench_evidence/20261116-node6-idle-with-05-23-readonly.log`）：6041h = 1540h、Data01 = 6、**Data02 = 0**、603Fh = 0、1001h = 0，RAM 05-23 仍是 500：**沒有 Enable 時，沒有通訊也不觸發**（與 MIT 相同）。Data02 在 15:21 之後的某一步變回 0（哪一步不知道）。6071h 仍是 50。
- 結論：alarm 21 在 CiA 402 下可用 Fault reset 解除並繼續使用；Alarm Reset（300Ah）不行。Alarm Reset 的確認框與說明書照這個改。
- 未測：觸發時刻的封包（EMCY 時間）；帶負載時觸發後軸的行為；大於 100‰；其他種類的警報（過流、過壓等）用 Alarm Reset／Fault reset 能否解除。

### HMI Multi-Drive 視窗的位置指令（2026-11-16 15:34～15:37，PJI106，node 6，韌體 OMS2MD1V100b，can0 1 Mbps，空載，操作員執行）

斷電重開後 EEP 01-11 = 1；RAM 01-11 = 2 加 Configure。HMI 日誌節錄：`bench_evidence/20261116-hmi-multidrive-position-node6.log`。回傳是指令執行前的狀態，所以每個指令的結果看下一筆回傳（3046h.16／.17 = 位置 High／Low）。

- SDK 的檢查通過，SVON 送出：**EEP 01-11 = 1 的驅動器，上電時的 RPDO 就是 Multi-Drive 對應**，只改 RAM 01-11 = 2 加 Configure 就能用（要改 EEP 並重置的只有 EEP 01-11 = 5 的驅動器）。
- CS 0 0（之前位置 17795）→ 下一筆回傳位置 0：通過。
- CMR 0 20000 → 下一筆回傳位置 20000：通過。
- CMA 0 0 → 下一筆回傳位置 0：通過。
- JG 0 60（速度上限 60）：39.6 s 後回傳 Data01 = 2、速度 60 r/min、位置 12／2815（789247；60 r/min × 39.6 s = 792000）。
- 轉動中 IMR 0 20000 → 12.9 s 後回傳速度 0、位置 12／22834（809266 = 送出前的回傳位置 + 20019）：再走 20000 後停下，通過。
- FREE、關閉視窗（送 FREE）：正常。全程 Data02 = 0。
- 沒有記到：確認框裡合成位置的文字（日誌不記內容）；各指令的移動速度。未測：負的位置、超過 16 位元的位置（Data1 ≠ 0）、SO、兩軸以上的位置指令。

### HMI Net IO 視窗（CAN）與緊急停止（2026-11-16 15:41～15:45，PJI106，node 6，韌體 OMS2MD1V100b，can0 1 Mbps，空載，操作員執行）

RAM 03-01 = 60（EEP 1500）、01-11 = 0（Speed）加 Configure。09-01～09-06 = 1、2、5、8、10、11（X0 S/S/FWD、X1 CCW/CW/REV、X2 FREE、X3 ALM-RST、X4／X5 D0／D1），09-16 = 0。HMI 日誌節錄：`bench_evidence/20261116-hmi-netio-node6.log`（當時的日誌不記 X 的值）；唯讀 `bench_evidence/20261116-node6-after-hmi-netio-readonly.log`。馬達的動作是操作員的觀察。

- X2（FREE）送出、全部取消；X0（FWD）送出後轉動、取消 X0 後停下；X0＋X1 送出、全部取消：操作員回報都做完，沒有回報異常。
- **X0（FWD）轉動中按 Esc（15:43:30～15:43:59 共 5 次，FD 都送出，`fd_errors=None`）：馬達沒有停下。** 15:44:09「全部取消」後停下（15:45 唯讀：3014h = 0、Data01 = 0、轉速 0、沒有警報）。結論：**FD 停不住 Net IO 啟動的運轉；X = 0 可以**（「已知限制」裡的 UNKNOWN 有答案了）。
- 已改（寫好時只在 mock 測過）：`Motor.write_net_io()` 會登記一個停止動作，緊急停止、中斷連線與 `Controller.close()` 在 FD 之後把 3014h 寫成 0（09-16 不是 0 時不寫並回報）；HMI 之後重讀 Net IO 視窗。HMI 日誌現在記錄 Net IO 寫入的 X 與參數寫入的目標和數值。
- 另外：唯讀讀到 **EEP 01-11 = 0**（15:32 時是 1）。這次測試中 01-11 被寫進了 EEP；當時的日誌不記目標，無法從紀錄確認。
- **改過的緊急停止實機通過**（15:57，重開 HMI；`bench_evidence/20261116-hmi-netio-stop-retest-node6.log`）：X = 0001h（FWD）轉動中按 Esc（15:57:40）馬達停下，Net IO 視窗 0.13 s 後重讀；再送 0001h，轉動中按「中斷連線」（15:57:57）馬達停下。15:58:21 唯讀：3014h = 0、Data01 = 0、轉速 0（`bench_evidence/20261116-node6-after-netio-stop-retest-readonly.log`）。馬達停下是操作員的觀察。
- 未測：SERVO-ON、HOME；模式 1／2 下的 FWD；反向邏輯（09-16 ≠ 0）；UART 上的同一件事。

### 步驟 32 實機（2026-11-16 16:05～16:22，PJI106，node 6，韌體 OMS2MD1V100b，can0 1 Mbps，空載，操作員執行）

HMI 1.6.0 之後的原始碼。HMI 日誌節錄：`bench_evidence/20261116-hmi-step32-node6.log`。畫面上的文字是操作員的回報；日誌能核對的另外寫出。

- (a) 小算盤寫 EEP 03-01、按「否」：通過（日誌沒有 03-01 的寫入）。
- (b) 參數檔視窗（`tests/data/106.PELB`）「比較」後「寫入驅動器」兩次、都按「否」：通過。兩次都先產生備份（`backups/eep-node6-20261116-160631.json`、`-160639.json`），兩份備份的 288 個值相同（EEP 沒被改）。確認框的數量與「比較」一致是操作員的回報。
- (c)(d) MIT（EEP 01-11 = 6 加 Configure）：操作員回報完成。日誌：Enable 兩次（16:07:01、16:08:01），期間沒有 Configure、Set Zero 或參數寫入被執行；SDK 看門狗在 16:07:44 與 16:08:32 各觸發一次（原因沒有確認：停止連續送出後不再送幀就會觸發）。
- (e) CiA 402 Enable 中（PV，16:14:37 起）按 C：被拒絕（操作員回報；日誌沒有 Configure 被執行）。Enable 之前按 C（16:09:09、16:14:25，只按過 Prepare）會執行：這是設計（Prepare 不算控制中）。當時被拒絕的動作不寫日誌，已補上（`refused while controlled`）。
- (f) MIT、CiA 402、Net IO 視窗的標題與確認框第一行是 Node 6 與 PJI106：通過（操作員回報；日誌的每個 confirm 行都是 node=6 model='PJI106'）。只有一台，切換目前軸後跟著變沒有測。
- (g) 拔掉馬達電源後按 Prepare（16:21:36）：錯誤框是「驅動器沒有回應。請檢查馬達電源、CAN 線、Node 與傳輸速率。」，空一行，「SdoTimeoutError: node 6: no SDO reply in 1.0s」：通過。
- 觀察：
  - 小算盤的寫入對象預設是「數值」（EEP，與 A_HMI 相同）：操作員三次要寫 RAM 01-11 都寫進了 EEP（EEP 寫入有確認框）。EEP 寫入後 RAM 讀到相同的值，Configure 後該模式可用。
  - 16:10 左右監視資料 Data02 = 23（參數檔的警報表只列到 22；Data01 = 6）。出現在 EEP 01-11 由 6 改成 5 並 Configure 之後；不妨礙之後的 CiA 402 Enable；斷電重開後是 0。原因 UNKNOWN。
  - 斷電約 20 s 後接回電源的瞬間，連線狀態出現一次 `CAN send failed: [Errno 105] No buffer space available`（Link Error），0.8 s 後自己回到 Fine。
- 切換目前軸後標題跟著變：2026-11-16 17:02 兩台通過（見「兩軸實機」）。未測：停止沒有確認、FD／FREE 送不出去的警告（要故障）。

### 步驟 33 實機（2026-11-16 16:23～16:27，PJI106，node 6，can0，操作員執行；(c) 另記）

- (a) 等級 0 時 01-01、01-23 的參數欄是「-」、雙擊提示需要存取等級 3；(b) 錯的密碼 → 等級 0 並詢問是否關閉，225 → 等級 3（標題、01-01 的名稱、小算盤），空白 → 等級 0：操作員回報做完，沒有回報不同。
- 日誌：16:25:08 level=0、16:25:21 level=3、16:25:41 level=0，每次都寫到 node 6（3064h sub 7Bh），`refused={} failed={}`：**CAN 上驅動器接受存取等級的寫入**（步驟 34 (f) 的前半；UART 上 11:35 已測）。等級在驅動器裡改變什麼仍是 UNKNOWN。
- (d) 型號：今天每次連線都是 `model='PJI106' source='device_name' control=True`。(e) 沒有辨識不到型號的驅動器，沒測。
- 清除紀錄之前的唯讀（16:27:13，`bench_evidence/20261116-node6-history-before-clear-readonly.log`）：Alarm 紀錄 1～7 = 23、21、21、21、23、23、23，8～10 = 0，EEP 錯誤指引 = 80；通訊錯誤紀錄與警告紀錄全是 0。**警報 23 不在參數檔的警報表裡（只列到 22）**，今天至少出現過一次（16:10，EEP 01-11 由 6 改 5 並 Configure 之後），意義 UNKNOWN（已列入要問公司的問題）。紀錄的新舊順序沒有確認。

### 步驟 33 (c) 與步驟 34 (a)～(c) 實機（2026-11-16 16:28～16:30，PJI106，node 6，can0，操作員執行）

HMI 日誌節錄：`bench_evidence/20261116-hmi-step33-34-node6.log`；之後的唯讀：`bench_evidence/20261116-node6-history-after-clear-readonly.log`。

- 33 (c) 等級 0 按「清除異常紀錄」（16:29:03，成功）：16:30:25 唯讀，Alarm 紀錄 1～10 全是 0（之前是 23、21、21、21、23、23、23），EEP 錯誤指引 80 → 0：**通過**。
- 34 (a)(b) 驅動器型號 Auto／V0100、改選 OMS2MD1 V0101 再選回 Auto（16:29:26、16:29:32 兩次「驅動器型號」成功）：操作員回報做完，沒有回報不同。中斷再連線後是否回到 Auto 沒有看。
- 34 (c) 「清除警告紀錄」（300Ah = 0025h，16:29:47）：**驅動器接受，沒有 SDO abort**。警告紀錄之前就全是 0，所以有沒有清掉看不出來。
- 34 (f)：見「步驟 33 實機」（CAN 上等級 0／3 的寫入都被接受）。
- 34 (d)(e)：見「步驟 34 (d)(e) 實機」。

### 步驟 34 (d)(e) 實機：IO 功能回復預設與參數回復預設（2026-11-16 16:32～16:38，PJI106，node 6，韌體 OMS2MD1V100b，can0，操作員執行）

之前與之後各唯讀一次全部 288 個參數的 RAM 與 EEP（`bench_evidence/20261116-node6-params-before-step34d.json`、`-after-step34de.json`、`-after-writeback-1.json`、`-after-writeback-2.json`），預設值 `-params-default.json`；HMI 日誌節錄 `20261116-hmi-step34de-node6.log`。

- 之前（16:32）：EEP 與預設值只差 01-11（5，預設 6）、01-24（21，預設 0）、09-19（6，預設 1）；06 群與 09-01～09-16 全部等於預設值；RAM = EEP。
- 16:33:22「IO功能回復預設」（300Ah = 0021h）、16:33:51「參數回復預設」（300Ah = 0020h）：**驅動器都接受，沒有 SDO abort**。兩個指令之間沒有讀取。
- 之後（16:35:14）：RAM 與 EEP 都只變了這 3 個：01-11 5 → 6、01-24 21 → 0、09-19 6 → 1；其他 285 個不變，Net IO 不變。**立刻生效（不用重置），RAM 與 EEP 一起改**。Node ID 改了之後驅動器在重置前仍以 Node 6 回應。
- 結論：**「參數回復預設」把 01～09 群的參數寫回預設值表，包含控制模式、位置校正值與 Node ID**（HMI 的確認框與說明書原本就這樣警告）。「IO功能回復預設」：IO 參數本來就是預設值，效果看不出來，只知道驅動器接受。
- 寫回（操作員，HMI 小算盤，EEP）：01-24 = 21、01-11 = 1（今天開始時的值）；第一次把 09-19 誤點成 09-16（09-16 = 6，16:36:33），唯讀比對發現後改回 09-16 = 0、09-19 = 6（16:38）。16:38:29 唯讀：與 16:32 的對照只差 01-11（5 → 1，刻意的），RAM = EEP。
- 斷電重開後（16:40:00 唯讀，`bench_evidence/20261116-node6-params-after-power-cycle.json`）：仍以 Node 6 回應；288 個參數的 RAM 與 EEP 與 16:32 的對照只差 01-11（5 → 1）；Data01 = 0、Data02 = 0；Alarm 紀錄仍是空的。
- 未測：預設值表以外（01～09 群以外）有沒有被改；IO 功能不是預設值時 0021h 的效果；位置校正值寫回後零點是否與之前相同（沒有量測方法）。

### 兩軸實機（2026-11-16 17:00 起，PJI106 node 3 與 node 6，韌體都是 OMS2MD1V100b，can0 1 Mbps，空載，操作員執行）

準備（唯讀，17:00:51～17:01:11，`bench_evidence/20261116-two-drives-node3-node6-readonly.log`、`20261116-node3-params-reference.json`）：兩台都回應；各連續讀 1000h 1000 次 0 次失敗；node 3 的 RAM = EEP，01-11 = 6，node 6 的 01-11 = 1；兩台 EEP 只差 01-11、01-23／01-24（校正值）、03-05（1000 對 100）、09-19。**EEP 01-11 = 6 的驅動器上電時的 RPDO1 也是 Multi-Drive 對應**（30510108／30510210／30510310，RPDO4 = 305B…；之前只知道 1 有、5 沒有）。接上第二台的過程中 bus 有錯誤訊框，兩台一度都不回應（16:58:40～16:59:36），重新接好後穩定。

- 掃描、連線、切換軸、存取等級（17:02～17:04，馬達不動，`20261116-hmi-two-axis-switch-node3-node6.log`）：連線設定的掃描列出 node 3、6；連線後兩台都 online；目前軸 6 → 3 時 MIT、CiA 402、Net IO 視窗的標題跟著換成 Node 3，Alarm Reset 確認框第一行是目前軸的 Node 與型號（取消，沒有執行）；進階設定 Ok 後 `access level to drives level=3 sent=[3, 6]`，沒有被拒絕或失敗。**通過**（標題與確認框是操作員回報；日誌有掃描、連線與存取等級）。
- Multi-Drive 視窗兩軸位置指令（17:05～17:09，`20261116-hmi-multidrive-two-axis-position-node3-node6.log`、之後唯讀 `20261116-two-drives-after-multidrive-readonly.log`）。準備：兩台 RAM 01-11 = 2 加 Configure（node 3 的 EEP 是 6：**EEP 6 的驅動器也只要改 RAM 加 Configure**）。回傳是指令執行前的狀態，結果看下一筆回傳。
  - 兩列選同一個 SubID 時被擋下（`同一個 SubID 選了兩次`）。
  - SVON 兩台（之前位置 2／36957、2／20875）；CS 0 0 → 下一筆回傳兩台都是 0／0：通過。
  - CMR 0 20000（17:07:36）→ 5 s 後的回傳 20000、20002：兩台各走 20000 inc，通過。操作員再送一次 CMR → 之後回傳兩台都是 40000。
  - CMA 0 0（17:08:01）→ 下一筆回傳 node 3 = 0／0、node 6 = 65535／65535（−1）：兩台回到 0，通過。
  - JG 60 兩台，7.1 s 後「全部 ISTOP」（兩幀相隔 2 ms，日誌時間）；13 s 後 FREE 的回傳兩台 Data01 = 7、速度 0、位置 139243 與 139154（60 r/min × 7.1 s = 141400）：兩台都停，通過。
  - FREE、關窗 FREE 兩台；全程 Data02 = 0；之後唯讀兩台 Data01 = 4。操作員回報都如預期。
  - 兩台的指令在同一毫秒內送出（日誌時間差 1～2 ms）；兩台實際起動的時間差沒有量。
  - 操作失誤：node 6 的 01-11 先寫進了 EEP（17:05:50，預設寫入對象），EEP 01-11 現在是 2（今天開始時 1）。
  - 未測：負的位置、超過 16 位元的位置、SO、兩台轉動中送 IMR。
- 兩軸、不同視窗同時運轉時的緊急停止（17:10～17:13，`20261116-hmi-two-axis-mixed-estop-node3-node6.log`、之後唯讀 `20261116-two-drives-after-mixed-estop-readonly.log`）。node 3：RAM 01-11 = 2，Multi-Drive 視窗只對它送 SVON、JG 60（17:12:20）。node 6：01-11 = 0（Speed）、RAM 03-01 = 60 加 Configure，Net IO 視窗 X = 0001h（FWD，17:12:39）。
  - 兩台都在轉時按 Esc（17:12:51.199，`emergency stop nodes=[3, 6] fd_errors=None`）：**兩台都停**（操作員回報）；Net IO 視窗 0.63 s 後重讀。
  - 17:13:41 唯讀：node 6 的 3014h = 0、Data01 = 0、轉速 0；node 3 Data01 = 4、轉速 0；兩台 Data02 = 0。
  - 結論：緊急停止在兩軸下對各軸送各自需要的停止（FD 兩台、node 3 FREE、node 6 X = 0），**通過**。
  - 操作失誤與還原：node 6 的 01-11 = 0 又寫進 EEP（17:10:44，預設寫入對象），17:13:22 寫回 EEP 01-11 = 1。唯讀比對：node 6 的 EEP 與 16:40 的對照完全相同，RAM 只差 03-01（60，重開後回到 1500）；node 3 的 EEP 與 17:01 的對照完全相同，RAM 只差 01-11（2）。
  - 觀察：今天日誌記到 9 筆 01-11 寫入，請操作員寫 RAM 的 7 次裡有 5 次寫進了 EEP（16:03:02、16:06:53、16:08:46、17:05:50、17:10:44）（小算盤的預設對象是「數值」，與 A_HMI 相同；EEP 寫入有確認框，操作員照樣按了「是」）。
- 切換軸的保護、MIT 加 Multi-Drive 的緊急停止（17:19～17:21，兩台斷電重開後；`20261116-hmi-two-axis-mit-multidrive-estop-node3-node6.log`、之後唯讀 `20261116-two-drives-after-mit-multidrive-estop-readonly.log`）。node 6：RAM 01-11 = 2 加 Configure；node 3：EEP 的 MIT 模式。
  - node 3 的 MIT 視窗 Enable（17:20:11，Kp = Kd = 0）後，軸選單改選 node 6：被擋下，目前軸仍是 node 3；按 Configure：被擋下。**通過**（操作員回報；當時執行中的 HMI 是 15:54 啟動的，還沒有「被擋下的動作寫日誌」那一行，日誌只能看出沒有 Configure 被執行）。
  - MIT 仍 Enable 時，Multi-Drive 視窗只對 node 6 送 SVON、JG 60（17:20:54）；8 s 後按 Esc（17:21:02.734，`emergency stop nodes=[3, 6] fd_errors=None`）：node 6 停下、node 3 放鬆（操作員回報）。17:21:44 唯讀：node 3 Data01 = 6、node 6 Data01 = 4，兩台轉速 0、Data02 = 0；兩台 EEP 與對照相同。**通過**。
  - 觀察：17:19:48 目前軸還是 node 6（模式 2）時按了 MIT 的 Enable 並確認，之後沒有 `mit enable` 紀錄：Enable 失敗只跳錯誤框、不寫日誌（操作員沒有回報當時的訊息）。已補上 `mit enable failed`（節點與原因）。
  - 未測：CiA 402 啟用中、Net IO 運轉輸入開著時切換軸被擋下；一台斷電時另一台的操作。
- 一台斷電時另一台的操作（17:28～17:30，馬達不動，重開過的 HMI；`20261116-hmi-two-axis-one-drive-off-node3-node6.log`）。目前軸 node 6，只拔掉 node 3 的電源（之後唯讀：node 3 的 RAM 回到 EEP、node 6 的 RAM 01-11 仍是 2，確認只有 node 3 斷過電）。
  - 日誌：17:29:22 連線狀態 `Time Out`（`node 3: no SDO reply in 1.0s`，can0 ERROR-PASSIVE）→ 17:29:32 `Fine` → 17:29:48 `Time Out` → 17:29:52 `Fine`。
  - 操作員回報：狀態欄顯示連線錯誤；node 6 的監視數值持續更新；電源接回後 node 3 很快自己恢復。沒有回報錯誤框。**通過**（一台斷電不影響另一台，恢復不用重新連線）。
  - 軸選單改選斷電的 node 3：**可以切過去**，只是沒有數據（操作員回報），沒有跳「Node 3 離線，不能切換」。原因（讀程式確認）：節點的離線／恢復只由「多軸總覽」視窗的輪詢更新（`OverviewWindow._tick` → `App.mark_offline`／`mark_online`）；總覽沒開時，連線後才斷電的節點仍算在線，連線時就沒回應的節點也不會自己恢復成在線。切到沒回應的節點只會讀取逾時（狀態欄 Time Out），不會送出控制。說明書 2.2 原本寫「每 10 秒重試」沒有說要開總覽，已改。要不要改成不開總覽也追蹤：待使用者決定。
  - 沒有確認：兩次 `Time Out` 各對應哪個動作（推測第二次是切到 node 3）。
  - 觀察：離線的不是目前軸時，狀態欄仍顯示整條連線 Time Out，要等下一個成功的動作才回到 Fine。節點離線與恢復原本不寫日誌，已補上（`node offline`、`node online again`）。
  - 確認框按了「是」：Alarm Reset 執行 3 次（當時沒有警報）。
- 依兩軸結果做的四個修改（2026-11-16；實機結果見「步驟 36 實機」；審查一輪後修正：多顆離線時重試可能一直輪到同一顆、兩個測試不夠嚴）：不開多軸總覽也追蹤離線與恢復（`App.probe`／`App._watch`，控制中暫停）；非目前軸離線不改連線狀態；小算盤沿用上次的寫入對象；PT／CST Enable 要求 RAM 05-23 不是 0。
  - 05-23 檢查的限制（UNKNOWN，要實機）：RAM 05-23 寫了非 0 但沒按 Configure 時檢查會放行，驅動器是否已有逾時保護讀不出來；PT／CST Enable 中把 05-23 寫回 0 不會被擋（不 Configure 會不會生效未知）；EEP 05-23 非 0 的驅動器上電後不按 Configure 是否就生效未知。

### 步驟 36 實機（2026-11-16 17:56～18:04，PJI106 node 3 與 node 6，can0，空載，操作員執行）

重開過的 HMI（含四個修改與審查後的修正），全程沒有開多軸總覽。電源是主電源接 node 6 再接到 node 3，所以只能單獨斷 node 3；(e) 改成 MIT 放在 node 6、斷 node 3。HMI 日誌節錄 `bench_evidence/20261116-hmi-step36-node3-node6.log`，之後唯讀 `20261116-two-drives-after-step36-readonly.log`。畫面上的文字是操作員的回報。

- (a) 目前軸 node 6，拔掉 node 3 的電源：17:56:53 `node offline node=3`；期間日誌沒有 `link` 行（連線狀態沒有變成 Time Out）；切換到 node 3 被擋下（操作員回報）。**通過**。
- (b) 電源接回：17:57:24 `node online again node=3`（31 s 後，含操作員接回電源的時間）。**通過**。
- (e) node 6 寫 01-11 = 6 加 Configure，MIT Enable（17:59:26，Kp = 0），Enable 期間拔掉 node 3 的電源（操作員確認）：到 17:59:59 Disable 為止 33 s 沒有被標成離線；Disable 後 6 s（18:00:05）才 `node offline node=3`；18:00:16 恢復。**通過**。
- (c) 小算盤：程式啟動後第一次打開是「數值」；寫過 Ram（18:00:56）之後打開 05-23 預設是 Ram；重開程式後回到「數值」（操作員回報）。**通過**。限制：啟動後第一次寫入仍預設「數值」，這次 (e) 的 01-11 = 6 就寫進了 EEP（17:59:15）。
- (d) node 6 RAM 01-11 = 5 加 Configure，CST Enable（18:01:10）：被拒絕，日誌的錯誤就是 05-23 的訊息，驅動器沒有收到任何寫入前的指令；RAM 05-23 = 500 加 Configure 後 Enable（18:01:40）成功。**通過**。沒有送力矩，也沒有在這次確認逾時真的觸發（那是「PT／CST 負方向與力矩模式通訊逾時」那一節測的）。
- 之後唯讀（18:05:12）：兩台 Data02 = 0；node 3 的 EEP、RAM 與對照相同；node 6 的 EEP 只差 01-11 = 6（對照 1，上面那次誤寫，待操作員寫回），RAM 01-11 = 5、05-23 = 500（斷電後消失）。
- 還原與一個新觀察（18:09～18:10，`bench_evidence/20261116-two-drives-end-of-day-readonly.log`）：操作員把 node 6 的 EEP 01-11 寫回 1（18:09:49）並按了 Configure（18:09:51），18:09:57 中斷連線。18:10:09 唯讀：node 6 的 EEP 與 16:40 的對照完全相同；RAM 05-23 仍是 500（還沒斷電）；**Data02 = 21、Data01 = 5**。也就是 **01-11 = 1（Duty）且 05-23 = 500 已套用時，沒有被 Enable、只是沒有 CAN 通訊，也會進 alarm 21**（之前在 CiA 402 模式、switch_on_disabled 下閒置不會觸發）。18:05:12 那次唯讀（模式 5、同樣 05-23 = 500、已 72 s 沒有通訊）Data02 是 0。所以 05-23 建議只寫 Ram：寫進 EEP 的話，Duty 模式下每次沒接 HMI 都會警報。模式 0、2、6 下閒置會不會觸發未測。
- 兩台斷電重開後（18:16:54 唯讀，`bench_evidence/20261116-two-drives-after-final-power-cycle-readonly.log`）：兩台的 RAM 與 EEP 都與當天的對照完全相同；node 6 的 Data01 = 0、Data02 = 0（alarm 21 與 RAM 05-23 = 500 都消失）；node 3 的 Data01 = 6、Data02 = 0。
- 未測：三顆以上、兩顆同時離線時的輪流重試（只有模擬）；開著多軸總覽時控制中不重試離線節點；UART。

### 步驟 37 Homing method 1／2／3 實機，Net IO 當開關（2026-11-17 13:51～14:32，PJI106，node 6，韌體 OMS2MD1V100b，can0 1 Mbps，空載，操作員執行）

RD 的說法：method 1、2、3 可以用 Net IO 模擬。關節模組沒有接限位或原點開關，改把 Net IO 的輸入設成開關功能，由操作員在 HMI 的 Net IO 視窗勾選。

證據：`bench_evidence/20261117-netio-homing-readonly-probe.log`（測試前唯讀，Claude）、`20261117-netio-homing-hmi.log`（HMI 日誌 13:50～14:32）、`20261117-netio-homing-cia402.csv`（CiA 402 視窗每 0.2 s 的 6041h、6064h）、`20261117-netio-homing-60fd-candump.log`（13:56～14:03，60FDh 的讀值）、`20261117-netio-homing-e-c2-candump.log`（14:27～14:32，method 3、method 1 第 2 次與收尾，含每 10 ms 的 TPDO1）。Mini-Master 的監聽只留最後 200000 幀，所以 14:03～14:27（下面的 A、B、method 1 第 1 次、method 2）沒有 candump，這幾段取自 HMI 日誌與 csv。

測試前（13:44 唯讀）：09-01～06 = 1、2、5、8、10、11，09-07～15 = 0，09-16 = 0；06-01～14 = 23、24、0…；3014h = 0；01-11 EEP 1、RAM 1；60FDh = 00000000h；6099h = 400000／40000，609Ah = 400000，607Ch = 0。

60FDh 與 Net IO（馬達沒有 Enable）：

- RAM 09-07 = 25、09-08 = 26、09-09 = 27：驅動器接受，讀回 RAM 25／26／27、EEP 0。HMI 重開（中斷連線）後 RAM 值還在。
- 01-11 = 1（Duty）：X6、X7、X8 各單獨送出，60FDh 都是 00000000h；按 Configure 後重做，還是 00000000h。馬達狀態 0、轉速 0、沒有警報。
- 01-11 = 5 加 Configure：不勾時 60FDh = FFFF0000h；X6（25 CW-LIMIT）= FFFF0002h（bit 1 正限位）；X7（26 CCW-LIMIT）= FFFF0001h（bit 0 負限位）；X8（27 HOME）= FFFF0004h（bit 2 原點開關）。**60FDh 只在 01-11 = 5 時反映 Net IO 的開關；CW-LIMIT 是正限位，CCW-LIMIT 是負限位。**
- 14:02:34 的 01-11 = 5 寫進了 EEP（HMI 重開後寫入對話框回到 EEP）；原本 EEP 是 1，依使用者決定留 5。
- 改 09-xx 之後要不要 Configure 才生效：分不出來（01-11 = 1 時有沒有 Configure 都沒反應，切到 5 時本來就按了 Configure）。UNKNOWN。
- 60FDh 的高 16 位元在 01-11 = 5 時是 FFFFh；監視 Data06（實體 I/O X 狀態）同時是 65535。推論高 16 位元是實體輸入，未驗證。

Homing（RAM 05-23 = 500 加 Configure 當斷訊保護；CiA 402 視窗 Homing、vmax 4000，Enable 時寫 6099h = 4000／1000 inc/s；每次之前 Disable Voltage、Prepare、Enable）：

- A（14:17，Enable 後不開始 Homing）：X7、X6、X8 各送出一次再全部取消，HMI 都送得出去；6041h 一直是 0737h，位置 135164～135169，沒有動。CiA 402 啟用中 Net IO 視窗可以送；限位或原點訊號在沒有 Homing 時不改變狀態字（bit 11 沒有亮）。啟用 107 s，05-23 = 500 沒有誤觸發。
- B（14:20，method 34，基準）：往正約 1000 inc/s，舊座標約 140000 看到 Z 相（1337h），1737h，停在 10。140000 是 20000 的 7 倍，與 2026-11-16 的零點一致。
- method 1 第 1 次（14:21:54，X7）：往負 4000 inc/s。操作員 48 s 後才送出 X7（14:22:42.6，已走 191800 inc，超過輸出軸一圈 180000）：**馬達停在 −191798，X7 開著的 41 s 都沒有動**（6041h 0337h）。14:23:23.5 全部取消後往正約 1000 inc/s，舊座標約 −180000（20000 的 −9 倍）看到 Z 相，14:23:38 1737h，位置 0。完成，但開關 ON 時是停住不是反轉。
- method 2（14:25:36，X6）：往正 4000 inc/s；14:25:43.7 送出 X6，在約 27640 反轉，往負約 1000 inc/s；X6 還開著時經過舊座標 20000 的 Z 相沒有停；14:25:54.6 全部取消（約 17100），繼續往負，舊座標 0 看到 Z 相，14:26:14.8 1737h，停在 9。
- method 3（14:27:47，X8）：往正 4000 inc/s；14:27:56.5 送出 X8，約 0.3 s 後速度過零，在約 37600 反轉，往負約 1000 inc/s；14:28:01.7 全部取消（約 33000），繼續往負，舊座標 20000 看到 Z 相，14:28:18.5 1737h，停在 1。
- method 1 第 2 次（14:29:41，X7）：往負 4000 inc/s；14:29:52.4 送出 X7（約 −43000），約 0.1 s 後速度過零，**立刻反轉**往正約 1000 inc/s；14:30:06.8 全部取消（約 −28800），繼續往正，舊座標 −20000 看到 Z 相，14:30:18.8 1737h，停在 10。
- 14:27～14:32 的 candump：沒有 SDO abort、沒有 EMCY、1001h = 0。之前各段的 EMCY 沒有 candump 可查（HMI 日誌沒有錯誤）。
- 收尾：14:31:38 X = 0000h；14:32:03 RAM 05-23 = 0；14:32:07 Configure。RAM 09-07～09 仍是 25／26／27（斷電或 reset node 後回 0）；EEP 01-11 = 5。

結論：

- method 1、2、3 用 Net IO 的 X7、X6、X8 當開關都能完成，原點都在 Z 相上（舊座標是 20000 的整數倍）。流程與 v8 §17.6.5 相同：往開關方向用 6099h sub 1，開關 ON 反轉並改用 sub 2，開關 OFF 之後才認第一個 Z 相。
- 例外：method 1 第 1 次在開關 ON 時停住 41 s，OFF 後才往回走。第 2 次沒有重現。兩次的差別只看到第 1 次走了超過輸出軸一圈；是不是原因 UNKNOWN（`docs/COMPANY_QUESTIONS.md`）。
- 模擬開關的原點位置取決於操作員何時取消，所以只驗證了流程，沒有驗證重複精度。
- TPDO1（186h）在 01-11 = 5 的內容，推論自這次的記錄、未對照 mapping：byte 0 是 Data01（6 未啟用、7 啟用、2 Homing 搜尋中；開關 OFF 之後找 Z 相時回到 7），byte 2～3 是轉速 (r/min)，byte 4～5 與 6～7 是位置的高、低 16 位元。
- HMI：Net IO 視窗每列前面加了 X 編號；CiA 402 的 Homing 確認框對 method 1、2、3 寫出開關與方向（4～30 仍寫未測）。HMI 的 Homing 沒有逾時與行程保護，沒送開關訊號馬達會一直轉。
- 未測：method 4～14、17～30；限位功能設在 Net IO 時會不會擋住一般運轉（PV 等）；01-11 不是 5 時 HOME（27）會不會啟動動作（01-11 = 1 時勾了沒有動，但功能可能沒有生效）；帶負載；607Ch 不是 0；PJI78。

### 步驟 38 Homing 逾時與行程上限實機（2026-11-17 16:08～16:16，PJI106 node 6，01-11 = 5，vmax 4000）

證據：`bench_evidence/20261117-homing-guard-candump.log.xz`（candump，只監聽）、`~/.config/dexmart_hmi/logs/hmi-20261117.log`、`~/.local/state/dexmart/hmi_cia402.csv`。16:08 驅動器斷電過，RAM 09-07／08／09 重寫 25／26／27（**之後沒有按 Configure**）。

| 階段 | 設定 | 結果 |
|---|---|---|
| A 行程 | 行程上限 200000（操作員沒有改成 20000），method 1，不送開關 | 16:10:17 開始，16:11:07 送出 Quick stop（6040h = 0002h），跳出「走了超過 200000 inc」；位置 139994 到 -60087，停止後 6041h = 0740h（switch on disabled，不是 quick stop active）。之後直接 Enable 成功，不用 Fault reset。20000 沒有測。 |
| B 逾時 | 逾時 10 秒 | 16:11:51.066 開始，16:12:01.270 送出 Quick stop（10.2 秒），跳出「超過 10 秒」，6041h = 0740h。 |
| C 正常 | method 34 | 16:13:37 開始，16:13:38.5 為 1337h（位置換成新座標 36），16:13:40.7 為 1737h，沒有訊息：通過。 |
| C 第二次 | 同一次 Enable 內 method 1 | **沒有保護**：第一筆輪詢就是 1337h（上一次的 bit 12 沒清），行程檢查一直沒跑；馬達以 4000 inc/s 往負走 77 秒共 307000 inc，由操作員 Disable voltage 停下。16:14:28 與 16:15:12 送出 X7（CCW-LIMIT）都沒有反轉。 |
| D | method 37 | 位置變 0，6041h 1737h。確認框沒有逾時那一行：未記錄，待操作員確認。 |

修正（mock 測過）：同一次 Enable 內 6041h bit 12 還在時，開始 Homing（37 除外）被拒絕，要先 Disable voltage 再 Enable；保護的警告框不再擋住輪詢（實機上警告框開著時 16:12:00～16:13:07 沒有輪詢）。

補測（16:37～16:42，修正後的 HMI，vmax 1000）：
- X7 ON（3014h = 0080h），沒有 Configure：60FDh = FFFF0000h（16:37:24）；按 Configure（16:38:23）後同樣 X7：FFFF0001h（16:38:45）。**改 RAM 09-xx 之後要按 Configure 才生效**（步驟 39 (b) 已回答）。所以 C 第二次 X7 沒有反轉，是驅動器沒收到 X7。
- 同一次 Enable 內 method 34 完成（16:40:11，1737h）後開始 method 1：被拒絕（「上一次 Homing 的完成狀態還在…」），沒有送出任何 6040h／6098h：通過。
- Disable voltage（1540h）再 Enable（0737h，bit 12 已清）後 method 1：16:40:38 往負 1000 inc/s；16:40:50.7 送 X7，約 0.3 秒內反轉往正（約 250 inc/s，6099h sub 2）；16:41:05.9 全部取消；16:41:38 在舊座標 0 附近的 Z 相出現 1337h，16:41:40 為 1737h：通過，保護沒有誤動作。
- 步驟 38 的確認框文字（method 37 沒有逾時那一行）仍未記錄。

### 步驟 39、41 實機（2026-11-17 16:42～17:02，PJI106 node 6，01-11 = 5，RAM 09-07／08／09 = 25／26／27 加 Configure）

證據：`bench_evidence/20261117-homing-guard-candump.log.xz`、HMI 日誌、`hmi_cia402.csv`；指令清單檔在 `bench_evidence/cl/`。

- **41 指令清單**：`unsafe.CL`（第 3 行是 6040h 寫入）一幀都沒送（這段時間 6040h 只有操作員的兩次 Disable voltage 0000h）；`node7.CL` 送出一次 607h 後停在第 1 行（日誌 SdoTimeoutError node 7）；循環中中斷連線停止、沒有錯誤框（操作員）。循環讀取的 6041h 與 CiA 402 輪詢混在一起，次數無法從記錄分出。UART 未測。
- **39 (a) 限位對 PV**（vmax 2000）：+2000 轉動中 X6（CW-LIMIT）ON：立刻停在 30204，6041h 在 1337h／1737h 間跳動，沒有 EMCY、沒有故障；X6 仍 ON 時 −2000 可以往負走。−2000 中 X7（CCW-LIMIT）ON：停在 2133；X7 仍 ON 時 +2000 可以往正走（到 8199）。**限位輸入只擋往該方向的運轉。**
- **39 (b)**：見步驟 38 補測：改 RAM 09-xx 要 Configure。
- **39 (c) method 3 開關已 ON**：X8 先 ON 再開始：往負走（v8 §17.6.5.3 Case 2）。X8 OFF 後以約 1000 inc/s（6099h sub 2）繼續往負；操作員在 81886 Disable，下一個 Z 相在 80000，未看到完成。另一次開始時 X8 OFF：往正走（Case 1）。
- **39 (d) 其他 method**（vmax 4000，每次重新 Enable）：
  - 17：往負，X7 ON 後慢速反轉，X7 OFF 後原點設在開關邊緣（位置變 −41，6041h bit 12）：通過。
  - 18：往正，X6 ON 後反轉；開關 OFF 前操作員 Disable：未完成。
  - 19：往正，X8 ON 後反轉往負，X8 一直沒 OFF 所以一直走（64 秒）直到操作員 Disable：符合預期，未完成。
  - 4：開始時 X8 OFF，以約 1000 inc/s 往正；X8 ON 後繼續往正，經過 100000、120000（Z 相位置）沒有停，操作員 Disable：結果不明。
  - 5：開始時 X8 ON，約 1000 inc/s 往正；X8 OFF 後繼續往正，下一個 Z 相（160000）前操作員 Disable：未完成。
  - 7：往正 4000 inc/s；X6＋X8 ON 後停在 261575 不動 12 秒（0337h），全部 OFF 後仍不動 3 秒，操作員 Disable。**UNKNOWN**，與步驟 37 method 1 停住 41 秒類似，見 `docs/COMPANY_QUESTIONS.md` C-9。
- **39 (d) 補測**（17:06～17:10，斷電後重寫 RAM 09-07／08／09 並 Configure，vmax 4000）：
  - 4：開始時 X8 OFF，以約 1000 inc/s 往正；17:07:23.7 X8 ON 後繼續往正，17:07:33.4 在下一個 Z 相出現 1337h，17:07:35.6 為 1737h（X8 仍 ON，17:07:39 才 OFF）：**原點是開關 ON 之後往正方向的第一個 Z 相**，通過。
  - 5：開始時 X8 ON，約 1000 inc/s 往正；17:08:45.5 X8 OFF 後繼續往正，17:08:56.7 在下一個 Z 相 1337h，17:08:58.7 為 1737h：**開關 OFF 之後往正方向的第一個 Z 相**，通過（符合 v8 §17.6.5.4 Case 1）。
  - 18：往正 4000 inc/s；17:09:40.8 X6 ON 後停在 39446，**不反轉，停住 42 秒**（0337h）；17:10:23.5 X6 OFF 時原點立刻設在停住的位置（1337h，位置 −32），17:10:25.9 為 1737h。16:54 那次 method 18 在 X6 ON 後有反轉。停住的情況這是第三次（步驟 37 method 1 41 秒、16:53 method 7、這次）：**UNKNOWN**，見 `docs/COMPANY_QUESTIONS.md` C-9 (a)。實體開關不會自己 OFF，停住時只有 Homing 逾時能停下它。
- **39 (e) 斷電後零點**：method 34 完成（0）後 PV 轉到 19450，Disable，斷電再上電：6064h = **39435**（差 19985，約一圈馬達），6041h 0140h（bit 12 已清）。**原點沒有保留**。不動馬達再斷電一次：又是 39435（操作員讀值）。上電位置可重現，但沒動過馬達，分不出是絕對值編碼器還是斷電時存下的位置；Homing 偏移（約 19985）斷電後消失。

### 步驟 40 Net IO 功能代碼實機（2026-11-17 17:13～17:21，PJI106 node 6，RAM 01-11 = 0、03-01 = 60 加 Configure）

讀值來自監視頁輪詢的 3046h（Data01 馬達狀態、Data02 報警狀態、Data04 目標轉速、Data05 實際轉速；candump 記錄）。每個代碼：RAM 09-07（X6）改代碼並 Configure，X0（S/S/FWD）讓馬達以 60 r/min 轉，轉動中加送 X6。

| 09-07 | 功能 | X6 ON 後 |
|---|---|---|
| 17 | STOP | Data01 2 → 0（Stop），轉速約 0.5 秒內到 0：停止 |
| 13 | EBRAKE | Data01 2 → 3（Breaking），轉速立刻 0，2 秒後 Data01 = 0：煞車停止 |
| 7 | EBRAKE／ALM-RST | 與 13 相同（ALM-RST 部分沒有警報可測） |
| 14 | SERVO-ON | 轉動中沒有變化；停止時單獨送 X6 沒做：作用未知 |
| 21 | EXT-ERROR | Data01 → 5（Fault），Data02 = 15（EXT Error），馬達停；全部取消後到 17:20:58 仍是 Fault。這段時間 candump 沒有 EMCY（Speed 模式）。 |

清警報（17:24～17:26）：RAM 09-04（X3）= 8（ALM-RST）加 Configure；17:24:26 X3 ON 時仍是 Fault（Data01 5、Data02 15）；**17:24:40 X3 OFF 後 0.4 秒 Data01 = 0、Data02 = 0：Net IO 的 ALM-RST 清得掉 EXT Error**，清除發生在取消 X3 的時候（是否要 OFF 的邊緣，或只是需要 ON 一段時間：UNKNOWN）。工具列 R 不用再試。這是實機第一次有警報可清。
SERVO-ON（14）補測：操作員又在轉動中送 X0＋X6，仍沒有變化；停止時單獨送 X6 沒做。作用仍 UNKNOWN（`docs/COMPANY_QUESTIONS.md` C-5）。
結束：RAM 01-11 = 5 加 Configure（Data01 = 6，Servo Off）。RAM 09-04 = 8、09-07 = 14 留到斷電。

### 1.8.0 發布版實機（2026-11-28 09:17～11:26，PJI106 node 6，韌體 OMS2MD1V101b 2026112010T2，can0 1 Mbps，空載，操作員執行；HMI da80467）

清單與逐步結果：`.audit/bench-2026-11-28.checklist.md`（未追蹤）；candump `bench_evidence/20261128-091740-candump.log`、`bench_evidence/20261128-095000-candump.log`；Windows 截圖與日誌 `bench_evidence/20261128-windows/`。

- 唯讀（Claude，`scripts/bench_readonly.py`）：23 段中 22 段 ok；`read_monitor_engineer` 依設計拒絕（此韌體沒有 3049h）。驅動器型號檔 OMS2MD1_V0101。
- **V0101 的 07-23：Max/Min（301Bh:17h／3025h:17h）讀出 0／0，但 EEP 寫 32 被接受（SDO 回覆 60，讀回 EEP 與 RAM 都是 32），寫回 0 也被接受。** V0100（2026-10-05）同樣的 0..0 會 abort `0x06090030`。V0101 對 07-24、07-25 的反應沒試：UNKNOWN。07-23 = 32 時 MIT 的位置範圍是否改成 3.2 rad：沒有在 MIT 下驗證（寫回 0 後才做 MIT），UNKNOWN。
- 47(a)、48(a)(b)：發布版連線用 `OMS2MD1_V0101_Note_CH.mdi2`；OD 用 OMS2MD1 V0100 EDS；全部重新讀取 35338 筆回覆、0 abort。
- 49(a)：一顆馬達時參數複製視窗可開，目標區「匯流排上沒有其他在線的馬達。」；等級 0「不複製」01～09 = 16、14、17、24、14、7、26、30、32（V0101 檔；Linux 與 Windows 相同）。
- 49(m)：等級 0 雙擊工程級 01-23 與保留列都跳「需要存取等級 3」框、沒有寫入；等級 3 寫 RAM 01-23 成功並讀回。存取等級 3064h:7Bh 寫 3 與 0 都被接受。保留列在等級 3 的寫入沒做。
- 參數檔「寫入驅動器」（等級 0）：確認框 1 列、工程級 69 與保留 86 不寫、先備份；candump 只有 EEP 03-05 的寫入，讀回原值。
- MIT：Enable → 180 s 連續送出（200 幀/s，最大間隔 13.5 ms）→ ■ 送 FD，FD 後沒有寫入；馬達走到目標並放鬆。MIT 中切語言、監看選 Dynamic、參數檔「比較」「寫入驅動器」都只在狀態列提示、不跳框、沒有寫入。
- 確認框開著時按 Esc：關掉確認框並觸發急停（FD），沒有寫入（Linux／GNOME）。
- 斷電重開時 HMI 顯示 Time Out，約 3 s 後自動恢復，不用重新連線。
- Windows 11（真實電腦）：免安裝 zip 與 Setup.exe 都能安裝並執行；Setup.exe 的 WinUSB 工作項目安裝後，gs_usb 通道 0 連上 node 6、MIT Enable／Disable、Esc 急停正常；中文選單與複製視窗的 ☑／☐ 正常。安裝精靈本身是英文介面（CI 的 Inno Setup 沒有 ChineseTraditional.isl）。客戶授權條款版的授權頁英文段顯示正常，中文段沒有截圖：UNKNOWN。換版疊裝（47(e)）沒做。
- Windows 11，發布版 47c1ffe 的 CI 安裝檔（13:06～13:12，操作員；證據只有 HMI 日誌 `bench_evidence/20261128-windows/final-windows-hmi-1306.log`，沒有截圖與 candump）：gs_usb 的三次自動搜尋（13:09:24、13:09:49、13:12:19）都找到 node 6（1 Mbit/s）並連線；UART（USB 轉 RS-485，COM3）在 13:10:46 的搜尋找到 RTU 115200 8N1、站號 255，之後 UART 連線兩次，各寫一次 EEP 01-11（1，再寫 5）並 Configure，都成功；13:12:19 的搜尋 CAN 與 UART 同時找到，改用 CAN 連線開 OD，用 OMS2MD1 V0100 EDS；這段時間 5 次急停都沒有 FD 錯誤；日誌沒有未處理的例外。操作員回報「使用起來都正常」。
  - 48(i) 沒有驗到：操作員看到 UART 連線時沒有 OD 分頁，但日誌顯示當時 OD 選項沒有打開（第一次 `od node=` 在 13:12:23，UART 之後），所以 UART 連線時停用選項的邏輯沒有被測到。要重做：先打開 檢視 → OD，再用 UART 連線。
  - 觀察：13:09:24、13:09:43、13:10:10 三次搜尋，UART 第 1 階段（站號 1、17、255，各鮑率）都沒有回應；前兩次 CAN 找到 node 6，13:10:10 那次沒有搜 CAN。11:25 與 13:10:46 的 UART 搜尋第一個組合（RTU 115200）就找到。三次沒有回應的原因 UNKNOWN（日誌看不出接線或驅動器狀態）。
  - 觀察：13:10:10 那次進到第 2 階段，先試的 RTU 各鮑率沒有回應（沒有回應的第 2 階段嘗試不寫日誌，13:10:14.958 到 13:10:41.485 之間 26.5 秒沒有紀錄），接著 ASCII 230400 回 `Write timeout`，之後第 2～4 階段其餘 299 個組合在 26 ms 內全部以「Cannot configure port … PermissionError(13, '存取被拒。')」失敗，等於沒有試，搜尋照常結束；5 秒後重新搜尋正常。寫入逾時後序列埠不能再設定的原因 UNKNOWN；搜尋沒有在這時停下或重新開埠，下一版要查。
  - 觀察：同一顆驅動器 UART 讀到硬體版本 `85`，CAN 讀到 `02`（日誌的 `node=6 online` 行）；UART 連線時日誌另有一行 `Modbus slave 255: COM code 86`。原因 UNKNOWN。
  - 結束時 node 6 的 EEP 01-11 = 5（13:11:44 寫入），沒有還原。
  - 日誌看不出來、沒有回報：授權頁中文段、安裝資料夾的兩個授權檔、未連線時的「？」、關於視窗、Dynamic 確認框。
- 一顆馬達做不到、仍未驗證：多目標複製、MIT 多軸、Net IO、Homing 等；說明書其餘「尚未經實機驗證」記號保留。

## 已知限制（1.0.0）

不修、等上機或下一版才處理的行為（來源：2026-10-05 全面審查的 🟢 與「已知限制」、各子專案 ledger 核對後仍開放的項目、1.0.0 最終審查）：

- quick stop 重送依賴 605Ah：若實機 605Ah 為 5～8，驅動器停在 quick_stop_active 並保持激磁，之後再收到 0x0F 會經 transition 16 重新 enable。605Ah 量到 5～8 時，halt／disable operation 的重送要改成 disable voltage。（PJI106 實機 605Ah = 2，不成立；其他型號未讀。）
- 同步型 RPDO：SDK 不檢查 RPDO transmission type，`Controller.send_sync` 也不檢查停機紀錄；同步型 RPDO 在下一個 SYNC 才生效，會晚於停機重送。（PJI106 預設 RPDO1～4 都是 FEh 非同步，預設設定下不成立。）
- Multi-Drive 停機計數：計數在送出停機幀之前增加，兩個停機同時執行時 `+1` 不是原子操作；依 §15，FREE／ISTOP／SVOFF／BRAKE 都不會激磁，實機行為 UNKNOWN。
- Net IO 視窗不支援 09-16 反向邏輯（遇到就拒送）；Y 輸出（301Eh）各位元功能手冊未列，HMI 不顯示。
- HMI 的 SDO 全部在同一條工作執行緒依序執行：離線的 node 每次重試要等滿 `sdo_timeout`（預設 1 s），這段期間其他視窗的更新會延後。
- HMI 不能自己重新啟動 CAN 介面（Linux 要 root）。2026-11-16 起：連線狀態改變時用 `ip -details link show` 讀介面狀態寫進日誌（`link` 行的 `can_state`），BUS-OFF 時狀態列顯示 `sudo ip link set canX down && sudo ip link set canX up`；ERROR-PASSIVE 只記錄（照 CAN 規格仍可通訊，會自己回到 ERROR-ACTIVE；實機沒有單獨確認，2026-10-07 那次是 down／up 後恢復）。只在模擬下測過（`ip` 的輸出格式照 iproute2，沒有在實機擷取）；每次狀態改變只讀一次，之後才進 BUS-OFF 不會顯示；Windows gs_usb 讀不到介面狀態。
- `PdoMapping.pack(values, signed=None)` 與沒傳 `signed` 的 `send_rpdo` 接受有號與無號範圍的聯集（i16 欄位可寫 40000，會以 -25536 送出）；只有 Multi-Drive 路徑傳入 `SIGNED` 做嚴格檢查（ledger C 核對，2026-10-07 仍開放）。
- 經 `send_rpdo` 送出的 CiA 402 欄位（60FFh、6071h、607Ah）沒有速度或力矩上限；上限只套用在 `set_velocity`、`set_torque`（README 已註明）。
- mock 的 PDO 對應固定是 MultiCMD（§16.1），不隨 01-11 改變；實機在上電時依 EEP 01-11 建立對應（01-11 = 5 時是 CiA 402 CAN 對應，Configure 不重建，2026-11-12）。所以 mock 上「RAM 01-11 = 2 + Configure 後 Multi-Drive 可用」在實機不成立，要寫 EEP 再重置。
- mock：dynamic 選頁（寫 09-17）立即生效，實機切換時機 UNKNOWN；沒有 TPDO event timer（與 bench 驅動器一致，TPDO 只在 SYNC 或 RPDO echo 時送出）。mock 在 NMT Stopped 下回應 MIT，與 2026-10-06 實機一致（SDO 不回的部分 mock 未模擬）。
- `bench_operator.py` 的 `_disabled_after`／`_cia_disabled_after`：停止指令本身丟例外時不會記錄 `state_after`／`status_after_disable`（JSON 仍寫出，例外文字在 `result`）。
- 1.0.0 最終審查（2026-10-07，三個 reviewer，mock）已修：SDO 分段上傳遇到空段無限迴圈、設定檔型別錯誤讓程式起不來、python-can 收到超過 8 byte 的 frame 會結束 RX、急停時正在執行中的 Net IO 寫入仍會送出、`send_rpdo` 的 `expect_mapping` 可繞過 Multi-Drive 檢查、MIT 頻率欄位未限制、急停丟掉排隊工作後參數／診斷頁與連線按鈕卡住、Disconnect 的 close 被急停丟掉、Dynamic 確認只問一次。未修（🟢）：`toggle_logger` 開檔失敗只記到 `report_callback_exception`（exe 看不到）；`test_language_switch_with_a_monitor_read_in_flight_keeps_the_worker_alive` 沒有真的讓舊回呼丟例外。
- 急停、中斷連線、`Controller.close()` 只送 FD，不會清 3014h（Net IO X）：FD 停不住 Net IO 的 FWD 運轉（實機 2026-11-16）。2026-11-16 起這三者在 FD 之後把這次連線寫過的 3014h 清成 0（09-16 ≠ 0 時不清並回報；不是這次連線寫的不清）。
- 2026-10-07 安全審查（兩個 reviewer，mock）已修：`send_rpdo` 可經 RPDO 寫參數物件（例：預設 RPDO3 把 RAM 03-01 寫成 65535，跳過 Max/Min、讀回與寫入封鎖）與送 M2 Multi-Drive（3052h）JG；參數檔「寫入驅動器」會把別台的 09-19 寫進來（重新上電後兩台同 ID）；其他主站送 reset communication 後的開機心跳清掉 01-11 未生效鎖定；SDO 逾時填 nan／inf 讓工作執行緒與中斷連線永遠卡住、bitrate 不在清單也接受。未修（🟢）：急停落在「Enable 工作已在執行」時，FD 可能早於 FC，馬達留在 motor mode 直到 Enable 的 wait_state 結束（≤ 0.3 s）或看門狗（0.1 s）送 FD；`theme.load_settings` 遇到極深巢狀的 settings.json 丟 RecursionError，程式起不來（刪掉該檔即可）。CAN 沒有身分驗證的固有限制：偽造的開機心跳（700h+node）仍會清掉 01-11 鎖定；`prepare()` 時偽造的 SDO 回覆可改讀到的 MIT 範圍（07-23～25）；Enable 後 0.3 s 內偽造的 0x10+id 回饋會成為保持位置。需上機確認：驅動器是否檢查 RPDO 寫入參數的範圍、RPDO 寫 07-23～25 是否立即改變 MIT 換算、OMS2 單軸驅動器是否處理 3052h／305Ch、FC 之後沒有 MIT 命令時是否出力、gs_usb 以清單外 bitrate 開啟時的行為。
- 2026-10-05 之前各子專案 ledger 的 25 條「minor (deferred)」已於 2026-10-07 逐條對程式核對：其餘 31 項（含子項）已修正，證據為程式位置（mock 驗證）。

## 1.0.0 驗收（2026-10-07）

三類結果分開記：

- **mock（從發布 zip 解壓，乾淨目錄，系統 Python 3.14，無安裝）**：zip 不含 tests、bench_evidence、CLAUDE.md、docs/superpowers；`dexmart.__version__` 為 1.0.0；`scripts/hmi_readonly_check.py --mock` 連線正常、參數 288 列、監視 32 列、診斷 28 列、三種語言切換、中斷連線（`bench_evidence/20261007-release-mock-readonly.json`）。全套測試 504 passed、1 skipped（mock），在 CPU 負載下連跑三次通過。Linux PyInstaller 煙霧測試：`--help` 可執行、8 個參數檔都有打包、mock 視窗可開啟（只證明打包設定，不是 Windows 驗證）。
- **實機（Linux SocketCAN，唯讀）**：can0、PJI106 node 6，1.0.0 程式的 `hmi_readonly_check.py`：連線正常、參數 288 列（01-11 EEP／RAM = 6）、監視與診斷有更新、三種語言切換、中斷連線；candump 16996 筆，只有 SDO 讀取（606／586 各 8497）與中斷時 1 筆 FD 及其回覆，介面全程 ERROR-ACTIVE（`20261007-release-can0-readonly.json`、`20261007-release-can0-candump.log`）。多顆（node 10～12）的唯讀檢查是同日上午用 1.0.0 之前的程式在 can1 做的（見上）；最終程式（`97f26b8`，含 2026-10-07 安全修正）的多顆實機重跑（2026-10-08，can0 1 Mbps，PJI106 node 10～12，唯讀）：掃描 10、11、12 都回應；HMI 連 `10-12` 三顆在線，總覽每顆 10 s 讀 6 次（約 1.7 s 一次），單軸視窗（11、12）10 s 更新 16 次，切換目前軸後參數頁跟著換、單軸視窗不變，中斷連線正常；candump 21872 筆只有 SDO 上傳請求（40／60／70）與回覆、中斷時每顆一筆 FD 及回覆，沒有 FC、MIT、SDO 寫入、NMT，介面全程 ERROR-ACTIVE（`bench_evidence/20261008-multi-final-readonly.json`、`20261008-multi-final-candump.log`）。
- **Windows exe（第二版：使用者在 Windows 以 gs_usb 連上並讀到馬達數值，2026-10-07，人工觀察）**：`DexmartHMI-py311.exe`、`-py312.exe`、`-py313.exe` 在本機用 Wine 10.0 與官方 Windows Python 3.11.9／3.12.10／3.13.16 安裝檔建出（`scripts/build_windows_exe_wine.sh`；pip `--require-hashes` 通過）。`file` 判定為 PE32+ GUI x86-64；在 Wine 下以 `--backend mock` 啟動後視窗維持開啟（25 s 內未結束）。第一版在使用者的 Windows 機器上：**介面完整顯示（中文與選單正常）**，但連線時 `No backend available`：pyusb 用 `ctypes.util.find_library` 從 PATH 找 `libusb-1.0.dll`，而 DLL 只在 bundle 的 `libusb/_platform/...` 子目錄（Wine Python 重現：PATH 沒有該目錄時 `usb.backend.libusb1.get_backend()` 為 None，加上就有 backend）。第二版把 DLL 放到 bundle 根目錄並由 `packaging/hmi_entry.py` 把 bundle 目錄加進 PATH；使用者在 Windows 以 gs_usb 通道 0 連線成功、監視頁讀得到馬達數值（人工觀察，唯讀；沒有截圖或封包紀錄，使用的 exe 版本與 node 未記錄）。Windows 上的寫入、MIT 控制、Net IO 送出、多軸總覽未測。第三版（同日安全修正後重建）：Wine 下三個 exe 以 `--backend mock` 啟動維持開啟、`--sdo-timeout nan` 以 exit 2 結束、`libusb-1.0.dll` 在 bundle 根目錄；**尚未在 Windows 重測**。第四版（2026-10-08，連線設定自動偵測通道）：Linux 實機 can0 偵測到 `can0 (UP)` 並掃到 node 10～12（只有 SDO 讀取）；Wine 下三個 exe 以 mock 啟動維持開啟，gs_usb 偵測在 Wine 看不到 USB 時回報原因而不當掉；Windows 重測（2026-10-08，`DexmartHMI-py313.exe`，使用者人工觀察，無截圖或封包紀錄）：連線設定偵測到 gs_usb 通道，連線後讀值正常；掃到的 node、py311／py312 版、寫入／MIT／Net IO／多軸總覽未記錄或未測。第五版（2026-10-08，加入 dm_serial；PyPI 已移除 py-utlx 2.5.5，改鎖 2.5.3）只建 py313：Wine 下 mock 啟動維持開啟、`--sdo-timeout nan` exit 2、`--backend dm_serial` 視窗維持開啟，exe 內有 pyserial 與 `dexmart.transport.dm_serial`；**尚未在 Windows 上跑過**。SHA256 在 `dist/windows/SHA256SUMS.txt`。多顆同時運轉、多軸急停：不測（連桿相連）。
- **Windows（使用者口述，2026-11-05）**：曾在 Windows 上安裝測試，唯一遇到的問題是 gs_usb 轉接器沒有先用 Zadig 綁 WinUSB；綁好後可用。exe 版本、日期與 node 未記錄。轉接器為 InnoMaker USB2CAN（`1d50:606f`，韌體 V3.4.3，bcdUSB 2.00：沒有 MS OS 2.0 描述元，Windows 不會自動綁 WinUSB；MS OS 1.0 字串 0xEE 未讀，UNKNOWN）。

## 已知文件疑點

- MIT v7 §2.4 範例 2 的 Data 行，與文件自己算出的 uint 不符。SDK 以 uint 打包結果為準。
- CANopen v8 §4.5 範例的 segmented upload 回覆少一個 `00`。實機 capture 證實 size 位於 byte 4～7（`robot_dog/docs/evidence/2026-09-29_preflight_id6.jsonl`）。
- CANopen v8 §4.4 的 abort 範例中，mux 與請求不符。實機（OMS2MD1V100b）的 abort 都帶回請求 mux，所以這是文件錯誤；SDK 比對 mux，不符時當成協定錯誤。
- OMS2 與 OMJ1 的參數檔早於 MIT 韌體：01-29～31、05-30、07-23～25 標「保留」，01-11 Max 為 5，與實機不符。
- 09-19 Node ID：參數檔 Max 為 32，MIT v7 的 motor_id 可到 0x6F。
- 09-17 頁數：mdi2 Max 為 3，ddi2 有 11 頁。
- EMCY byte 6、7 在 OMS 系列是否為 M1、M2 Alarm Code：§6 只以 DEV 系列說明（UNKNOWN）。
- PDO Inhibit time 的單位：§5.1 為 0.1 ms，§14.2.1 為 0.1 µs。
- 模式 2 下 MIT 的 FD **不能**停止 Multi-Drive 的運轉（2026-10-06 實機）；模式 0、1 未測。SDK 的 `close()` 會另外送 Multi-Drive FREE。
- PDO mapping 項的位元數：§5.4 寫只支援 8 或 16 bits，§16 寫支援 8、16、32 bits。OMSX 是否接受 32-bit 項目待實機確認。
- 在 NMT Operational 下修改 PDO mapping 是否允許（§16 只說 EtherCAT 要在 Pre-OP 下修改）。
- 6071h（Target torque）型別：§17.9 寫 u16，§17.10 寫 i16，SDK 採 i16。
- 60CCh（Torque limitation status）型別：§17.10.7 寫 Unsigned8，PJI106（OMS2MD1V100b）回 2 byte（`583#4BCC6000…`，2026-11-12）。SDK 採 u16。
- 2026-11-11 DRIVERLIST：OMS2 V0101、OMJ1 V0101、OM21 V0101、RMS1 V0101 的 01-11 說明列出「6 = MIT_Mode」，Max 卻是 5。HMI 照舊檔做法開放 6（使用者 2026-11-11），超出驅動器自己範圍時由驅動器 abort。這些韌體都沒有實機連過。
- 2026-11-11 DRIVERLIST：I01SMD1 V0100～V0103 的 09-09 預設值是 Excel 錯誤 `#REF!`，四個版本不打包。
- 2026-11-26 EDS（`src/dexmart/data/eds/`，公司提供的 13 個檔，內容未改）：60E3h（Supported Homing Methods）在 OMS2MD1 V0100 的 EDS 是單一數值（ObjectType 7、UNSIGNED32），CANopen v8 §17.6.6.2 與實機（PJI106、PJI78）都是有子索引的陣列。OD 分頁照 EDS 顯示成一列，讀到的是 sub 0（個數）。EDS 列出的其他物件驅動器是否全部實作、回覆長度是否都符合 EDS 的資料型別：UNKNOWN，見步驟 48。
- 2026-11-26 EDS：`[FileInfo]` 的 `FileName` 與實際檔名的日期不同（例如檔名 `OMS2MD1_V0100_20260506_…`，內容寫 `…_20251125_…`）。程式只看檔名。
- 2026-11-11 DRIVERLIST：部分 _EN 檔的 Default／Max／Min 與 _CH 檔不同：E02VDU1 V0405／V0406、I04VDU1 V0503（例如 01-11 Max：CH 5、EN 2）、J06VDU1 V0204（05-07 預設值）。HMI 的數字一律取自 _CH 檔，_EN 只提供文字。
