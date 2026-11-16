# CiA 402 控制視窗（Dexmart HMI）

狀態：2026-11-11 操作員在本視窗對 PJI106（node 3，OMS2，can0 1 Mbps，空載）逐一跑過七種模式：PP、PV、CSV、Homing（method 37）、CSP 通過；標準 PT（6060h = 4）、CST（10）送出力矩後馬達不轉（6071h 寫入被接受，6074h 一直是 0）。2026-11-12 實機量到 Basic Joint Control（6060h = −1，Kp = Ks = 0）會出力，PT 與 CST 面板改用它送 6071h；2026-11-12 14:10 實機通過，拿掉自動歸零後 14:49 再通過（步驟 30：50‰、空載；負方向、大於 100‰、帶負載未測）。逐項紀錄在 `docs/ACCEPTANCE.md`「1.5.0 HMI 實機驗收」。其他型號、帶負載、其他 Homing method 未測。mock 測試：`tests/test_hmi.py` 中 `cia402` 開頭的測試。

## 位置

工具 → CiA 402 控制，或右側工具列「402」，開啟獨立視窗（與 MIT 控制相同），對應目前軸。程式：`src/dexmart_hmi/pages.py` 的 `Cia402Window`、`Cia402Page`、`CIA402_MODES`；SDK：`src/dexmart/cia402.py`（`Motor.cia402()`）。1.2.x 以前是主視窗的第四個分頁。

版面：上方是 Prepare／Enable／Fault reset 與停止按鈕（Halt、Quick stop、Disable Voltage、緊急停止）；左側是模式清單；中間是所選模式的操作；右側固定顯示驅動器狀態。

模式（`CIA402_MODES`）：PP、PV、PT、Homing、CSP、CSV、CST，全部開放（使用者 2026-11-11，需求 #5）。每個模式的面板下方只有一行用法，實機紀錄與注意事項在標題列的「說明」按鈕裡（使用者 2026-11-12：視窗上說明太多）：按下開 `NoteWindow`，一次一個、可縮放，分「實機紀錄」「注意事項」兩段條列，只列該模式用得到的注意事項，文字隨視窗寬度換行（使用者 2026-11-12：原本的訊息框太擠、拉動不會變）；「限制」區只顯示該模式會用到的欄位，欄位旁寫可填範圍；標題旁標「已實機驗收（PJI106）」（綠）或「尚未在本視窗實機驗收」（黃；目前七種都已驗收）。驅動器可能仍激磁時不能切換模式。

| 模式 | Enable 前的設定 | 面板 | 實機狀況 |
|---|---|---|---|
| PP（1） | `set_profile(vmax, acc, acc)` | Move（絕對位置，中心 ± N） | 通過（+20000 inc，目標到達） |
| PV（3） | `set_profile(acceleration=acc, deceleration=acc)` | 目標速度 60FFh：送出（確認，一直維持到歸零或停止）、歸零（不確認） | 通過（2000 inc/s） |
| PT（以 −1 送出） | 讀 `torque_limit(BASIC_JOINT)`（峰值力矩／額定力矩），沒有就拒絕 Enable；`enable_operation` 要求 RAM 07-21／07-22 = 0，並把 6071h、60B2h、60FFh 寫 0、607Ah 寫成 6064h | 目標力矩 6071h（額定力矩的 0.1%）：送出後由視窗以 1000‰/s 斜坡加上去，維持到歸零或停止 | 通過（50‰：node 3 穩在約 90000 inc/s；node 6 正負方向都約 25000 inc/s，2026-11-16）。標準 PT（4）：20～500‰ 不出力 |
| Homing（6） | `set_homing_speeds(vmax, vmax // 4)` | method（預設 37）、開始 Homing；method 要在驅動器的 60E3h 清單內（Enable 時讀取），確認框依 method 寫出動作 | method 37 通過；33／34 以 bench 腳本通過（2026-11-16：33 負方向、34 正方向），本視窗以 vmax 1000 送 33／34 也通過（34 用了 73 秒）；1～30 要開關，未測 |
| CSP（8） | 無（`enable_operation` 把 607Ah 設成 6064h） | Move（斜坡）：每 10 ms 一步 607Ah＋SYNC，一步 vmax × 10 ms | 通過（20000 inc，2.6 s） |
| CSV（9） | 無 | 同 PV（寫一次 60FFh，不送 SYNC） | 通過（不送 SYNC 也會跟） |
| CST（以 −1 送出） | 同 PT | 同 PT，但目標力矩直接寫入，不加斜坡 | 通過（50‰，中途歸零與 Halt）。標準 CST（10）：不出力 |

