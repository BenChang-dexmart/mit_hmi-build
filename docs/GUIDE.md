# Dexmart HMI 與 dexmart SDK 使用手冊

> 專案首頁與快速開始見 [README](../README.md)。本文是完整的使用說明與實機量測紀錄。

Dexmart 關節模組（PJI106、PJI78、PJI57 CAN 版）的控制軟體，公司內部使用：

- **dexmart SDK**：純 Python（只用標準函式庫），OMX MIT 控制與 CANopen（SDO 參數、PDO、NMT、EMCY、Multi-Drive、CiA 402），多顆馬達共用一條匯流排。
- **Dexmart HMI**：tkinter 視窗程式，功能對照 A_HMI（參數、監視、診斷、參數檔），另加 MIT 控制、CiA 402 控制、Net IO、多軸總覽。

驗證狀態：PJI106（韌體 `OMS2MD1V100b 2026070210T11`）的控制在實機驗證過。**PJI78（`01-OMS1C-N010RE`，韌體 `OMS1MD1V101b`）依 2026-10-19 規則可寫入與控制（Enable 會讓馬達出力）**：操作員實機跑過 RAM／EEP 參數寫入、單顆 MIT enable／位置步階／disable、CiA 402 homing（method 37）與 PP 移動／halt／quick stop（2026-10-19，無負載）；Multi-Drive、Net IO、有負載、多顆同時未驗證。PJI57 的 device name 未知：有 `.mdi2`＋`.ddi2` 時可控制，型號要在連線設定選 PJI57（未實機驗證）。Windows exe 只確認過 gs_usb 連線與讀取（2026-10-07，人工觀察）。各項目的實機／mock／未驗證狀態見 [CHANGELOG.md](../CHANGELOG.md) 與 [docs/ACCEPTANCE.md](ACCEPTANCE.md)。

## 安裝與啟動

需要 Python 3.11 以上。SDK 不需安裝任何套件；從 zip 解壓後把 `src/` 放進 `PYTHONPATH` 即可（啟動腳本已處理）。

| 平台 | 啟動 HMI | 轉接器 |
|---|---|---|
| Linux | `scripts/hmi_linux.sh`（可加 `--channel can1 --nodes 10-12`） | SocketCAN，介面要先 `sudo ip link set can0 type can bitrate 1000000 && sudo ip link set can0 up` |
| SOULDE／DingLAB USB2CAN（Linux／Windows） | 介面選 `soulde_serial`，通道選 `/dev/ttyACM0@2` 或 `COM3@2`（`@1`／`@2` 是板上的 CAN 埠，`@1+2` 是兩個埠一起用）；命令列 `--backend soulde_serial --channel /dev/ttyACM0@2` | 列舉名稱 `SOULDE Studio USB2CAN`（VID `1483`）的板子（USB 序列埠，不必刷 gs_usb）。Linux 上裝 `scripts/99-dexmart-soulde.rules`（安裝指令在檔案開頭）後，任何本機使用者都能開，不必加入 `dialout`。固定 1 Mbps；一塊板只能被一個程式開啟，`@1+2` 時兩條匯流排的 node ID 不能重複。Linux 實機驗證過讀取、單顆 MIT 使能／位置移動／放鬆，以及兩個埠各一顆同時 MIT 位置移動（PJI106，2026-10-12）；參數寫入、Multi-Drive、CiA 402、NMT、Windows 未驗證（見 `docs/ACCEPTANCE.md`）。HMI 連線（`Controller.soulde_serial`，預設 `auto_preop=True`）開啟時不送任何 NMT；某通道收到 TPDO 時，對 node 0 在該通道送一次 NMT Pre-operational（每通道每秒最多一次），因為 TPDO 流量會讓轉接器丟掉 SDO 回覆（2026-10-15 實機：未送時 1.3–2.2% 遺失，手動送後 4291 次讀取 0 次遺失）；HMI 掃描與 `hmi_readonly_check.py` 用 `auto_preop=False`，不送。要用 PDO 控制時呼叫 `nmt_start`（需 `confirm=True`，之後不再自動送）。Pre-operational 下 CiA 402 經 SDO 的實機紀錄只有一次（操作員執行，桌上 node 6，無負載，PP 目標 +200 inc，實走 191 inc，5 s 內 target reached 未設位，轉動看不出來，原始輸出未存檔）：見 `../robot_dog/docs/evidence/2026-10-15_soulde_cia402_pdo_loss.md`「桌上 node 6」一節。自動送出的程式路徑目前只有離線測試；其餘限制見「NMT、EMCY、心跳」一節。 |
| Windows（有 Python） | `scripts\hmi_windows.bat`，第一次先 `py -m pip install --require-hashes -r requirements-windows.txt` | gs_usb（InnoMaker／candleLight），經 python-can；要用 Zadig 把裝置綁成 WinUSB 驅動 |
| Windows／Linux（不裝 Python） | `app/DexmartHMI-<版本>-Windows.exe`、`app/DexmartHMI-<版本>-Linux`（可雙擊）（`bash scripts/build_app.sh` 建置；`app/README.txt` 是給使用者的說明，`app/driverlist/` 放參數檔） | Windows exe **未在 Windows 上跑過**（Wine 建置）；用 `app/SHA256SUMS.txt` 核對 |
| 任何平台 | `python -m dexmart_hmi --backend mock` | 模擬，不需硬體 |

