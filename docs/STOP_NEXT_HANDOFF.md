# 2026-12-14 停止路徑交接

本機分支 `codex-stop-next`，worktree 在主目錄的 `.claude/worktrees/codex-stop-next`。基底為 `integration/rc-1214` 的 `88d5f00954cb1411d430594d0a9d74859dd8e34c`，未包含主工作區未提交的變更。請先確認整合目標，避免把整個 RC 的差異算進本次修改。此次沒有改韌體、版號或安裝程式。最新的 SDO 研究和上機準備見「第四輪」。

## Claude Code 接手

從主目錄執行以下唯讀檢查。對照下方測試紀錄，程式、測試和基底相同時可沿用本機回歸結果。若整合到其他版本，重新驗證衝突及受影響的路徑。出貨仍需依 [交付驗證](RELEASE_QUALIFICATION.md) 完成正式檢查。

```bash
wt=.claude/worktrees/codex-stop-next
git -C "$wt" status --short --untracked-files=no
git -C "$wt" diff --stat 88d5f00 HEAD
git -C "$wt" diff 88d5f00 HEAD -- src tests scripts
```

## 修改與限制

1. `src/dexmart/session.py` 在每個 Session 的節點通道按 index、subindex 記錄未確認的下載。進入送出流程後若逾時、傳輸出錯或回覆無效，即使後來收到相符的 ACK，也不能確認同物件的下一筆寫入。停止仍會送出，模糊回覆會拋出 SdoProtocolError。其他節點、子索引獨立。既有寫入封鎖規則仍適用。
2. `src/dexmart_hmi/stop_reports.py` 保留中斷連線的 close 工作。若此時退出，Tk 隱藏主視窗並每 50 ms 檢查結果，待清理完成才彙整錯誤、顯示警告及銷毀視窗。已完成的工作毋須等待 Tk 回呼。一般背景工作仍按原規則取消。
3. `src/dexmart_hmi/app.py` 退出先啟動緊急停止，再儲存設定。中斷連線及退出都等本次緊急停止執行緒結束，再由 Controller.close 重試已註冊的停止並關閉傳輸。其他獨立的 Net IO 停止若尚未完成，沿用原警告。停止結果檢查移到 StopReports，依規則降低 `scripts/length-baseline.json` 的 app.py 上限。
4. 等待沒有強制截止時間。若底層呼叫永久卡住，直接退出可能停在等待執行緒，中斷連線後退出可能留在背景。模擬測試涵蓋延遲後完成，沒有證明實體驅動一定返回。

### 尚未證實的 SDO 行為

主工作區 `tech file/DEXMART CANopen 說明-v8-20260115.pdf` §4.2、§4.4 描述 60h 回覆與 Abort，未找到能保證清除舊 ACK 的往返同步程序。沒有自動重試、固定等待後解鎖或額外送 Reset。新 Session 不繼承舊標記。跨重連的殘留封包、成功交易的重複 ACK、讀取回覆及實體停機狀態不在這項保護範圍。

請向韌體端確認 Abort 是否有完成屏障、轉接器是否可能保留舊回覆。實機由操作員在受控台架依 [驗收單](ACCEPTANCE.md) 執行。保留帶時間戳的匯流排紀錄、節點、韌體、獨立回授和 HMI 警告。核對同物件延遲確認、各軸 FD 與註冊停止的先後、斷線立即退出時最後的停止與關埠，以及停止後有無舊命令。上述均為 UNKNOWN。

## Windows 實機紀錄表

目前只有 Ubuntu。靜態核對 `packaging/windows/setup.iss` 的最低權限、模式選擇與 WinUSB 條件。以下各項都要綁定同一份候選安裝檔。舊版 ZIP 不能代表此分支。

記錄操作員、日期、Windows 版本與組建、帳號權限、候選與上一版 commit、建置網址、安裝檔名稱及 SHA-256、簽章、轉接器及驅動版本。可用 PowerShell 的 `Get-FileHash -Algorithm SHA256` 及 `Get-AuthenticodeSignature` 留證，主程式和驅動簽章另記。

