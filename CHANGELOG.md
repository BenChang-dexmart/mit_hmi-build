# 變更紀錄

## 未發布

### 新增

- **診斷頁 OP Data 的 Table03 列直接從診斷頁修改參數，像 A_HMI**（使用者 2026-11-25）：目標速度、Duty 輸出、加速度時間、減速度時間、轉矩限制的「來源」欄不再固定顯示 `Table03`，而是照 A_HMI 的 `ReadOpTable` 規則（`tmDiagOPTableLookUpCode85`）依驅動器目前的控制模式（Diag07）、轉速（Duty）設定方法（Diag08）與 Digital Num.（Diag09）解讀：顯示參數檔指出的參數（例如「參數 03-05」，藍色），雙擊開同一個小算盤修改（控制中拒絕、存取等級、範圍檢查、確認都沒變）；Digital Num. 改變時來源欄與雙擊開啟的參數一起改。規則的結果也可能是「Analog X」「XH」「Cia402」「MIT_Mode」（這個值不是由參數決定）或「NA」（A_HMI 的規則對這一列查表的結果，不代表數值不存在）。參數檔對目前模式沒有定義（例如 OMS2MD1 V0100 沒有 MIT 模式的表，A_HMI 顯示「?」）、所指參數不在這顆驅動器的參數表裡、或檔案寫法與 A_HMI 的讀法對不上（C05IDA1 V0300、F02MDB V0203／V0300／V0400；I04VDU1 V0503、J06VDU1 V0204 有空的儲存格）的列，維持原來的提示；所指參數在 `.mdi2` 標為保留時（例如 OMS2MD1 V0100 的 03-17～03-20）顯示參數但不是藍色、雙擊只提示；讀取失敗時來源欄回到 `Table03`，直到下一次讀到；換「驅動器型號」時，同一軸另開的監視／診斷視窗與開著的小算盤會關閉（它們的列、連結、名稱與範圍來自舊檔），需要時再開；換檔前按下確定、還在排隊的小算盤寫入不會送出（參數頁開的小算盤也一樣，以前會用新檔寫入舊畫面上的參數）；`.ddi2` 的 Diag 描述含引號內換行時整個參數檔仍可載入（那一列維持提示；用到它的值的列也維持提示，因為 A_HMI 讀不到它的位址）。MIT 執行中，小算盤與診斷頁的拒絕訊息顯示在狀態列，不跳出對話框；診斷頁雙擊參數列不開小算盤（狀態列提示先停止 MIT）。SDK：`Motor.write_raw(..., driver=)` 在寫入的同一把鎖內確認參數檔仍是呼叫端顯示的那一個；每個參數寫入（`write_raw`、`write_param`、`write_many`）都在這把鎖內、照當下使用的參數檔檢查範圍與遮罩，所以換檔後才送出的寫入不會用舊檔較寬的範圍，換過檔的 `driver=` 寫入一律回報「參數檔已改變」；語言重新載入的讀檔與換檔整段在這把鎖內，不會把剛換的「驅動器型號」（或切回 Auto）蓋回舊檔。`Add<n>Diag<m>` 的 n 本身超出 C++ int 時照 A_HMI 不解讀。`.ddi2` 的 Code 照 A_HMI 只讀第二行；最後一個表格沒有 TableEnd 就到 DataEnd 時不解讀。SDK：`.ddi2` 的 Tables 與 Digital* 清單、`DiagItem.function`／`arguments` 由 `driverlist` 讀入，`optable.resolve_op_source` 是不碰 Tk 的純函式，`Motor.read_diagnosis` 的 `DiagReading.resolved` 帶出結果；英文介面顯示 `Parameter 03-05`。只在模擬下測過（`docs/ACCEPTANCE.md` 步驟 45）。
- **UART 介面標籤改為「UART」**：原「UART（RS-485）」已過時——UART 也支援 RS-232，名稱現在只顯示協議名稱，接線方式由下方的選項決定。
- **連線設定：RS-232 / RS-485 改為兩個並排的選項按鈕**：原勾選框（RS485）改成「RS-232」與「RS-485」兩個選項按鈕，標籤「RS-232 / RS-485」；選 RS-232 時站號欄停用（固定站號 17），與原邏輯相同；只在模擬下測過。
- **日誌視窗加入「匯出日誌…」**（幫助 → 檢視日誌 → 匯出日誌…）：可匯出「本次連線」或「日期範圍」的日誌行到 `.log` 檔；「本次連線」依最近一次 `log.session_start` 過濾；「日期範圍」在月曆上點兩個日期選 `hmi-YYYYMMDD.log` 檔（粗體日期有日誌檔），附快速選按鈕（近 3 天、近 7 天、近 30 天）；未連線時「本次連線」停用；只在模擬下測過。

## 1.7.1 — 2026-11-19（預先發行版）

1.7.0 加上當天實機驗收發現的修正。1.7.0 只打了 tag，沒有發布安裝檔（建置時 GitHub Actions 的儲存額度已滿），所以 1.7.1 是第一個含下列 1.7.0 內容的安裝檔。Windows 上的項目還沒有實機驗收，見 `docs/GO_LIVE_1.7.0.md`；1.6.1 仍是正式版。

### 修正

- **01-11 寫入 EEP 之後，要重新上電（或 Configure）才能 Enable**（2026-11-19 實機，`docs/ACCEPTANCE.md` 步驟 42 (p)）：操作員把兩顆 PJI106 的 01-11 寫入 EEP = 6 後沒有重新上電就按 MIT Enable。驅動器的 RAM 01-11 馬上讀到 6，但仍在上電時的模式運作，對 Enter Motor Mode 沒有回應；程式原本只在寫 RAM 的 01-11 之後擋，所以放行了。現在寫 RAM 或 EEP 都一樣：MIT、Multi-Drive、CiA 402 的控制在 Configure、重置或重新上電之前都被拒絕。同日實機（node 6，韌體 V100b，步驟 42 (r)）：寫入 EEP 後按 Enable 被拒絕，按 Configure 後可以 Enable。
- **驅動器沒有回傳 MIT 回授時，訊息不再是「發生未預期的錯誤」**：改成「驅動器沒有回傳 MIT 回授」，並提示檢查電源與 CAN 線、01-11 改成 6 之後要重新上電。

## 1.7.0 — 2026-11-19（只有 tag，沒有安裝檔）

打 tag 時 MIT 多軸控制（`docs/ACCEPTANCE.md` 步驟 42）與 Windows 上的項目還沒有實機驗收；MIT 多軸控制同一天稍後在 Linux 實機跑過（步驟 42 (p)(q)）。安裝檔從 1.7.1 開始。

### 變更

