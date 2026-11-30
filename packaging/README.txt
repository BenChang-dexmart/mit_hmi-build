Dexmart HMI @VERSION@
Dexmart 關節模組（PJI57／PJI78／PJI106）的參數、監視、診斷與 控制（MIT、CiA 402、Multi-Drive）。授權條款見 LICENSE。

快速開始（建議用安裝檔，從 Release 頁面下載）
  Windows：執行 DexmartHMI-@VERSION@-Windows-Setup.exe，按「是」允許系統管理員權限。
           會一起裝好 gs_usb 轉接器（InnoMaker／candleLight）的 WinUSB 驅動，不用 Zadig；裝完從開始選單開啟。
           安裝檔沒有程式碼簽章：若出現「Windows 已保護您的電腦」，按「其他資訊」→「仍要執行」。
  Linux（Ubuntu 22.04 以上）：雙擊 dexmart-hmi_@VERSION@_amd64.deb 用軟體中心安裝，
           或 sudo apt install ./dexmart-hmi_@VERSION@_amd64.deb。轉接器規則與中文字型一起裝好，從應用程式選單開啟。
  接好轉接器、CAN 線，馬達上電，再開程式：會自動找到馬達並連線。

免安裝版（這個資料夾）
  Windows：直接執行 DexmartHMI-@VERSION@-Windows.exe。gs_usb 轉接器第一次要用 Zadig 綁 WinUSB（見「轉接器」）。
  Linux：第一次在這個資料夾執行一次 bash install-linux.sh（要輸入 sudo 密碼），之後雙擊 DexmartHMI-@VERSION@-Linux。

檔案
  DexmartHMI-@VERSION@-Windows.exe   Windows 10/11 x64，直接執行，不需安裝 Python。
  DexmartHMI-@VERSION@-Linux         Linux x86-64，雙擊或在終端機執行 ./DexmartHMI-@VERSION@-Linux。
                                     複製到別台後若不能執行：右鍵 → 內容 → 勾選「可執行」，或 chmod +x。
  driverlist/                        A_HMI 參數檔（.mdi2 參數、.ddi2 監視／診斷），每個驅動器系列一個資料夾（例如 OMS2MD1/）。
                                     新韌體：把它的兩個檔放進該系列的資料夾，或直接放在 driverlist/，重新連線。
                                     同一個檔不能放兩份（例如新版解壓縮到舊資料夾上）：程式會拒用全部參數檔。換版時整個 driverlist/ 換掉。
  eds/                               CANopen EDS 檔（物件字典），OD 分頁使用，也可匯入自己的 CANopen 工具。新韌體：把它的 .eds 放進來，重新連線。
  install-linux.sh                   Linux 第一次使用的設定（裝下面的規則，馬上生效）。
  99-dexmart-gsusb-can.rules         Linux 用 gs_usb 時，插上就自動把 can0 設成 1 Mbps 並啟用。
  DexmartHMI-Manual.pdf              使用說明書（介面、操作步驟、緊急處置、已知限制）。先讀第 6 章開頭的安全注意事項。
  SHA256SUMS.txt                     檔案校驗碼。
  third-party-sources/               Windows 版內含的 LGPL 元件（python-can、libusb）原始碼，說明見其中的 README.txt。

能做什麼（依參數檔）
  同型號的 .mdi2 和 .ddi2 都在   全部：參數讀寫、監視、診斷、MIT、Multi-Drive、CiA 402、Net IO
  只有 .mdi2                    只能讀寫參數
  沒有對應的 .mdi2               只能讀取
  型號決定力矩上限：device name 已登記時用登記的型號（PJI106 = 01-OMS2C-N015RE，PJI78 = 01-OMS1C-N010RE）；
  對不到時只能讀寫參數，不能控制；要控制請以命令列 --model 型號 啟動程式（PJI57（OMJ1）尚未登記：--model PJI57）。
  進階 → 進階設定與 A_HMI 相同：驅動器型號（參數說明檔的型號與版本，預設 Auto）、存取等級、進階工具。
  存取等級 0（預設）看不到也不能改工程級參數；密碼與 A_HMI 相同，按 Ok 時等級也會寫入驅動器。詳見說明書 7.2。
  檔名不限，程式看檔頭的 Model／FW／Version 對韌體版號。