| 案例 | 核對內容 | 結果 | 證據路徑 |
|---|---|---|---|
| 乾淨安裝 | 一般帳號選「僅為我安裝」，核對無提權、預設位置在 %LOCALAPPDATA%\\Programs、無 WinUSB 安裝選項，另一帳號無此捷徑 | UNKNOWN | 待填 |
| 啟動 | 核對版本、繁中與英文、縮放、關閉及重新啟動，移除後重裝 | UNKNOWN | 待填 |
| 升級 | 上一支援版建立測試設定和記錄，備份後同模式升級，核對版本、資料及捷徑 | UNKNOWN | 待填 |
| 回退 | 在測試機還原上一支援版及備份，核對啟動、設定與記錄 | UNKNOWN | 待填 |
| 所有使用者 | 獨立環境核對提權、Program Files 及 WinUSB 選項預設未勾，記錄實際簽署狀態 | UNKNOWN | 待填 |
| 退出 | 中斷連線立即關閉、直接關閉各一次，核對錯誤提示、程序退出、轉接器可重新開啟 | UNKNOWN | 待填 |

未完成 Windows 及台架簽核，維持預先發行狀態。

## 第一輪本機回歸報告（2e617d8）

Ubuntu 26.04.1、Python 3.14.4、pytest 9.1.1、Tk/Xvfb、mock。主工作區下的 `.audit/qualification/codex-stop-next-20261214/` 保存逐項輸出、失敗初跑、靜態檢查和受測修補檔。此目錄僅留本機。確認測試涵蓋的程式版本可執行下列指令，預期 SHA-256 為 `515ee783c9e6c43ef2dc1b25ff78ac517480282bbef560bbe038c9f4241bd950`。

```bash
git -C "$wt" diff 88d5f00 2e617d8 -- src tests scripts | sha256sum
(cd .audit/qualification/codex-stop-next-20261214 && sha256sum -c SHA256SUMS)
```

以下是實際執行指令，供需要重現時使用。

```bash
wt=.claude/worktrees/codex-stop-next
.claude/tools/lowmem-test.sh "$wt" -vv tests/test_exit_alert.py tests/test_sdo_channels.py tests/test_sdo.py tests/test_controller.py tests/test_cia402.py tests/test_motor.py tests/test_session.py tests/test_multi_motor.py tests/test_hmi_connection.py tests/test_hmi_control.py tests/test_hmi_listen.py tests/test_hmi.py -k "test_exit_alert or test_sdo or test_controller or test_cia402 or stop or shutdown or disconnect or quit or timeout or unknown or close or late or abort"
(cd "$wt" && env -u PYTHONPATH .venv/bin/python scripts/typecheck.py && .venv/bin/python scripts/ratchet.py)
```

| 項目 | 結果 | 日誌 |
|---|---|---|
| 合併回歸 | 361 通過、0 失敗、344 未選取，267.90 秒，含前次失敗的 6 項純監聽案例 | final.log |
| Ruff 與格式 | 通過，135 個檔案格式符合 | final.log |
| Pyright | 143 個既有錯誤，無新增 | typecheck.log |
| Ratchet | 139 個既有發現、4 個長檔，無新增 | ratchet.log |

### 除錯歷程

- 初跑舊測試假設退出同步完成，未等清理就檢查錯誤，後續對話框逾時（initial-timeout.log）。調整測試等待銷毀後，核心組 196 項通過（core.log）。
- 擴大測試有 149 項通過、6 項純監聽失敗（before-fix.log）。單跑純監聽前四項通過，模擬 destroy 後接續三項失敗（listen-repro.log）。退出旗標使測試替身還原後的清理失效，Tk 預設根視窗殘留。修正為清理期間防止重入、銷毀結束後復原旗標。測試共用 fixture 也會等到 Tk 完成退出。
- 新增測試見 test_sdo_channels.py 的 test_late_download_ack_cannot_confirm_a_stop，以及 test_exit_alert.py 的 test_immediate_quit_waits_for_disconnect_cleanup、test_exit_stops_before_saving_and_closes_after_emergency_pass。前次通過數不重複計入最終結果。
- 此次沒有執行完整 pytest、volume、vcan、Windows CI 或任何真實裝置操作。

## 追加實測 2026-12-14 16:31–16:33 台北

本節更新前述未上機狀態。Node 6 唯讀與離線重播已完成。Windows、真實寫入逾時與實際停機仍為 UNKNOWN。程式版本仍為 2e617d8。