- **連線設定的「自動搜尋」取代「偵測通道與 Node」**（使用者 2026-11-18：常拿到不知道設定的馬達；`docs/ACCEPTANCE.md` 步驟 43）：不用先知道介面、速率或站號。按一下就依序試每個介面的每個通道：Windows 的 gs_usb 轉接器試 1M、500K、250K、125K、100K；Linux 的 SocketCAN 用系統設定的速率（程式不能改，找不到時列出改速率的指令）；CAN 每個速率一次問完 Node 1～127（原本逐一問 1～32）。每個序列埠分階段搜尋，前一階段都沒找到才進下一階段：① 站號 255（RS-485）、17（RS-232）、1（09-19 出廠值），8N1，RTU 與 ASCII 各 6 種鮑率（9600～230400）；② 站號 1～32；③④ 同樣的站號配上其餘同位元、停止位元、資料位元（RTU 5 種、ASCII 11 種）。四個階段都沒有回應時，詢問是否繼續搜尋站號 33～254（約二十多分鐘，可隨時停止）。站號與格式都由使用者 2026-11-19 提出：255 與 17 只是出廠設定，可能被改掉。搜尋範圍由 `tests/test_search_space.py` 對照全部 DRIVERLIST 檔，之後新增的驅動器系列若有範圍外的設定，測試會失敗。上次的設定先試；每個階段對所有通道都做完，才進下一階段。找到後一律列出結果，使用者按 OK 或 Enter 才連線，因為只憑一次讀取分不出對方是不是驅動器；Modbus exception 與不像 Node 的暫存器值只列為候選，不會結束搜尋。回覆損壞時同一站號多問一次。搜尋中按鈕變成「停止」，視窗不能關閉。只送 SDO／Modbus 讀取，馬達不會動。實機：UART 從錯的 ASCII 9600 開始，2.6 秒找到 RTU 115200 的 node 6（`bench_evidence/20261118-uart-auto-search.jsonl`）；2026-11-19 PJI106 實機（Linux）另外找到 RTU 9600、ASCII 57600 與改成 Node 7 的驅動器（`docs/ACCEPTANCE.md` 步驟 43 (p)）；gs_usb 跨速率搜尋、8N1 以外的 UART 資料格式與站號 33 以上的深度搜尋，都只在模擬下測過。不要在有其他主站正在控制的匯流排上搜尋：錯誤速率的送出會產生錯誤幀。
- **傳輸速率多了 100K，鮑率多了 230400**：驅動器參數 09-22／09-20 支援這兩個值，原本的選單沒有。
- **序列埠清單不再列出沒有硬體的 ttyS**（Linux）：系統為每個 8250 插槽建立 `/dev/ttyS*`，沒有晶片的（sysfs type 0）打不開，原本會出現在清單裡（bench 機 32 個）。
- **參數頁可以搜尋**（使用者 2026-11-18）：表格上方的「搜尋」欄邊打邊找，比對參數編號（`01-29`、`0129`、`1-29` 都可）、Modbus 位址（`011C`）、名稱與說明；符合的列標成橘色並跳到第一筆，下方說明欄同時顯示說明。Enter／▼ 下一筆，Shift+Enter／▲ 上一筆，旁邊顯示第幾筆／共幾筆。離線檢視也能搜尋。存取等級 0 隱藏的參數只比對編號與位址，不會因搜尋露出名稱。在搜尋欄按 Esc 仍是急停，之後才清除搜尋文字。
- **MIT 多軸控制視窗**（工具 → MIT 多軸控制；2026-11-18，只在模擬下測過，`docs/ACCEPTANCE.md` 步驟 42）：勾選要控制的軸，各列填位置、Kp、Kd、前饋力矩；Enable 先對每一軸做完檢查才送第一個 FC（有一軸不通過就都不送），目標位置先設成各軸目前位置；「送出目標」一次更新全部軸；Disable、緊急停止、關窗、斷線都對全部軸送 FD。任一軸送出失敗、看門狗觸發或回授超過 0.1 秒沒更新，全部軸 Disable 並說明是哪一軸。前饋力矩不能超過該型號峰值力矩；多軸與單軸 MIT 合計的送出頻率超過 CAN 匯流排負載 50% 時拒絕（多軸 Enable、單軸 Enable、單軸連續送出都檢查）。多軸控制中的軸，MIT 控制視窗、Multi-Drive、Set Zero、Configure、切換目前軸都會拒絕；在 MIT 控制視窗對它按 Disable 會停下整組。送出頻率用 MIT 控制視窗的 Hz 欄。多軸控制中不能換驅動器型號（換檔會重新載入每個視窗）。拒絕與跳脫的原因寫在視窗內。Enable 的確認框列出每一軸；型號不是由驅動器自動辨識的軸，警告列在最前面，每一軸的回答都寫進日誌。確認之後再檢查一次各軸有沒有被其他視窗占用。Enable 逐軸送 FC 時，已經啟動的軸出錯或看門狗觸發，就不再對下一軸送 FC，全部 Disable。匯流排負載用目前連線的 bitrate 計算（連線中在 ⚙ 改的值要重新連線才算）。**拉桿**（使用者 2026-11-18）：點 Node 號碼選一軸，下方的位置、Kp、Kd、前饋力矩拉桿就調整那一軸，拖動立即套用到該軸（同 MIT 控制視窗）；表格輸入按 Enter 只套用該列，「送出目標」一次套用全部軸。前饋力矩拉桿的範圍是 ±min(5, 該型號峰值力矩)。說明書 6.7。
- **MIT 控制中（單軸或多軸）的拒絕訊息改顯示在狀態列，不再跳出對話框**：Configure、寫參數、Set Zero、參數複製等在控制中被拒絕時（單軸 MIT 視窗自己的 Set Zero 也是），原本跳出警告框，會擋住停止鈕；現在寫在主視窗下方的狀態列（紅字）。CiA 402、Multi-Drive 控制中仍跳框。
- **程式開啟時不再自動連線**（使用者 2026-11-17）：1.2.0 起開啟程式會自動掃描轉接器與 Node 並連線；現在開啟後維持未連線，按 ✔ 才用上次的設定連線（第一次使用先到 ⚙ 按「自動搜尋」）。啟動掃描的程式與它的提示文字一併移除。
- **離線檢視顯示上次連線那顆驅動器的參數檔**：原本沒選過檔案時顯示清單第一個（B01VDU2 V0401）。
- **表格的文字欄可以橫向捲動看完整文字**（參數、監視、診斷、參數檔視窗、多軸總覽）：原本名稱、說明這類欄位跟著視窗寬度截斷，視窗小的時候下方的橫向拉桿捲不到文字結尾。現在這些欄的寬度等於該欄最長的文字，最後一個文字欄另外補滿視窗剩下的寬度。
- **介面語言只剩中文(繁)與 English**（使用者 2026-11-17）：移除簡體中文。設定檔裡存的是簡體時，啟動後回到繁體中文。SDK 仍認得 `_CHS` 的參數檔（不然會被當成重複的中文檔），只是介面不再用。
- **英文介面的參數、監視、診斷文字都是英文**（使用者 2026-11-17；關節模組的驅動器）：原本只有 `OMS2MD1 V0101`、`RMS1MD1 V0101` 有英文檔，其他韌體（`OMS2MD1 V0100`、`OMS1MD1 V0101／V0102`、`OMJ1MD1 V0100／V0101`、`OM11MD1 V0102`、`OM21MD1 V0101`）在英文介面仍顯示中文。現在這 7 個韌體各加一組英文檔（.mdi2、.ddi2）：由它自己的中文檔逐列產生，數值、範圍、位址、列的位置都不變，只換文字。文字取自同系列既有的英文檔（中文完全相同的句子），剩下 35 句自行翻譯（清單在 `scripts/gen_driverlist_en.py`）。這些英文檔不是 RD 提供的。
- 英文介面下，診斷頁的「來源」欄（例如 Parameter 01-11）與 01-11、09-19 的 MIT 附註也顯示英文；既有英文檔裡殘留的中文（引數2～5、保留）改成英文。
- **其他系列的驅動器在英文介面也顯示英文**（使用者 2026-11-17：離線檢視選到其他系列的參數檔仍是中文）：內建 112 個韌體中 88 個沒有英文檔，現在各加一組（.mdi2、.ddi2），做法同上：由它自己的中文檔逐列產生，數值、範圍、位址、列的位置都不變。文字取自既有英文檔裡中文完全相同、數字也相同的句子；其餘 1003 句自行翻譯（`scripts/driverlist_en.json`），**RD 尚未審過**。RD 的英文檔有些句子的數字與中文不同（描述的是別的韌體），這些句子不沿用。RD 自己的 17 個英文檔裡殘留的中文（引數1～5、保留、單位等）也改成英文。測試檢查每個內建韌體在英文介面沒有中文。
- 離線檢視記住的參數檔不再因為切換語言而跳回清單第一個。
- **Net IO 視窗每列顯示輸入編號**（X0～X14；使用者 2026-11-17）：送出的確認框也寫出編號（例如 `X7 CCW-LIMIT`）。
- **CiA 402 Homing method 1、2、3 實機通過，以 Net IO 的輸入當限位與原點開關**（2026-11-17，PJI106，空載，`docs/ACCEPTANCE.md`「步驟 37」）：09-xx = 26（CCW-LIMIT，負限位）、25（CW-LIMIT，正限位）、27（HOME，原點開關），01-11 = 5；驅動器只在 01-11 = 5 時把這些輸入回報在 60FDh。往開關方向走，開關 ON 反轉，OFF 之後停在第一個 Z 相。其中一次 method 1 在開關 ON 時停住 41 秒，原因未知（`docs/COMPANY_QUESTIONS.md` C-9）。Homing 確認框對 method 1、2、3 寫出開關與方向；4～30 仍標未測。
- **Mini-Master 可以執行 A_HMI 的指令清單（.CL）**（2026-11-17；只在模擬下測過，`docs/ACCEPTANCE.md` 步驟 41）：「執行指令清單…」「循環」「停止執行」。檔案一行一個 `CMD 幀` 或 `DELAY 毫秒`；CAN 用 cansend 寫法，UART 用 16 進位位元組。和 A_HMI 不同的地方：執行前整個檔案先過送出規則（只送讀取與停止），有一行不合就整個不送；每一幀等到回覆才送下一幀，失敗就停在那一行；看不懂的行會被拒絕（A_HMI 會重送上一行）。
- **CiA 402 視窗的 Homing 加上逾時與行程上限**（2026-11-17，`docs/ACCEPTANCE.md` 步驟 38）：限制欄多兩項「Homing 逾時 (秒)」（預設 120）與「Homing 行程上限 (inc)」（預設 200000）。開始 Homing 後超過時間，或找到原點前離開始位置超過行程上限，程式送出 Quick stop 並跳出訊息；確認框寫出這兩個數值。method 37 不轉，不套用。同一次 Enable 內第二次 Homing（37 除外）會被拒絕，要先 Disable voltage 再 Enable：實機上驅動器的完成位元（6041h bit 12）會留著，第二次 method 1 沒有行程保護，走了 307000 inc。實機（步驟 38）：行程上限與逾時都送出 Quick stop、馬達停下。起因：實機 method 1 在開關訊號送出前空轉了 191800 inc。保護在視窗的輪詢裡執行（約 0.2 秒一次），視窗關著、程式關閉或 CAN 斷線時沒有作用。
- 使用說明書：6.2 加「沒有實體開關時的 Homing」；6.3 的輸入功能表加 25、26、27；第 8 章拿掉「驅動器只支援代碼 1、2、5、6」（找不到出處，與實機不符）；Mini-Master 存檔只保留最後 200000 幀。

### 修正