速度上限 vmax 用於 PP／PV／CSV／CSP 與 Homing 速度（SDK `set_velocity_limit`）；PT／CST 不用 vmax，改用「力矩模式速度上限」。力矩上限（‰，預設 100、最大 1000）在 Enable 時取 min(輸入值, SDK 的峰值力矩上限)。

PT／CST 的力矩由視窗自己的背景執行緒看守（`Cia402Page._torque_guard`，力矩送出後一直跑到歸零或停止）：Basic Joint Control 在 Kp = Ks = 0 時驅動器沒有阻尼（空載 150 約 1.1×10⁶ inc/s²），所以每約 5 ms 讀 6064h 算速度，順著力矩方向的速度到上限的一半開始把 6071h 按比例減小，到上限時為 0（送出的力矩永遠在 0 與目標之間）；速度超過上限 1.5 倍時寫 0 並送 Quick stop。運轉中送新的目標力矩，看守執行緒直接跟新目標（PT 以 1000‰/s 斜坡過去）。按「歸零」、任何停止（含別的視窗的停止）、中斷連線，或下一次 Enable，執行緒就結束並寫 6071h = 0（`Cia402.zero_torque()`，停止後仍可寫）；那一次寫 0 失敗時送 Disable Voltage（Halt 在 −1 不煞車，6071h 可能還留著力矩）。停止之後不能再送力矩，要先 Disable Voltage 再 Enable。每 0.2 s 記一筆到 CSV（事件 `torque_run`）。輪詢照常在 worker 上跑，狀態欄的力矩讀數持續更新。**限速只在 HMI 執行時有效**：HMI 當掉或 CAN 斷線時，驅動器保持最後一筆 6071h；驅動器的 CAN 逾時（05-23）在 CiA 402 下的行為 UNKNOWN。驅動器的 Ks（07-22）不使用：300 與 1000 在實機上振盪。

CSP 的單步上限也在 SDK（`Cia402.set_position`：一步不超過 vmax × min(距上一步時間, 10 ms)），vmax 小於 100 inc/s 時 CSP 不能移動。CSP 斜坡期間按任何停止，SDK 拒絕下一步，斜坡中斷。

PV／CSV／PT／CST 的目標沒有自動歸零（使用者 2026-11-12：2026-11-11 的 3 秒歸零只是測試用），會一直維持到按「歸零」或停止。PV／CSV 的目標或歸零寫入失敗（SDO 逾時等）而且沒有停止生效時，本視窗送 Quick stop（停止字不受寫入封鎖限制），再顯示錯誤。

## 按鈕

| 按鈕 | 行為 | 確認 |
|---|---|---|
| Prepare | `prepare()`。RAM 01-11 不是 5 時顯示錯誤，不送出任何東西。 | 否 |
| Enable | `set_velocity_limit(vmax)`（PT／CST 除外）、`set_mode(所選模式)`、該模式的設定（見上表）、`enable_operation()`。成功後把目前位置記為安全窗口中心。 | 是 |
| Move | 絕對目標 `move_to(target, relative=False)`。目標必須在中心 ± N 之內，否則不送出，訊息寫出可填的範圍。 | 是 |
| Halt／Quick stop／Disable Voltage | 停止。不經 Worker 佇列，在背景執行緒送出（與 App 的緊急停止相同）。排隊中的 Enable／Move 會因停止而不執行。 | 否 |
| Fault reset | 送 `0x00` 再 `0x80`，不會激磁，所以不確認。 | 否 |