- can0、gs_usb、1 Mbps，01-OMS2C-N015RE，硬體 02，韌體 OMS2MD1V101b 2026112010T2。前後 ERROR-ACTIVE，error-pass 累計維持 1，RX dropped 維持 2，無新增傳輸錯誤。未改設定、未對實機寫入、未發送 Abort 或控制命令。
- 先被動監聽，再以 SocketCAN 查詢身分及狀態。1001h、1017h、6041h 均為 0。交替單筆讀這三個物件各 100 次，兩次查詢間監聽 20 ms。300/300 相符。candump 請求至回覆時間中位數 0.481 ms、P95 0.741 ms、最大 0.978 ms。包含身分等額外查詢，整段共 329 個請求幀與 329 個回覆幀。狀態字沒有獨立機械回授的效力。
- 離線檢查當天操作員既有 CAN 紀錄。Node 6 共 33 筆下載都有相符確認，未見孤立或重複 ACK。最慢 21.567 ms。3014h:0 的 14 筆中最慢 0.672 ms。不同寫入值都能收到相同確認 6014300000000000。樣本沒有逾時，不能據此設定可靠的自動解鎖時間。
- 離線故障重播取 14:50 那份紀錄的首兩筆 3014h:0，讓第一筆逾時，在第二筆送出後只注入第一筆 ACK。兩版都送出兩筆模擬請求。88d5f00 誤判成功，2e617d8 回報結果不明。獨立 pytest 1 passed，1.87 秒。延遲是模擬注入，沒有在實機製造故障。
- 證據放在主工作區的 `.audit/qualification/codex-stop-next-20261214/readonly-node6-1631/`。在該目錄執行 `sha256sum -c SHA256SUMS`。analysis.txt 與 replay.log 可直接查看。read.py 與 series.py 會存取實機，無須為交接重跑。重播僅用 mock，從主工作區執行以下指令。

```bash
.claude/tools/lowmem-test.sh .claude/worktrees/codex-stop-next -s "$PWD/.audit/qualification/codex-stop-next-20261214/readonly-node6-1631/test_replay.py"
```

保留同一 Session 內的保守判定。尚無證據證明 Abort、讀取其他物件或重新開埠能排除舊 ACK。需韌體端說明同步條件與轉接器排隊行為，才能評估自動恢復。

## 第二輪　主機端處理未確認寫入

此輪從 995758d 接續。只改 SDK、HMI、測試與對應檔案長度基準。程式沒有送出新的 Reset、Abort 或試寫命令來解鎖。

### 操作員會看到什麼

- 若出現「停止命令沒有確認」，依現場安全程序處理。診斷讀值不能取代獨立停機確認。不要為取得 ACK 重送原動作。
- 已確認現場安全、保持 CAN 連線時，選擇對應軸，再選「檢視 → 停止狀態查詢」。顯示該 Node 的 Net IO X（3014h）、CiA 402 狀態字（6041h）、有號速度原始值（606Ch），以及本次連線中未確認的 SDO 物件。有破折號代表無有效讀值。切換節點或斷線後捨棄舊結果。
- 此功能只讀。三筆讀取依序進行，時間點不同，各自不重試。MIT、Multi-Drive 的停機不能由這三個欄位證明。查詢不會解除寫入限制。停止已送出、SDO 已確認、機械已停止是三件事。
- 這版不會自動恢復同一連線中不明的寫入。新連線沒有舊標記。重新連線前需由操作員確認現場安全及舊通訊已結束，重新核對設備與參數。無法確認舊回覆是否仍在佇列時，保持停用。不能把重新開啟 CAN 介面、任一正常讀值或固定等候時間當作同步證明。

### 程式與測試變更

1. Session 對無等待者的 SDO 停止補送也記錄不確定性。即使第一筆收到明確 Abort，補送本身仍可能產生遲到的 ACK。受寫入檢查的同物件一般命令在送出前拒絕，停止仍能發送。後續回覆無法歸屬時拋出 AmbiguousDownloadError。
2. CiA 402 對模糊回覆保留後續停止責任，避免因該回覆立刻再送一筆。關閉時未確認的 Disable Voltage 進入 close_errors。控制頁和 Mini-Master 對 SDK 的無確認補送也檢查控制字確認狀態。
3. 架構測試發現原 RC 的 MIT Enable 與 Disable 交錯時，補發的 FD 未更新該軸停止計數。本輪補計一次，讓兩次 FD 之間排隊的工作失效。原本的幀順序不變。
4. 初跑 406 項中 7 項 OD 測試仍要求失敗後下一筆停止回覆能解除限制。修正斷言，確認停止有送出、不能把模糊 ACK 當成功、控制權仍受保護。後續 734 項中架構檢查指出兩處停止送出路徑。保留原檢查，調整補送標記位置與上述 MIT 計數。Mini-Master 的舊驗收也改為檢查警告與控制權保留。
5. 新增測試覆蓋無等待者的回覆、同物件普通寫入拒絕、停止仍送出、關閉錯誤、唯讀查詢及跨停止世代的結果失效。

