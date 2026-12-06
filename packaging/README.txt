Dexmart HMI @VERSION@
Dexmart 馬達驅動器的參數、監視、診斷與控制（MIT、CiA 402、Multi-Drive、Net IO）工具。
程式只看驅動器，不看馬達型號：驅動器用的是本公司發布過的參數檔就能控制，馬達可以是你自己的。授權條款見 LICENSE。

快速開始
  執行 Dexmart_hmi_setup.exe（版本 @VERSION@），按「是」允許系統管理員權限，選擇安裝位置。
  會一起裝好 gs_usb 轉接器（InnoMaker／candleLight）的 WinUSB 驅動，不用 Zadig；裝完從開始選單或安裝資料夾開啟。
  安裝檔沒有程式碼簽章：若出現「Windows 已保護您的電腦」，按「其他資訊」→「仍要執行」。
  接好轉接器、CAN 線，驅動器上電，再開程式。程式開啟時不會自動連線：
  第一次使用先按「⚙ 連線設定」選介面、通道與 Node，按 OK，再按工具列的「✔」連線；之後按「✔」就用上次的設定。
  只提供 Windows 版（Windows 10/11 x64），不提供 Linux 版。

安裝資料夾裡的檔案
  DexmartHMI.exe                     Windows 10/11 x64，不需安裝 Python。
  _internal/                         程式本身需要的檔案，不要移動或刪除。
  driverlist/                        A_HMI 參數檔（.mdi2 參數、.ddi2 監視／診斷），每個驅動器系列一個資料夾（例如 OMS2MD1/）。
                                     新韌體：把它的兩個檔放進該系列的資料夾，或直接放在 driverlist/，重新連線。
                                     同一個檔不能放兩份（例如新版解壓縮到舊資料夾上）：程式會拒用全部參數檔。換版時整個 driverlist/ 換掉。
                                     注意：每次執行 Setup.exe（升級或重裝）都會清空 driverlist/ 與 eds/，自己放進去的檔案先另存備份，裝完再放回。
  eds/                               CANopen EDS 檔（物件字典），OD 分頁使用，也可匯入自己的 CANopen 工具。新韌體：把它的 .eds 放進來，重新連線。
  DexmartHMI-Manual.pdf              使用說明書（介面、操作步驟、緊急處置、已知限制）。先讀第 6 章開頭的安全注意事項。
  driver/                            WinUSB 驅動（安裝時已選「安裝 WinUSB 驅動」就已裝好）。
  third-party-sources/               Windows 版內含的 LGPL 元件（python-can、libusb）原始碼，說明見其中的 README.txt。

能做什麼（依參數檔）
  同型號的 .mdi2 和 .ddi2 都在   全部：參數讀寫、監視、診斷、MIT、Multi-Drive、CiA 402、Net IO
  只有 .mdi2                    只能讀寫參數
  沒有對應的 .mdi2               只能讀取
  只看驅動器：馬達型號與 device name 不影響。參數檔要是已發行的檔案才能控制。
  力矩上限是驅動器自己的值：MIT 用 T_MAX（RAM 07-25），CiA 402 力矩用 6072h（是 0 或讀不到時拒絕）。
  進階 → 進階設定與 A_HMI 相同：驅動器型號（參數說明檔的型號與版本，預設 Auto）、存取等級、進階工具。
  存取等級 0（預設）看不到也不能改工程級參數；密碼與 A_HMI 相同，按 Ok 時等級也會寫入驅動器。詳見說明書 7.2。
  檔名不限，程式看檔頭的 Model／FW／Version 對韌體版號。

