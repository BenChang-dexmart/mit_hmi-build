# 子專案 D：Multi-Drive 設計 spec

日期：2026-10-02　狀態：使用者授權自主推進
上層：子專案 C（PDO）

## 1. 目標

提供 CANopen v8 §15 的 Multi-Drive 與 Multi-Drive Lite 指令，依 §16 的預設 mapping 經 RPDO 一次送出，並透過 TPDO 接收回應（echo）。

## 2. 依據

| 事實 | 章節 |
|---|---|
| Multi-Drive 指令碼（Echo）：ISTOP 0、FREE 5、SVON 6、SVOFF 7、ALM-RST 8、BRAKE 9、JG 10、IMR 11、CS 14、CMR 15、CMA 16、NET-IO 20、SO 30（僅 OMS1）、NULL 99；NoEcho = Echo + 100 | §15.1 |
| 資料：DATA1、DATA2 為 signed16。位置類指令（IMR、CS、CMR、CMA、SO）的 32-bit 值拆成「上位」DATA1、「下位」DATA2；JG 的轉速放在 DATA2（r/min）；NET-IO 的位元放在 DATA2 | §15.1 |
| Lite 指令碼：ISTOP 0、JG 1（DATA：轉速 r/min 或 Duty 0.1%）、FREE 5、SVON 6、SVOFF 7、ALM-RST 8、BRAKE 9、NET-IO 14h、NULL 63h；只有一個 signed16 DATA | §15.2 |
| 作動條件不滿足時，驅動器會回例外應答（Multi-Drive：FC 67h；Lite：FC 43h）。這是 Modbus 用語，CAN 上的呈現方式未定義 | §15 |
| 物件：3051h:01 CMD、02 Data1、03 Data2；305Bh:01 CMD、02 Data，都只能寫入 | §14.4 |
| 09-26 = 0 時：RPDO1 = 3051h:01（8 bit）、3051h:02（16）、3051h:03（16），RPDO4 = 305Bh:01（8）、305Bh:02（16）。09-26 = 1 時：RPDO1 = 305Bh:01、305Bh:02。TPDO1 = 3046h:01（狀態）、02（Alarm）、05（轉速）、16h（編碼器 index）、17h（編碼器位置） | §16.1 |
| MultiCMD mapping 適用於控制模式 0（Speed）、1（Duty）、2（Position） | §16 |
| TPDO 傳輸型態 FEh：收到 RPDOn 後送出 TPDOn | §5.2.3 |

## 3. 範圍

1. 純函式 `multidrive.py`：指令碼表、`encode(cmd, data1, data2)`、`split32(value) -> (hi, lo)`，以及 Lite 的對應函式。
2. `MultiDrive` 物件（`motor.multidrive()` 取得）：
   - `prepare()`：
     - 通過 verified-firmware 檢查，並確認 RAM 01-11 ∈ {0, 1, 2}。
     - 讀 RPDO1～4 與 TPDO1，找出 Multi-Drive 與 Lite 實際對應的 RPDO。對應方式必須與 §16.1 的兩種 mapping 之一完全相同，否則拋 `SafetyError`。
   - 不會讓馬達運轉的指令，不需要 `confirm`：`null()`、`svoff()`、`free()`、`istop()`、`brake()`、`alarm_reset()`。
   - 會讓馬達運轉或改變位置基準的指令，需要 `confirm=True`：`svon()`、`jog(rpm)`、`move_absolute(pos)`、`move_relative(dist)`、`interrupt_move(dist)`、`set_position(pos)`、`set_origin(pos)`、`net_io(bits)`。
   - 每個方法都有 `echo=True` 參數，`echo=False` 時改用 NoEcho 碼。
   - `wait_echo(timeout)`：等待 TPDO1，回傳狀態、Alarm、轉速、編碼器值。
3. Lite：`motor.multidrive_lite()`，同樣的分級規則，只有一個 DATA。
4. 關閉時的清理：
   - 曾送過運轉類指令的 Multi-Drive 或 Lite 物件，在 `Controller.close()` 時經 `send_best_effort` 送一次 FREE（馬達不激磁）。
   - FREE 的作動條件是 Multi-Drive「位置控制模式」、Lite「皆可執行」，所以以 FREE 作為最保守的清理。

## 4. 安全規則

- 運轉類指令都要 `confirm=True` 與 `prepare()`，實機上只由操作員執行。
- 需要 NMT Operational 才能送 PDO。SDK 不自動送 NMT Start；`prepare()` 會提示呼叫端自行處理。
- 沒有收到 echo 時不重送，與第一版的原則相同。

## 5. 驗證

- **Mock**：覆寫 `on_rpdo`，模擬 Multi-Drive 的狀態（SVON 後狀態為 Running、JG 後轉速等於目標、FREE 後為 Free 等）。這只用來驗證打包與流程，不是物理模擬。
- **純函式**：用 §15 的指令碼表驗證編碼，32-bit 拆分測試 -1 與 0x12345678。
- **實機**（全部由操作員執行）：
  1. 01-11 設成 0 或 2。
  2. NMT start。
  3. 依序送 NULL → SVON → JG ±60 r/min → ISTOP → FREE，記錄每一筆 echo。

## 6. UNKNOWN

- 例外應答在 CAN 上如何呈現：可能是 TPDO 中的 Alarm 欄位，也可能是 EMCY 或沒有回應。
- 經 SDO 分三次寫 3051h 時，驅動器何時執行指令。因此 SDK 只用 RPDO 送出。
- MIT 模式（01-11 = 6）下 Multi-Drive 是否可用。依 §16 判斷應不可用。