### 第二輪實機證據

台北時間 2026-12-14 16:43，Node 6、can0。以限制封包的 SocketCAN 傳輸執行新查詢的讀值函式，沒有啟動實體 HMI 視窗。側錄只有三筆唯讀要求、三筆回覆。3014h = 0x0000，6041h = 0x0000，606Ch = 0，沒有新增介面錯誤。沒有在實機製造寫入逾時或改變運轉狀態。仍需操作員驗證真實故障、獨立回授與 Windows。

### 第二輪重現方式

從主工作區執行。日誌與校驗檔位於 `.audit/qualification/codex-stop-recovery-20261214/`。舊結果只供追溯，請依此輪修補檔與日誌判斷涵蓋範圍。

```bash
wt=.claude/worktrees/codex-stop-next
out=.audit/qualification/codex-stop-recovery-20261214
git -C "$wt" diff 995758d 5b05567 -- src tests scripts | cmp - "$out/tested.patch"
(cd "$out" && sha256sum -c SHA256SUMS)
.claude/tools/lowmem-test.sh "$wt" -vv tests/test_exit_alert.py tests/test_sdo_channels.py tests/test_sdo.py tests/test_object_write.py tests/test_controller.py tests/test_cia402.py tests/test_motor.py tests/test_session.py tests/test_ui_text.py tests/test_architecture.py tests/test_hmi.py::test_every_interface_string_has_simplified_and_english
.claude/tools/lowmem-test.sh "$wt" -vv tests/test_hmi_control.py tests/test_hmi_cia402.py tests/test_hmi_tools.py tests/test_hmi_monitor.py -k "stop or disable or unacknowledged or controlword or cia402_hold or enable or mini_master or minimaster"
(cd "$wt" && env -u PYTHONPATH .venv/bin/python scripts/typecheck.py && .venv/bin/python scripts/ratchet.py)
```

重播取同一天已錄好的 Net IO 兩筆不同寫入及 ACK。第一筆固定逾時，再試普通寫入應在傳送前被拒絕，停止則送出。測試分別注入僅舊回覆、重複舊回覆、舊回覆再加真回覆、全部遺失、僅真回覆。五種情形都必須保留標記。最後一種會保守地把真回覆列為結果不明，因為其內容與第一種完全相同。測試使用 mock，無實機傳送。第一次收集外部測試時誤載主工作區模組，未執行案例。已指定 worktree 設定，並在測試內檢查實際載入路徑。

```bash
.claude/tools/lowmem-test.sh "$wt" -c pyproject.toml -vv "$PWD/$out/test_capture.py"
```

| 第二輪最終項目 | 結果 | 日誌 |
|---|---|---|
| SDK、OD、退出、介面文字、架構等 | 734 通過，136.31 秒 | core.log |
| 實機封包離線故障重播 | 5 通過，2.79 秒 | replay.log |
| Ruff、格式、Pyright、Ratchet | Ruff、格式通過。143 個既有型別錯誤、139 個既有 Ruff 發現與 4 個長檔，皆無新增 | core.log、typecheck.log、ratchet.log |
| HMI 第一組 | 164 通過，1 項 Mini-Master 控制權失敗，已修正並複驗 | hmi.log、mini-fixed.log |
| HMI 第二組 | 183 通過，含上述控制權測試。3 項 UART 測試替身仍指向舊方法，更新後 3 項皆通過 | final-hmi.log、uart.log |
| 最終重點複驗 | 46 通過，19.62 秒，包含上述 4 項 | smoke.log |