轉接器
  gs_usb（InnoMaker、candleLight）
    Windows：用 Setup.exe 安裝時已綁好 WinUSB；免安裝版第一次要用 Zadig 綁。介面選 gs_usb（預設）。
      Zadig（https://zadig.akeo.ie）：插上轉接器 → Options → List All Devices → 選轉接器（名稱通常含 CAN，
      例如 candleLight 或 USB2CAN）→ 右邊的驅動選 WinUSB → Replace Driver（或 Install Driver）。只需做一次。
    Linux：介面選 socketcan，通道 can0（預設）。install-linux.sh 跑過一次後，插上就是 1 Mbps、UP，拔插也一樣。
    沒跑時要手動執行：sudo ip link set can0 type can bitrate 1000000 && sudo ip link set can0 up
  UART（USB 轉 RS-485，1.6.0 起；與 A_HMI 相同的 Modbus RTU／ASCII）
    「⚙ 連線設定」的介面選「UART（RS-485）」，選序列埠，鮑率 115200、站號 255（與 A_HMI 預設相同），按 OK 再按「✔」。
    一個序列埠連一台驅動器。可用：參數、參數檔、監視、診斷、Net IO、Multi-Drive／Lite、Mini-Master、進階設定。
    MIT 與 CiA 402 需要 CAN。選 Modbus ASCII 時會自動改成 8、N、1（驅動器的 09-18 要先改成 ASCII 並斷電重開）。
    Linux：使用者要在 dialout 群組才能開序列埠（sudo usermod -aG dialout $USER，登出再登入）。
    同一個序列埠不能同時給 A_HMI 和本程式用。細節見說明書 2.5。
  開啟時會自動掃描介面上的 node 1–32（只讀取），找到就連線。沒找到時，狀態列會寫原因。
  手動：「⚙ 連線設定」→「自動搜尋」會試每個通道與通訊設定，找到後列出結果，按 OK 連線。

連不上時（依序檢查）
  1. 找不到轉接器：換 USB 孔或線，拔插一次。
     gs_usb：Linux 用 ip -br link 確認有 can0；Windows 在 Zadig 確認裝置是 WinUSB 驅動。換了 USB 孔，Windows 可能要重綁一次。
     gs_usb 在 Linux 是 DOWN：上面的 ip link 指令或規則沒做。
     gs_usb 在 Windows 開不起來：WinUSB 同時只給一個程式用，先關掉其他 CAN 工具。
  2. is in use by another program：轉接器同時只能一個程式開。關掉其他 HMI、A_HMI、CAN 工具，或拔插 USB。
  3. 轉接器有開，但掃不到 node：
     - 馬達有上電嗎？
     - 通道對嗎？接了兩支轉接器時，用「自動搜尋」找出馬達在哪一個。
     - CAN_H／CAN_L 有沒有接反？線要接牢。匯流排兩端各要一個 120 Ω 終端。
     - 驅動器的 CAN 速率要是 1 Mbps。
  4. 以上都對還是沒回應：先拔插轉接器 USB，再把馬達斷電重開，然後重掃。
  5. ip -details link show can0 要是 UP、ERROR-ACTIVE。如果是 ERROR-PASSIVE 或 BUS-OFF，執行 sudo ip link set can0 down && sudo ip link set can0 up。
  6. 還是不行：用 幫助 → 匯出診斷包…，把 zip 連同操作步驟交給 Dexmart 的聯絡窗口。

試用與設定
  全部命令列參數：--help。
  設定檔：Windows %APPDATA%\dexmart_hmi\settings.json，Linux ~/.config/dexmart_hmi/settings.json。出問題可刪掉。
  資訊視窗（驅動器資料）列出型號來源、參數檔來源、外部資料夾路徑與讀取失敗原因。
  日誌：Linux ~/.config/dexmart_hmi/logs/、Windows %APPDATA%\dexmart_hmi\logs\，每天一檔，保留 14 天。
  回報問題：幫助 → 匯出診斷包…，把存出的 zip（日誌、設定、版本與各 node 的識別資訊）附上。

安全
  緊急處置：1. 立即切斷馬達電源。2. 按 ■ 或 Esc（對全部馬達送停止，釋放扭力）。
  ■／Esc 只送停止命令，不是硬體急停：必須能隨時切斷馬達電源。Esc 在任何視窗都是緊急停止。
  下列情況 ■／Esc 可能停不住，只能斷電：不是這次連線開啟的 Net IO 運轉；程式當掉或 CAN 斷線後的 CiA 402 力矩模式
  （驅動器保持最後的力矩）；轉接器被拔掉；程式跳出「停止命令沒有送出／沒有確認」的訊息。
  讓馬達出力前，確認機構與負載安全；有負載時，停止會讓負載落下。
  力矩模式（CiA 402 的 PT）不保持位置：Enable 後軸可以自由轉動，「歸零」只放掉力矩，不煞車。
  每個控制視窗的標題與確認框的第一行都寫出 Node 與型號：按「是」之前先確認是要動的那一顆。
  寫入 EEP 前會先詢問；寫入整個參數檔前會先備份驅動器的 EEP（設定資料夾的 backups/）。
  尚未在實機測試：有負載、多顆同時 MIT、新版參數檔的驅動板、外部 driverlist 資料夾。
  第一次使用先只讀取，再空載、低速、低力矩測試。已知限制見 DexmartHMI-Manual.pdf 第 8 章。
