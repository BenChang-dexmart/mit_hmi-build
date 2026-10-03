# 子專案 E：CiA 402 設計 spec

日期：2026-10-02　狀態：使用者授權自主推進
上層：子專案 C（PDO）

## 1. 目標

在控制模式 01-11 = 5（CIA402_CAN）下，提供 CiA 402 的功能：
- 狀態機、運作模式、目標值與實際值。
- Homing。
- Factor group。
- PP、PV、PT 以 SDO 控制；CSP、CSV、CST 以 RPDO 加 SYNC 控制。

## 2. 依據（CANopen v8 §17、§16.3）

| 事實 | 章節 |
|---|---|
| 狀態機：Not ready、Switch on disabled、Ready to switch on、Switched on、Operation enabled、Quick stop active、Fault reaction active、Fault；狀態字編碼表 | §17.1.1、§17.1.4.2 |
| 控制字命令：Shutdown `0110b`、Switch on `0111b`、Enable operation `1111b`、Disable voltage（bit1 = 0）、Quick stop（bit2 = 0，bit1 = 1）、Disable operation `0111b`、Fault reset（bit7 上升沿） | §17.1.4.1 |
| 狀態字 bit9 remote = 1 表示目前受 CiA402 控制（01-11 = 4 或 5） | §17.1.4.2 |
| 模式：1 PP、3 PV、4 PT、6 HM、8 CSP、9 CSV、10 CST（6060h i8、6061h i8） | §17.1.3 |
| PP 控制字：bit4 New set-point（0→1）、bit5 Change set immediately、bit6 abs/rel、bit8 Halt、bit9 Change on set-point；狀態字：bit10 Target reached、bit12 Set-point acknowledge、bit13 Following error | §17.3.6、§17.3.7 |
| HM：控制字 bit4 啟動；狀態字 bit13、12、10 組合表示進行中、完成、錯誤 | §17.6.3、§17.6.4 |
| PV、PT、CSV、CST：控制字 bit8 Halt；狀態字 bit10、12、13 依模式而定 | §17.7～§17.10 |
| 物件型別：607Ah、6064h、606Ch、60FFh、60F4h 為 i32；6071h、6077h、6078h 為 i16（§17.10 表；§17.9 表寫 u16，兩處衝突，採 i16）；6081h、6083h、6084h、6085h、6099h、609Ah 為 u32；6098h 為 i8；6072h、60E0h、60E1h 為 u16；Factor 608Fh、6091h、6092h、6096h、6097h 為 u32 陣列 | §17 各表 |
| CiA402 CAN 預設 mapping（09-26 = 0）：RPDO1 = 6040h、6060h、607Ah；RPDO2 = 60FFh、6081h；RPDO3 = 6083h、6084h；TPDO1 = 6041h、6061h、6064h；TPDO2 = 606Ch、60FDh；TPDO3 = 60CBh、6077h | §16.3 |

## 3. 範圍

1. 純函式 `cia402.py`：狀態字解碼、控制字常數、模式表、物件型別表（決定 SDO 大小與正負號）。
2. `Cia402` 物件（`motor.cia402()` 取得）：
   - `prepare()`：通過 verified-firmware 檢查，並確認 RAM 01-11 = 5。
   - 讀取：`state()`（讀 6041h 並解碼）、`statusword()`、`mode_display()`、`position()`、`velocity()`、`torque()`、`following_error()`、`read_object(index, sub)`。
   - 狀態機：
     - `shutdown()`、`switch_on()`、`disable_voltage()`、`quick_stop()`、`disable_operation()`、`fault_reset()`，前五個不會讓馬達出力，所以不需要 `confirm`。
     - `enable_operation(confirm=True)`：依狀態機逐步轉換，每一步讀狀態字確認，逾時拋 `StaleStateError`。
   - 模式與目標值，都要 `confirm=True`：
     - `set_mode(mode)`
     - PP：`move_to(pos, relative=False, immediate=True, timeout)`。依 New set-point 握手：寫 607Ah → bit4 上升沿 → 等 bit12 → 清 bit4。
     - PV：`set_velocity(v)`
     - PT：`set_torque(t)`
     - HM：`start_homing(method=None)`
     - 剖面參數：`set_profile(velocity, acceleration, deceleration)`
   - 同步模式：`cyclic_send(values)`，經已讀到的 RPDO mapping 送出（使用 C 的 `send_rpdo`），搭配 `Controller.send_sync()`。
   - Factor group：`read_factors()`；`write_factor(index, sub, value, confirm=True)`。
3. 關閉時的清理：曾 enable 的 CiA402 物件，在 `Controller.close()` 時以 SDO 寫控制字 `0x0000`（Disable voltage）。這是 best-effort，送不出去時只記錄。

## 4. 安全規則

- 會讓馬達出力或運轉的操作都要 `confirm=True` 並先 `prepare()`，實機上只由操作員執行。
- 不提供自動 Fault reset 或自動重新 enable。
- 狀態轉換逾時就停止，不重試。

## 5. 驗證

- **Mock**：模擬 6040h、6041h 狀態機（依 §17.1 的轉換表）、6060h、6061h、PP 握手、HM 完成旗標，以及 6064h、606Ch 跟隨目標值。這只驗證流程，不是物理模擬。
- **純函式**：狀態字編碼表的 8 個狀態都要測到。
- **實機**（操作員）：
  1. 01-11 設成 5。
  2. 依序執行 shutdown → switch on → enable → PV ±小速度 → disable。
  3. PP 小位移。
  4. HM 依 60E3h 列出的方法。

## 6. UNKNOWN

- 6071h 的型別：§17.9 表寫 u16，§17.10 表寫 i16。
- Factor group 的預設值，以及它與 MIT 參數（01-29、01-30）的關係。
- CSP、CSV、CST 需要的 SYNC 週期（60C2h）實際限制。
- CiA402 CAN 模式下，RPDO 的 Halt 與 bit4 握手是否與 SDO 寫入行為一致。
