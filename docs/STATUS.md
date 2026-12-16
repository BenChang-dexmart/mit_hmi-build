# 進度（2026-12-16 更新）

## 版本

- 1.11.1（2026-12-16，公司 repo `master` 381138e，沒有 tag 與 Release）：Reset Drive 等驅動器開機與讀回後才恢復更新；Linux 連線時可選擇重新啟動 ERROR-PASSIVE 的介面；Windows 的 Net IO 閃爍與診斷頁殘影修正。安裝檔由 build 鏡像 CI（commit 987c8e3）產生。只在 mock 與 Wine 測過，實機見 `docs/ACCEPTANCE.md` 步驟 80。
- 1.11.0（2026-12-15，`master` e98a770，沒有 tag 與 Release）：停止路徑與 SDO 通道（見 `CHANGELOG.md`）、Net IO 運轉前檢查故障、存取等級 3 手冊。實機（2026-12-15，Node 6，PJI106 空載）：關閉程式與中斷連線後關閉都在 0.2 秒內結束並送出 FD；Net IO 與 Multi-Drive JG 運轉中按停止，FD、X = 0、FREE 都送出且轉速歸零；沒有第二條 SDO 通道（1200h～127Fh 都回物件不存在）。存取等級 3 的步驟 78 還沒有實機結果。
- 以下為 2026-12-05 以前的紀錄。
- 未發布。關閉時的工作佇列與未交付連線已加入模擬回歸。Windows 轉接器釋放待驗，見 [交付驗證](RELEASE_QUALIFICATION.md)。
- 未發布（2026-12-11，分支 `feat/level3-unlocked`，尚未合併，等使用者核可）：存取等級 3 不再被視窗之間的連鎖、數值範圍與控制權限檢查擋住（Chaim 2026-12-10 項目 2～4）；停止、確認框與「MIT 送出中不開對話框」保留，馬達運轉中改 09-16 或 Multi-Drive 的 RPDO 照送、不先送停止（使用者 2026-12-11，比照 A_HMI；寫入後 ■ 可能停不了馬達，說明書 7.2 請操作員先停止再改）；存取等級 0 不變，中斷連線時等級回到 0（使用者 2026-12-11）。SDK 新增 `Controller.unrestricted`。只在模擬下測過，實機見 `docs/ACCEPTANCE.md` 步驟 76；逐項清單見 `CHANGELOG.md` 未發布段。
- 1.10.0（準備中，分支 `docs/release-1.10.0`）：要交給客戶的版本，內容是下面 1.9.0 那幾項加上 PR #22～#28（見 `CHANGELOG.md` 1.10.0 段）。版號由使用者 2026-12-05 決定：Chaim 手上已有一份 CI 建置、內容不同的 1.9.0，不再沿用 1.9.0。還沒有 tag，也沒有 Release；使用者 2026-12-07 上機測試後再決定發布。客戶只拿 Windows 的 Setup.exe 與 PDF 說明書，.deb 只留在 repo（使用者決定）。
- Release 頁的現況（2026-12-05，`git ls-remote --tags build origin`、`gh release list`）：兩個 remote 都沒有 v1.9.0 tag。公司 repo（origin）的 tag 到 v1.7.1，Release 頁標 Latest 的是 1.6.1；個人的 build repo 只有 v1.8.0（預先發行版）。
- 1.9.0（CI 建置交給 Chaim 測試，沒有 tag 與 Release；2026-11-30）：Windows 插兩支 gs_usb 轉接器時，通道清單標出序號或 USB 位置；gs_usb 連線送不出去或沒有 Node 回應時自動搜尋所有 gs_usb 通道，找到的由使用者按 OK 才連線，找不到時錯誤框加註可能選錯通道。只在模擬下測過，實機見 `docs/ACCEPTANCE.md` 步驟 55。
- 1.9.0（CI 建置交給 Chaim 測試，沒有 tag 與 Release；2026-12-02）：gs_usb 通道號碼依 USB 位置（bus、孔位、位址）排序，連線、搜尋與 SDK 都用同一個排序，並以那一筆的 USB bus／address 開啟（Chaim 的雙通道轉接器在 Windows 上 CH0／CH1 對調）。Linux 實機（2026-12-02，只讀，沒有存 capture）：外殼 CH0 是 USB 位置較小的那半；Windows 上的 port path 與 HMI 顯示的通道號碼還沒看過，見 `docs/ACCEPTANCE.md` 步驟 64。
- 1.9.0（CI 建置交給 Chaim 測試，沒有 tag 與 Release；2026-11-26）：HMI 的 CANopen OD（物件字典）分頁（檢視選單開啟；依公司的 EDS 檔列出物件、展開時讀值；只有 EEP／RAM 參數物件可以改，走參數分頁的小算盤，其他一律唯讀）；13 個 EDS 檔內建並放進發行資料夾的 `eds/`。只在模擬下測過，實機見 `docs/ACCEPTANCE.md` 步驟 48。
- 1.9.0（CI 建置交給 Chaim 測試，沒有 tag 與 Release；2026-11-25）：HMI 的 CiA 402 視窗只留 PP、PV、PT、Homing，拿掉 CSP、CSV、CST（會議決定：PC 做不到毫秒級同步控制；SDK 不變）。只在模擬下測過，PT 的行為沒有改。
- 1.10.0（2026-12-03，PR #26）：控制只看驅動器的參數檔，不再有馬達型號；MIT 力矩範圍用 07-25，CiA 402 力矩上限用 6072h；移除 `--model`。只在模擬下測過，實機見 `docs/ACCEPTANCE.md` 步驟 66～68。
- 預先發行版：1.7.1（tag `v1.7.1`，2026-11-19）= 1.7.0 加上當天實機發現的修正（01-11 寫入 EEP 後要 Configure 或重新上電才能 Enable，實機步驟 42 (r)；沒有 MIT 回授時的訊息）。1.7.0（tag `v1.7.0`）只有 tag，沒有安裝檔（建置時 Actions 儲存額度已滿）。內容：自動搜尋、參數頁搜尋、MIT 多軸控制視窗等，見 `CHANGELOG.md`。自動搜尋與參數搜尋已在 Linux 實機驗收（步驟 43 (o)(p)）；MIT 多軸控制同日在 Linux 實機跑過（兩顆 PJI106 空載，步驟 42 (p)(q)：Enable、送出目標、Disable、Esc、拉桿、占用拒絕、20 Hz、500 Hz、切斷一顆電源的跳脫；(k)(l) 與 ERROR-PASSIVE 的原因還開著）；Windows 項目還沒有實機驗收，所以不是正式版，待辦見 `docs/GO_LIVE_1.7.0.md`。
- 正式版（Latest）：1.6.1（tag `v1.6.1`，2026-11-16，master）：1.6.0 加上 2026-11-16 的實機逐項補測與修正（緊急停止會清 Net IO、Homing 檢查、不開總覽也追蹤離線、PT／CST Enable 要求 05-23、小算盤沿用寫入對象；都在 PJI106 實機測過，步驟 22、31～34、36 與「兩軸實機」）。
- 1.6.0（tag `v1.6.0`，2026-11-16）：1.5.1 加上 UART（USB 轉 RS-485，Linux 實機測過，步驟 35；Windows 上的 UART 還沒跑過）、2026-11-13 全專案審查的修正、幫助 → 檢視日誌、背景偵測與 CAN 介面狀態提示（後三項只在模擬下測過）。
- 1.5.1（tag `v1.5.1`，分支 `release-1.5` = 1.5.0 加上 Windows gs_usb `Access denied` 修正，只有 CAN；Windows 實機確認可以連線）。1.5.0（tag `v1.5.0` = `4f9f79f`，2026-11-12 建置）。計畫：`docs/superpowers/plans/2026-11-11-release-1.5.0.md`。

