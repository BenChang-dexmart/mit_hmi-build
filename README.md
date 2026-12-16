# Dexmart HMI · dexmart SDK

Dexmart 關節模組（PJI106／PJI78／PJI57）的設定與控制工具，分成兩部分：

- **Dexmart HMI**：桌面程式，介面依照 A_HMI，有參數、監視、診斷，另外加上 MIT 控制、CiA 402、Net IO 和多軸總覽。Windows 和 Linux 都可以直接執行。
- **dexmart SDK**：純 Python 函式庫，只用標準函式庫，提供 OMX MIT 控制，以及 CANopen 的 SDO、PDO、NMT、EMCY、Multi-Drive、CiA 402。

![version](https://img.shields.io/badge/version-1.11.1-blue) ![python](https://img.shields.io/badge/python-3.11%2B-blue) ![platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-lightgrey) ![deps](https://img.shields.io/badge/SDK%20dependencies-none-green)

公司內部使用（[LICENSE](LICENSE)）。

## 功能

| | |
|---|---|
| **自動辨識** | 依韌體版號（100Ah）載入對應的 A_HMI 參數檔（`.mdi2`／`.ddi2`）。遇到新韌體，把檔案放進 `driverlist/`（或其中的系列資料夾，例如 `driverlist/OMS2MD1/`）就好，不用重新建置 |
| **參數** | 全部參數都能讀寫（EEP／RAM）。寫入前依參數檔和驅動器自己的 Max／Min 檢查，寫完讀回確認；參數檔（PELB）可以比對、整批寫入、另存 |
| **監視與診斷** | Monitor、Dynamic、Alarm／COM Error 歷史，即時圖表，數據紀錄器 |
| **物件字典（OD）** | 依公司的 EDS 檔列出驅動器的全部 CANopen 物件並讀值（HMI 的 OD 分頁，CAN）；只有參數物件可以改，其他唯讀。EDS 檔隨發行資料夾的 `eds/` 提供 |
| **MIT 控制** | 200 Hz 位置／速度／力矩控制；tau 上限是驅動器自己的 T_MAX（RAM 07-25）；0.1 s 看門狗 |
| **CANopen** | CiA 402（PP、PV、PT、CSP、CSV、CST、Homing）、Multi-Drive、PDO、NMT、EMCY、心跳 |
| **多軸** | 同一條匯流排接多顆，用 `send_mit_many` 一次送出；HMI 有多軸總覽 |
| **工具** | Multi-Drive、Multi-Drive Lite 視窗（照 A_HMI）；Mini-Master 匯流排監聽（送 SDO 讀取與停止幀；存取等級 3 可送運轉幀，經 SDK 的檢查與停止；可存 candump .log）；CiA 402 視窗四種模式（PP、PV、PT、Homing） |
| **轉接器** | CAN：gs_usb（InnoMaker、candleLight），Windows 經 WinUSB，Linux 經 SocketCAN。UART：USB 轉 RS-485（Modbus RTU／ASCII，照 A_HMI），可用參數、監視、診斷、Net IO、Multi-Drive／Lite、Mini-Master；MIT 與 CiA 402 需要 CAN |

## 支援的硬體

| 馬達 | 驅動器 | device name | 狀態 |
|---|---|---|---|
| PJI106 | OMS2 | `01-OMS2C-N015RE` | 完整控制，實機驗證過：參數寫入、MIT、CiA 402（PP、PV、CSV、CSP、Homing） |
| PJI78 | OMS1 | `01-OMS1C-N010RE` | 完整控制，實機驗證過：參數寫入、MIT、CiA 402 |
| PJI57 | OMJ1 | — | 未實機驗證；韌體有已發行的 `.mdi2` 與 `.ddi2` 就能控制 |

CiA 402 視窗的 PT 以 Basic Joint Control（6060h = −1）送力矩（標準的 PT 在 PJI106 不出力）；視窗只有 PP、PV、PT、Homing；實機只測過空載 50‰；新版參數檔的驅動板尚未在實機驗證。

控制的條件只看驅動器（2026-12-03 起）：韌體對到的參數檔是已發行的檔案，且同一型號的 `.mdi2` 和 `.ddi2` 都在。馬達型號與 1008h device name 不影響控制。力矩上限是驅動器自己的值：MIT 用 T_MAX（RAM 07-25），CiA 402 力矩用 6072h（Max torque），6072h 是 0 或讀不到時拒絕。只有 `.mdi2` 時只能讀寫參數；連 `.mdi2` 都沒有時只能讀取。

## 下載與執行

**Windows 安裝檔**有兩個版本，程式內容相同（2026-12-16 起）：

- 客戶版 `Dexmart_hmi_setup.exe`：放在 [Releases](https://github.com/Dexmart-electronics/mit_hmi/releases)，執行時要系統管理員權限，為所有使用者安裝（預設在 Program Files）。
- 內部版 `Dexmart_hmi_setup_internal.exe`：只在建置的 `release` artifact，不放 Releases。可選「僅為我安裝」，不需要系統管理員權限，裝在 `%LOCALAPPDATA%\Programs`；也可選「為所有使用者安裝」（需要權限）。

執行後選擇安裝位置，程式、參數檔、EDS、說明書與授權都裝在那裡。InnoMaker USB2CAN 由 Windows 自動載入驅動；WinUSB 驅動只在以系統管理員權限安裝時可選（預設不勾；內部版要選「為所有使用者安裝」），給 Windows 沒有自動辨識的 gs_usb 轉接器用。Linux 請從原始碼執行。

**從原始碼執行**（Python 3.11 以上）：

```bash
python -m dexmart_hmi --backend mock                                           # 模擬，不需硬體
python -m dexmart_hmi --backend socketcan --channel can0 --nodes 1-4,6            # Linux SocketCAN
python -m dexmart_hmi --backend uart --channel COM3 --baud 115200 --slave 255     # USB 轉 RS-485（要 pyserial）
```

上面的指令要在 `src/` 下執行，或把 `src/` 加進 `PYTHONPATH`。Linux 可以直接用 `scripts/hmi_linux.sh`，Windows 用 `scripts\hmi_windows.bat`。

**自己建置發布檔**：`bash scripts/build_app.sh`，輸出到 `app/`。

## SDK 範例

```python
from dexmart import Controller

with Controller.socketcan("can0") as bus:                     # Windows：Controller.pycan("gs_usb", 0)
    m = bus.add_motor(3)
    print(m.identity, m.read_param("01-11", "ram"))

    m.prepare()                                                 # 檢查權限與模式，讀 MIT 範圍
    m.enable()
    state = m.wait_state(0.3)
    for _ in range(300):                                        # 200 Hz；停送 0.1 s，看門狗就送 FD
        m.send_mit(pos=state.pos, vel=0.0, kp=20.0, kd=1.0, tau=0.0)
        state = m.wait_state(0.01, after_seq=state.seq)
    m.disable()
```

完整 API、多馬達、PDO、Multi-Drive、CiA 402 和實機量測結果，見[使用手冊](docs/GUIDE.md)。

## 安全

- 會讓馬達出力的動作都要先 `prepare()`；寫 EEP、set zero、NMT、Configure 等操作都要傳 `confirm=True`。
- SDO 寫入結果不明時（例如逾時），之後的寫入會全部封鎖，避免在狀態不確定時繼續寫。
- ■／Esc 和 `disable()` 只是送出 FD，**不是硬體急停**，隨時要能切斷馬達電源。
- CAN 沒有身分驗證，只能用在可信任、獨立的匯流排上。

完整規則見[使用手冊的安全規則](docs/GUIDE.md#安全規則)。

## 文件

| 文件 | 內容 |
|---|---|
| [docs/GUIDE.md](docs/GUIDE.md) | 使用手冊：HMI 操作、SDK API、實機量測結果 |
| [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md) | 架構、測試、bench 流程、發布 |
| [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md) | 驗收紀錄、未驗證項目（UNKNOWN）、已知文件錯誤 |
| [docs/COMPANY_QUESTIONS.md](docs/COMPANY_QUESTIONS.md) | 要問公司（韌體／文件）的問題，附實測證據 |
| [CHANGELOG.md](CHANGELOG.md) | 各版本的變更與驗證範圍 |
| [docs/STATUS.md](docs/STATUS.md) | 目前進度與下一步 |

## 專案結構

```
src/dexmart/        SDK（Controller → Motor → mit / sdo → Session → Transport）
src/dexmart/data/   參數補充（params.json）、內建 A_HMI 參數檔
src/dexmart_hmi/    桌面程式（tkinter）
scripts/            測試、建置、只讀檢查、操作員 bench 步驟
packaging/          PyInstaller 設定、發布用 README.txt
tests/              自動測試（mock）
bench_evidence/     實機量測紀錄
```

測試：`bash scripts/check.sh`（ruff 加 pytest，用 mock）；GitHub Actions 在每次 push 也跑同一套，打 `v<版本>` tag 會自動建置並把 Windows Setup.exe 掛到 Release 草稿。mock 測試通過，不代表實機驗證過。