- **MIT 控制視窗：Enable 確認框開著時按 Esc，再按「是」，馬達仍會激磁**（1.6.1 以前都有；2026-11-18 審查發現，只在模擬下測過）：急停的計數在確認之後才記下，Esc 之後的「是」照樣送 FC 並開始連續送出。現在確認框開著時發生的急停一律取消這次 Enable。多軸控制視窗用同樣的檢查。
- **MIT 控制視窗的滑桿不再接受鍵盤焦點**（2026-11-18 審查發現）：在數值欄按 Tab 可能跳到滑桿，此時按 End 或 Home 會把目標直接設成範圍端點（位置 ±12 rad），方向鍵一次 ±1。現在滑桿只能用滑鼠拖，數值用輸入欄調整。多軸控制視窗的拉桿相同，且在 Enable 尚未完成時停用（那時拖動只會改欄位，不會送出）。
- 開啟檔案的對話框不再列出 .PEL2、.PEL：這兩種檔一直無法載入（只支援 .PELB）。說明書同步修正。
- **英文介面的參數名稱錯列**（2026-11-17，1.5.0 起）：內建的 `OMS2MD1_V0101_Note_EN.mdi2` 群組 02～06 的名稱與說明比參數早一列（02-01「調速上限」顯示成 Speed Control Lower Limit），`RMS1MD1_V0101_Note_EN.mdi2` 的群組 05、06、09 晚一到兩列，群組 04、07、09 的標題列不是群組編號。兩個檔已對回各自的列（只動名稱與說明兩欄；數值、範圍、位址本來就取自中文檔，不受影響）。`OMS2MD1_V0101_Note_EN.ddi2` 的通訊錯誤 1～10 也早一列，一併改正。只影響英文介面與韌體 `OMS2MD1 V0101`、`RMS1MD1 V0101`。
- SDK：套用其他語言的參數檔時，群組標題列不是群組編號、或中文檔保留的參數在該語言檔有名稱，整個群組維持中文（`driverlist.misaligned_groups`）。外部 `driverlist/` 資料夾的檔也適用；標題列正確、又沒有跨過保留列的錯位偵測不到。測試檢查所有內建的翻譯檔。
- RD 2026-11-14 的 DRIVERLIST（`tech file/DRIVERLIST`）與內建相比只有 7 個英文檔不同、多一組英文檔，其餘 251 個檔相同。收進來的：`I04VDU1_V0503_Note_EN`（.mdi2、.ddi2，重新翻譯並補齊原本標成保留的項目）、新增的 `M01VDU1_V0301_Note_EN`（.mdi2、.ddi2）、`OMS2MD1_V0101_Note_EN.mdi2` 的群組 06。沒有收的：`J06VDU1_V0203`、`J06VDU1_V0204` 的新英文檔（多個群組錯列，內建的舊版沒有）、`I01SMD1`（.mdi2 仍有 `#REF!`）、`MDI/` 的舊格式檔。

## 1.6.1 — 2026-11-16

1.6.0 加上 2026-11-16 在 PJI106 實機（一顆，之後兩顆）逐項補測的結果與修正。最重要的一項：1.6.0 按緊急停止停不住 Net IO 啟動的運轉。

### 新功能與修正

- 使用說明書 Revision 1.4：Homing、力矩模式與 05-23、Fault reset、Net IO 與緊急停止、Multi-Drive 的準備、離線的 Node、小算盤的寫入對象、進階工具的實機結果、第 8 章的驗證範圍。
- CiA 402 Homing（實機 2026-11-16，PJI106，`docs/ACCEPTANCE.md`「步驟 22」）：method 33、34（只找編碼器 Z 相）通過：33 往負方向、34 往正方向，最多約一圈馬達，找到後回到 Z 相並把位置歸零。以 bench 腳本執行（歸原速度 10000 inc/s）。HMI 視窗（vmax 1000）：35 被擋下、33 與 34 完成；33／34 用「找零點」的速度 vmax ÷ 4（實測 248 inc/s），34 走約 17700 inc 用了 73 秒。確認框現在會寫出這個速度與最長時間。
- HMI Homing 面板：Enable 時讀驅動器支援的 method（60E3h），不在清單內的 method（例如 15、16、35）不送出並列出可用的；確認框依 method 寫出動作（37 不轉；33／34 轉動找 Z 相；1～30 要接開關、未實機測過、沒接開關會一直轉）。SDK：`Cia402.homing_methods()`。
- `bench_operator.py cia402-homing`：行程保護拿歸零後的位置跟歸零前的起點相減，起點離 0 很遠時（實機 179964）在找到原點後誤送 Quick stop。改成驅動器已回報找到原點時不比行程。
- 驅動器的 CAN 通訊逾時（05-23）在 CiA 402 下的實機結果（2026-11-16，PJI106，PV 2000 inc/s，05-23 = 500 ms，`docs/ACCEPTANCE.md`「步驟 31」）：只有 SDO 輪詢時不觸發；完全沒有 frame 1.5 秒內觸發，EMCY 8100h、alarm 21、fault，馬達停止；NMT reset node 清掉警報。力矩模式（PT，50‰）下強制結束 HMI：約 0.5 秒後同樣進入 alarm 21 並停下，6071h 仍留著 50。HMI 還沒有使用這個保護；說明書力矩模式的注意事項加上 05-23 的說明。
- **緊急停止、中斷連線與關閉程式現在會把 Net IO 設為 OFF**（實機 2026-11-16，PJI106，CAN）：Net IO 的 FWD 轉動中按 Esc 五次，FD 都送出，馬達沒有停；「全部取消」才停。SDK：`Motor.write_net_io()` 登記一個停止動作，`Controller.close()`／`run_stops()` 在 FD 之後把 3014h 寫成 0（09-16 不是 0 時不寫並回報；不是這次連線寫的不動）。HMI 停止後重讀 Net IO 視窗。改完後實機重測：Esc 與中斷連線都停下。
- HMI 日誌：Net IO 寫入記錄 X 的值，參數寫入記錄目標（RAM／EEP）與數值；控制中被拒絕的動作（Configure、寫參數、Set Zero）也記錄。
- 存取等級與進階設定在實機看過一次（`docs/ACCEPTANCE.md`「步驟 33 實機」等）：等級 0／3 的切換與寫入驅動器、清除異常紀錄、驅動器型號改選、清除警告紀錄（300Ah = 0025h，驅動器接受）。參數回復預設（0020h）與 IO 功能回復預設（0021h）驅動器也接受：參數回復預設立刻把 RAM 與 EEP 寫回預設值，在 PJI106 上改掉的是控制模式 01-11、位置校正值 01-24 與 Node ID 09-19（重置後才以新的 Node ID 回應）。
- 2026-11-12 加的保護在實機看過一次（`docs/ACCEPTANCE.md`「步驟 32 實機」）：EEP 寫入確認、參數檔寫入前的備份、MIT 與 CiA 402 控制中的拒絕、確認框的 Node／型號、斷電時的錯誤訊息，都通過。
- 兩顆 PJI106 實機（2026-11-16，node 3、6，空載）：切換目前軸後視窗標題與確認框跟著換；存取等級寫入兩顆；Multi-Drive 視窗兩軸的 CS、CMR、CMA、全部 ISTOP；兩顆用不同視窗同時運轉時按緊急停止都停下（Multi-Drive 加 Net IO、Multi-Drive 加 MIT）；MIT 控制中不能切換軸；一顆斷電時另一顆照常更新，電源接回後自己恢復。EEP 01-11 = 6 的驅動器也只改 RAM 01-11 = 2 加 Configure 就能用 Multi-Drive。
- 日誌補記：MIT Enable 失敗的原因、節點離線與恢復連線。
- **不開多軸總覽也追蹤每顆馬達是否在線**（兩顆實機 2026-11-16：斷電的 Node 仍算在線、可以切過去；連線時沒回應的 Node 不會自己恢復）。連線兩顆以上時每 2 秒確認一顆，離線的每 10 秒重試一顆；控制中暫停。離線的不是目前軸時，左下角的連線狀態不再變成 Time Out，改顯示「Node n 沒有回應，標為離線」。兩顆 PJI106 實機通過（`docs/ACCEPTANCE.md`「步驟 36 實機」）；兩顆同時離線時的輪流重試只在模擬下測過。
- **PT／CST 的 Enable 要求 05-23（CAN 通訊逾時）不是 0**（使用者 2026-11-16）：力矩模式的限速在本程式裡，程式關閉或 CAN 斷線時驅動器會保持最後的力矩；05-23 = 500 時驅動器約 0.5 秒後自己停下（實機）。實機：05-23 = 0 時 CST Enable 被拒絕，設成 500 加 Configure 後可以 Enable。程式只能讀到 05-23 已寫入，讀不到 Configure 是否做過。05-23 建議只寫 Ram：實機上 Duty 模式（01-11 = 1）、05-23 = 500 時，沒有 Enable、只是中斷連線也進 alarm 21。
- 小算盤的寫入對象沿用上一次寫入時選的（程式啟動時是「數值」）：實機 7 次要寫 RAM 有 5 次寫進了 EEP。實機通過；啟動後的第一次寫入仍預設「數值」。
- HMI Multi-Drive 視窗的位置指令（實機 2026-11-16，PJI106 單軸）：CS、CMR、CMA、IMR 通過。EEP 01-11 = 1 的驅動器只改 RAM 01-11 = 2 加 Configure 就能用 Multi-Drive（說明書 6.5 補上）。
- CiA 402 視窗的「Fault reset」：還沒 Prepare 時提示「請先 Prepare」（原本顯示 SDK 的錯誤文字）。
- 通訊逾時警報（alarm 21）的解除（實機 2026-11-16）：CiA 402 的 Fault reset 可以解除，之後能再 Enable 運轉；Alarm Reset（R）不行。沒有 Enable 時，沒有通訊也不會觸發。Alarm Reset 的確認框與說明書照這個改。
- HMI PT／CST 負方向（−50‰，實機 2026-11-16，PJI106 node 6）通過。這一台正負方向都約 25000 inc/s（另一台是 90000）：介面與說明書的參考值改成 25000～90000 inc/s，並不再寫「會加速到速度上限並維持」。
- `bench_operator.py cia402-comm-timeout`：接受「RAM 01-11 = 5、EEP 是別的模式」；reset node 後驅動器回到 EEP 的模式時，收尾只看警報字（原本等 switch_on_disabled，誤報失敗）。
- 使用說明書 8.1：「存取等級寫入驅動器」的說明在 1.6.0 被驗證範圍的文字蓋掉，8.2 仍寫 UART 上沒寫過；兩處改正。「存取等級」一列不再寫「CAN 版只在程式內生效」（1.5.0 起就會寫入驅動器）。

## 1.6.0 — 2026-11-16

### 新功能