## 1.5.0 實機驗收（`docs/ACCEPTANCE.md` 步驟 23～27）

| 步驟 | 內容 | 結果 |
|---|---|---|
| 23 | CiA 402 視窗七種模式（PJI106 node 3，空載，2026-11-11） | PP、PV、CSV、Homing（method 37）、CSP 通過；標準 PT（4）、CST（10）不出力。2026-11-12 PT／CST 面板改用 Basic Joint Control（6060h = −1）後通過（步驟 30：50‰、空載） |
| 24 | Multi-Drive／Multi-Drive Lite 視窗（PJI106 node 3，2026-11-12） | 通過。單軸（node 3）：SVON、JG、ISTOP、FREE、全部 ISTOP、關窗 FREE、兩視窗互斥、Lite。兩軸（node 3、6）：兩個視窗的 SVON、JG、全部 ISTOP、FREE、關窗 FREE。要先寫 EEP 01-11 = 2 再重置驅動器 |
| 25 | Mini-Master（PJI78 node 3，2026-11-11） | 通過 |
| 26 | 自訂馬達 | 功能已移除（使用者 2026-11-11） |
| 27 | 新版參數檔的驅動板 | 未執行（手邊沒有新板子） |

## 已驗證（實機）

- PJI106（`OMS2MD1V100b`）：MIT、參數讀寫、監控、Configure、Alarm Reset、NMT、通訊逾時、PDO echo、看門狗、set zero、維護功能；SDK 的 Multi-Drive JG／位置／Net IO／Lite（2026-10-05～06）；HMI CiA 402 視窗五種模式（2026-11-11）；HMI Multi-Drive／Lite 視窗單軸與兩軸、兩顆轉動中急停（Multi-Drive）、CiA 402 轉動中急停、參數複製到第二顆（2026-11-12）；兩顆（node 3、6）切換軸、兩軸位置指令、Multi-Drive 加 Net IO 與 Multi-Drive 加 MIT 的急停、一顆斷電時另一顆照常（2026-11-16）。
- PJI78（`OMS1MD1V101b`）：參數寫入、單顆 MIT、CiA 402 Homing（method 37）與 PP（SDK 腳本，2026-10-19）；Mini-Master（2026-11-11）。
- HMI 唯讀：單顆與三顆（node 10～12）的掃描、連線、總覽、單軸視窗、斷電偵測與恢復（2026-10-06～08）。
- Windows：gs_usb 連線與讀值（人工觀察，2026-10-07、10-08）；1.5.1 安裝檔連線（2026-11-16）。
- UART（USB 轉 RS-485 `1a86`，Linux，PJI106 node 6，2026-11-16，步驟 35）：Modbus RTU 與 ASCII（8N1）連線、全部參數與監視資料讀取（與 CAN 逐項比對）、參數寫入、Configure、Net IO、存取等級、Mini-Master、Multi-Drive／Lite（空載）、動態資料頁切換；10 分鐘 10,400 輪讀取 0 錯誤；拔 RS-485 線與驅動器斷電後自動恢復。