SDK 的用法從下面「快速開始」開始；HMI 操作見「視窗程式」。

## 快速開始（模擬，不需硬體）

```python
from dexmart import Controller, ModelSpec

model = ModelSpec(name="SIM", peak_torque_nm=10.0, verified_firmware=("OMS2MD1V100b 2026070210T11",))
with Controller.mock() as bus:
    m = bus.add_motor(6, model)
    print(m.identity)
    m.prepare()
    m.enable()
    seq = m.wait_state(1.0).seq
    m.send_mit(pos=0.5, vel=0.0, kp=10.0, kd=1.0, tau=0.0)
    print(m.wait_state(1.0, after_seq=seq))
```

## 接真實 CAN

介面要先由操作員設定好，SDK 不會更改 bitrate：

```bash
sudo ip link set can0 type can bitrate 1000000
sudo ip link set can0 up
```

```python
with Controller.socketcan("can0") as bus:
    m = bus.add_motor(6, "PJI106")
    print(m.identity, m.read_param("07-23", "ram"))
```

### MIT 控制（PJI106 實機，2026-10-06）

```python
import time

with Controller.socketcan("can0") as bus:
    m = bus.add_motor(6, "PJI106")        # 01-11 = 6（出廠 EEP）
    m.prepare()                            # 範圍固定 12.5 rad / 65 rad/s / 18 Nm
    m.enable()
    state = m.wait_state(0.3)
    p0 = state.pos
    for _ in range(300):                   # 200 Hz，每圈都要送，否則 0.1 s 後看門狗送 FD
        m.send_mit(pos=p0 + 0.5, vel=0.0, kp=20.0, kd=1.0, tau=0.0)
        state = m.wait_state(0.01, after_seq=state.seq)   # 這一幀的回覆
        time.sleep(0.004)
    m.disable()
```

實機量到的行為（`docs/ACCEPTANCE.md` 第五、六輪）：

- 位置（kp 20、kd 1、0.5 rad 步階）：1.5 s 內誤差 ≤ 0.012 rad，超越量 ≤ 0.019 rad。速度（kp 0、kd 1）與力矩前饋（tau ±1 Nm）方向正確；只用 kd 追速度時，摩擦會留下約 20% 的穩態誤差。
- MIT 的 pos／vel 是輸出軸側；監控 Data05 與 Multi-Drive JG 的 rpm 是馬達側，比值約 9。
- 每送一幀都會回一幀，延遲中位數約 1 ms（最大 2.5 ms）；200／500 Hz 無掉幀。Python 迴圈約 850 Hz 就到頂。
- 回饋 tau 有約 +0.3 Nm 的量測偏移（停用時也有）。
- MIT 在 NMT pre-op 與 Stopped 下都可用；Stopped 下 SDO 不回，`prepare()` 要在 operational 或 pre-op 下做。
- FD 停不了 Multi-Drive 下令的運轉，只有 MIT 模式下的 FD 是停機手段。
- **位置範圍 ±12.5 rad（輸出軸約 ±2 圈）是硬限制**：碰到時驅動器停住並回報 error 6，之後連反向命令、FD + FC 都解不開，只能 NMT reset node（位置會重新計算）。應用程式要自己留餘量。
- **速度上限約 1.75 rad/s（輸出軸約 17 rpm）**：目標再高也不會更快；原因 UNKNOWN。位置斜坡要低於這個速度，否則追蹤誤差會變大。
- 只送 FC 不會套用上一筆 MIT 命令。`set_zero` 在 disable 時就生效，而且 NMT reset 後仍保留（等於永久寫入）。

