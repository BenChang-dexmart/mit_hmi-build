# 2026-12-14 停止路徑交接

本機分支 `codex-stop-next`，worktree 在主目錄的 `.claude/worktrees/codex-stop-next`。基底為 `integration/rc-1214` 的 `88d5f00954cb1411d430594d0a9d74859dd8e34c`，未包含主工作區未提交的變更。請先確認整合目標，避免把整個 RC 的差異算進本次修改。此次沒有改版號、安裝程式或新增功能。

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

## 本機回歸報告

Ubuntu 26.04.1、Python 3.14.4、pytest 9.1.1、Tk/Xvfb、mock。主工作區下的 `.audit/qualification/codex-stop-next-20261214/` 保存逐項輸出、失敗初跑、靜態檢查和受測修補檔。此目錄僅留本機。確認測試涵蓋的程式版本可執行下列指令，預期 SHA-256 為 `515ee783c9e6c43ef2dc1b25ff78ac517480282bbef560bbe038c9f4241bd950`。

```bash
git -C "$wt" diff 88d5f00 HEAD -- src tests scripts | sha256sum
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