- UART 連線（USB 轉 RS-485，照 A_HMI V3.02 搬入，使用者 2026-11-13）：連線設定的「介面」多了「UART（RS-485）」，欄位同 A_HMI：序列埠、鮑率（預設 115200）、資料位元 7／8、同位 N／E／O、停止位元 1／2、通訊協議 Modbus RTU／Modbus ASCII、RS485 勾選與站號（Slave ID，預設 255，同 A_HMI 隨附的 Init.txt；不勾 RS485 時固定用 17）。一個序列埠只連一台驅動器，Node 取自驅動器的 09-19。參數讀寫、參數檔、參數複製、監視資料、歷史紀錄、診斷、多軸總覽、Net IO、Configure、Alarm Reset、進階設定（含存取等級與進階工具）都照常使用。MIT 與 CiA 402 需要 CAN，UART 連線時拒絕並說明。啟動時不掃描，直接連設定的序列埠與站號。命令列：`--backend uart --channel COM3 --baud 115200 --protocol rtu --slave 255`（`--rs232` = 站號 17）；`--backend mock-uart` 是模擬。
- UART 上的 Multi-Drive／Multi-Drive Lite：照 A_HMI 送一個廣播幀（站號 0，FC 65h／41h，最多 8 列，每列 SubID、CMD、Data1、Data2），指令表照 A_HMI（Multi-Drive：ISTOP、JGF、JGR、JGS、JG0、FREE、SVON、SVOFF、JG、IMR、MR、MA、CS、CMR、CMA、NULL；Lite：ISTOP、JG、FREE、SVON、SVOFF、RST、EBrake、NULL），SubID 可直接輸入，不勾 Echo = 指令碼加 100（Lite 的 Echo 勾選 = Data2 回傳全部 7 項）。送出與驅動器回傳的位元組以 16 進位列出（回傳格式未知；2026-11-16 起，之前是十進位）。保留 CAN 版的保護（A_HMI 沒有）：運轉指令送出前確認、JG 速度上限、關閉視窗與緊急停止對送過運轉指令的 SubID 送 FREE、全部 ISTOP。
- UART 上的 Mini-Master：照 A_HMI 輸入以空白分開的 16 進位位元組，勾「加檢查碼」時自動加 CRC（RTU）或 `:`、LRC、CR LF（ASCII），送出與收到的位元組以 16 進位顯示，和輸入相同（可改以字元顯示；2026-11-16 起，之前是十進位）。只送讀取（FC3）與每一列都是停止指令的 Multi-Drive／Lite 幀，與 CAN 版相同；A_HMI 什麼都送。
- UART 上的 Reset Drive：照 A_HMI 送 DTR 脈衝（A_HMI 不確認，本程式先確認）。只有 A／B 兩線的 USB 轉 RS-485 轉接器上沒有作用（2026-11-16 實機：DTR 沒有接到驅動器，要斷電重開）。
- UART 上沒有通用的停止命令：緊急停止對 Multi-Drive 視窗送過運轉指令的 SubID 送 FREE，並在狀態列提示 Net IO 要按「全部取消」，必要時切斷電源。
- SDK：`Controller.uart(port, baudrate, slave=..., protocol="rtu"|"ascii", bytesize, parity, stopbits)`、`Controller.can_frames`、`dexmart.modbus`（FC3／FC6 編解碼、CRC、暫存器對應）、`transport.modbus_serial.ModbusSerialTransport`（把 SDK 的 SDO 讀寫轉成 Modbus：群組一次讀一個區塊、寫入用 FC6、300Ah 命令寫到 0A00h＋命令碼、Modbus 例外變成 SDO abort、沒有回應或回覆不對就當成逾時、讀取多試一次、寫入不重送）、`transport.mock.MockSerialPort`；`ModbusSerialTransport.send_raw()`（Mini-Master、Multi-Drive）與 `pulse_dtr()`；`modbus.multidrive_body()`、`ascii_frame()`。ASCII 模式的識別字串照 A_HMI 讀（字元直接放在資料欄，每個暫存器 4 個字元）。第一次通訊讀 8000h（COM 碼決定區塊大小與識別字串的讀法）；回覆跟請求一模一樣時判定為轉接器回音或 TXD／RXD 短路，之後所有通訊都拒絕（避免把回音當成寫入成功）。pyserial 是選用套件，Windows 安裝檔與 .deb 已內含。
- 連線設定選 Modbus ASCII 時，資料位元、同位、停止位元自動改成 8、N、1（PJI 驅動器的 ASCII 是 8N1，7 位元的設定不會回應；2026-11-16 實機）。之後仍可手動修改。
- UART 修正（2026-11-16 實機壓力測試）：一筆請求沒收到完整回覆後，下一筆先等線路安靜 50 ms 再送，避免把晚到的舊回覆當成答案（實機 50 次中 17 次讀錯，修正只在模擬下驗證）；連不上時（鮑率、站號、通訊協議不對）提示檢查 RS-485 線、站號、鮑率與通訊協議，不再顯示「轉接器或 CAN 介面出錯」；Linux 的序列埠清單用 `/dev/serial/by-id/` 的固定名稱（USB 重插後 ttyACM0 會變 ttyACM1）；連線狀態改變（逾時、轉接器錯誤、恢復）寫入日誌。
- 幫助 → 檢視日誌：在 HMI 裡看今天的日誌（最新的在最下面），可重新整理或開啟日誌資料夾。
- 使用說明書 Revision 1.3：2.5 UART 連線、8.2 改成 UART 的實機範圍（Linux 測過，Windows 還沒）、2.4 的 CAN 介面狀態、7.4 檢視日誌。`README.md` 與免安裝版 `README.txt` 補上 UART。
- **UART 實機**（`docs/ACCEPTANCE.md` 步驟 35，PJI106，2026-11-16）：連線、全部參數與監視資料的讀取（與 CAN 逐項比對）、參數寫入、Configure、Net IO、存取等級、Mini-Master、Multi-Drive／Lite（空載）、動態資料頁切換、Modbus ASCII（驅動器 09-18 要斷電重開才生效，ASCII 也是 8N1）通過；Reset Drive（DTR）在只有 A／B 兩線的轉接器上沒有作用（要斷電重開）；RS232（站號 17）還沒測。

### 修正與改進（2026-11-16，只在模擬下測過）

- 連線設定的「偵測通道與 Node」改在背景執行：掃描期間（每個通道最多約 3 秒）視窗不再沒有反應；掃描占用轉接器，期間視窗不能關閉、OK 無效，偵測按鈕停用。傳輸速率欄位填錯時跳提示，不再是程式錯誤。
- Linux（SocketCAN）：連線狀態改變時讀 CAN 介面的狀態（`ip -details link show`）寫進日誌的 `link` 行（`can_state`）。介面是 BUS-OFF 時，狀態列直接顯示要執行的指令（`sudo ip link set can0 down && sudo ip link set can0 up`）；ERROR-PASSIVE 只記錄。程式沒有權限自己重新啟動介面。Windows 的 gs_usb 讀不到介面狀態。
- 測試：`test_cia402_pt_ramps_the_torque` 改成依每一筆寫入的時間檢查斜率（之前假設剛好 0.3 秒，電腦忙的時候偶爾得到 61 > 60）。
- 測試：`test_cia402_halt_while_a_torque_is_on_zeroes_it` 改成等 Halt 送出（Halt 與力矩歸零在不同執行緒，誰先完成不一定；單獨跑三次失敗過一次）。
- `scripts/check.sh` 不帶參數時把測試分成兩個行程同時跑（HMI 視窗測試、其餘）：全套由 10 分 40 秒降到 5 分 20 秒。CI 不變。

### 修正（2026-11-13 全專案審查，只在模擬下測過）

- Multi-Drive：JG 等其他工作（參數寫入、PDO 讀取）結束的期間送出的 FREE／ISTOP 沒有被算到，匯流排上變成停止之後才送出 JG。現在等待期間有停止就不送出運轉指令。
- CiA 402 Basic Joint Control：07-21／07-22（Kp／Ks）的寫入可以插在 Enable 的增益檢查與 Enable Operation 之間。現在檢查與寫入、檢查與 Enable 各自一次完成。
- `send_rpdo`：對應到 6060h（模式）的 RPDO 也要先 `cia402().prepare()`，停止之後拒絕。RPDO 仍可在運轉中改模式，驅動器的反應未知。
- Net IO：「全部取消」不再被緊急停止從佇列丟掉或拒絕；送出還在路上時不能切換軸、語言或驅動器型號；Net IO 仍讓馬達運轉時不能切換語言。
- UART：Modbus ASCII 下線上一直有位元組但沒有結尾時，讀取不逾時且佔住線路，停止命令送不出去；RTU 也改成每次都檢查期限。
- UART：Multi-Drive／Lite 的運轉指令要通過控制條件（與 CAN 相同）；停止的補送改用送出當時的連線；Mini-Master 的停止廣播立刻送出，不排在其他工作後面。
- UART：連線後 MIT 與 CiA 402 視窗會真的關閉（之前只隱藏，仍一直讀 6041h）；啟動時自動連線失敗只顯示在狀態列；COM 碼 83／84 的驅動器名稱是空白時不再把韌體字串當成名稱。
- SDK：UART 連線上 `Motor.prepare()`、`cia402().prepare()`、`multidrive().prepare()` 直接拒絕（之前到送第一幀才失敗）；`send_raw()` 無回應時丟 `OSError`。
- 參數檔：`params.json` 的控制模式選單、寫入遮罩與單位換算只套用在關節模組的參數檔（OMS1／OMS2／OMJ1／OM11／OM21／RMS1）。其他系列同編號的參數意義不同（例如 B01VDU2 的 01-11 是時間），之前會被拒絕寫入或換算錯誤；它們的保留列改用驅動器自己的上下限。
- 參數複製：目標軸正由 MIT、CiA 402 或 Multi-Drive 控制時拒絕。
- MIT「送一幀」：排隊期間按了 Disable 或停止就不送出。
- 更新間隔欄位輸入 inf 不再讓參數頁停止更新；檔案視窗在比較途中關閉不再跳出程式錯誤；緊急停止丟掉的預設值／上下限讀取會再讀一次。

## 1.5.1 — 2026-11-16

分支 `release-1.5`：1.5.0 加上這一項修正（只有 CAN）。1.6.0 也包含。

