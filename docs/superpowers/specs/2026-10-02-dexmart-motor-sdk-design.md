# Dexmart Motor SDK 設計 spec

日期：2026-10-02　狀態：待使用者審閱

## 1. 目標與範圍

重寫一套 Python motor library（套件名 `dexmart`），只服務 Dexmart 自家馬達，取代 Codex 寫的 `omx_mit`。重點是**擴充彈性**：新增型號、協定、傳輸時不改核心。架構概念對齊 motorbridge（分層、統一單位、可替換傳輸），但**不做多廠牌外掛**。

- 型號：PJI57（CAN 版）、PJI78、PJI106。
- 依據文件：`tech file/` 內 `DEXMART CANopen 說明-v8-20260115.pdf`、`OMX MIT Mode-v7-20260611.pdf`、三份 PJI 規格書、`UART&CAN(WINDOWS)/A_HMI_V0301/DRIVERLIST`。解析版在 `tech file/parsed/*.md`。
- 第一版功能：MIT 控制（enable、disable、set_zero、send_mit、回饋）與 SDO 參數讀寫（身分、RAM、EEP）。
- 不做：GUI、PDO、NMT、CiA 402、多廠牌。後三項之後以新 Protocol 加入。
- 本機無 CAN 介面：第一版只能做 mock 與 vcan 驗證，不能宣稱實機驗證。

## 2. 分層

```
應用程式 → Controller → Motor → Protocol（MIT、SDO） → Transport（SocketCAN、Mock）
```

- **Transport**：`send(frame)`、`recv(timeout)`、`close()`。唯一持有 bus 與 RX thread，依 CAN ID 分派回覆。其他層不得自行 `recv()`。
- **Protocol**：只做封包編解碼與一次交易（SDO 讀寫、MIT 幀、回饋解碼）。不管型號。
- **Motor**：綁定 node id 與型號，提供工程單位 API；套用安全規則。
- **Controller**：持有一個 Transport，管理多顆 Motor，`close()` 時對曾使能者送 disable。
- 擴充點只有三個：型號資料檔、Protocol、Transport。

## 3. 公開 API

```python
from dexmart import Controller

with Controller.socketcan("can0") as bus:      # 測試用 Controller.mock()
    m = bus.add_motor(6, model="PJI106")
    m.identity                                  # SDO 讀 1008／1009／100A
    m.read_param("07-23")                       # 工程值
    m.prepare()                                 # 讀 RAM 控制模式與 P/V/T 範圍
    m.enable()
    m.send_mit(pos=0.0, vel=0.0, kp=0.0, kd=0.0, tau=0.0)
    m.state                                     # pos、vel、tau、溫度 raw、錯誤碼、age
    m.disable()
```

- 單位：rad、rad/s、Nm。換算由型號資料與馬達 RAM 範圍決定。
- 一次呼叫送一個封包，**不背景重送**。週期迴圈由使用者負責。
- `state` 帶 `age`；超過期限標 `stale`，stale 只代表主機沒有新資料，不代表馬達已停。
- 離開 `with` 時對曾嘗試 enable 的馬達逐顆送 disable（含結果不確定者）。

## 4. 安全規則（已與使用者確認）

| 動作 | 規則 |
|---|---|
| SDO 讀、聽回饋、disable | 直接允許 |
| enable、`send_mit` | 必須先 `prepare()`；RAM 控制模式須為 MIT（值待依 MIT v7 §6 核對） |
| 寫 RAM | 只限白名單；寫後讀回核對 |
| 寫 EEPROM、set_zero | 必須明確傳 `confirm=True` |
| SDO 寫入逾時 | 標「結果未知」，停止該 node 後續寫入；不自動重送，需重新連線並讀回 |
| `send_mit` 的 `tau` | 超過型號峰值轉矩直接拒絕；仍須在編碼範圍內 |
| 輸入 | 拒絕 NaN、Inf、超出編碼範圍 |

- Disable 不是硬體急停，也不是失能 ACK；文件與 API docstring 須明寫。
- 型號為 `UNKNOWN`（含 PJI57 CAN 版精確型號未取得前）：只允許讀取，禁止寫入與控制。
- 群組 10～12 無 CAN 映射，不推算位址。`0x300A` 是維修命令，SDK 不得寫入。