轉接器
  gs_usb（InnoMaker、candleLight）
    Windows：Setup.exe 安裝時已綁好 WinUSB（沒勾驅動時重新執行安裝檔並勾選）。介面選 gs_usb（預設）。
  UART（USB 轉 RS-485，1.6.0 起；與 A_HMI 相同的 Modbus RTU／ASCII）
    「⚙ 連線設定」的介面選「UART（RS-485）」，選序列埠，鮑率 115200、站號 255（與 A_HMI 預設相同），按 OK 再按「✔」。
    一個序列埠連一台驅動器。可用：參數、參數檔、監視、診斷、Net IO、Multi-Drive／Lite、Mini-Master、進階設定。
    MIT 與 CiA 402 需要 CAN。選 Modbus ASCII 時會自動改成 8、N、1（驅動器的 09-18 要先改成 ASCII 並斷電重開）。
    同一個序列埠不能同時給 A_HMI 和本程式用。細節見說明書 2.5。
  按「✔」時只讀取連線設定裡填的 Node（預設 6）。gs_usb 送不出去或沒有 Node 回應時，程式自動搜尋所有 gs_usb 通道，
  找到的驅動器列出來，按 OK 才連線。
  不知道通訊設定時：「⚙ 連線設定」→「自動搜尋」會試每個通道與通訊設定，找到後列出結果，按 OK 才連線。

連不上時（依序檢查）
  1. 找不到轉接器：換 USB 孔或線，拔插一次。
     gs_usb：在裝置管理員確認轉接器用的是 WinUSB 驅動（不是時重新執行安裝檔並勾選驅動）。換了 USB 孔，可能要重綁一次。
     gs_usb 開不起來：WinUSB 同時只給一個程式用，先關掉其他 CAN 工具。
  2. is in use by another program：轉接器同時只能一個程式開。關掉其他 HMI、A_HMI、CAN 工具，或拔插 USB。
  3. 轉接器有開，但掃不到 node：
     - 驅動器有上電嗎？
     - 通道對嗎？接了兩支轉接器時，用「自動搜尋」找出馬達在哪一個。
     - CAN_H／CAN_L 有沒有接反？線要接牢。匯流排兩端各要一個 120 Ω 終端。
     - 驅動器的 CAN 速率要是 1 Mbps。
  4. 以上都對還是沒回應：先拔插轉接器 USB，再把驅動器斷電重開，然後重新連線。
  5. 還是不行：用 幫助 → 匯出診斷包…，把 zip 連同操作步驟交給 Dexmart（聯絡方式見下方「聯絡我們」）。

試用與設定
  全部命令列參數：--help。
  設定檔：%APPDATA%\dexmart_hmi\settings.json。出問題可刪掉。
  檢視 → 驅動器資料列出使用的參數說明檔與來源、外部參數檔資料夾與參數檔的問題。
  日誌：%APPDATA%\dexmart_hmi\logs\，每天一檔，保留 14 天。
  回報問題：幫助 → 匯出診斷包…，把存出的 zip（日誌、設定、版本與各 node 的識別資訊）連同操作步驟寄給 Dexmart（見「聯絡我們」）。

安全
  緊急處置：1. 立即切斷馬達電源。2. 按 ■ 或 Esc（對全部馬達送停止，釋放扭力）。
  ■／Esc 只送停止命令，不是硬體急停：必須能隨時切斷馬達電源。Esc 在任何視窗都是緊急停止。
  下列情況 ■／Esc 可能停不住，只能斷電：不是這次連線開啟的 Net IO 運轉；程式當掉或 CAN 斷線後的 CiA 402 力矩模式
  （驅動器保持最後的力矩）；轉接器被拔掉；程式跳出「停止命令沒有送出／沒有確認」的訊息。
  讓馬達出力前，確認機構與負載安全；有負載時，停止會讓負載落下。
  力矩模式（CiA 402 的 PT）不保持位置：Enable 後軸可以自由轉動，「歸零」只放掉力矩，不煞車。
  每個控制視窗的標題與確認框的第一行都寫出 Node：按「是」之前先確認是要動的那一顆。
  寫入 EEP 前會先詢問；寫入整個參數檔前會先備份驅動器的 EEP（設定資料夾的 backups/）。
  尚未在實機測試：有負載、三顆以上同時 MIT、新版參數檔的驅動板、外部 driverlist 資料夾。
  第一次使用先只讀取，再空載、低速、低力矩測試。已知限制見 DexmartHMI-Manual.pdf 第 8 章。

聯絡我們
  https://www.dexmart.com.tw/contact