依 pytest 案例 ID 去重，core、hmi、final-hmi、uart、smoke 五份日誌共 964 個案例，各自最後一次皆通過。另有 5 個外部重播案例。這是分批回歸結果，沒有在最終版本重跑全部案例。可直接查 last-results.tsv 的案例、結果及日誌。測試期間的程式版本分別存為 before-mini.patch（core、hmi）、before-uart-test.patch（final-hmi）和 tested.patch（uart、smoke）。最後兩版只差 UART 測試。最終修補檔 SHA-256 為 `b9eeb1122f5f22751d5c431319991a9448ae6ddae4d2a2efa9a371cb0296d9d8`。

Mini-Master 的 on_stop 原會在失敗時清掉所有控制權。現在以 SDK 的 CiA 402 啟用標記判斷，未確認時保留，確認完成或中斷連線後清除。UART 測試改攔截 StopReports.run_stops，驗證退出先完成停止，再關閉控制器，接著顯示 FREE 失敗，最後才銷毀視窗。Esc 與斷線維持背景停止。

```bash
.claude/tools/lowmem-test.sh "$wt" -vv tests/test_exit_alert.py tests/test_architecture.py tests/test_ui_text.py tests/test_hmi.py::test_every_interface_string_has_simplified_and_english tests/test_hmi_control.py::test_minimaster_keeps_a_cia402_hold_its_unacknowledged_disable_voltage_left_on tests/test_hmi_multidrive.py tests/test_hmi_cia402.py tests/test_hmi_tools.py -k "test_exit_alert or test_architecture or test_ui_text or test_every_interface or unacknowledged or minimaster or stop or disable"
.claude/tools/lowmem-test.sh "$wt" -vv tests/test_hmi_multidrive.py::test_uart_minimaster_free_failure_box_opens_after_the_other_stops_started
.claude/tools/lowmem-test.sh "$wt" -vv tests/test_exit_alert.py tests/test_sdo_channels.py tests/test_hmi_control.py::test_minimaster_keeps_a_cia402_hold_its_unacknowledged_disable_voltage_left_on tests/test_hmi_multidrive.py::test_uart_minimaster_free_failure_box_opens_after_the_other_stops_started tests/test_motor.py::test_enable_in_flight_repeats_disable tests/test_hmi_multidrive.py::test_minimaster_keeps_its_own_cia402_run_with_the_cia402_window_open tests/test_hmi_multidrive.py::test_emergency_stop_says_when_a_cia402_stop_was_not_acknowledged tests/test_architecture.py::test_every_stop_frame_the_sdk_sends_counts_for_its_motor
```

## 第三輪　離線研究與主機監聽延遲（基底 5b05567）

**結論**　SDK 能自行辨識一種假逾時。若回覆確實尚未到達接收執行緒，仍沒有可證實的自動解除寫入限制條件。這一輪未存取 CAN 介面或改動韌體。上一輪的日誌與 SHA-256 對應當時的程式，核對第二輪時請用 `git diff 995758d 5b05567 -- src tests scripts`。

### 修正與邊界

- 原流程在接收執行緒取得回覆後先叫用監聽回呼，再把資料交給等待者。監聽回呼卡住時，已收到的 ACK 仍會被判定逾時，觸發不必要的寫入封鎖。修改測試後先在舊程式重現，見 red.log。
- Session 在監聽回呼前把第一筆完整相符的下載 ACK 或 Abort 及單調時鐘時間記在原本請求上。正常情況仍走原本佇列。等待屆滿時，只有期限內已收到的相符回覆可供原請求使用。Abort 仍回報拒絕，既有不確定標記仍生效。沒有新增傳輸、重送或等候時間。
- 時間點是主機 RX 取得並記錄回覆的時間，非驅動器、USB 或 CAN 線上的時間。若監聽回呼卡在更早一幀而 RX 尚未讀到本次 ACK，仍會判定逾時。這項修正不清除先前的封鎖，不保證跨重連的舊回覆已排空。

### 為何不能用讀取成功解除限制

在 mock 讓 3014h:00h 的寫入逾時，連讀三次 6041h 成功，然後送出 3014h:00h 清除命令。此時收到的 `60 14 30 00 00 00 00 00` 可能是上一筆的遲到確認，也可能是本次清除命令的確認。即使兩次收發紀錄逐位元組相同，實際執行結果仍可能不同。test_read_barrier_cannot_prove_which_download_was_acknowledged 保留此反例。能讓舊回覆延遲任意久的模型下，增加有限次讀取或等待也無法排除此反例。

