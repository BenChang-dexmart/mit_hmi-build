Dexmart HMI @VERSION@
Dexmart 關節模組（PJI57／PJI78／PJI106）的參數、監視、診斷與 MIT 控制。公司內部使用（見 LICENSE）。

快速開始（建議用安裝檔，在 GitHub Release 下載）
  Windows：執行 DexmartHMI-@VERSION@-Windows-Setup.exe，按「是」允許系統管理員權限。
           會一起裝好 gs_usb 轉接器（InnoMaker／candleLight）的 WinUSB 驅動，不用 Zadig；裝完從開始選單開啟。
           安裝檔沒有程式碼簽章：若出現「Windows 已保護您的電腦」，按「其他資訊」→「仍要執行」。
  Linux（Ubuntu 22.04 以上）：雙擊 dexmart-hmi_@VERSION@_amd64.deb 用軟體中心安裝，
           或 sudo apt install ./dexmart-hmi_@VERSION@_amd64.deb。轉接器規則與中文字型一起裝好，從應用程式選單開啟。
  接好轉接器、CAN 線，馬達上電，再開程式：會自動找到馬達並連線。

免安裝版（這個資料夾）
  Windows：直接執行 DexmartHMI-@VERSION@-Windows.exe。gs_usb 轉接器第一次要用 Zadig 綁 WinUSB（見下）。
  Linux：第一次在這個資料夾執行一次 bash install-linux.sh（要輸入 sudo 密碼），之後雙擊 DexmartHMI-@VERSION@-Linux。

檔案
  DexmartHMI-@VERSION@-Windows.exe   Windows 10/11 x64，直接執行，不需安裝 Python。
  DexmartHMI-@VERSION@-Linux         Linux x86-64，雙擊或在終端機執行 ./DexmartHMI-@VERSION@-Linux。
                                     複製到別台後若不能執行：右鍵 → 內容 → 勾選「可執行」，或 chmod +x。
  driverlist/                        A_HMI 參數檔（.mdi2 參數、.ddi2 監視／診斷）。新韌體：把它的兩個檔放進來，重新連線。
  install-linux.sh                   Linux 第一次使用的設定（裝下面兩個規則，馬上生效）。
  99-dexmart-soulde.rules            Linux 用 SOULDE USB2CAN 時的權限規則。
  99-dexmart-gsusb-can.rules         Linux 用 gs_usb 時，插上就自動把 can0 設成 1 Mbps 並啟用。
  SHA256SUMS.txt                     檔案校驗碼。

能做什麼（依參數檔與型號）
  同型號的 .mdi2 和 .ddi2 都在，且驅動器 device name 對得到型號  全部：參數讀寫、監視、診斷、MIT、Multi-Drive、CiA 402、Net IO
  只有 .mdi2，或 device name 對不到型號                         只能讀寫參數
  沒有對應的 .mdi2                                              只能讀取
  已登記的 device name：PJI106 = 01-OMS2C-N015RE，PJI78 = 01-OMS1C-N010RE。PJI57（OMJ1）尚未登記。
  檔名不限，程式看檔頭的 Model／FW／Version 對韌體版號。

轉接器
  SOULDE／DingLAB USB2CAN（建議）
    Windows：插上會出現 COM 埠，不用 Zadig。「⚙ 連線設定」介面選 soulde_serial，通道選 COM3@1（@1／@2 是板上的 CAN 埠，@1+2 兩個一起用）。
    Linux：install-linux.sh 跑過一次就能開，任何帳號都可以；沒跑時會顯示 permission denied。通道寫 /dev/ttyACM0@1。
  gs_usb（InnoMaker、candleLight）
    Windows：用 Setup.exe 安裝時已綁好 WinUSB；免安裝版第一次要用 Zadig 綁。介面選 gs_usb（預設）。
    Linux：介面選 socketcan，通道 can0（預設）。install-linux.sh 跑過一次後，插上就是 1 Mbps、UP，拔插也一樣。
    沒跑時要手動執行：sudo ip link set can0 type can bitrate 1000000 && sudo ip link set can0 up
  開啟時會自動掃描介面上的 node 1–32（只讀取），找到就連線。沒找到時，狀態列會寫原因。
  手動：「⚙ 連線設定」→「偵測通道與 Node」會掃 node 1–32 並帶入；按 OK，再按「✔」連線。

連不上時（依序檢查）
  1. 找不到轉接器：換 USB 孔或線，拔插一次。
     SOULDE：Linux 用 ls /dev/ttyACM* 確認；Windows 看裝置管理員的 COM 埠。
     gs_usb：Linux 用 ip -br link 確認有 can0；Windows 在 Zadig 確認裝置是 WinUSB 驅動。換了 USB 孔，Windows 可能要重綁一次。
     gs_usb 在 Linux 是 DOWN：上面的 ip link 指令或規則沒做。
     gs_usb 在 Windows 開不起來：WinUSB 同時只給一個程式用，先關掉其他 CAN 工具。
  2. permission denied（Linux）：裝上面的權限規則，拔插 USB 一次。
  3. is in use by another program：同一個埠只能一個程式開。關掉其他 HMI、A_HMI、序列埠工具，或拔插 USB。
  4. 轉接器有開，但掃不到 node：
     - 馬達有上電嗎？
     - 通道對嗎？馬達接在板上 CAN1 就用 @1，CAN2 就用 @2；不確定就用 @1+2。
     - CAN_H／CAN_L 有沒有接反？線要接牢。匯流排兩端各要一個 120 Ω 終端（板上撥碼）。
     - 驅動器的 CAN 速率要是 1 Mbps（SOULDE 板只支援 1 Mbps）。
     - @1+2 時，兩個埠上的 node ID 不能重複。
  5. 以上都對還是沒回應：先拔插轉接器 USB，再把馬達斷電重開，然後重掃。實機看過換線加拔插 USB 後才回應的例子，原因未確認。
  6. gs_usb／socketcan：ip -details link show can0 要是 UP、ERROR-ACTIVE。如果是 ERROR-PASSIVE 或 BUS-OFF，執行 sudo ip link set can0 down && sudo ip link set can0 up。
  7. 還是不行：用 幫助 → 匯出診斷包…，附上 zip 回報。

試用與設定
  不接硬體：加參數 --backend mock。全部參數：--help。
  設定檔：Windows %APPDATA%\dexmart_hmi\settings.json，Linux ~/.config/dexmart_hmi/settings.json。出問題可刪掉。
  資訊視窗（驅動器資料）列出型號來源、參數檔來源、外部資料夾路徑與讀取失敗原因。
  日誌：Linux ~/.config/dexmart_hmi/logs/、Windows %APPDATA%\dexmart_hmi\logs\，每天一檔，保留 14 天。
  回報問題：幫助 → 匯出診斷包…，把存出的 zip（日誌、設定、版本與各 node 的識別資訊）附上。

安全
  ■ 按鈕或 Esc 對全部馬達送停止（FD，釋放扭力）。這不是硬體急停：必須能隨時切斷馬達電源。
  讓馬達出力前，確認機構與負載安全；有負載時 FD 會讓負載落下。
  未在實機驗證：PJI78 的 Multi-Drive、Net IO、有負載、多顆同時（參數寫入、單顆 MIT、CiA 402 PP 已驗證，2026-10-19）、Windows 上的 SOULDE、外部 driverlist 資料夾。第一次使用先只讀取。
