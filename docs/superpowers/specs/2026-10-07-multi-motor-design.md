# 多馬達（同一條 CAN 匯流排）設計

日期：2026-10-07。狀態：設計已與使用者逐段確認，待審 spec。

## 目的與範圍

- 給兩種用途：程式端用 SDK 做多軸同時 MIT 控制；人工用 HMI 在同一條匯流排上逐顆設定與監看。
- 只處理 Dexmart 驅動器，接在同一個 CAN 介面，bitrate 相同。
- 不做：MIT 多軸同步（MIT 沒有 SYNC）、Multi-Drive 多軸命令（A_HMI 多軸功能原本就排除）、HMI 的多軸同時 MIT 控制、看門狗或 error 的連動停機。

## 使用者決定（2026-10-07）

| 項目 | 決定 |
|---|---|
| 用途 | SDK 與 HMI 都要 |
| HMI 呈現 | 目前軸下拉切換＋唯讀總覽 |
| 總覽位置 | 獨立視窗，不鎖在主視窗；另可對任一顆開單軸監視視窗，可同時開多個 |
| 看門狗／error | 只停那一顆，連動由呼叫端決定；人按的急停一律全部停 |
| 改 Node ID | 不另做工具，用參數頁寫 09-19 |
| 參數說明 | 01-11 說明補「6 = MIT_Mode」；09-19 說明補「MIT 只能用 1～15」 |

## 已知事實與限制

- MIT 合法 motor_id：0x01～0x0F、0x21～0x2F、0x41～0x4F、0x61～0x6F（`mit.VALID_MOTOR_IDS`，MIT v7 §1.4／§5）。回覆 ID 為 `0x10 + motor_id`。
- 參數檔 09-19 Max 為 32（`docs/ACCEPTANCE.md` 已知文件疑點）。兩者交集為 **1～15**。驅動器是否接受大於 32：UNKNOWN。
- 出廠 Node ID 是否都是 6：UNKNOWN（只看過一顆 PJI106）。
- `Session` 的 SDO 全匯流排共用 `_sdo_lock`：一次只有一個 SDO 交換。離線的 node 每次 SDO 都要等滿 `sdo_timeout`（預設 1 s），期間其他 node 的 SDO 都在等。MIT 不經這把鎖。
- `Motor.send_mit` 持 `_op_lock`；同一顆在做 SDO 寫入、`prepare()`、`read_pdo()` 時會等。
- 單顆實測 Python 迴圈約 850 Hz 到頂（送一幀等一幀）。
- 頻寬（理論估算，未量測）：一幀 8 byte 約 125 bit，1 Mbps 下約 0.13 ms；MIT 每顆每週期一送一回。12 顆 × 200 Hz 約 60%，12 顆 × 500 Hz 超過 100%。
- `Controller` 已支援多個 `add_motor`；`close()` 已逐顆送 FD 與停止指令。實機從未同時接過兩顆。

## SDK

### 1. ID 檢查

`Controller.add_motor(node, ...)`：
- node 重複：拒絕（現有行為）。
- node 不在 `mit.VALID_MOTOR_IDS`：照樣加入，SDO 功能可用；`prepare()`、`enable()`、`send_mit()`、`set_zero()` 丟 `ConfigError`，訊息說明 MIT 可用 ID。

### 2. 批次 MIT

```python
sent = bus.send_mit_many({6: (pos, vel, kp, kd, tau), 7: (...)})   # {node: bool}
states = bus.wait_states(0.01, after={6: seq6, 7: seq7})          # {node: MotorState | None}
```

- 每顆仍走 `Motor.send_mit` 的全部檢查（prepare、tau 上限、`FF×7` 前綴、看門狗餵狗只在送出時）。
- 依 dict 順序逐顆送，不在送之間等回覆。
- 某顆被拒絕（例外）或其 `_op_lock` 正被佔用：該顆回傳 `False`，其他顆照送；不讓一顆拖慢整批。為此 `Motor.send_mit` 加內部參數 `blocking`（預設 `True`，行為不變）；`send_mit_many` 用 `blocking=False`。例外內容放在 `bus.last_mit_errors`（`{node: Exception}`），供呼叫端檢查。
- `wait_states` 等到每顆都有 `seq > after[node]` 的回饋或逾時；逾時的那顆回 `None`。
- 頻寬警告：`send_mit_many` 依最近 1 秒的實際呼叫次數 × 顆數 × 2 幀 × 125 bit 估算，超過 50% 時 `log.warning` 一次（不拒絕）。125 bit 是理論值。

### 3. `bus.disable_all()`

- 對每顆送 FD（`Motor.disable()`，不加鎖），不論是否 enable 過（驅動器停用時也回 FD，2026-10-05 實機）。
- 再逐顆執行已註冊的 frame-only 停止，最後 SDO 停止（與 `close()` 相同順序），但不關 Controller、不呼叫 `stop_control()`。
- 回傳 `{node: [Exception, ...]}`；任何一顆失敗不影響其他顆。