[CiA 的 SDO 說明](https://www.can-cia.org/can-knowledge/sdo-protocol)列出伺服器通道參數位於 1200h–127Fh，只有第一通道必須支援。本機 DEXMART CANopen 說明 v8 §4.1、§4.2、§4.4 描述預設通道、下載 initiate 與 Abort，沒有找到能證明舊回覆已清除的規定。專案隨附 13 份 EDS 皆未列出這個範圍的物件，含 OMS2MD1 V0100 的兩份。EDS 未列不能直接推論 V101b 韌體一定不支援。

掃描 44 份既有紀錄，限定文字格式符合 candump 的 Node 6、606h/586h、8-byte 資料幀。15,528,233 幀中辨識 1,240 筆 expedited 寫入，下一個請求前配到相同物件的 ACK 1,238 筆、Abort 2 筆。未發現 1201h–127Fh 的讀取要求。不同檔案可能重疊，且混合不同時間與韌體。紀錄僅是觀察次數，不能據此承諾延遲上限或排除舊 ACK。

未來若有該型號的第二條獨立 SDO 通道規格，可評估以不同回覆 CAN ID 隔離舊確認。這也不能撤銷已排隊的舊寫入，仍需確認原寫入的副作用與設備狀態。另一條可行路徑是取得設備和轉接器的明確清空保證。這兩項都不要求先修改韌體。

### 第三輪複驗

證據在主工作區 `.audit/qualification/codex-stop-offline-20261214/`。scan.py 只讀取檔案。captures.tsv 列出各來源檔的路徑、SHA-256 與計數。執行以下指令可核對受測版本和重現測試。

```bash
wt=.claude/worktrees/codex-stop-next
out=.audit/qualification/codex-stop-offline-20261214
git -C "$wt" diff 5b05567 f87e004 -- src tests | cmp - "$out/tested.patch"
(cd "$out" && sha256sum -c SHA256SUMS)
.claude/tools/lowmem-test.sh "$wt" -vv tests/test_session.py tests/test_sdo_channels.py tests/test_sdo.py tests/test_controller.py tests/test_cia402.py tests/test_motor.py tests/test_object_write.py tests/test_architecture.py tests/test_exit_alert.py tests/test_hmi_multidrive.py::test_session_tap_sees_rx_and_tx_and_a_failing_tap_is_harmless tests/test_hmi_multidrive.py::test_minimaster_ends_a_segmented_upload_it_started tests/test_hmi_control.py::test_minimaster_keeps_a_cia402_hold_its_unacknowledged_disable_voltage_left_on
.claude/tools/lowmem-test.sh "$wt" -c pyproject.toml -vv "$PWD/.audit/qualification/codex-stop-recovery-20261214/test_capture.py"
(cd "$wt" && env -u PYTHONPATH .venv/bin/python scripts/typecheck.py && .venv/bin/python scripts/ratchet.py)
```

最終回歸 regression.log 為 739 通過（124.65 秒），另以既有封包重播 replay.log 為 5 通過（2.28 秒）。Ruff、格式通過，Pyright 與 Ratchet 無新增問題。未重跑全套、Windows 或實機測試。受測差異的 SHA-256 為 `41df0fd446bb3c68e1233216b05366ae7ef4127d53633a3557f7ee603118a66c`。

## 第四輪　2026-12-14 離線研究與 12-15 上機準備

**決策**　維持 f87e004 的寫入限制。這輪只新增獨立探測腳本、離線測試及交接資料。沒有改 SDK、HMI 或韌體，沒有開啟實體 CAN。自動重新同步和解除限制仍未驗收。Windows 驗收另列。

### 哪些資訊還不夠

[CiA 301 §7.2.4.2.16](https://blog.mbedded.ninja/misc/can-protocol/cia-301-canopen-specification-document.pdf#page=47) 定義 Abort 為無確認服務。送出 Abort 無法證明先前的請求或回覆已排空。手邊 DEXMART CANopen 說明 v8 §4.1、4.2、4.4 也未提供排空保證。

新增兩個純記憶體測試，分別比較主機看到完全相同回覆的兩種歷史。這是對恢復條件的反例，並未證實 V101b 會重排封包。

| 案例 | 主機所見 | 仍可能不同的結果 |
|---|---|---|
| test_abort_and_reads_cannot_distinguish_delayed_ack | 第一次逾時、Abort、連讀三次、送停止後收到 6014300000000000 | 停止生效，或停止遺失且收到第一次寫入的舊確認 |
| test_fresh_zero_does_not_exclude_a_queued_write | 第一次逾時、Abort、停止確認、真正讀回零 | 第一次請求已遺失，或仍在排隊並於讀回之後才抵達 |

判定要分開處理兩件事。第一，如何排除舊確認被配對到新請求。第二，如何排除舊請求稍後生效。第二條通道若有獨立回覆 ID，只提供區分回覆的線索。要自動恢復，仍需確認主機、轉接器和驅動器的傳送順序、取消或排空語意及回覆來源。可採用現有設備的書面保證或可驗證的既有協定機制，無須預設更改韌體。有限次測到的最大延遲不能直接當成保證上限。

### 明天的唯讀實機檢查

依 [CiA SDO 說明](https://www.can-cia.org/can-knowledge/sdo-protocol) 和 [CiA 301 圖 65、表 64](https://blog.mbedded.ninja/misc/can-protocol/cia-301-canopen-specification-document.pdf#page=125) 搜尋選配通道。限操作員確認單一隔離、閒置驅動器、無其他主站、已知節點與 can0 設定正確後執行。以下假設節點仍為 6。先記錄實機型號、韌體、轉接器及位元率。腳本不變更介面設定。

```bash
cd /data/Dexmart/mit_hmi/.claude/worktrees/codex-stop-next
out=../../../.audit/qualification/codex-sdo-study-20261214
.venv/bin/python scripts/bench_sdo_channels.py --live --node 6 --out "$out/live-$(date +%Y%m%d-%H%M%S).json"
```

只從 600h + Node-ID 發 40h 讀取。前後讀 1001h，依序讀 1200h–127Fh 子索引 0，存在才按回報讀 1–3。探測前等 2 秒，請求間等 50 ms。SDK 可見的其他標準資料幀（含心跳）、逾時、非預期回覆、寬度錯、非零錯誤暫存器或未預期 Abort 都會中止。SocketCAN 封裝會忽略延伸、RTR 與錯誤幀，安靜檢查不能證明匯流排隔離。不要為跑完探測而停用心跳。未指定 --live 時只跑 mock。輸出檔不覆寫。

- complete=false 時保留部分 trace，檢查最後請求及 error。不要推論剩餘通道不存在。
- complete=true 只代表讀取流程完成。06020000 僅記為該索引回報物件不存在。即使 1200h 不公開也可能有預設 SDO 通道。
- candidate_only 僅通過基本格式與局部 ID 檢查。仍要核對主通道、客戶端限制、其他節點、PDO 與其他服務的 ID 占用。腳本不會用發現的 ID 發送，不會解鎖。elapsed_us 是本機觀測值。
- 若沒有候選通道，保留限制並向供應商核對上述順序和排空語意。不要用實機運動寫入重演記憶體反例。

### 第四輪測試與交接核對

在 worktree 執行 `../../tools/lowmem-test.sh . -vv tests/test_sdo_probe.py tests/test_sdo_channels.py tests/test_sdo.py tests/test_bench_scripts.py`。mock-final.json 共 130 筆，全部為 606h 上的 40h 讀取，其中 128 筆為模擬的物件不存在。Ruff 檢查兩個新檔通過。ratchet 既有 139 項與 4 個長檔，型別基線 143 項，皆無新增。

本機原始日誌留在主目錄下的 .audit，未提交。Claude Code 可從主目錄核對以下檔案，若 HEAD 已前進可指定第四輪提交代替 HEAD。

```bash
wt=.claude/worktrees/codex-stop-next
out=.audit/qualification/codex-sdo-study-20261214
(cd "$out" && sha256sum -c SHA256SUMS)
git -C "$wt" diff f87e004 HEAD -- src tests scripts | cmp - "$out/tested.patch"
```

tested.patch SHA-256 為 `6cbb39085dea18d9adbe2bcdcd5e29d5fabc7a5a84ec9fbafd82d54fc050cb2c`。

本輪 154 個案例全部通過（含新增 13 個），耗時 259.72 秒，check.sh 結束碼 0。均為離線測試。