## 只在 mock

- 2026-12-10：Mini-Master「純監聽」（韌體工程師需求）：未連線時勾選，HMI 不送任何幀，轉接器以硬體 listen-only 開啟（不支援就拒絕），每一幀（11／29-bit、RTR、錯誤幀）串流寫入 `captures/listen-*.log`，一次錄製只有這一個檔案；停止原因寫在 HMI 日誌與 Mini-Master 狀態列。錄檔就到最後一行為止，本身不說明是否完整，也不保證沒有掉幀（gs_usb 拔線像沒有流量、SocketCAN 接收佇列滿不計數、CAN FD 幀不錄；Linux 介面開了 FD 時拒絕）；監聽中連線、搜尋、連線設定與送出停用。轉接器韌體是否支援並遵守 listen-only、關閉後下次一般連線是否正常、拔線時的行為：UNKNOWN，`docs/ACCEPTANCE.md` 步驟 76 待操作員。UART 見下一行。
- 2026-12-11：Mini-Master「純監聽」也錄 UART（RS-485，Modbus RTU；Chaim 12-10 第 6 項）：HMI 不對序列埠寫任何位元組，開埠前把 DTR、RTS 設為關閉，不用流量控制；幀靠功能碼給的長度與 CRC 切開，錄檔一行一筆 `(時間) 序列埠 RTU|RAW 位元組`，沒有組成幀的位元組記成 `RAW`，不丟棄；Modbus ASCII 拒絕。只認得功能碼 1–6、15、16、例外回應與 Multi-Drive 廣播，其他記成 `RAW`；序列埠接收溢位看不出來。只在 mock 與虛擬終端機（pty）測過，沒有開過真的序列埠。轉接器的驅動器致能是否跟著 RTS／DTR、開埠瞬間這兩條線的狀態、拔線時的行為：UNKNOWN，`docs/ACCEPTANCE.md` 步驟 77 待操作員。
- 2026-12-03：Net IO 視窗「立即傳送」（Chaim 12-03；程式啟動時預設勾選，選擇保留到關閉程式，照 A_HMI；點 X 就走「送出訊號」的同一條路，讀取與停止（全部取消、急停）不會觸發立即傳送，停止只送 X = 0）；Mini-Master 控制中的拒絕訊息改指向 ■ 緊急停止 (Esc)（「停止執行」只停清單、不停馬達）。實機（操作員 2026-12-03，PJI106 node 6）：點 X0／X1 各送一筆寫入，正常；快速連點與停止競態未在實機測過，見 `docs/ACCEPTANCE.md` 步驟 69。
- 2026-12-03：Chaim 意見（照 A_HMI）：寫過生效方式為 C 的參數後工具列 C 閃爍到 Configure 為止（SDK `Motor.config_pending`，每個寫入路徑都算，監視頁 Dynamic 選頁除外）；存取等級 3 的驅動器資料加「頁碼」與 Configure 按鈕（`Motor.select_hw_page` 寫 RAM 09-17 再讀該頁，換頁後問要不要 Configure；超出 .mdi2 09-17 範圍的頁被拒絕）。實機：操作員 2026-12-03 在 PJI106 用當天的版本（頁碼清單改為只列 0～09-17 Max 之前）做完 `docs/ACCEPTANCE.md` 步驟 70，頁碼 0～3、換頁、Configure 提問正常。只在 mock 測過：換頁途中停止、換軸、中斷連線、存取等級下降或任一軸開始 MIT 時不寫、不讀、不問 Configure；排隊中的 Dynamic 讀取不把舊頁寫回（`Motor.dynamic_page`）；.ddi2 沒有命名的頁。
- 2026-12-03：Mini-Master 指令清單開啟只顯示、「開始執行」才送、「停止執行」暫停（不送幀給驅動器）、再按「開始執行」從下一行繼續（Chaim 12-03）；繼續前重新檢查整份清單並再確認；暫停時已排隊的那一行不送出（以前停止後仍會送出）。實機步驟 72 待操作員；暫停後驅動器狀態已改變時繼續的行為 UNKNOWN（步驟 72）。
- 2026-12-06（分支 `fix/od-stop-in-order`，由 `fix/stop-priority-advisory` 移來，取代 `fix/stops-never-queue` 與 `fix/stop-priority`，那兩個分支不合併）：停止送出時其他 SDO 讀寫先讓開。送停止的執行緒在 `Session.stops_first()` 裡登記（一個 dict，不拿鎖、不等待）；其他傳輸在拿 node 鎖之前呼叫 `Session.let_stops_go()`（`SdoClient` 的每一次讀取嘗試、每一筆寫入、`probe_node`），有別的執行緒的停止在送就等，每一筆最多 0.1 秒（`SECONDS_A_TRANSFER_WAITS_FOR_STOPS`），然後照常去排隊；一個停止的登記從開始算起只算 2 × `sdo_timeout`，過了沒有人再等它。node 鎖（`threading.RLock`）、`Session._sdo_lock`（`threading.Lock`）、`sdo_exchange` 與回覆的配對都沒有改。登記的範圍：CiA 402 停止字、Halt／Shutdown／Disable operation 前的 6041h 讀取、Net IO X = 0 與它之前的 09-16 讀取（每一條路）、`zero_torque()`。mock 量測（Python 3.13.18，Linux 本機，改之前 → 改之後 `f83bcbd`，交錯各 10 次）：一筆不回應的讀取後停止字 0.60～0.90（中位數 0.90）→ 0.30 秒（逾時 0.3 秒），連續 4 次不回應的讀取 1.20～2.41（中位數 2.41）→ 0.20 秒（逾時 0.2 秒），連續 3000 次有回應的讀取中按下後先送出 2～2797（中位數 566）→ 1～4 筆；3.12.14 與 3.14.4 的數字在 CHANGELOG。Ctrl-C 落在登記裡（真的訊號，3.12.14 873 次、3.13.18 831 次、3.14.4 370 次）：之後的停止照常送出，別的執行緒的讀取最多多等 0.10 秒。停止送給不回應的 node 時另一軸的讀取一次最長停住：3.13／3.14 0.40 秒（逾時 0.4 秒），和改之前相同；3.11／3.12 1.20 秒（改之前 1.20～1.60 秒，既有）。仍然要等：正在進行的那一筆；按下那一刻已在等鎖的其他執行緒各一筆；分段讀取剩下的幾段。X = 0（等 X 寫入）與走寫入那條路的 X = 0／力矩歸零，在另一個停止同時在送時，握著鎖的那一筆寫入每次傳輸最多多等 0.1 秒。`build` 的 CI 2026-12-06 沒有執行（Actions 帳務），3.11 與 3.13 改在本機跑（conda-forge）；Windows 沒有測。實機步驟 75 待操作員。
- 2026-12-06（分支 `fix/od-stop-in-order`，取代 `fix/od-stop-off-op-lock`，那個分支不合併）：OD 分頁寫 6040h:00h = 0／2 是 CiA 402 停止字（`Cia402.stop_from_object`，過寫入閘門、仍在 `_op_lock` 下、仍是背景工作佇列裡的一筆）；按下確認時 `App.count_stop(m)`；`enable_operation` 在開始前與每一筆寫入前看 `Motor.stop_count` 與呼叫端的 `stop`（不在 `_stop_lock` 裡問），CiA 402 視窗傳 `stop=check`；沒有確認的停止字再送一次後拋出。實機步驟 74 待操作員。
- 2026-12-03（Chaim，分支 `feat/od-refresh-controlword`）：OD 分頁畫面上看得到的列每 0.5 秒自動重讀（分頁在前景、上一次讀完才讀、失敗時拉長間隔）；CiA 402 沒有呼叫端速度上限時以驅動器的 607Fh 為上限（每次讀取，0 或讀不到就拒絕），PP 從 OD 寫 6040h = 0x1F 不必先在 CiA 402 視窗 Enable。實機步驟 71 待操作員；607Fh 實際值與驅動器自己是否限制速度 UNKNOWN。
- 2026-11-30：OD 分頁存取等級 3 寫入任何可寫物件（`Motor.write_object`、`object_route`，`ObjectDialog`）；控制中只准寫該控制自己的物件，CiA 402 命令物件讓停止送 Disable Voltage、3014h 讓停止清 X；第二軸 CiA 402 命令與 SDO 的 Multi-Drive 命令拒絕。實機步驟 56 待操作員；驅動器收到 OD 寫入的 6040h、6060h、PDO 設定等之後怎麼動作 UNKNOWN。
- 2026-12-02：監視頁間隔下限 20 ms、預設 50 ms、顯示實際更新週期；馬達運轉中、Net IO 輸入開著或停止命令還在送時下限 100 ms。Linux 實機（PJI106，1 Mbps）通過 `docs/ACCEPTANCE.md` 步驟 65 (a)(c)(d)：設 50／100 ms 量到 51／101 ms，設 20 ms 約 38 ms，MIT 送出與 Net IO 開著時 100～109 ms。(b)、Windows、其他 bitrate 未量；「背景有工作排隊時不接著讀」只在 mock 測過。
- 2026-12-02：Windows 只交付 Setup.exe（`Dexmart_hmi_setup.exe`，精靈可選繁體中文或 English），程式裝成資料夾（PyInstaller onedir）；捷徑圖示指向安裝的 `DexmartHMI.ico`；OD 分頁寬度改為最少 12 字寬；標題列改白底、logo 用原色。Wine 上編譯、安裝、執行、解除安裝過（開啟到啟動紀錄：單一 exe 4.5～5.2 秒，資料夾版 1.9～2.6 秒）；Windows 實機的秒數與捷徑圖示待使用者確認，CI 的 Windows 建置尚未跑。
- 2026-11-30：Chaim 回饋中不需決定的項目：OD 分頁與檢視選單改名「CANopen OD（物件字典）」；小算盤點數值直接帶入顯示欄；監視更新間隔預設 100 ms 且記住所選值；數據紀錄器檔案第一列為欄位名稱；診斷頁不列 Hide 狀態列，IOFunction 列顯示 ON／OFF 與功能名稱。只在 mock 測過。
- 2026-11-30：MIT 多軸控制的速度欄與速度拉桿（Chaim 意見 14；範圍 ±1.75 rad/s、每格 0.1，與單軸相同；Enable 時速度從 0 開始；拖拉桿、Enter、送出目標都送該列速度）。測試與 verify（`run.sh mit_group`，解碼 MIT 幀的速度）只在 mock；實機步驟 42(s) 待操作員。
- 2026-12-01：Mini-Master 在存取等級 3 送會讓馬達運轉的幀（Chaim 11-30 第 16 條，取代 11-11 的決定）：每一幀解讀成 SDK 裡送同一幀的呼叫（`minimaster.plan_motion`：`Controller.nmt`／`send_sync`、`Motor.prepare`+`enable`、`send_mit`、`set_zero`、`write_raw`、`write_net_io`、`Cia402` 與 `MultiDrive` 的方法），停止走既有的 `Controller.run_stops` 與 FD；每幀或每份清單確認一次；MIT 連續送出中、其他視窗控制該 Node、Node 未連線時拒送；UART 等級 3 另可送運轉的 Multi-Drive／Lite 廣播（急停送 FREE），FC6 仍不送。手打的 MIT FC 0.1 秒後由 watchdog 送 FD。Mini-Master 的 Net IO 控制由 `Motor.net_io_writer` 判斷（最後一次 X ≠ 0 的寫入者；別人寫 X、確認過的 X = 0、任何停止都會清掉），確認框之後再檢查停止與其他視窗。實機步驟 61 待操作員。
- 2026-11-30：診斷頁 MIT 模式（01-11 = 6）在沒有 MIT 表的參數檔顯示 NA／MIT_Mode；監視頁拿掉 Warning 歷史；Engineer 監視經 CAN 物件不存在時顯示一列說明。實機上 OMS2 V0100 的 3049h abort 已在 2026-10-05 記錄（`docs/ACCEPTANCE.md`），新畫面本身只在 mock。
- 2026-11-30：小算盤的 Bit 列每格上方標 bit 編號（15～0）；存取等級 3 可從小算盤寫驅動器的預設值／最大值／最小值表（`Motor.write_raw` 的 `"default"`／`"max"`／`"min"`：要 confirm 與畫面上的舊值 `expected`（表值已被改過就拒絕）、等級 3、參數檔的 Min～Max（列舉列也是；有遮罩的 05-30 比較整個 word）、寫完仍 Min ≤ Default、EEP、RAM ≤ Max、控制中拒絕，同一把鎖內在下載前再查一次；被拒或失敗後重新讀取三個表）。批次寫入與參數複製仍只寫 EEP／RAM；OD 分頁與診斷頁開的是同一個小算盤。驅動器是否接受、是否斷電保留 UNKNOWN，實機步驟 52 待操作員。
- 2026-11-30：未驗證的外部參數檔（內容不在 `driverlist-trusted.txt`）可讀、寫入需等級 3、不給控制、Net IO X 即使韌體已驗證也需等級 3（`DriverFile.published`，`Motor._require_control`／`_check_rule`／`_require_net_io`）；實機步驟 51 待操作員。EDS 檔（OD 分頁）沒有同樣的清單，下一版再看。
- 2026-11-30：MIT 連續送出時不開對話框（App.warn／error／info／ask 改寫狀態列；設定、進階設定、連線與更新、匯出診斷包、Alarm Reset、Reset Drive 在 MIT 中拒絕），`tests/test_dialogs.py` 只准減少直接開框的次數；實機步驟 50 待操作員，MIT 中開檔案選擇視窗會不會擋住停止鈕 UNKNOWN。
- 2026-11-26：`driverlist/` 依驅動器系列分資料夾（發布資料夾、Setup.exe、`.deb` 都是 `driverlist/<系列>/<檔案>`；程式讀最上層與一層子資料夾；同一檔頭兩份仍拒用全部）；實機步驟 47 待操作員。
- 2026-11-26：參數複製視窗重做（每個參數群組一個「不複製」下拉清單、只讀的「比較」與差異表、每顆目標一列的結果；SDK `Motor.check_many`）。純邏輯在 `src/dexmart_hmi/copy_plan.py`（不碰 Tk）。在模擬下用測試與 verify（本機桌面，繁中與英文、2 顆與 12 顆目標、預設與最小視窗）跑過；實機沒有跑過，Windows 上的清單焦點與 ☑／☐／✕／→ 字元顯示沒看過。2026-11-12 的實機複製（node 3 → node 6）用的是舊視窗。實機步驟與 UNKNOWN 見 `docs/ACCEPTANCE.md` 步驟 49。2026-11-27：保留列（參數檔標為保留、沒有名稱）與工程級參數的規則改在 SDK `Motor` 寫入的那一刻、同一把鎖內檢查（`Controller.access_level`），每一條參數寫入路徑都經過；保留列在存取等級 0 一律不寫，在等級 3 可寫，但複製與「寫入驅動器」預設都不選（以前預設會複製），目標自己的參數檔標為保留的列在複製視窗標成 ✕。比較或按下「寫入驅動器」之後換了目標的「驅動器型號」（包括排在工作佇列、確認之後才生效的變更），整批不寫，狀態列提示重新比較。只在模擬下測過，實機見步驟 49(m)。
- 2026-11-26：MIT 停止流程的競態修正（`MitStreamer.stop()` 不再 join 還沒啟動的執行緒；單軸 Disable、多軸 Disable 與急停的停止連續送出出錯時不略過 FD）。用測試把執行緒卡在 `Thread.start()` 內重現（`tests/test_hmi.py` 的 `_gate_mit_start`）。不加實機步驟：正常路徑的幀順序沒變；競態視窗只有微秒，操作員無法刻意按到，在那個瞬間只是 FD 提早並多送一次（群組 Disable 原本就會補送）；各軸 FD 與 Esc 已由步驟 42 涵蓋。已知未處理（改動前就有）：MitStreamer 在 `send_mit` 卡住超過 1 秒時 join 逾時，FD 之後可能還有一個 MIT 幀；Disable 落在 Enable 工作的 `cancelled()` 檢查與 FC 之間時，FC 在 FD 之後送出，最多激磁 0.3 秒才由工作補送 FD。
- 2026-11-26：介面配色改成公司官網風格（深灰標題列、青綠強調色、表格標題深灰底白字），說明書截圖重拍；只在模擬下（Linux）看過截圖，Windows 上的顯示還沒看過。
- 2026-11-26：MIT 控制中（單軸或多軸）參數頁與診斷頁雙擊參數列不再開小算盤，改在狀態列說明（#14）；小算盤與其他強制回應對話框（連線設定、進階設定、連線與更新、匯出日誌、參數複製）裡按 Esc 會執行緊急停止，已有測試；只在模擬下測過，實機見 `docs/ACCEPTANCE.md` 步驟 45。
- 2026-11-25：診斷頁 OP Data 的 Table03 列（目標速度、Duty 輸出、加減速時間、轉矩限制）照 A_HMI 的 ReadOpTable 規則解讀：來源欄顯示參數檔指出的參數（例如「參數 03-05」，藍色），雙擊開小算盤；規則在 `src/dexmart/optable.py`，表格由 `.ddi2` 讀入。對照內建 112 個檔案逐一測過不會出錯；C05IDA1 V0300 與 F02MDB V0203／V0300／V0400 的檔案寫法與 A_HMI 的讀法對不上，I04VDU1 V0503 與 J06VDU1 V0204 有空的表格儲存格，這些列照舊顯示提示。整個功能只在模擬下測過，沒有上機驗證；實機步驟與 UNKNOWN 清單見 `docs/ACCEPTANCE.md` 步驟 46。
- 2026-11-25：UART 介面標籤改為「UART」、連線設定的 RS-232／RS-485 選項按鈕、日誌視窗「匯出日誌…」（本次連線與月曆點選日期範圍，`log.session_start` 過濾）；只在模擬下測過。
- 2026-11-19：連線設定的自動搜尋（站號、資料格式、Node 1～127、找到後由使用者按 OK 才連線、候選裝置、回覆損壞重問）與參數頁搜尋。同日 Linux 實機（PJI106）已驗收 RTU 9600、ASCII 57600、站號與 Node 改成 7、選擇視窗與參數搜尋（`docs/ACCEPTANCE.md` 步驟 43 (o)(p)）；Windows、gs_usb 跨速率、CAN 錯誤速率、8N1 以外的資料格式與深度搜尋仍只在 mock。
- 2026-11-18：MIT 多軸控制視窗（工具 → MIT 多軸控制；勾選的軸一起 Enable、各自連續送 MIT、送出目標、一起 Disable；任一軸出錯、看門狗、回授超過 0.1 秒全部 Disable；前饋力矩上限、匯流排負載 50% 上限；單軸 MIT、Multi-Drive 對被占用的軸拒絕）。實機 2026-11-19 跑過（步驟 42 (p)(q)）。同日審查兩輪後修正：確認框的型號警告與每軸日誌、Enable 途中已啟動的軸出錯就不再送下一軸的 FC、負載用目前連線的 bitrate、確認後再查占用；單軸與多軸的 Enable 確認框開著時按 Esc 不再在「是」之後激磁（單軸是 1.6.1 以前就有的問題）。拉桿（使用者 2026-11-18）：選一軸的拉桿面板，拖動立即套用到該軸，Enter 套用該列，說明書 6.7（步驟 42 (o)）。`.claude/skills/verify`（本機，不在 git）用真的 HMI 視窗跑多軸流程：`bash .claude/skills/verify/run.sh mit_group`。