### 修正

- Windows 開程式或按「偵測通道與 Node」時，gs_usb 一直出現 `[Errno 13] Access denied (insufficient permissions)`，沒有其他程式占用也一樣。原因：列出轉接器時讀產品名稱、以及關閉連線時，pyusb 開的 USB handle 都沒有關，而 WinUSB 一個轉接器只准一個 handle。現在列完轉接器、關閉連線後都會釋放 handle。Windows 實機確認可以連線（2026-11-16）。

## 1.5.0 — 2026-11-12

### 新功能

- CiA 402 視窗開放其他模式：PV、PT、Homing、CSP、CSV、CST（之前只有 PP）。Enable 依所選模式設定（PV 加減速、Homing 速度、PT／CST 先確認有力矩上限）；PV／CSV 送目標速度（不超過 vmax），PT／CST 送目標力矩（新欄位「力矩上限」，預設 100‰，也不超過型號峰值電流），Homing 送 method（預設 37），CSP 在安全窗口內以每 10 ms 一步、每步送 SYNC 的斜坡移動。實機結果見「實機驗證」；PT／CST 在實機不出力。SDK：`Cia402.set_velocity` 也接受 CSV、`set_torque` 也接受 CST；新增 `set_position`（CSP，單步不超過速度上限 × 10 ms）。
- CiA 402 PV／CSV／PT／CST：送出的速度或力矩一直維持到按「歸零」或任何停止（開發期間的 3 秒自動歸零已拿掉）。「歸零」在前一個指令還沒完成時也會送出（排在它後面），不再只跳提示。CiA 402 視窗的提示訊息也寫入日誌。
- 工具 → Multi-Drive、Multi-Drive Lite（照 A_HMI 的兩個視窗）：Step 1 選驅動器數量，Step 2 每列選 SubID（只能選已連線的軸）、Echo、CMD 與 Data，按「傳送指令」依序送出，下方列出送出的指令與驅動器回傳。CAN 上每顆驅動器各送一個 RPDO（CANopen v8 §15、§16.1）。送出前每顆都先檢查（控制條件、RAM 01-11 要是 0／1／2、RPDO mapping），有一顆不通過就整批不送；會讓馬達運轉的指令（SVON、JG、位置指令、NET-IO、ALM-RST）送出前確認一次並列出各軸；JG 要先填速度上限。停止類（ISTOP、FREE、SVOFF、BRAKE）不受任何限制；「全部 ISTOP」立即送出；關閉視窗與緊急停止會對收過運轉指令的驅動器送 FREE。兩個視窗都開著時，一顆驅動器只能從其中一個視窗收運轉指令（另一個視窗要先關閉，關閉時送 FREE）。驅動器的 PDO 對應在上電時依 EEP 01-11 決定：EEP 01-11 = 5 的驅動器要先寫 EEP 01-11 = 2 再重置。
- 工具 → Mini-Master（CAN 版的迷你上控）：顯示匯流排上收到與送出的每一幀；用 cansend 格式輸入（例如 `603#4000100000000000`）。只會送出不會讓馬達運轉的幀：SDO 讀取請求（600h＋Node，第一個位元組 40h）、送給已連線 Node 的 MIT FD、已準備的 Multi-Drive／Lite FREE 與 ISTOP，其他一律拒送並說明原因。這些都經由 SDK 的同一個呼叫送出（SDO 讀取排在 SDK 的 SDO 之間；讀到 segmented 物件時會送 client abort 結束傳輸）。可存成 candump -l 格式的 .log，匯出診斷包時也會附上 `candump.log`。SDK：`Session.tap`（每個收到與送出的幀）。
- 內建參數檔更新為公司 2026-11-11 的 DRIVERLIST（258 檔、112 個型號版本，含 OMS1 V0102、OMS2 V0101、OMJ1 V0101、OM11、OM21、RMS1 與其他系列）。I01SMD1 四個版本不放：檔案 09-09 的預設值是 Excel 錯誤 `#REF!`，等公司修正。除了 OMS1／OMS2／OMJ1 的舊版本，這些驅動板都沒有在實機上連線過。
- 新參數檔 OMS2 V0101、OMJ1 V0101、OM21 V0101、RMS1 V0101 的 01-11 說明有「6 = MIT_Mode」但 Max 寫 5：控制模式選單照舊檔做法列出 6（MIT），超出驅動器範圍時由驅動器拒絕。
- 參數、監視、診斷的名稱與說明跟著介面語言：有英文檔（_EN）的型號在英文介面顯示英文，有 _CHS 的在簡體介面顯示簡體，其他型號仍顯示繁體中文。預設值、最大／最小值與保留列一律取自繁體中文檔（部分英文檔的範圍跟中文檔不同，例如 I04VDU1 V0503 的 01-11），切換語言不會改變寫入範圍。英文檔的「Reserved」列也視為保留列。
- 監視資料的 Monitor 分區照參數檔（.ddi2）列出：除了 User、Engineer，新驅動板的檔案還有 Motor1、Motor2、「HIMI, GW」等分區，選單上都會出現（之前只顯示 User，遇到其他分區名稱整個檔案讀不進來）。SDK：`DriverFile.monitor`（分區名稱 → 項目）、`Motor.read_monitor(group=...)`。新驅動板未在實機上確認。
- CiA 402 視窗在 PT／CST 啟用時多讀四個值並顯示在狀態欄：力矩命令（6074h）、實際力矩（6077h）、實際電流（6078h）與力矩限制狀態（60CCh），也寫進 CiA 402 紀錄檔。用來查 PT／CST 在實機不出力停在哪一段。
- 使用說明書更新到 1.5.0：CiA 402 七種模式與實機結果、Multi-Drive／Multi-Drive Lite、Mini-Master、Monitor 分區、參數名稱語言。

- CiA 402 視窗的 PT 與 CST 面板改用 Basic Joint Control（6060h = −1，Kp = Ks = 0）送目標力矩：標準 PT（4）與 CST（10）在 PJI106 （韌體 `OMS2MD1V100b`）不出力，Basic Joint Control 實機量到 150 ≈ 1.46 Nm（單位是額定力矩的 0.1%）。PT 由視窗以 1000‰/s 斜坡加力矩，CST 直接寫入；新增「力矩模式速度上限」（預設 100000 inc/s）：速度到上限的一半開始減力矩，到上限時力矩為 0，超過 1.5 倍歸零並 Quick stop；運轉中可以直接送新的目標力矩；按「歸零」或任何停止就結束並把目標力矩寫回 0。限速由 HMI 執行，HMI 關閉或 CAN 斷線時不存在。Enable 時 RAM 07-21／07-22（Kp／Ks）不是 0 會拒絕。實機（PJI106，空載，50‰，當時還有 3 秒自動歸零）通過：加速後穩在約 90000 inc/s，歸零後滑行停下；拿掉自動歸零後的版本只在模擬測過。
- CiA 402 視窗簡化：每個模式只留一行用法；「限制」區只顯示該模式會用到的欄位，欄位旁寫可填範圍；實機紀錄與注意事項移到標題列的「說明」按鈕，按下開一個可縮放的視窗（分「實機紀錄」「注意事項」兩段，文字隨視窗寬度換行）。

### 修正與改進

- CiA 402 視窗依 2026-11-11 實機結果（PJI106）更新：PP、PV、CSV、Homing、CSP 標「已實機驗收（PJI106）」；PT、CST 標「實機不出力（PJI106），未驗收」，說明寫出實測情況（送出力矩後馬達不轉，待公司回覆）。PT／CST 的 Enable 不再檢查速度上限 vmax（用不到；空著會擋住 Enable）。目標超出安全窗口時，訊息寫出可填的絕對位置範圍。
- CiA 402 視窗的加減速預設由 2000 改為 200000 inc/s²（上限由 20000 改為 1000000）：實機上 2000 讓 PV 的速度命令（606Bh）一直是 0，馬達不轉（PJI106、PJI78，2026-11-11）。Enable 只檢查所選模式用得到的欄位（之前力矩上限空著會擋住 PV）。Mini-Master 說明加上「視窗開著並勾選監聽時才記錄」。
- 修正（2026-11-12 審查，mock 重現）：
  - PV／CSV／PT／CST 的目標或歸零送出失敗時（例如 SDO 逾時，結果未知），程式立即送 Quick stop，不再只跳錯誤框讓馬達繼續轉。已經送過停止時不重複送。
  - Multi-Drive／Lite 視窗送過運轉指令或有指令未完成時，不能切換語言（切換會重建視窗，忘記哪個視窗在控制哪一顆）。
  - Multi-Drive 視窗在指令送出途中被關閉後，另一個視窗不再被誤擋。
  - Multi-Drive 的確認框對位置類指令（IMR、CS、CMR、CMA、SO）多顯示 Data1／Data2 合成的 32 位元位置（Data1 = 0、Data2 = -100 實際是 +65436，不是 -100）。
  - SDK：`Cia402.stopped`（上次 `enable_operation()` 之後是否送過停止）。