### 看門狗（預設開啟）

`enable()` 之後，超過 0.1 秒沒有呼叫 `send_mit`，SDK 會自動送 FD（Exit Motor Mode）；送失敗會重試到送出為止。之後 `send_mit` 會被拒絕，直到再呼叫 `enable()`，或 `disable()` 成功送出 FD（`disable()` 送失敗時看門狗保持 arm）。`send_mit` 送失敗不算餵狗。寫參數、`prepare()`、`read_pdo()` 期間 `send_mit` 會等待，SDO 逾時可能觸發看門狗：控制迴圈執行時不要在其他執行緒做這些事。控制迴圈較慢時用 `add_motor(node, model, watchdog=0.5)` 調整，或 `watchdog=None` 關閉；之後用 `set_watchdog(0.1)` 再打開時，若馬達已 enable 或送過 MIT，會立即開始計時。驅動器自己的通訊逾時預設關閉，而且會被 SDO 流量重置（見下文），所以不要只靠它。

控制（MIT、Multi-Drive、CiA 402、Net IO X）的條件：同一型號的 `.mdi2` 與 `.ddi2`（檔頭 Model／FW／Version 相同）都在，或韌體在 `verified_firmware`。只有 `.mdi2`、或 `.ddi2` 不是同一型號時，只能讀寫參數；沒有 `.mdi2` 時只能原始讀取（2026-10-19 使用者決定）。1008h device name 不再限制控制（2026-11-09 使用者決定：測試用馬達常燒「test」等名稱）：名稱列在某型號的 `device_names` 時用該型號，否則用連線設定選的型號；力矩上限跟著這個型號，選錯時上限會錯（例如 PJI57 當成 PJI106，上限 60 Nm 而不是 14 Nm）。HMI 狀態列這時標「型號取自連線設定」，MIT Enable、CiA 402 Enable、Net IO 送出的確認框會寫出型號與峰值力矩，回答記入日誌；SDK 對每顆馬達記一次警告。例外：名稱列在別的型號、而指定的型號也有自己的名稱清單時仍拒絕（例如 PJI106 的馬達被指定成 PJI78）。實機步驟見 [docs/ACCEPTANCE.md](ACCEPTANCE.md)。

### 多馬達（同一條匯流排，mock 驗證）

```python
with Controller.socketcan("can0") as bus:
    motors = {n: bus.add_motor(n, "PJI106") for n in (6, 7)}
    for m in motors.values():
        m.prepare(); m.enable()
    seqs = {n: m.wait_state(0.3).seq for n, m in motors.items()}
    for _ in range(200):
        bus.send_mit_many({6: (0.2, 0, 20, 1, 0), 7: (-0.2, 0, 20, 1, 0)})
        states = bus.wait_states(0.01, after=seqs)
        seqs = {n: s.seq if s else seqs[n] for n, s in states.items()}
        if any(s and s.error_code for s in states.values()):
            bus.disable_all()                      # 連動停機由呼叫端決定
            break
        time.sleep(0.004)
    bus.disable_all()
```

- MIT 只能用 node 1～15（MIT 合法 ID 0x01～0x0F 與參數檔 09-19 Max 32 的交集；驅動器是否接受大於 32：UNKNOWN）。其他 ID（1～127）可以加入，但只能做 SDO（`mit_capable` 為 False）。
- `send_mit_many` 先把每顆的命令送出再等回覆；某顆被拒絕或正在做 SDO 時跳過那顆，原因在 `bus.last_mit_errors`。頻寬估算超過 50%（以 1 Mbps、每幀 125 bit 的理論值）時記一次 warning。
- 看門狗與 error 只影響該顆。`disable_all()` 對每顆送 FD 並執行已註冊的停止指令，不關閉 Controller。
- SDO 全匯流排共用一把鎖：離線的 node 每次 SDO 都要等滿逾時，期間其他 node 的 SDO 也在等（MIT 不受影響）。
- 實機只接過一顆 PJI106；多顆同時運轉：UNKNOWN（見 `docs/ACCEPTANCE.md`）。

