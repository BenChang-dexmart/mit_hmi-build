# 子專案 C：PDO 設計 spec

日期：2026-10-02　狀態：使用者授權自主推進（範圍：TPDO＋RPDO）
上層：子專案 A、B spec。後續 D（Multi-Drive）與 E（CiA 402）會用 C 收送指令與回饋。

## 1. 目標

提供一套通用的 PDO 引擎，功能如下：
- 讀取 PDO 的通訊參數與 mapping。
- 依文件程序修改 mapping 與 TPDO 傳輸型態。
- 依 mapping 打包 RPDO、解包 TPDO。
- 送出 SYNC。

## 2. 依據（CANopen v8）

| 事實 | 章節 |
|---|---|
| PDO 只在 NMT Operational 狀態下運作 | §7.1 |
| 通訊參數：RPDO 1400h～、TPDO 1800h～；sub 01h COB-ID（u32）、02h 傳輸型態（u8）、03h Inhibit（u16，0.1 ms）、05h Event timer（u16，ms）、06h SYNC start（u8） | §5.1 |
| OMSX 的 1400h～1403h、1800h～1803h：sub 00h（=06h）、01h（COB-ID）、04h 唯讀；02h（u8）、03h（u16）、05h（u16）、06h（u8）可寫。PDF 擷取後表格錯位，但 RPDO 與 TPDO 的 sub 結構看起來相同。TPDO 傳輸型態上電值取自參數 09-27（0 → FEh） | §14.2.1 |
| 傳輸型態：00h 非循環同步、01h～F0h 循環同步、FEh 收到對應 RPDO 後送出 TPDO、FFh 依 Event timer 送出；FCh、FDh 不支援 | §5.1、§5.2 |
| Mapping：RPDO 1600h～、TPDO 1A00h～；sub 00h 項數（最多 8），sub 01h～08h 為 `index<<16 \| sub<<8 \| bits`，只支援 8、16、32 bits | §5.4、§16 |
| 修改 mapping 的程序：先把 sub 00h 寫 0，再寫各項，最後寫 sub 00h = 項數 | §16 |
| 預設 COB-ID：TPDO1～4 = 180h／280h／380h／480h + node；RPDO1～4 = 200h／300h／400h／500h + node | §3 |
| 預設 mapping 由控制模式與參數 09-26 決定：模式 0、1、2 用 MultiCMD；模式 4 用 CiA402 ECat；模式 5 用 CiA402 CAN。模式 6（MIT）不在表中 | §16 |

## 3. 範圍

1. `pdo.py`（純函式）：
   - `MapEntry`：與 u32 互轉。
   - `PdoMapping`：計算長度（上限 8 bytes），`pack(values)`、`unpack(data, signed)`。
   - 預設 COB-ID 的計算。
2. `Motor` 的讀取：
   - `read_pdo(kind, n) -> PdoConfig`：讀不到的 sub 記為 None，不中斷。
   - `read_all_pdo()`：讀 RPDO1～4 與 TPDO1～4。
   - 讀取類都屬唯讀，星期一可以加進唯讀檢查。
3. `Motor` 的寫入，都要 `confirm=True`，並通過 `_check_writable`，實機上只由操作員執行：
   - `set_pdo_mapping(kind, n, entries)`：依 §16 程序寫入。
   - `set_tpdo_timing(n, transmission_type, inhibit=None, event_time=None)`。
4. TPDO 接收：
   - Motor 訂閱四個 TPDO 的 COB-ID，依已知的 mapping 解包。mapping 的來源是本 session 讀到或寫入的值。
   - 3046h 的正負號依 ddi2 判斷，其餘一律無號。
   - mapping 未知時只保留原始 bytes。
   - API：`tpdo(n)`、`wait_tpdo(n, timeout, after_seq)`。
5. RPDO 送出：
   - `send_rpdo(n, values, *, confirm=True)`：依已知的 mapping 打包，經 `Session.send` 送出。
   - 送出前要通過 verified-firmware 檢查，並設定 `enable_attempted`，因為 RPDO 可能帶有運轉指令。
6. SYNC：`Controller.send_sync(*, confirm=True)`，ID 080h，資料為 0 bytes。

**不做**：修改 COB-ID（OMSX 為唯讀）、MPDO、PDO 逾時監控（RPDO timeout）。

## 4. 安全規則

- **RPDO 與 SYNC 會讓馬達動作**：RPDO 可能帶 Multi-Drive 或 CiA402 運轉指令，SYNC 會讓同步 RPDO 生效。所以兩者都要 `confirm=True`，`close()` 開始後一律拒絕，實機上只由操作員執行。
- **mapping 未知時不送 RPDO**：mapping 必須是本 session 讀到或寫入的。不信任呼叫端自己帶入的 mapping，以免錯位打包。
- **修改 mapping 失敗時**：與其他寫入一樣，SDO abort 以外的失敗都封鎖後續寫入；sub 00h 可能停在 0，回報時要說明。

## 5. 驗證

- **Mock**：
  - 加入 1400h～1403h、1600h～1603h、1800h～1803h、1A00h～1A03h，預設值照 §16.1 的 MultiCMD mapping（09-26 = 0）。
  - 強制修改程序：sub 00h 不為 0 時，寫 mapping 項會被拒絕。
  - NMT Operational 時，收到 RPDO 就寫入對應物件；若該 TPDO 的傳輸型態為 FEh，就回 TPDO。這也是子專案 D 用來模擬 echo 的方式。
- **實機**：
  - A 部分：`read_all_pdo()`。
  - B 部分（操作員）：在模式 0 或 2 下，用 NMT start 搭配 Multi-Drive NULL 指令觀察 TPDO1 echo，詳見子專案 D。

## 6. UNKNOWN

- MIT 模式（01-11 = 6）下的 PDO 預設 mapping 與行為。
- Inhibit time 的單位：§5.1 寫 0.1 ms，§14.2.1 寫 0.1 µs，兩處衝突。SDK 只傳 raw 值，不換算。
- 在 NMT Operational 之下修改 mapping 是否允許。文件只說 EtherCAT 要在 Pre-OP 下修改。
