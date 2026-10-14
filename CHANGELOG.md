# 變更紀錄

## 未發布

- 新增 `soulde_serial` 傳輸層：SOULDE Studio／DingLAB USB2CAN（USB 序列埠，VID `1483`，兩路 CAN，固定 1 Mbps）。SDK：`Controller.soulde_serial(port, channel)`；HMI：介面選 `soulde_serial`，通道寫成 `<序列埠>@<1|2>`。每幀一次 write，幀與幀至少間隔 1 ms（板子連續收超過 4 幀會無聲丟棄；兩筆回覆太接近時板子會掉一筆，實機量測）。驗證：Linux 實機唯讀（PJI106，2026-10-12，`hmi_readonly_check.py --backend soulde_serial`）與單顆 MIT（操作員，`bench_operator.py --channel <port>@1` 的 `prepare`／`enable-zero`／`mit-move`）；參數寫入、資料長度小於 8 的幀、Windows 未驗證。`bench_operator.py` 的 `--channel` 接受 `<序列埠>@<1|2>`。exe 尚未重建。
- `soulde_serial` 雙埠模式：通道 `<序列埠>@1+2`（`Controller.soulde_serial(port, 0)`）讓一個 Controller 同時用板上的 CAN1、CAN2。node 走哪個埠由 SDO 回覆學到；未知 node 只放行 SDO 讀取與 FD，同一個 node 在兩個埠都回覆時只放行 FD，所以兩條匯流排的 node ID 不能重複。連續兩次 write 送往不同埠時間隔 1 ms（`_CROSS_GAP`）：板子在兩個埠幾乎同時收到幀時會掉一幀（實機量測）。HMI 的通道清單多一項 `CAN1+CAN2`。
- `bench_operator.py` 新增 `multi-mit-move --nodes 5,6`：多顆同時做 `mit-move` 的位置步階，任一顆沒有回饋就中止，結束時每一顆都放鬆並確認。實機（操作員，2026-10-12）：node 5（CAN2）與 node 6（CAN1）同時運轉 completed。
- 新增 `scripts/soulde_rate_check.py`（唯讀量測：只送 SDO 讀取，量往返延遲與負載下的掉幀）。目前版本只跑過 `--selftest`；`bench_evidence/20261012-soulde-rate-check-*.json` 出自較早的版本，延遲數字不可引用。
- 移除 `dm_serial`（達妙 `55 AA` 格式，`f7d0ec7` 加入、只有離線測試）：台架上的板子是 SOULDE 格式，操作員 2026-10-12 決定刪除。已存的連線設定若是 `dm_serial`，HMI 啟動時改用預設值。`../Dexmart_cancontrol/` 的第五版 exe 仍含 `dm_serial`、不含 `soulde_serial`，對這塊板無效，待重建。

## 1.0.0 — 2026-10（收尾中）

首個正式版：Dexmart 關節模組的 `dexmart` SDK 與 Dexmart HMI 視窗程式。

### 內容

- SDK（純 Python 標準函式庫）：OMX MIT 控制（看門狗預設 0.1 s）、CANopen SDO 參數讀寫（A_HMI 參數檔、Max／Min 檢查、讀回核對）、監控／履歷／診斷、NMT／EMCY／心跳、PDO、Multi-Drive（§15）、CiA 402（§17）、多顆馬達（`send_mit_many`、`wait_states`、`disable_all`）。
- HMI（tkinter，三語）：參數、監視資料（圖表、數據紀錄器）、診斷、參數檔開啟／比較／寫入、MIT 控制視窗、Net IO、多顆 node 連線、通道與 node 自動偵測（不必知道 can0 或裝置編號）、目前軸切換、多軸總覽與單軸監視視窗、急停（對全部馬達送 FD）。
- 平台：Linux SocketCAN；Windows 經 python-can gs_usb（腳本或 exe）。

### 驗證範圍

- 實機（PJI106，韌體 `OMS2MD1V100b 2026070210T11`，Linux SocketCAN）：SDK 的 MIT、參數、監控、NMT、PDO、Multi-Drive、CiA 402 各步驟（2026-10-05～06，單顆）；HMI 唯讀檢查（2026-10-06）；多顆（node 10～12）的掃描、連線、總覽、單軸視窗、切換軸、斷線偵測與上電恢復（2026-10-07，唯讀，不運轉）。細節與證據：`docs/ACCEPTANCE.md`、`bench_evidence/`。
- 只在 mock：多顆同時運轉（`send_mit_many`）與多軸急停、HMI 的 MIT 控制與寫入、Net IO 送出、CiA 402 與 Multi-Drive 的少數競態路徑。
- Windows（人工觀察，2026-10-07）：exe 第二版以 gs_usb 通道 0 連線並讀到馬達數值（唯讀）。安全修正後的第三版、通道偵測的第四版只在 Wine 下以 mock 啟動過。三個 exe 在 Linux 以 Wine＋官方 Windows Python 建出。
- 未驗證：Windows 上的寫入、MIT 控制、Net IO 送出；PJI78、PJI57（韌體字串未登記，只能讀取）；帶負載運轉。

### 已知限制

見 `docs/ACCEPTANCE.md`「已知限制（1.0.0）」與「待查」。

### 安全性

- 相依套件（只有 Windows 路徑需要）在 `requirements-windows.txt`（執行）與 `requirements-build-windows.txt`（PyInstaller）鎖定版本與 CPython 3.11／3.12／3.13 的 wheel 雜湊；2026-10-07 以 pip-audit 2.10.1 檢查：No known vulnerabilities found。
- 發布檔的 SHA256 在 `dist/SHA256SUMS.txt`；exe 沒有程式碼簽章。
- 2026-10-07 安全審查（mock）後修正：RPDO 不能再寫驅動器參數物件或送 M2 Multi-Drive 命令；參數檔寫入不會改 Node ID（09-19）；其他主站的 reset communication 不會解除 01-11 未生效的鎖定；SDO 逾時與 bitrate 在 SDK、命令列與設定視窗都會檢查。細節與未修項目見 `docs/ACCEPTANCE.md`「已知限制（1.0.0）」。
- CAN 匯流排沒有身分驗證：只用在可信任、未橋接到外部網路的獨立匯流排。