- 外部 driverlist 資料夾；新版參數檔的 Monitor 分區與英文／簡體名稱。
- UART：晚到回覆的修正（下一筆請求前等線路安靜 50 ms）只在模擬下驗證（實機上修正前 50 次中 17 次讀錯）；Windows 上的 UART 還沒跑過。
- 2026-11-16：背景執行的「偵測通道與 Node」、CAN 介面狀態（`can_state`）與 BUS-OFF 提示、幫助 → 檢視日誌。
- 2026-11-13 全專案審查的修正（CHANGELOG「未發布」→「修正」）：Multi-Drive 等待期間的停止、Basic Joint Control 增益檢查與 Enable 的鎖、6060h RPDO 要先 `prepare()`、Net IO 全部取消、`params.json` 只套用在關節模組的參數檔、參數複製在控制中拒絕。
- 存取等級、驅動器型號、進階工具：步驟 33、34。
- 2026-11-12 給內部與客戶使用前的整理（CHANGELOG「安全與錯誤處理」）：EEP 寫入確認、參數檔寫入前的備份與差異確認、控制中拒絕 Configure／寫參數／Set Zero、MIT 目標範圍檢查、停止沒有確認的警告、Net IO 的關窗與切換軸提醒、確認框與標題的 Node／型號、新的錯誤訊息。實機檢查項目：`docs/ACCEPTANCE.md` 步驟 32；步驟 31（05-23 在 CiA 402 下是否作用）2026-11-16 跑過：PV 下會觸發。