- Multi-Drive／Lite 視窗把送出的指令、驅動器回傳、被拒絕的原因與關窗送的 FREE 都寫進日誌（2026-11-12 實機驗收時，拒絕訊息只出現在對話框，事後查不到）。找不到 Multi-Drive 對應時的錯誤訊息改成說明原因：驅動器的 PDO 對應在上電時依 EEP 01-11 決定，要寫 EEP 01-11 = 0／1／2 再重置驅動器（只改 RAM 再 Configure 不會換對應，2026-11-12 實機）。
- Multi-Drive／Lite 視窗：各列的指令先全部送出，再等回傳。Lite 沒有回傳時，之前每列等 0.3 秒才送下一列，兩顆的 JG 相隔 0.3 秒起動（2026-11-12 實機）。從選單換指令時，新指令不用的 Data 欄自動回到 0（JG 之後換 FREE 不再因為 Data 還留著 60 被擋）。
- 參數複製到多顆馬達：預設不複製的「偏移類」加上名稱含「校正」的參數（OMS2 的 01-23、01-24 外加定位 Encoder 位置校正值）。2026-11-12 實機比對兩顆同韌體的 PJI106，EEP 288 列只有 5 列不同：01-23／01-24（65534／60549 對 0／21，每顆各自的值）、03-01、03-05、09-19。
- 確認框與提示框開在操作中的視窗上面：從工具視窗（CiA 402、Multi-Drive 等）跳出的確認框之前會被該視窗蓋住，要從底下點出來（2026-11-12 實機）。
- CiA 402 視窗：Enable 之後右邊狀態欄變寬時，視窗跟著放大，中間的按鈕（例如 PV 的「歸零」）不再被切掉（2026-11-12 實機截圖）。
- 工具視窗（MIT、CiA 402、Net IO、Multi-Drive、Multi-Drive Lite、Mini-Master）可以拉大，但不能縮到比內容小，元件不再互相蓋住或被切掉；CiA 402 的停止按鈕排版優先，視窗窄時也不會被擠掉。
- 介面小修：連線設定的型號標籤不再被截斷（說明移到下方）；圖表視窗右側的即時數值最多顯示 6 位有效數字；設定檔巢狀過深時照常啟動（當成沒有設定檔）。

### 存取等級與驅動器型號（2026-11-12，主管需求，照 A_HMI 的進階設定；只在 mock 測過）

- 進階 → 進階設定的版面與功能和 A_HMI 相同：驅動器型號（兩個選單）、存取等級（密碼、Ok）、進階工具（五個按鈕）。原有的 SDO 逾時與更新間隔移到 進階 → 連線與更新。
- 驅動器型號是參數說明檔（DRIVERLIST）的型號與版本（例如 OMS2MD1、V0100），不是馬達型號。Auto（預設）依韌體自動選檔；選其他型號會先提醒「強制使用不同的說明顯示檔有風險」，立刻套用到目前軸，重新連線回到 Auto；未連線時顯示在離線檢視。所選的檔案當成這台驅動器的參數說明檔（與 A_HMI 相同，使用者 2026-11-12）：參數讀寫與控制都照該檔，**韌體沒有對應檔案的驅動器也因此可以控制**，力矩上限仍依馬達型號（SDK：`Motor.use_driver_file()`）。參數檔整批寫入與多顆複製判斷「馬達自己的校正值」時，會同時參考韌體原本的檔案。
- 按 Ok 後照 A_HMI 把等級寫入所有已連線的驅動器（3064h sub 7Bh = A_HMI 的 Modbus 100-123；SDK：`Motor.write_access_level()`），再詢問「存取等級已設為 N，是否關閉進階設定？」；密碼不對就是等級 0，不另外提示。實機唯讀探測（2026-11-12，PJI106 node 6，`bench_evidence/20261112-node6-3064h-read-probe.log`）：3064h sub 7Bh 回 06010001（只能寫入），sub 00h／7Ch 回 06020000（不存在）。**寫入本身未在實機做過**；驅動器拒絕時只記錄在 log。
- 存取等級只有 0 與 3（同 A_HMI），密碼與 A_HMI 相同；每次開程式都是等級 0，不儲存；密碼留空按 OK 回到等級 0。主視窗標題顯示「存取等級 3」。
- 等級 0：工程級參數（參數檔 `Lv` = 1；PJI106 有 67 個，例如馬達／Sensor 類型、Encoder Offset、保護點、01-23／01-24 位置校正值）在參數欄顯示「-」，不能從參數頁或診斷頁修改；參數檔「寫入驅動器」與「參數複製到多顆馬達」會略過並在確認框註明。控制功能（MIT、CiA 402、Multi-Drive、Net IO）不分等級（使用者決定）。
- 進階工具五個按鈕：參數回復預設、IO功能回復預設、清除異常紀錄（Alarm 與 1003h）、清除警告紀錄、清除通訊異常紀錄（COM_Error），不分存取等級（與 A_HMI 相同），執行前再確認；工具 → 清除歷史紀錄也不分等級。**未在實機確認**：參數回復預設、IO功能回復預設、清除警告紀錄送的是 300Ah = 0020h／0021h／0025h，取自 A_HMI 的命令碼（32、33、37；文件有記載的 0022h／0026h／0027h 與 A_HMI 的 34／38／39 相同），CANopen 說明 v8 沒有記載（SDK：`Motor.reset_parameters()`、`reset_io_functions()`、`clear_warning_history()`）。參數回復預設後要先 Configure 或 Reset Drive 才能再 Prepare（01-11 可能已改）。MIT／CiA 402／Multi-Drive 控制中或 Net IO 仍開著運轉輸入時，不能改驅動器型號或執行回復預設與清除警告紀錄。
- 連線設定拿掉「型號」，介面上不再選馬達型號（使用者 2026-11-12）：馬達型號只依 device name 判斷。**行為改變**：device name 對不到型號的驅動器（PJI57、device name 是 test 的測試板）在介面上不能控制（之前預設用 PJI106 的力矩上限並提醒）；要控制請以命令列 `--model 型號` 啟動。設定檔裡的型號不再讀取也不再儲存。

### 安全與錯誤處理（2026-11-12，給內部與客戶使用前的整理；只在 mock 測過）

- 確認框與工具視窗標題寫出 Node 與型號：每個控制確認框第一行是 `Node n　型號`，MIT、CiA 402、Net IO 等視窗連線後標題加上 Node 與型號。
- 寫入 EEP 前先詢問：小算盤寫 EEP 時確認框寫出 Node、舊值與新值；09-19（Node ID）、通訊速率與 01-11 另外提醒。寫入後讀回失敗時說明「已寫入，但讀回失敗」。
- 參數檔「寫入驅動器」：先讀驅動器的 EEP 存成備份（設定資料夾 `backups/eep-node<n>-<時間>.json`），確認框寫出不同的參數數量、備份位置、韌體不同、含這顆馬達自己的校正值（名稱含 Offset／校正）；寫入中按 ■／Esc 停止，剩下的列不寫。
- 控制中不能改設定：MIT 送出中不能寫參數、Set Zero；MIT、CiA 402、Multi-Drive 控制中不能按 C（Configure）或寫 01-11。拒絕訊息寫出是哪個功能在控制。
- MIT 目標超出滑桿範圍或不是數字時不送出（之前會被截到邊界值），視窗內以紅字寫出原因；連續送出維持上一個目標。
- 緊急停止：停止命令沒有得到驅動器確認（CiA 402 仍是 enabled）時跳出「請立即切斷馬達電源」；MIT 的 FD 送不出去、Multi-Drive 關窗的 FREE 送不出去時也一樣。
- Net IO：還有會讓馬達運轉的輸入開著時，不能切換目前軸；關閉視窗前先詢問（關閉視窗不會停止馬達）。
- 力矩模式（PT、CST）的提示與「模式說明」加上：不保持位置，Enable 後軸可以自由轉動，「歸零」只放掉力矩，不煞車，有負載會落下。
- 錯誤訊息改為「發生什麼＋該怎麼做」，原始訊息放在下一行（例如逾時：檢查電源與接線；結果不明的寫入：重新連線後讀回確認）。按 ■ 取消的工作在狀態列寫「已按停止，未執行」。
- 連線設定的型號不存在時，在連線前就拒絕（之前連上後才報錯）。
- 介面文字（繁體、簡體、英文）整理成給使用者看的說法：確認框第一段是危險提示；不再出現測試日期與內部用語；簡體與英文用詞統一。
- 使用說明書 Revision 1.2：拿掉「內部測試版」標示；新增「2.4 連不上時」與第 6 章的「緊急處置」；第 8 章改為「已知限制與尚未測試的項目」；掃描範圍更正為 Node 1～32。免安裝版 `README.txt` 補上 Zadig 步驟與緊急處置。
- 幫助 → 使用說明書：開啟執行檔旁的 `DexmartHMI-Manual.pdf`。診斷包多放 CiA 402 視窗的操作紀錄（`hmi_cia402.csv`）；這個檔超過 5 MB 時改名為 `.csv.1`，只留一個舊檔（之前只增不減，兩天約 3 MB）。
- 參數檔「寫入驅動器」：備份讀取或確認框期間按了停止、斷線、關掉視窗或有控制視窗接手時不寫入；寫到一半被停止時提示「只寫入了一部分」，不再顯示「完成」。MIT：Enable 或「目前位置當目標」帶入的實際位置在滑桿範圍外時仍可保持。
- 狀態列的提醒（例如「型號取自連線設定」「已按停止，未執行」）停留 6 秒，不再被下一次「連線正常」立刻蓋掉；錯誤狀態照常立即顯示。
- 同時開第二個 HMI 時跳出警告（設定資料夾的 `hmi.lock`；Windows 的鎖定未在實機測過）。
- 發行流程：`release.yml` 先跑檢查（tag 與版本一致、ruff、pytest），通過才建 Linux／Windows；Setup.exe 帶版本資訊，升級時清掉舊的內建 `driverlist`；版本一致性測試多檢查 README 徽章、CHANGELOG 與說明書。

### 實機驗證（2026-11-11～12，操作員執行，PJI106 韌體 `OMS2MD1V100b`，空載）