相對移動不允許（60F2h 參考 UNKNOWN），一律用絕對目標。

## 輸入範圍

超出範圍或不是整數就拒絕（顯示訊息），不會自動截斷。

目標位置一律是**絕對**值：輸入 `+45000` 會被當成絕對位置 45000，不是中心 + 45000（不允許相對移動）。目標輸入框旁邊顯示目標相對安全窗口中心的偏移；沒有中心時顯示「—」。Move 確認視窗也顯示同一個偏移。

| 欄位 | 範圍 | 預設 | 套用時機 |
|---|---|---|---|
| 安全窗口 N（inc） | 1～50000 | 500 | Move 時檢查 |
| vmax（inc/s） | 1～10000 | 1000 | Enable 時套用 |
| 加減速（inc/s²） | 1～1000000 | 200000 | PP／PV Enable 時套用（2000 在 PJI106、PJI78 上讓 606Bh 停在 0，2026-11-11） |
| 力矩上限（‰，額定力矩的 0.1%） | 1～1000 | 100 | PT／CST Enable 時套用 |
| 力矩模式速度上限（inc/s） | 1～300000 | 100000 | PT／CST Enable 時套用 |

安全窗口中心在每次 Enable 開始時清除，按 Disable Voltage 時也清除；只有 Enable 成功時才記錄實際位置。Enable 失敗，或 Enable 在最後一次停止檢查之前被停止，中心就是空的，Move 會被拒絕，直到下一次 Enable 成功。Halt 與 Quick stop 不清除中心。App 的緊急停止不經過本頁按鈕，中心不會在那時清除，但下一次 Enable 開始時會清除。

## 顯示與輪詢

- 狀態名稱（`decode_state`，SDK 原文）、Statusword（6041h）、Mode display（6061h）、位置（6064h）、目標到達（6041h bit 10）、最後 EMCY（SDK 已記錄的 EMCY，不送 SDO）。
- 約每 0.2 秒以 SDO 讀取一次，只在視窗開啟、已連線時。關閉視窗或斷線後不再讀取（計時器仍在跑，但不送讀取）。
- **估算角度（UNVERIFIED）**：「估算輸出角度」列與目標輸入框旁邊顯示的是相對安全窗口中心的偏移，格式「相對中心 +X inc ≈ Y°（估算，未驗證）」，X = 位置 − 中心（或目標 − 中心），Y = X × 360 ÷ (20000 × 9)。沒有中心（尚未 Enable，或 Disable Voltage 之後）顯示「—」。絕對位置（6064h）仍在「位置」列顯示；絕對角度不再顯示，因為零點未知。20000 來自 608Fh = 20000/1 的讀值（PJI106，2026-10-15）；它是馬達圈還是輸出圈 UNKNOWN；減速比 9 來自 MIT 的 01-29／01-30。在驗證前，角度只能當作粗略參考。

## CSV 紀錄（給值班者 `tail -f`）

