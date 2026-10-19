Dexmart HMI @VERSION@
Dexmart 關節模組（PJI57／PJI78／PJI106）的參數、監視、診斷與 MIT 控制。公司內部使用（見 LICENSE）。

檔案
  DexmartHMI-@VERSION@-Windows.exe   Windows 10/11 x64，直接執行，不需安裝 Python。
  DexmartHMI-@VERSION@-Linux         Linux x86-64，雙擊或在終端機執行 ./DexmartHMI-@VERSION@-Linux。
                                     複製到別台後若不能執行：右鍵 → 內容 → 勾選「可執行」，或 chmod +x。
  driverlist/                        A_HMI 參數檔（.mdi2 參數、.ddi2 監視／診斷）。新韌體：把它的兩個檔放進來，重新連線。
  99-dexmart-soulde.rules            Linux 用 SOULDE USB2CAN 時的權限規則（見下）。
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
    Linux：先裝一次權限規則，之後任何帳號都能開：
      sudo cp 99-dexmart-soulde.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger
    沒裝時會顯示 permission denied 和這行指令。通道寫 /dev/ttyACM0@1。
  gs_usb（InnoMaker、candleLight）
    Windows：第一次用 Zadig 把轉接器綁成 WinUSB。介面選 gs_usb。
    Linux：介面選 socketcan，先 sudo ip link set can0 type can bitrate 1000000 && sudo ip link set can0 up
  「偵測通道與 Node」會掃 node 1–32 並帶入；按 OK，再按「✔」連線。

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