## 5. MIT 編碼

- P/V/T 範圍**不寫死在型號檔**：由驅動器參數 `07-23／07-24／07-25` 決定，raw 為 0 時分別等於 12.5 rad、65.0 rad/s、18.0 Nm（單位 0.1）。`prepare()` 時讀取。Kp 0～500、Kd 0～5（MIT v7 §2.1 預設，須再核對是否可變）。
- 位元排列與 float→uint 公式依 MIT v7 §2.2、2.3；回饋解碼與錯誤碼依 §3、§3.2。
- 改了範圍參數後，舊編碼器失效，須重新 `prepare()`。

## 6. 型號資料檔

JSON，隨套件發佈。每個型號含：

| 類別 | 欄位 | 來源 |
|---|---|---|
| 規格書 | 額定電壓、額定與峰值轉矩、額定與峰值電流、減速比、轉速 | 三份 PJI PDF；缺項標 `UNKNOWN` |
| 身分 | 預期型號字串、已核對的韌體版本 | SDO 讀取；PJI57 CAN 版為 `UNKNOWN` |
| 參數表 | 編號、名稱、單位、RAM／EEP 位址、讀寫權限 | CANopen v8、DRIVERLIST |
| 安全 | 可寫白名單、`tau` 上限（取峰值轉矩） | 使用者確認 |

資料與程式分離：新增型號只加資料。韌體相容用**精確版本**比對，不用前綴。

**第一版範圍（使用者 2026-10-02 確認）**：參數表為全型號共用的 `params.json`，只收 MIT v7 §6 與 §1.4 的 10 個參數；其餘參數以 `read_raw` 讀 raw 值。DRIVERLIST 完整名稱表之後再加。可寫白名單 = 01-11、05-30（只限 bit0）、07-23～25；03-05 Duty 因文件沒寫允許範圍而唯讀。

## 7. 錯誤模型

獨立例外類別：逾時、SDO abort（帶 abort code）、馬達錯誤碼、傳輸故障（RX 失效）、設定／型號錯誤、被取消。傳輸故障後禁止新的控制與 SDO，但仍嘗試 best-effort disable。

## 8. 驗證計畫（三級分開報告）

1. **Mock**：軟體模擬驅動器，與真實傳輸同一介面；故障注入（abort、逾時、讀回不符、RX 失效）。所有單元測試使用。
2. **vcan**：獨立 user／network namespace，不碰實體 CAN。受限主機若禁止 `unshare`，記為「未執行」，不可算通過。
3. **實機**：產出驗收清單，由使用者在有馬達的機器執行；結果回填前一律標「未驗證」。

另以文件範例封包作測試向量（MIT v7 三個範例、CANopen v8 SDO 範例）。報告只說「mock／vcan 通過」，不說「已驗證馬達」。

## 9. 舊程式處理

使用者決定：**實作開始時直接刪除舊 `omx_mit`，不備份，且不參考舊碼**。`mit_sdk/` 為 git 未追蹤，刪除後無法還原。

- 刪除：`src/`、`tests/`、`scripts/`、`profiles/`、`artifacts/`、`dist/`、`.pytest_cache`、`.ruff_cache`、舊 `docs/*.md`、`README.md`、`CAN_HMI_PLAN.md`、`MANIFEST.in`、`install.sh`、`start.sh`。
- 保留：`tech file/`、`techfile/`、`docs/superpowers/`（本 spec）、`.venv/`（依需要重建）。
- 重寫：`pyproject.toml`、`CLAUDE.md`（現有內容描述舊架構，需更新）。
- 實作前須再向使用者確認一次刪除清單。

## 10. 未決事項

- PJI57 CAN 版的精確型號與韌體：`UNKNOWN`，待使用者提供。
- MIT 指令幀的 CAN ID 規則、RAM 控制模式值：實作前逐項對照 PDF 核對，不憑記憶。
- Kp／Kd 範圍是否由參數改變：待核對。
- 套件結構與相依（python-can 版本、Python 版本）：交由實作計畫決定。