- CiA 402 視窗：PP、PV、CSV、CSP、Homing（method 37）通過；PP 轉動中按緊急停止通過。標準 PT（6060h = 4）、CST（10）送出力矩後馬達不轉（6071h 寫入被接受，6074h 一直是 0），原因待公司回覆；PT／CST 面板改用 Basic Joint Control（6060h = −1）後通過（50‰：CST、PT、中途歸零、中途 Halt）。
- Multi-Drive 與 Multi-Drive Lite 視窗：單軸與兩軸（node 3、node 6）的 SVON、JG、ISTOP、FREE、全部 ISTOP、關窗送 FREE、兩個視窗互斥、兩顆轉動中按緊急停止通過。Lite 在 09-27 的預設值下沒有回傳。「各列先送出再等回傳」只在 Multi-Drive 視窗看到效果（兩顆相隔 0.14 ms），Lite 上沒有重測。
- Mini-Master（PJI78）：監聽、送 SDO 讀取、拒送寫入、存檔格式通過。
- 參數複製到第二顆馬達（PJI106 → PJI106，同韌體）通過：只寫入不同的一列，讀回與來源相同，寫入前有備份。
- 確認框開在操作中的視窗上面：操作員確認。
- 逐項紀錄與證據：`docs/ACCEPTANCE.md`「1.5.0 HMI 實機驗收」、`bench_evidence/20261111-*`、`20261112-*`。

### 未驗證

- 新版參數檔的驅動板（OMS1 V0102、OMS2 V0101、OMJ1 V0101、OM11、OM21、RMS1 與其他系列）：沒有在實機連線過；Monitor 的新分區與英文／簡體名稱只在 mock 測過。
- CiA 402：PJI106 以外的型號、其他 Homing method、帶負載；PT／CST 的負方向、大於 100‰、超速跳脫。Multi-Drive：三顆以上。
- 只在 mock：2026-11-12 審查後的修正（目標送出失敗時的 Quick stop、切換語言的限制、關窗競態）、PT／CST 歸零失敗時送 Disable Voltage、力矩模式超過速度上限 1.5 倍的跳脫、「說明」視窗、CiA 402 視窗隨狀態文字放大、Lite 的 Data 自動清零。
- 只在 mock：上面「安全與錯誤處理」的全部項目（EEP 寫入確認、參數檔備份與差異確認、控制中拒絕、MIT 範圍檢查、停止沒有確認的警告、Net IO 提醒、新的錯誤訊息）。
- Windows：本版的新視窗沒有在 Windows 上操作過。
- 要問公司的問題：`docs/COMPANY_QUESTIONS.md`。

## 1.4.0 — 2026-11-11

- 移除 SOULDE／DingLAB USB2CAN 轉接器（`soulde_serial`）：這塊板子是達妙馬達用的，不是公司馬達用的（使用者決定）。連線設定的「介面」只剩 gs_usb（Linux 顯示為 gs_usb（SocketCAN））；SDK 移除 `Controller.soulde_serial` 與它的自動 NMT Pre-operational；安裝檔與免安裝版不再附 `99-dexmart-soulde.rules`，Windows 版不再帶 pyserial。設定檔裡存的介面若是 `soulde_serial`，啟動時改用預設值。之前用這塊板子量到的實機紀錄留在 `docs/ACCEPTANCE.md` 與 `bench_evidence/`。
- 使用說明書 `DexmartHMI-Manual.pdf`（依 A_HMI 使用說明 UM-01-S0281 的章節）：介面、連線、參數、監視、診斷、MIT／CiA 402／Net IO 控制，最後一章列出尚未完成與未驗證的功能。放在免安裝版資料夾、Windows 安裝目錄（開始選單「Manual」）與 Linux `/opt/dexmart-hmi/`。原始檔與截圖腳本在 `docs/manual/`（`python3 docs/manual/build.py` 重產，需要 Google Chrome）。
- SDK：`Cia402.set_homing_speeds(search, zero, confirm=True)` 設定 6099h（受 `set_velocity_limit` 限制）；`OBJECTS` 加 60E3h（支援的歸原方法）。mock 的 60E3h 依 PJI78 node 3 實機讀值（31 種：1–14、17–30、33、34、37）。
- `bench_operator.py cia402-homing --method 33|34`：只找 Z 相的歸原（不需接開關），歸原速度設 10000 inc/s，5 秒未完成或行程超過 30000 inc 就 Quick stop；記錄 60E3h、60FDh、6099h、607Ch、6064h。1–30 需要限位或原點開關，腳本拒絕。只在 mock 測過。
- 參數鍵盤的 Bit 列改成一列二進位「0000 0000 0000 0000」（Bit 15 → 0，每 4 位一組），點一下該位就在 0／1 之間切換，數值與 16 進位同步；寫入遮罩外的位顯示為灰色、不能點。

## 1.3.0 — 2026-11-09

- 檢視 → 監視資料（另開視窗）、診斷（另開視窗）：把目前軸的監視或診斷開成獨立視窗，可以和主視窗並排；視窗綁定開啟時的 node，切換目前軸不影響它，離線時標題標示。另開的診斷視窗不是目前軸時，雙擊參數列只提示先切換軸，不會改到別顆。分頁本身不能拖出來（簡化版）。
- 參數複製到多顆馬達（工具 → 參數複製到多顆馬達…）：讀取目前軸的 EEP，寫入勾選的其他在線馬達。清單每列顯示型號、device name、韌體；型號或韌體與來源不同、或任一邊的型號取自連線設定（驅動名稱對不到型號）時紅字標示，並在確認框再列一次。09-19 Node ID 一律不複製，通訊設定 09-xx 預設不複製，偏移類參數（參數檔名稱含 Offset，例如 OMS2 的 01-07、01-16、08-14，可能是每顆的校正值，未實機確認）預設不複製，可另外填要排除的參數編號。每顆寫入前先把 EEP 備份成 JSON（設定資料夾的 `backups/`），寫入後重新讀取，列出與來源不同的列；某顆失敗時其他顆照常處理，備份失敗的那顆不寫；按緊急停止後，寫到一半的那顆剩下的列不再寫、也不寫下一顆（SDK `write_many(stop=...)`）。關閉視窗不中斷進行中的複製，結果仍寫入日誌。只在 mock 測過。
- 診斷分頁：雙擊沒有參數編號的列不再沒反應：量測值列提示「此項為量測值，無法修改」；Table03 五列（目標速度、Duty 輸出、加減速時間、轉矩限制）提示到參數分頁改 03-xx／04-xx（對應到哪個段落的規則尚未確認，不自行推測）。說明欄也顯示同樣的原因。
- 版面：說明文字的換行寬度改以字數計（跟著字型大小與螢幕縮放），不再用固定像素，字變大時不會提早斷行。MIT、CiA 402、Net IO 等工具視窗第一次開啟時會放大到容得下內容（不超過螢幕）。Windows 100%／125%／150% 縮放尚未在實際電腦上看過。
- 控制條件：1008h 驅動名稱不再限制控制（測試用馬達常燒「test」等名稱）。仍需同一型號的 `.mdi2`＋`.ddi2` 或已驗證韌體。名稱對不到型號時，型號與力矩上限用連線設定選的型號：狀態列標「型號取自連線設定」，MIT Enable、CiA 402 Enable、Net IO 送出的確認框寫出型號與峰值力矩，回答記入日誌。型號選錯時力矩上限會錯。名稱列在別的型號時（例如 PJI106 的馬達被指定成 PJI78）仍拒絕控制。
- 參數分頁離線檢視：未連線時可選參數檔（內建或外部資料夾），列出全部參數、說明與檔案的預設／最大／最小值，數值與 Ram 顯示「？」；記住上次選的檔。連線後隱藏，斷線後再出現。未連線開啟參數檔視窗時也用這個檔顯示參數名稱，標題寫出所用的參數檔，「寫入驅動器」「跟驅動器參數比較」在連線前停用。從離線檢視連線時，若馬達用的是另一個參數檔，狀態列會說明已改用馬達的檔。
- 參數鍵盤：數字預先填入所選目標（數值／Ram）目前的值，第一個按鍵取代它；沒有列舉的列多一列 Bit 15..0 勾選框與 16 進位顯示，勾選與數字同步，寫入遮罩外的 bit 不能勾。
- MIT 控制：移除 Prepare 按鈕。視窗開啟時自動檢查（只讀取：MIT ID、控制條件、RAM 01-11 = 6、P／V／T 範圍），第二列顯示狀態：就緒（含範圍）、未就緒（原因）、Enable 中、運轉中、已 Enable 未送出、看門狗已送 FD、參數已變更。「送一幀」與「開始連續送出」只在本視窗 Enable 之後可用（停止、FD、看門狗之後要再 Enable），未 Enable 時不會送出任何 MIT 封包。「重新檢查」可手動再檢查。
- 日誌：參數檔整批寫入有失敗或未執行的列時，記錄為失敗並列出各狀態列數與失敗原因（之前一律記為成功）。參數檔視窗的狀態列顯示寫入、略過、未執行的列數。
- CiA 402 從主視窗分頁改成獨立工具視窗（工具 → CiA 402 控制，或工具列「402」），與 MIT 控制相同。版面分三欄：左側模式清單（PP、PV、PT、Homing、CSP、CSV、CST），中間是所選模式的操作，右側固定顯示驅動器狀態；目前只開放 PP，其他模式顯示 SDK 實機紀錄與開放條件。仍啟用時關閉視窗會送 Disable Voltage；啟用中不能切換模式。工具列新增「MIT」「402」按鈕，CiA 402 視窗也有緊急停止鈕。
- MIT 控制：目標與回饋的小數位數依封包解析度（位置 4 位、速度 2 位、Kp 1 位、Kd 3 位、力矩 3 位），拖動滑桿不再出現 0.48684210526315796 這類長小數；上下鍵步進為位置 0.001、速度 0.1、Kp 1、Kd 0.01、力矩 0.01。回饋的速度改為 2 位、力矩改為 3 位。
- Linux 連線設定的「介面」與狀態列把 socketcan 顯示為「gs_usb（SocketCAN）」，說明 gs_usb 轉接器在 Linux 透過 can0 使用；設定檔仍存 socketcan。

## 1.2.1 — 2026-11-05

- 連線設定的「介面」只列出這台電腦能用的：Linux 為 socketcan、soulde_serial，Windows 為 gs_usb、soulde_serial。mock 從清單移除（仍可用命令列 `--backend mock` 測試）。