## 未驗證或未解決

- 標準 PT（4）／CST（10）不出力的原因、Basic Joint Control 的 Kp／Ks 可用範圍（Ks = 300 振盪）；HMI 力矩模式大於 100‰、帶負載未測（負方向 2026-11-16 通過）；PP／PV 加減速 2000 不起步的原因（要問公司的問題整理在 `docs/COMPANY_QUESTIONS.md`）。
- PJI57；帶負載；同一條匯流排多顆同時運轉。
- Windows：程式碼簽章、100%／125%／150% 縮放版面、1.9.0 起的新安裝精靈（資料夾版、繁中／English）在實機安裝與換版疊裝，以及下面列出以外的寫入與控制。已在實機做過的：1.8.0 的 Setup.exe 在 Windows 11 實機裝好 WinUSB 後 gs_usb 連上 node 6，MIT Enable／Disable 與 Esc 正常（`docs/ACCEPTANCE.md` 1.8.0 發布版實機段）；UART 在 Windows 11 實機連線與寫 EEP 正常（同段）。
- UART：Reset Drive（DTR）在只有 A／B 兩線的轉接器上沒有作用；RS232（站號 17）、其他型號、一條 RS-485 線多台驅動器沒有測（使用者 2026-11-16：只需要再做 Windows 的 RS-485，其他型號跟 CAN 一致，先不接多台）；拔掉 USB 轉接器後要手動 ✖ 再 ✔（使用者 2026-11-16 決定維持）。
- 其他 UNKNOWN：`docs/ACCEPTANCE.md`「待查」與「已知限制」。