### 4. 連動停機

不做。README 寫明：看門狗與 error 只影響該顆；需要連動時，呼叫端在 `state.error_code != 0` 或某顆 `watchdog_tripped` 時呼叫 `bus.disable_all()`，附範例。

### 5. 參數說明補註

在 `catalog.py` 合併說明處補上（不改 `data/driverlist/` 原始檔）：
- 01-11：說明結尾加「；6 = MIT_Mode（MIT v7 §6）」。
- 09-19：說明結尾加「；MIT 只能用 1～15（MIT 合法 ID 與參數檔 Max 32 的交集）」。

## HMI

### 1. 連線設定

- 「Node ID」改為「Node IDs」，接受 `6`、`1-4,6`；只允許 1～127，重複自動去除。
- 「掃描 1～15」按鈕：另開暫時 Controller（`sdo_timeout=0.1`），逐顆讀 1000h，有回應的填入，結束後關閉該 Controller。全部無回應約 1.5 s。gs_usb 不能同時開兩次，所以掃描只在未連線時可用。
- 連線：逐顆 `add_motor` 並讀 identity。無回應的標「離線」並保留在清單；至少一顆在線才算連線成功，否則照舊報錯。
- mock：依清單為每個 node 建一個 `MockDrive`。
- 設定檔記住 node 清單與上次的目前軸。

### 2. 目前軸

- 工具列下拉選單，顯示 `Node 6  PJI106`（離線的顯示「離線」且不可選）。
- 切換：所有頁面先 `on_disconnected()` 再 `on_connected(新馬達)`；左下角連線資訊跟著換。
- MIT 視窗執行中不能切換（同語言切換的限制）。
- 參數頁、監視頁、診斷頁、MIT 視窗、Net IO 視窗都只針對目前軸。

### 3a. 多軸總覽視窗

- 獨立 Toplevel，可拖到另一個螢幕；入口：「檢視 → 多軸總覽」與工具列按鈕。
- 每顆一列：Node、型號／韌體、在線／離線、Data01 馬達狀態、Data02 報警、Data08 電壓、最後一筆 EMCY、心跳狀態與距今時間。
- 更新：每 0.5 s 只讀一顆（輪流），總 SDO 量不隨顆數增加。離線的 node 每 10 s 重試一次，回應就恢復在線。
- 雙擊某列：開那一顆的單軸監視視窗。
- 只讀，沒有任何寫入或控制按鈕。

### 3b. 單軸監視視窗

- 每顆可開一個，可同時開多個；綁定開啟時的那一顆，不跟目前軸連動。標題 `Node 6 監視`。
- 內容沿用監視頁的 Monitor（User）與歷史紀錄、雙擊開圖表、數據紀錄器。
- 不含 Dynamic（會寫 RAM 09-17）；Dynamic 只在主視窗的監視頁。
- 同一顆重複開：把既有視窗帶到最前。
- 該顆離線或連線中斷：視窗顯示「離線」並停止更新；中斷連線時全部關閉。

### 4. SDO 排程

- 所有 SDO 仍在同一條 worker 依序執行。
- 每個視窗每秒排一次讀取；上一次未完成就跳過這次（沿用監視頁現有做法），避免排隊累積。
- README 寫明：更新間隔約為「開啟的視窗數 × 單次讀取時間」，實際數字要上機量。

### 5. 急停

- 工具列 ■、Esc、MIT 視窗的急停按鈕都改為：Tk 執行緒上對每顆送 FD（`disable_all()` 的 FD 部分），再在背景執行緒跑其餘停止指令。
- FD 送出失敗時跳窗提示切斷電源（現有行為），列出失敗的 node。

## 測試

全部 mock（`Controller.mock(*drives)`），必要時以 `drive.inject` 讓某顆不回應：
- SDK：非法 ID 的 `add_motor` 可讀不可控；`send_mit_many` 一顆被拒或鎖住時其他顆照送；`wait_states` 逾時回 `None`；`disable_all` 對每顆送 FD 且單顆失敗不影響其他；頻寬警告只記一次；01-11／09-19 說明含補註。
- HMI（`tests/test_hmi.py`）：Node IDs 解析；3 顆其中 1 顆離線時連線成功並標離線；切換目前軸後各頁顯示新 node；MIT 執行中禁止切換；總覽輪流讀取與離線重試；單軸視窗不跟目前軸連動、重複開只帶到最前；急停對每顆送 FD。

## 實機驗證（待辦，需兩顆以上）

- 兩顆不同 Node ID 同時連線、總覽、單軸視窗、急停全部 FD。
- `send_mit_many` 在 2 顆 × 200 Hz 的掉幀與延遲。
- 一顆斷電時其他顆的監控延遲。
- 匯流排實際負載與本設計的估算比較。

以上目前只有一顆 PJI106，無法在本機實機驗證；加入 `docs/ACCEPTANCE.md` 待查。