## 1.2.0 — 2026-11-05

- 安裝檔：Windows `DexmartHMI-1.2.0-Windows-Setup.exe`（安裝到 Program Files、開始選單與桌面捷徑、解除安裝；一起安裝 gs_usb 轉接器 InnoMaker／candleLight `1D50:606F` 的 WinUSB 驅動，不用 Zadig）；Linux `dexmart-hmi_1.2.0_amd64.deb`（`/opt/dexmart-hmi`、應用程式選單、udev 規則安裝後馬上生效、建議安裝中文字型）。由自動建置產生，並在建置機上靜默安裝測試；建置機沒有接轉接器，驅動實際綁定要在公司電腦上確認。
- Linux 執行檔改在 Ubuntu 22.04 建置，CI 檢查需要的 glibc ≤ 2.35（本機 26.04 建的版本需要 2.42，22.04／24.04 打不開）。
- WinUSB 驅動的 catalog 由 CI 產生的自簽憑證簽章，私鑰不離開 runner；安裝時把公開憑證放進「受信任的根憑證」與「受信任的發行者」（與 Zadig 相同做法），解除安裝時移除憑證、驅動留在系統。
- HMI 開啟時自動偵測轉接器與 node 並連線（只送 SDO 讀取，不送 NMT）；gs_usb 自動啟用規則與 `install-linux.sh`（免安裝版）。

- HMI 日誌：`~/.config/dexmart_hmi/logs/hmi-<日期>.log`（Windows：`%APPDATA%\dexmart_hmi\logs\`），每天一檔、保留 14 天。記錄啟動（版本、OS、Python、連線設定）、掃描結果、每個 node 的連線結果（型號、device name、韌體、參數檔來源與問題）、斷線、緊急停止、參數寫入、Alarm Reset／Configure／Reset Drive／Set Zero、MIT Enable／Disable、CiA 402 命令、Net IO 送出，以及 SDK 的警告（看門狗、關閉時的停止失敗）。目錄不可寫時照常啟動、不寫日誌。
- 程式錯誤不再無聲消失：Tk 回呼、工作執行緒與主執行緒的未捕捉例外都寫進日誌（含 traceback）並跳出「程式錯誤」對話框（列出日誌檔路徑；MIT 執行中改寫在狀態列，不開對話框，以免蓋住停止鈕）。
- 幫助 → 匯出診斷包…：另存 zip，內含日誌、`settings.json` 與 `info.txt`（版本、OS、Python、連線設定、參數檔資料夾與問題、每個 node 的識別資訊與權限）。回報問題時附這個檔。
- CI（自動建置）：每次 push 跑 ruff 與全部 pytest（Python 3.11、3.13，Tk 在 xvfb 下）；打 `v<版本>` tag 時在 ubuntu-22.04 建 Linux 執行檔、在 Windows runner 建 exe 並以 mock 開 10 秒確認不閃退，組成 `app/` 的 zip 掛到 Release 草稿。mock 開啟不是硬體驗證。
- `scripts/assemble_app.sh`：從建好的 exe 與 Linux 執行檔組 `app/`（`build_app.sh` 與 CI 共用）。
- 測試：`test_both_mode_second_reply_on_the_other_channel_marks_a_conflict` 偶發失敗（約 30%）的原因是測試在轉接器執行緒讀完兩筆上傳前就取計數；已改成先等。

## 1.1.0 — 2026-10-19

- 參數檔資料夾：執行檔旁的 `driverlist/`放 A_HMI 的 `.mdi2`／`.ddi2`，重新連線就認得；依檔頭 Model／FW／Version 比對韌體字串，檔名不限；`.ddi2` 依檔頭與 `.mdi2` 配對；同一資料夾檔頭重複或檔案壞掉時該 node 當成沒有參數檔，原因顯示在資訊視窗。只在 mock 驗證；外部資料夾在實機 UNKNOWN。
- 權限分層（使用者決定 2026-10-19）：有參數檔＝可讀寫參數；控制（MIT、Multi-Drive、CiA 402、Net IO X）需要同一型號的 `.mdi2` 與 `.ddi2`，且 1008h device name 列在該型號的 `device_names`（或韌體在 `verified_firmware`）。device name 對不到型號＝只能讀寫參數。
- 型號依 1008h device name 自動選；PJI78 登記 `01-OMS1C-N010RE`（實機只讀讀到，2026-10-19）。PJI78 的參數寫入與控制在實機未執行（UNKNOWN）。
- 連線：識別字串讀取被拒時該欄顯示 UNKNOWN，node 仍算上線；掃描 node 1–32（讀 1001h，回錯誤也算有 node）；參數／監視／診斷頁沒有檔案時顯示說明。只在 mock 驗證；實機只讀檢查 PJI78 node 3。
- SOULDE 在 Linux 權限不足時，錯誤訊息列出 udev 規則與 dialout 兩種修法。
- 發布：`scripts/build_app.sh` 一次建 `app/`（Windows exe、Linux 執行檔（可雙擊）、`driverlist/`、udev 規則、說明）；Windows exe 未在 Windows 上跑過。

## 未發布（1.1.0 之前，已含在 1.1.0）

- 新增 `soulde_serial` 傳輸層：SOULDE Studio／DingLAB USB2CAN（USB 序列埠，VID `1483`，兩路 CAN，固定 1 Mbps）。SDK：`Controller.soulde_serial(port, channel)`；HMI：介面選 `soulde_serial`，通道寫成 `<序列埠>@<1|2>`。每幀一次 write，幀與幀至少間隔 1 ms（板子連續收超過 4 幀會無聲丟棄；兩筆回覆太接近時板子會掉一筆，實機量測）。驗證：Linux 實機唯讀（PJI106，2026-10-12，`hmi_readonly_check.py --backend soulde_serial`）與單顆 MIT（操作員，`bench_operator.py --channel <port>@1` 的 `prepare`／`enable-zero`／`mit-move`）；參數寫入、資料長度小於 8 的幀、Windows 未驗證。`bench_operator.py` 的 `--channel` 接受 `<序列埠>@<1|2>`。exe 尚未重建。
- `soulde_serial` 雙埠模式：通道 `<序列埠>@1+2`（`Controller.soulde_serial(port, 0)`）讓一個 Controller 同時用板上的 CAN1、CAN2。node 走哪個埠由 SDO 回覆學到；未知 node 只放行 SDO 讀取與 FD，同一個 node 在兩個埠都回覆時只放行 FD，所以兩條匯流排的 node ID 不能重複。連續兩次 write 送往不同埠時間隔 1 ms（`_CROSS_GAP`）：板子在兩個埠幾乎同時收到幀時會掉一幀（實機量測）。HMI 的通道清單多一項 `CAN1+CAN2`。
- `bench_operator.py` 新增 `multi-mit-move --nodes 5,6`：多顆同時做 `mit-move` 的位置步階，任一顆沒有回饋就中止，結束時每一顆都放鬆並確認。實機（操作員，2026-10-12）：node 5（CAN2）與 node 6（CAN1）同時運轉 completed。
- 新增 `scripts/soulde_rate_check.py`（唯讀量測：只送 SDO 讀取，量往返延遲與負載下的掉幀）。目前版本只跑過 `--selftest`；`bench_evidence/20261012-soulde-rate-check-*.json` 出自較早的版本，延遲數字不可引用。
- 移除 `dm_serial`（達妙 `55 AA` 格式，`f7d0ec7` 加入、只有離線測試）：台架上的板子是 SOULDE 格式，操作員 2026-10-12 決定刪除。已存的連線設定若是 `dm_serial`，HMI 啟動時改用預設值。`../Dexmart_cancontrol/` 的第五版 exe 仍含 `dm_serial`、不含 `soulde_serial`，對這塊板無效，待重建。
- SDO 讀取（upload）逾時會自動重試：每次讀取共 3 次嘗試（`SdoClient` 的 `upload_retries` 預設 2；`Motor` 沒有傳入其他值，HMI 與命令列也沒有設定），所以沒有回應的節點要等 3 倍 `sdo_timeout` 才會回報逾時（原本只試 1 次）。寫入（download）不重試。每次嘗試各自取節點鎖，停止指令（controlword 寫入）可以插在兩次嘗試之間。驗證：mock／離線測試（`tests/test_sdo.py`）。
- `soulde_serial` 自動送 NMT Pre-operational（node 0，`80 00`）：開啟時不送；每個 TPDO（預設 COB-ID）出現時，該通道送一次，每秒最多一次。不在開啟時送的理由（設計決定 2026-10-15）：MIT 模式的驅動器不送 TPDO，所以不應收到 NMT；NMT 對 MIT、FC、FD 的影響 UNKNOWN。`nmt_start`（`confirm=True`）或 `close()` 後停止；`Controller.soulde_serial(..., auto_preop=False)` 關閉。HMI 掃描與 `hmi_readonly_check.py` 用 `auto_preop=False`，不送。已知限制：自動送出不經 `nmt()`，不做它的 FREE／Disable voltage 前置停止；單一通道看不到另一通道的 TPDO，要用 `@1+2`。實機依據：2026-10-15 手動送 Pre-operational 後 4291 次 SDO 讀取 0 次遺失（robot_dog 證據 `2026-10-15_soulde_cia402_pdo_loss.md`）；自動送出的路徑只有離線測試。
- CiA 402 頁（HMI 第四個分頁「CiA402」）：Prepare、Enable（PP 模式）、Move（絕對目標，須在安全窗口內）、Halt／Quick stop／Disable Voltage、Fault reset。僅 mock／離線測試；實機上此頁未跑過，只有同順序的 SDK 腳本在桌上 node 6 跑過一次（見 `docs/CIA402_PAGE.md` 開頭）。未驗證：估算輸出角度、60F2h 參考、殘留風險（見該文件「未驗證／UNKNOWN」）。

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
