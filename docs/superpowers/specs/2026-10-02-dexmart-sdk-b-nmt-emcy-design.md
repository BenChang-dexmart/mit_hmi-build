# 子專案 B：NMT、EMCY、心跳設計 spec

日期：2026-10-02　狀態：使用者已授權自主推進（2026-10-02「把能做的都做到，星期一實機驗收」），由 advisor 審閱後執行
上層：`2026-10-02-dexmart-motor-sdk-design.md`、`2026-10-02-dexmart-sdk-a-params-monitor-design.md`

## 1. 目標

讓 SDK 能接收驅動器的 EMCY（錯誤）與心跳／上線報文，讀取錯誤暫存器與錯誤歷史，並送出 NMT 狀態切換命令。這是子專案 C（PDO）的前置：PDO 只在 NMT Operational 狀態下運作。

## 2. 依據（CANopen v8）

| 事實 | 章節 |
|---|---|
| EMCY ID = `0x80 + node`；byte 0～1 = Error Code（LE），byte 2 = Error Register，byte 3～5 保留，byte 6 = M1 Alarm Code，byte 7 = M2 Alarm Code。一個錯誤事件只送一次；全部解除時送全 0 | §6 |
| EMCY Error Code 表（0000h～FF00h）、Error Register 位元意義（bit0～7） | §6 |
| NMT 命令 ID = `0x000`，2 bytes：`[cmd, node]`；cmd 01h Start、02h Stop、80h Pre-operational、81h Reset node、82h Reset communication；node 0 = 全部 | §7.4 |
| 心跳／上線 ID = `0x700 + node`，1 byte 狀態：00h 上線（Boot-up）、04h Stopped、05h Operational、7Fh Pre-operational | §7.2、§7.3 |
| 各狀態可用的服務：Pre-operational 除 PDO 外都可用；Stopped 只剩 NMT 與心跳 | §7.1 |
| 1001h Error register（u8，唯讀）；1003h:00 錯誤筆數（u8，寫 0 清除）；1003h:01～10h 錯誤歷史（u32，`alarm << 16 \| error_code`，01h 為最新）；1017h Producer heartbeat time（u16 ms，開機時取自參數 09-29，預設 0 = 不送） | §14.1 OMSX OD |

ID 衝突檢查：MIT 指令 `0x01～0x6F`、MIT 回饋 `0x11～0x7F`、EMCY `0x81～0xEF`、SDO `0x581～`／`0x601～`、心跳 `0x701～`，彼此不重疊。

## 3. 範圍

1. **EMCY 接收**：每顆馬達保留最近 64 筆 `EmcyEvent`（error_code、error_register、m1_alarm、m2_alarm、raw、received_at），並提供 `last_emcy` 與 `wait_emcy(timeout)`。只接收，不影響控制。
2. **心跳接收**：記錄最近狀態 `NmtState` 與時間，提供 `nmt_state`、`heartbeat_age`。上線報文（00h）記成 `BOOT_UP`。
3. **SDO 讀取**：`read_error_register()`、`read_error_history()`（依 1003h:00 筆數讀取）、`read_heartbeat_time()`。
4. **SDO 寫入**：
   - `clear_error_history(confirm=True)`：寫 1003h:00 = 0，需要 u8 下載。
   - `set_heartbeat_time(ms, confirm=True)`：寫 1017h。
   - 這兩項都要通過 verified-firmware 檢查。
5. **NMT 命令**（Controller 層）：
   - 方法：`nmt_start(node)`、`nmt_stop(node)`、`nmt_pre_operational(node)`、`nmt_reset_node(node)`、`nmt_reset_communication(node)`。
   - 一律需要 `confirm=True`。node = 0 代表廣播。
   - Reset node 會讓驅動器重開機，馬達失去出力。
6. **SDO 協定擴充**：`SdoClient.write_u8`（`2F`）、`write_u32`（`23`）、`read_u32`。子專案 C 也會用到。

**不做**：Node guarding、SYNC 產生器。SYNC 留給子專案 C。

## 4. 安全規則

- **NMT 與寫入**：
  - 所有 NMT 命令都要 `confirm=True`。
  - `close()` 開始後，NMT 命令與其他控制封包一樣被拒絕（`Session.send`）。
  - 實機上的 NMT 命令、1003h 清除、1017h 寫入，都只由操作員執行。
- **NMT 不屬於「已 enable」的追蹤範圍**：NMT Start 本身不會讓馬達出力，但會讓已設定的 RPDO 生效。這一點在子專案 C 處理。
- **EMCY 與心跳只做記錄**：SDK 不因此自動送 disable 或任何封包。是否反應由呼叫端決定，與「不在背景重送」的原則一致。

## 5. 驗證

- **Mock**：
  - MockDrive 加入 1001h、1003h、1017h 物件。
  - MockDrive 處理 NMT 命令：切換狀態；Reset node 等同斷電重開，並送出上線報文。
  - 測試可以注入 EMCY 與心跳封包。
  - EMCY 解碼測試向量取自 §6 的格式表。
- **實機**：
  - A 部分（Claude 可執行，只聽不送）：candump 監聽 EMCY 與心跳，讀 1001h、1003h、1017h。
  - B 部分（操作員）：NMT 命令、1017h 設定、清除錯誤歷史。

## 6. UNKNOWN

- OMS 系列的 EMCY byte 6、7 是否與 DEV 系列相同，都是 M1、M2 的 Alarm Code。
- MIT 模式下 NMT 狀態是否影響 MIT 封包的處理，例如 Stopped 狀態下 MIT 是否仍有效。
- 上電後驅動器是否送出上線報文。