## 視窗程式（Dexmart HMI）

tkinter 視窗，功能對照 A_HMI（手冊 UM-01-S0281；A_HMI 的多軸功能除外，改以本程式的多軸總覽取代），另加 MIT 控制頁。啟動方式見「安裝與啟動」。

- 版面照 A_HMI V3.00：上方選單列（檔案：開啟檔案、參數另存為、離開／檢視：驅動器資料／工具：MIT 控制、CiA 402 控制、Net IO、清除歷史紀錄、Reset Drive／進階：進階設定／語言／幫助），右側直排快速工具列（只有圖示：✔ 連線、✖ 中斷、MIT、402（CiA 402 控制）、IO、▦ 多軸總覽、⚙ 連線設定，下方 C＝Configure、R＝Alarm Reset、■＝緊急停止，Esc 也有效），左下角連線狀態（連接埠未開啟／連線正常／連線逾時／資料錯誤／指令拒絕）。
- 參數頁：依群組分段（Motor、General…），欄位 位址／ID／參數／數值（EEP）／預設值／最大值／最小值／Ram；連線後自動讀取，顯示這頁時每 2 秒重讀 RAM／EEP。雙擊開小算盤：選「數值」寫 EEP、「Ram」寫 RAM；生效方式 C 的參數寫完要按 C。
- 檔案 → 開啟檔案：另開視窗顯示參數檔，雙擊單筆寫入、「跟驅動器參數比較」（不同的列標黃）、「寫入驅動器」（完成後需重新上電；參數檔的 09-19 Node ID 與目前 node 不同時不寫入，確認視窗會註明，要改 Node ID 請雙擊 09-19 單筆寫入）。
- 監視資料頁：右側「監視項目」選 Dynamic（Page0～3，會寫 RAM 09-17，第一次先確認）／Monitor（User）／歷史紀錄（Alarm、COM_Error、Warning），連線後持續更新；雙擊項目開圖表視窗（從原點、暫停／繼續、存圖、清除）；數據紀錄器存成以 tab 分隔的 .txt。
- 診斷頁：依群組分段，持續更新；藍色的「參數 xx-xx」雙擊直接開小算盤修改。
- 工具 → MIT 控制：獨立視窗；Enable 後立刻以 200 Hz 連續送出（目標先設成目前位置），關閉視窗會停止並送 FD。工具 → CiA 402 控制（工具列 402）：獨立視窗，左側選模式、中間是該模式的操作、右側是驅動器狀態；目前只開放 PP，其他模式列出 SDK 實機紀錄與開放條件（見 [docs/CIA402_PAGE.md](CIA402_PAGE.md)）；仍啟用時關閉視窗會送 Disable Voltage。工具列 IO：Net IO 視窗，只列有指定功能（09-01～09-15 非 0）的輸入，勾選後按「送出訊號」；會讓馬達運轉的功能是紅字；09-16 設成反向邏輯或沒有參數檔時不能送出；送出前會重讀 09-01～09-16，被改過就不送。
- 語言（選單「語言 (Language)」）：中文(繁)／中文(简)／English，切換時連線不中斷（MIT 執行中不能切）。參數、監視、診斷的名稱與說明來自參數檔，只有繁中版，所以維持繁中（與 A_HMI 相同）。語言與連線設定存在 `~/.config/dexmart_hmi/settings.json`（Windows：`%APPDATA%\dexmart_hmi\`）。
- 日誌與回報問題：每次啟動、掃描、連線、寫入、Enable／Disable、緊急停止與程式錯誤都寫進 `~/.config/dexmart_hmi/logs/hmi-<日期>.log`（Windows：`%APPDATA%\dexmart_hmi\logs\`），保留 14 天。程式發生未預期的錯誤時會跳出「程式錯誤」對話框並列出日誌路徑。回報問題時用「幫助 → 匯出診斷包…」另存 zip（日誌、settings.json、版本與每個 node 的識別資訊）一起附上。
- `hmi_linux.sh` 預設關掉輸入法（`XMODIFIERS=@im=none`）：Tk 經 ibus 時開啟與切換語言要 20 秒以上，關掉約 0.5 秒（本機實測）；要打中文就用 `HMI_IME=1 scripts/hmi_linux.sh`。
- 多軸：連線設定的 Node IDs 可填 `6` 或 `1-4,6`，「通道」是下拉選單，開啟時自動列出插著的通道（Linux：`can0 (UP)`、`can1 (DOWN)`；Windows：gs_usb 轉接器 `0`、`1`…）並選好一個；Linux 介面未啟用時會顯示要執行的 `ip link` 指令，Windows 找不到轉接器時提示 Zadig／WinUSB。兩種寫法都接受（Windows 填 `can0` 等於 `0`）。「偵測通道與 Node」對每個通道掃 node 1～15（只送 SDO 讀取，只在未連線時可用），把第一個有 node 的通道和 Node IDs 帶入。沒回應的 node 標「離線」，總覽每 10 秒重試。上方「目前軸」切換參數、監視、診斷、MIT、Net IO 針對的馬達（MIT 執行中不能切）。「檢視 → 多軸總覽」（工具列 ▦）開獨立視窗，每顆一列、只讀，每 0.5 秒輪流讀一顆；雙擊開該顆的單軸監視視窗（可同時開多個，不含 Dynamic）。所有 SDO 依序執行：開越多視窗，每個更新越慢（約 視窗數 × 單次讀取時間，實際數字待上機量）。急停（■、Esc）對全部馬達送 FD。型號設定套用到所有 node。多軸的連線、總覽、單軸視窗、切換軸、斷線偵測在實機（can1，PJI106 node 10～12，2026-10-07，唯讀）驗證過；多軸同時運轉與多軸急停只在 mock 上測過。
- 驗證狀態：Linux mock 上自動測試過（`tests/test_hmi.py`）。實機（Linux SocketCAN，PJI106）只跑過唯讀檢查：單顆 node 6（2026-10-06，`scripts/hmi_readonly_check.py`：連線、參數 288 列、監視、診斷、三種語言切換、中斷）與多顆 node 10～12（2026-10-07，見上）。HMI 的 MIT 控制、參數寫入、Net IO 送出沒在實機跑過；Windows 只確認過 exe 以 gs_usb（Zadig 綁 WinUSB）連線並讀到數值；Windows 上 gs_usb 的通道號是第幾支轉接器（從 0 起），不是 can0／can1。

## 參數與監控（A_HMI 對等功能）

SDK 依驅動器韌體自動選用 A_HMI 參數檔（OMS2 → PJI106、OMS1 → PJI78、OMJ1 → PJI57），讀寫時一律指定 `"ram"` 或 `"eep"`。

```python
m.param_info("01-04")                 # 名稱、說明、Max/Min、Apply、Lv
m.read_param("01-04", "ram")
m.write_raw("01-04", 4000, "ram")     # 依參數檔 Max/Min 檢查，寫後讀回
snap = m.read_all("eep")              # 01～09 組 288 項
m.write_many(snap.writable_values(), "eep", confirm=True)
save_pelb("backup.PELB", m.read_pelb_columns())
m.read_monitor(); m.read_alarm_history(); m.read_dynamic(0); m.read_diagnosis()
m.alarm_reset(confirm=True); m.configure(confirm=True)
```

- 參數檔內的參數都可寫，範圍依檔案 Max／Min，與 A_HMI 相同；標「保留」的列只能寫 0。MIT 相關參數（07-23～25 等）的範圍取自 MIT v7，但寫入前會再讀驅動器自己的 Max／Min，超出就不送出。PJI106 韌體 `OMS2MD1V100b 2026070210T11` 的 07-23～25 是 0..0，所以 MIT 範圍固定為 12.5 / 65 / 18（2026-10-05 實機）。
- HMI 未連線時，參數分頁上方可選一個參數檔（內建或外部資料夾），離線查看全部參數的名稱、說明與檔案的預設／最大／最小值；數值與 Ram 欄顯示「？」，不能寫入。也可在未連線時開啟 PELB 檔比對。連線後這一列隱藏。
- HMI 工具 → 參數複製到多顆馬達…：把目前軸的 EEP 寫入其他在線馬達（金樣本複製）。09-19 一律不複製，09-xx 預設不複製；型號或韌體不同時紅字並再確認；每顆先備份 EEP 到設定資料夾的 `backups/`，寫入後讀回並列出差異。寫完要重新上電才生效。
- `configure(confirm=True)` 讓 Apply 為 C 的 RAM 值生效，不會把 RAM 存進 EEP（2026-10-05 實機，05-23）。
- `read_monitor_engineer()`：上述韌體沒有 3049h，會丟 `ConfigError`。
- 韌體沒有相符的參數檔時，只能用 `read_raw()` 讀取，但 MIT 控制照常可用。
- `read_dynamic()` 會寫 RAM 09-17 選頁，但不會清除 `prepare()`。
- PELB 的 value／Ram 欄對應 EEP／RAM 是依欄名推定，尚未實機核對（見 `docs/ACCEPTANCE.md` A.7）。核對前不要把 PELB 整批寫回驅動器。

## NMT、EMCY、心跳

```python
m.last_emcy; m.wait_emcy(1.0); m.heartbeat; m.wait_heartbeat(1.0)
m.read_error_register(); m.read_error_history(); m.read_heartbeat_time()
m.set_heartbeat_time(100, confirm=True); m.clear_error_history(confirm=True)
bus.nmt_start(6, confirm=True)      # node 0 = 全部；reset_node 會讓驅動器重開機
```

EMCY 與心跳只做記錄，SDK 不據此自動送出任何封包。驅動器上電後直接進入 operational，不需要 `nmt_start`（2026-10-05 實機；`soulde_serial` 上不成立，見下段）。

`Controller.soulde_serial` 是 SDK 中唯一會自動送 NMT 的路徑（`auto_preop=True` 為預設）：開啟時不送；每個 TPDO 出現時（預設 COB-ID 0x181–0x1FF、0x281–0x2FF、0x381–0x3FF、0x481–0x4FF）該通道送一次 NMT Enter Pre-operational（node 0，資料 `80 00`），每通道每秒最多一次。不在開啟時送的理由（設計決定 2026-10-15）：MIT 模式（01-11 = 6）的驅動器不送 TPDO，所以不應收到 NMT；NMT 對 MIT、FC、FD 的影響 UNKNOWN。它不是由 EMCY 或心跳觸發。要用 PDO 時，在它之後呼叫 `nmt_start(node, confirm=True)`；之後不再自動送，`close()` 也會停止。`auto_preop=False` 關閉此行為。

已知限制：
- 自動送出不經 `nmt()`：不做它的前置停止（對有 `motion_sent` 的 Multi-Drive 送 FREE、對已啟用的 CiA 402 送 Disable voltage），也不呼叫 `Motor._forget_drive_state`（清掉快取的 MIT 範圍與回饋）。TPDO 觸發的那次送出在 RX 執行緒上寫入。對已啟用的 CiA 402 馬達，Pre-operational 會造成什麼動作：UNKNOWN（未實機量測）。
- 單一通道（`@1`、`@2`）只看得到自己通道的 TPDO，另一通道的 TPDO 不會觸發重送。要看兩個通道時用 `@1+2`；兩條匯流排的 node ID 必須不同。開啟時不送，所以沒有開啟時的廣播。
- NMT 狀態不保存，每次上電都要再送（`../robot_dog/docs/evidence/2026-10-15_soulde_cia402_pdo_loss.md` 結論 3）。

### CAN 通訊逾時（05-23）

2026-10-05 在 PJI106（`OMS2MD1V100b 2026070210T11`）實測：

- 預設 0 = 不作動。寫 RAM 後要 `configure(confirm=True)` 才生效；寫 EEP 則重新上電後生效。
- 計時從這個 node 最後一筆 CAN 通訊算起，**SDO 也算**。控制迴圈停了但還有 SDO 監控在跑時，不會觸發；所以 SDK 另有看門狗（見上文）。
- 觸發時：EMCY 8100h、alarm 21，馬達進入 Fault，之後的 MIT 回饋 error = 0xD。
- `alarm_reset()` 清不掉；用 `bus.nmt_reset_node(node, confirm=True)` 或斷電。

## PDO

```python
m.read_all_pdo()                                   # 讀取通訊參數與 mapping（唯讀）
m.set_pdo_mapping("tpdo", 2, [MapEntry(0x3046, 5, 16)], confirm=True)
m.set_tpdo_timing(2, 0xFF, event_time=10, confirm=True)
bus.nmt_start(6, confirm=True)
m.send_rpdo(1, [99, 0, 0], confirm=True)           # 依本 session 讀到的 mapping 打包；Multi-Drive mapping 只能送 NULL，其他命令用 multidrive()
m.wait_tpdo(1, 1.0).values                         # {(index, sub): value}
bus.send_sync(confirm=True)
```

- RPDO 不能映射驅動器參數物件（EEP 3001h～3009h、300Ah、Default／Max／Min 表 300Bh～3027h（Net IO 3014h、301Eh 除外）、RAM 303Dh～3045h）：參數一律經 `write_raw`／`write_many` 寫入（Max/Min 檢查與讀回）。預設 RPDO3 含 RAM 03-01，要先重新映射才能用。M2 Multi-Drive（3052h、305Ch）和 M1 一樣只放行 NULL。
- RPDO 只用本 session 讀到或寫入的 mapping 打包。COB-ID 不是預設值的 PDO 不會被使用（SDK 只在預設 COB-ID 收發）。
- 重開機或讀取失敗後 mapping 快取會清除，要重新 `read_pdo()`。

## Multi-Drive 與 CiA 402

```python
md = m.multidrive(); md.prepare()          # 需要 01-11 = 0/1/2，RPDO 為 §16.1 預設 mapping 與預設 COB-ID
bus.nmt_start(6, confirm=True)
md.set_speed_limit(60)                     # 必填，沒有預設值（rpm）
md.svon(confirm=True); md.jog(60, confirm=True); md.wait_echo(0.5); md.istop(); md.free()