- 路徑：`$XDG_STATE_HOME/dexmart/hmi_cia402.csv`，未設定時為 `~/.local/state/dexmart/hmi_cia402.csv`（程式：`pages.cia402_log_path()`，每次呼叫時讀環境變數）。目錄不存在時會建立。檔案超過 5 MB（`pages.CIA402_LOG_MAX`）時改名為 `hmi_cia402.csv.1`（只留一個舊檔），再開新檔。幫助 → 匯出診斷包會把兩個檔都放進 zip。
- 第一行是欄位：`time,node,event,state,statusword,mode,position,target_reached,center,detail`。`time` 是本機時間（ISO，毫秒）；`statusword` 形如 `0737h`；`target_reached` 是 6041h bit 10（1／0）；沒有安全窗口中心時 `center` 留空。
- `event=poll`：每次成功的輪詢一列（視窗開啟、已連線時約每 0.2 秒），使用畫面上已讀到的值，不另外送 SDO。`event=poll_error`：輪詢失敗，`detail` 為 `error: 型別: 訊息`。
- 按鈕（`prepare`／`enable`／`move`／`halt`／`quick_stop`／`disable_voltage`／`fault_reset`）：開始一列，`detail` 為 `start` 加參數（例如 `start vmax=1000 acc=2000`、`start target=12845 N=500`）；結果一列，`detail` 為 `ok` 或 `error: 型別: 訊息`。按鈕列的驅動器欄位（`state` 到 `target_reached`）留空。停止按鈕的兩列在停止送出之後寫入，`time` 是按下的時間。
- 不記錄：被前置檢查拒絕、沒有送出的按鈕（例如超出窗口、尚未 Enable），以及沒有確認的 Move；被緊急停止丟掉、從未開始執行的排隊工作（不會有任何列）；App 的緊急停止（不經過本頁按鈕）。
- 寫入失敗（例如路徑的上層是一般檔案）：第一次寫入失敗時在 stderr 印一行 `hmi_cia402.csv: not written (...)`，之後的失敗靜默略過；頁面與停止都不受影響。
- 驗證狀態：只有 mock 測試（路徑指向 tmp_path）。實機上的紀錄內容與寫入行為未驗證。


## 停止、切換軸與語言

- 驅動器可能仍被激磁時（SDK 的 `enabled` 旗標，只有 Disable Voltage 確認後才清除），或有 Enable／Move 排隊或執行中：**切換軸與切換語言會被拒絕**，與 MIT 控制相同。
- 關閉視窗：驅動器可能仍激磁時先送 Disable Voltage（與 MIT 關窗送 FD 相同），再隱藏並停止讀取。最小化不會停止。
- 斷線與關閉程式：App 先做緊急停止（FD 與 SDK 註冊的 SDO 停止）；SDK 的 `close()` 再送 Disable Voltage。
- Halt 後驅動器仍是 operation enabled，SDK 拒絕移動；要先按 Disable Voltage，才能再 Enable。
- `halt()` 與 `quick_stop()` 會把 SDK 的 `enabled` 旗標設為 True，即使驅動器原本閒置。在閒置驅動器上按了其中任一個後，切換軸、切換語言與 Enable 都會被拒絕，直到按 Disable Voltage 為止（這是預期行為，不是頁面故障）。
- 停止失敗時跳出錯誤視窗（不是狀態列的提示，因為下一次輪詢會把提示覆蓋掉）。

## 未驗證／UNKNOWN

- 估算輸出角度（見上）。
- 60F2h 參考（為何相對移動不允許）。
- 實機上此頁的按鈕：未驗證（只有上面的 SDK 腳本跑過實機）。PV、PT、Homing、CSP、CSV、CST 面板（2026-11-11）只在 mock 測過。
- 6071h 的換算基準：Basic Joint Control 是額定力矩的 0.1%（PJI106 實測一點：150 ≈ 1.46 Nm）；標準 PT／CST 不出力，基準 UNKNOWN。
- Basic Joint Control 的 Kp／Ks 可用範圍：UNKNOWN（Ks = 300、1000 振盪）。
- CSP 不送 SYNC 時驅動器是否跟 607Ah：UNKNOWN（本視窗照實機腳本每步送 SYNC；SYNC 是廣播，會讓其他節點的同步 PDO 也回應）。
- EMCY 顯示：沒有自動測試，只在程式碼中讀取 `Motor.last_emcy`。
- CSV 紀錄在實機上的內容與寫入行為：未驗證（只有 mock 測試）。
- **殘留風險（SDK 行為，未修改）**：Enable 的最後一次停止檢查之後、SDK 清除停止紀錄（`enable_operation` 開頭）之前送出的停止，會被這次 Enable 蓋過。Enable 期間只要有停止，就會嘗試送出撤回（Disable Voltage），包括 `position()` 或 Enable 拋錯的情況，所以驅動器只在 Enable 期間可能是激磁的，撤回後才關掉（時間約等於一次 Enable 步驟的 SDO 往返；撤回若沒有回覆，只是未確認，`enabled` 保持 True）。
