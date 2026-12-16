# 交接（2026-12-16 更新）

這份文件寫給之後接手 Dexmart HMI 的人。內容只列現況、步驟與還沒解決的事，細節在各檔案。

## 現況

- 公司 repo `Dexmart-electronics/mit_hmi` 的 `master` 是 1.11.1（381138e，2026-12-16）。1.11.0（12-15）與 1.11.1 都直接合併進 `master`，合併 commit 標 `[skip ci]`，沒有 tag 與 Release 頁。內容見 `CHANGELOG.md`。
- 下一版的開發分支 `dev/next-listen-level3`（Mini-Master 錄檔分析、等級 3 整批寫入含保留參數）：未審查，不發布、不合併，範圍等使用者決定。
- 公司 repo 的 GitHub Actions 因帳務額度停用，CI 一律在個人 repo `BenChang-dexmart/mit_hmi-build` 上跑，跳過公司 CI：`.claude/tools/ci-build.sh <分支>` 跑 `check.yml`，`.claude/tools/mirror-build.sh <commit> <新資料夾>` 跑 `release.yml` 並下載 Setup.exe 與 .deb。不要同時跑兩個。本機打包的 Linux 執行檔需要較新的 glibc，客戶的 Ubuntu 22.04 跑不起來，交付一律用 CI 的輸出。

## 實機驗證範圍

- 實機（操作員，PJI106 Node 6，韌體 OMS2MD1V101b，空載，Linux SocketCAN）：2026-12-14 驗過 MIT 運轉與停止、IO 運轉、03-05 RAM 與 EEP 寫入、Multi-Drive JG 與停止、Net IO 運轉與停止、關閉程式。證據在 `.audit/bench-accept-node6-20261214-145047/` 與 `.audit/rc-1214-fix/bench-20261214-155745/`（本機，未進 repo）。2026-12-15 在 1.11.0 的停止路徑上再驗：關閉程式、中斷連線後關閉、Net IO 與 Multi-Drive JG 運轉中停止，證據在 `.audit/bench-1215-XpIbVx/`（本機）。
- 1.11.1 新增的 Reset Drive 等待、介面修復與 Windows 畫面修正還沒有實機或 Windows 實測（`docs/ACCEPTANCE.md` 步驟 80）。
- 只在 mock 驗過：多軸同時運轉時的停止交錯、遲到的 SDO 回覆、UART 純監聽、Mini-Master 等級 3 運轉指令，以及 `docs/ACCEPTANCE.md` 裡標「待操作員」的步驟。
- 沒有驗過：Windows 實機安裝、升級、回退與執行；PJI57、PJI78；有負載的運轉。

## 發布前要做的事

1. 升版：`pyproject.toml`、`src/dexmart/__init__.py`、`tests/test_params_models.py` 的版本字串、README 的徽章；`docs/manual/manual.html` 裡每個 `DexmartHMI x.y.z`、Revision 與日期，再用 `/usr/bin/python3 docs/manual/build.py` 重建 PDF（需要 `google-chrome`、`pdfinfo`、`pdftotext`）；`CHANGELOG.md` 的「未發布」改成新版本標題。
2. 測試：在記憶體少於 8 GB 的電腦上一律用 `.claude/tools/lowmem-test.sh <checkout>`，它會一次跑一組；其他電腦可直接跑 `bash scripts/check.sh`。
3. 實機：照 `docs/ACCEPTANCE.md`，標「只由操作員執行」的步驟會讓馬達運轉或寫參數，要空載、旁邊開 `candump` 監聽。
4. 安裝檔：在合併後的 commit 上跑 `mirror-build.sh`，客戶只拿 `Dexmart_hmi_setup.exe`（需要系統管理員權限），公司內部用 `Dexmart_hmi_setup_internal.exe`（不需要）；腳本會核對兩個檔案各自的 Windows 與 release 兩份相同。

## 還沒解決的事

- 停止路徑（下一版優先）：同一物件、同一類 SDO 回覆沒有序號，遲到的確認可能被當成下一筆寫入的成功；中斷連線後立刻關閉程式，排隊中的清理可能還沒做完；關閉時的停止順序。
- 驅動器：V101b 韌體與 V0100 EDS 有 3 處寬度不同；2026-12-14 上午 can0 曾在 HMI 送出前就是 ERROR-PASSIVE，重啟介面後恢復，原因 UNKNOWN。
- Windows 上的 UART 純監聽拿不到同一批資料內的時間間隔，只能靠功能碼長度與 CRC 切幀（#50）。
- `feat/motor-control-owner`、Mini-Master 在看門狗 FD 之後是否自動停下、HWEEP 3081h 換頁、gs_usb 雙通道對應：仍待決定或驗證（見 `docs/ACCEPTANCE.md`）。

## 去哪裡找

- 功能說明與限制：`docs/manual/manual.html`（PDF 在同一個資料夾）。
- 每一項修改：`CHANGELOG.md`。
- 實機步驟與已知 UNKNOWN：`docs/ACCEPTANCE.md`。
- 開發方式、測試指令：`docs/DEVELOPMENT.md`。