c = m.cia402(); c.prepare()                 # 需要 01-11 = 5（CIA402_CAN）
c.set_velocity_limit(2000)                  # 必填，沒有預設值；單位 inc/s（PJI106：20000 inc/rev）
c.set_mode(cia402.PROFILE_VELOCITY, confirm=True)
c.enable_operation(confirm=True); c.set_velocity(2000, confirm=True); c.disable_voltage()
```

2026-10-05 PJI106 實機：

- Encoder 馬達的 Multi-Drive JG 要 01-11 = **2**。模式 0 會回 echo 但不轉，也不回例外應答。
- echo 反映的是處理指令**之前**的狀態，要看下一筆 echo 才看得到指令效果。
- CiA 402 PV 的速度單位是 inc/s：2000 = 6 rpm。
- 01-11 只改 RAM 再 `configure()` 就會生效；`reset_node` 會回到 EEP 的值。寫 RAM 01-11 後，在 `configure()`、NMT reset node 或重開機之前，所有 `prepare()` 都會拒絕（reset communication 不算，其他主站在匯流排上送的也一樣）。其他工具或先前的 Controller 寫的 RAM 01-11 偵測不到。寫 01-11、`configure()`、重開機後，Multi-Drive 與 CiA 402 物件都要重新 `prepare()`，PDO mapping 也要重新 `read_pdo()`（停止指令不受影響）。
- CiA 402：`move_to` 與歸原會先讀驅動器的 6081h／6099h，超過 `set_velocity_limit` 就拒絕；PV／PT／CSV／CST 模式 `enable_operation` 前先把 60FFh／6071h 寫 0，CSP 把 607Ah 設成目前位置；operation enabled 時不能 `set_mode`；`switch_on` 要 `confirm=True`。
- Multi-Drive：ALM_RST 要 `confirm=True`；NMT pre-op／stop／reset 前，SDK 會先對送過運轉指令的 Multi-Drive 送 FREE、對已啟用的 CiA 402 送 Disable voltage。
- `set_torque` 的上限是峰值電流／max(型錄額定電流, 驅動器 6075h)（‰）；PJI106 的 6075h 是 15 A，上限 3000‰。驅動器實際用哪個基準：UNKNOWN，所以取較大者，上限不會超過峰值電流。

- 停止類指令一律不經任何閘門，寫入被封鎖或 `close()` 期間也送得出去：Multi-Drive 的 FREE、ISTOP、SVOFF、BRAKE，以及 CiA 402 的 Disable voltage、Quick stop、Halt、Shutdown、Disable operation（後兩者在較低狀態時改送 Disable voltage，避免把狀態機往上推）。
- `close()` 先對所有馬達送 FD，再送 Multi-Drive FREE，最後送需要 SDO 的 CiA 402 Disable voltage。

## 安全規則

| 動作 | 規則 |
|---|---|
| 讀參數、讀身分、聽回饋、disable | 直接允許 |
| enable、send_mit、set_zero | 必須先 `prepare()`：確認韌體、RAM 01-11 = 6，並讀取 07-23～25 的範圍 |
| 寫 RAM | 依 A_HMI 參數檔 Max／Min 檢查（與 A_HMI 相同），寫後讀回核對 |
| 寫 EEP、set_zero | 必須傳 `confirm=True` |
| Alarm Reset、Configure、清除履歷、寫 Net IO、NMT 命令、1017h／1003h 寫入、PDO 設定、RPDO、SYNC | 必須傳 `confirm=True` |
| SDO 寫入逾時 | 結果未知，之後封鎖寫入；需建立新的 Controller 並重新讀取 |
| tau | 前饋 tau 超過型號峰值轉矩直接拒絕（Kp、Kd 產生的力矩不受限） |
| MIT 控制迴圈中斷 | 看門狗預設 0.1 秒後送 FD |
| CiA 402 速度／力矩 | 速度要先 `set_velocity_limit()`；力矩上限為峰值／max(額定, 6075h) |
| Multi-Drive JG | 要先 `set_speed_limit()` |
| 寫 RAM 01-11 | `configure()` 或重開機前，`prepare()` 一律拒絕 |

- SDK 不會在背景重送控制命令，控制迴圈由呼叫端負責。背景只會送看門狗的 FD。
- `disable()` 不是硬體急停，也沒有確認回覆。HMI 的急停（■、Esc）同樣只是對每顆送 FD；要能隨時切斷馬達電源。
- `stale` 只代表主機沒有收到新回饋，不代表馬達已停止。
- 參數寫入後必須重新 `prepare()`。在那之前，回饋不會被解碼。

### 資訊安全

- CAN 匯流排沒有身分驗證：接在同一條匯流排上的任何裝置都能對馬達下指令。SDK 與 HMI 只用在可信任、沒有橋接到外部網路的獨立匯流排。
- HMI 不開任何網路連線埠，只讀寫 `~/.config/dexmart_hmi/`（settings.json 與 `logs/`；Windows：`%APPDATA%\dexmart_hmi\`）、使用者選的參數檔、數據紀錄檔與診斷包。
- 參數檔（PELB／JSON）在寫回驅動器前會檢查格式與範圍，每筆寫入都要確認；仍然只開啟來源可信的檔案。
- Windows exe 沒有程式碼簽章，SmartScreen 會警告；用 `app/SHA256SUMS.txt` 核對檔案。Windows 路徑的相依套件在 `requirements-windows.txt` 鎖定版本與雜湊。

## 已知限制與未驗證項目

- 未解決事項、UNKNOWN 與已知文件疑點：[docs/ACCEPTANCE.md](ACCEPTANCE.md)。
- 版本內容與驗證範圍：[CHANGELOG.md](../CHANGELOG.md)。
- 目前進度與下一版候選：[docs/STATUS.md](STATUS.md)。

## 開發

架構、測試、mock、實機 bench 與發布流程見 [docs/DEVELOPMENT.md](DEVELOPMENT.md)。擴充方式：新型號加進 `src/dexmart/data/models.json`；新參數加進 `params.json`（只限 01～09 組）；新傳輸實作 `dexmart.transport.Transport` 的 `send`、`recv`、`close`。

mock 與 vcan 測試通過，不代表實機已驗證。