## 之後

- 用 1.6.1 的安裝檔在 Windows 跑 RS-485（步驟 35 的 (a)、(c)、(g)，再拔一次線看日誌的 `link` 行）。
- 2026-11-16 起逐項補測（使用者：一個一個測完整）。已完成：Homing 33／34（步驟 22，通過；HMI Homing 面板加上 60E3h 檢查與依 method 的確認內容，HMI 按鈕送 33／34 也通過）；步驟 31（05-23 在 CiA 402 PV 下會觸發並停下馬達，SDO 輪詢會重置計時；力矩模式下 HMI 被強制結束後約 0.5 秒也觸發；HMI 還沒有用它）；PT／CST 負方向（−50‰ 通過）；Alarm Reset（真實的 alarm 21：R 清不掉，CiA 402 Fault reset 可以，之後能再運轉；其他種類的警報沒有機會測）；Multi-Drive 視窗的位置指令（CS／CMR／CMA／IMR 單軸通過）；CAN 的 Net IO（FWD、反轉、FREE、全部取消通過；Esc 停不住 Net IO 的運轉，已改成停止時把 X 清成 0，實機重測通過）；步驟 32（客戶用前的保護，(a)～(g) 通過，切換軸與故障時的警告除外）；步驟 33（存取等級、清除異常紀錄通過）；步驟 34 (a)(b)(c)(f)（清除警告紀錄 0025h 與存取等級寫入被驅動器接受）。34 (d)(e)：驅動器接受兩個回復預設指令；參數回復預設立刻把 RAM 與 EEP 的 01-11、01-24、09-19 改回預設值，其他不變。逐項補測到此做完。之後接上第二顆（node 3）做了兩軸的五項（見 ACCEPTANCE「兩軸實機」），並依結果改了四件事，步驟 36 實機通過（17:56～18:04）：不開總覽也追蹤離線與恢復、非目前軸離線不改連線狀態、小算盤沿用上次的寫入對象、PT／CST Enable 要求 05-23 不是 0。
- 手邊的 PJI106 可以做、還沒做的實機驗收：UART 晚到回覆修正的實機確認（唯讀）。
- 待問公司的見 `docs/COMPANY_QUESTIONS.md`（8 題，含有沒有 Modbus 重啟命令）。
- `tests/test_hmi.py::test_cia402_pt_ramps_the_torque` 偶爾失敗（`61 <= 60`）：2026-11-16 改成依每筆寫入的時間檢查斜率。同一天 `test_cia402_halt_while_a_torque_is_on_zeroes_it` 的競態也修掉（測試的問題，不是程式）。
- 2026-11-18 全套 `test_hmi.py` 兩次各有不同的測試偶發失敗，單獨重跑都通過：`test_mit_group_stale_feedback_on_one_axis_disables_both`（失敗那次日誌在預期跳脫前出現一次不明的 emergency stop，懷疑是桌面上的 Esc，未證實）、`test_minimaster_window_captures_both_directions_and_stops_listening_when_closed`、`test_cia402_torque_guard_fades_the_torque_near_the_speed_limit`（−73 超出 −50）。原因未查明。
- 2026-11-19 全套跑第四次時 `tests/test_bench_scripts.py::test_operator_steps_rehearse_on_mock[watchdog-trip]` 失敗一次（`drive not in motor mode before the test: Data01=6, tripped=True`：看門狗設 0.5 秒，在模擬驅動器上的一次 SDO 讀取超過這個時間）。同一天前三次全套與 CI 都通過，單獨重跑 5 次通過；改動只有版本字串與文件。判斷是兩個測試行程同時跑時的排程抖動，原因未證實。
- 全套測試：1012 通過、1 略過（2026-11-27）；`scripts/check.sh` 依閒置核心數分成多個行程跑，12 核閒置時約 1 分 30 秒。
- 型別檢查只准減少（2026-11-19）：`scripts/typecheck.py` 用 pyright 1.1.414 檢查 `src/`（以 Python 3.11、不裝第三方套件分析，讓本機與 CI 看到同樣的錯誤；CI 上的結果待這個分支第一次跑完確認），和 `scripts/pyright-baseline.json` 比對。多出一個錯誤就失敗並列出位置；修掉錯誤後要跑 `--update` 把較低的數字記下來。CI 與不帶參數的 `scripts/check.sh` 會跑（只跑指定測試時不跑）。目前基準 166 個錯誤、16 個檔案（`pages.py` 59、`app.py` 39、`transport/mock.py` 26；2026-11-30 在 1.8.0（47c1ffe）上重算）。拿 2026-11-19 的 `283c63d`（自動搜尋）驗證：相對它的前一版新增 14 個錯誤、修掉 1 個（167 → 180），會被擋下。CI 另外帶 `--base` 比對 master 的基準：PR 不能用 `--update` 把新錯誤寫進基準。基準以「所在的類別、函式或 lambda（類別與函式從第一個 decorator 起算；lambda 依欄位判斷，同一行 lambda 外的錯誤算外層，只換行不改歸屬）＋規則＋訊息」記錄，錯誤換到別的函式也算新增。`--base` 只讓新檔案接手其他檔案少掉的錯誤，所以模組改名或拆檔（例如拆 `pages.py`）跑 `--update` 後可過；在既有檔案修一個錯誤、在另一個既有檔案加一個相同的錯誤，仍算新增。類別或函式改名時，先修掉其中的錯誤。分支落後 master、master 又修掉錯誤時，分支自己的 push 檢查會失敗，先合入 master 再推。已知限制：限定名稱相同的範圍（同一個函式、property 的 getter 與 setter、`@overload`、新檔案裡同名的範圍）之間，修掉一個錯誤又加一個訊息完全相同的錯誤，不會被擋。
- 介面文字的規則改由測試檢查（2026-11-19）：`tests/test_ui_text.py` 掃過 `src/dexmart_hmi/` 的每個字串（docstring 除外），出現日期（`2026-11-12` 或 `2026年11月`）、「mock」（不分大小寫）或 UNKNOWN 就失敗；`--backend` 的值 `mock`、`mock-uart` 除外，但出現在 `T(...)` 的參數裡（含關鍵字參數與條件式）時不除外。對 2026-11-12 修正前的版本（`574c87e^`）執行會找到 15 處。
- SDK 的分層改由測試檢查（2026-11-19）：`tests/test_architecture.py` 讀 `src/dexmart/` 每個模組的 import，違反下列任一條就失敗並指出該走哪個模組：SDK 不 import HMI 或 tkinter；硬體函式庫（`serial`、`can`、`usb`、`gs_usb`）只在 `transport/`；編解碼模組（`mit`、`sdo`、`pdo`、`nmt`、`modbus`、`frame`、`params`）只 import `errors`；`motor`、`cia402`、`multidrive`、`monitor`、`catalog`、`snapshot` 不 import `session`、`transport`、`controller`；`transport/` 不 import `motor`、`controller`、`session`、`multidrive`（模擬驅動器用到 `cia402` 的物件表，允許）；用到 `threading.Thread`／`Timer`（建立、繼承或改名匯入）只能在 `session.py` 與 `motor.py`（`transport/` 也不行；型別標註不算）。`if TYPE_CHECKING:` 底下的內容不算；`from dexmart import Controller` 這種經由套件公開名稱的匯入，照它定義所在的模組判斷。目前的程式 0 處違反；這條沒有對應的過去錯誤，是預防用。編解碼模組清單裡 `frame`、`nmt`、`modbus`、`params` 是照現有程式加的，`CLAUDE.md` 只寫了 `mit`、`sdo`、`pdo` 是純編解碼、`session.py` 擁有唯一的 RX 執行緒；其餘的匯入清單與「執行緒只在 `session.py`、`motor.py`」是照現有程式另訂的規則。
- 存取等級與進階設定（2026-11-12 完成，mock）：進階設定與 A_HMI 相同（驅動器型號 = DRIVERLIST 的型號與版本、存取等級 0／3、密碼同 A_HMI、五個進階工具）；介面上不再選馬達型號（只剩命令列 `--model`）。參數回復預設、IO功能回復預設、清除警告紀錄用 A_HMI 的命令碼送到 300Ah（0020h／0021h／0025h），文件沒有記載，待實機（`docs/ACCEPTANCE.md` 步驟 34）與公司回覆（`docs/COMPANY_QUESTIONS.md`）；進階工具與驅動器型號不分等級、強制的檔案當成驅動器自己的檔案（可控制）、按 Ok 把等級寫入驅動器（3064h sub 7Bh；實機只做過唯讀探測，確認是只能寫入的物件），三項都照 A_HMI（使用者 2026-11-12）。
- 多軸時降低參數頁重讀頻率；英文說明書（介面有英文，說明書只有中文）；Windows 程式碼簽章（要憑證）。

## 紀錄位置

- 實機結果、待查、已知限制、文件疑點：`docs/ACCEPTANCE.md`；證據：`bench_evidence/`。
- 版本內容：`CHANGELOG.md`。開發與發布流程：`docs/DEVELOPMENT.md`。使用說明書：`docs/manual/`。
