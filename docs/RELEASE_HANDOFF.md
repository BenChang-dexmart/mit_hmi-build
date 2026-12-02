# Release 交接（2026-12-02，Ben → Chaim）

這份文件寫給接手下一次 release 的人。內容只列現況與步驟，細節在各檔案。

## 現況

- 公司 repo `Dexmart-electronics/mit_hmi` 的 `master` 停在 1.7.1 加上 PR #6（`22bf876`，UART 標籤、RS 選項、日誌匯出）。
- 1.8.0 已在 2026-11-28 以預先發行版發布，但發布在 Ben 的個人 repo `BenChang-dexmart/mit_hmi-build`（tag `v1.8.0`），沒有進公司 repo 的 `master`。
- 這次推上來的分支包含 1.8.0 的全部內容，加上 1.8.0 之後的修改（`CHANGELOG.md` 的 1.9.0 段落）。版本號已升為 1.9.0（預先發行版）。
- 所有新功能都只在 mock（模擬驅動器）上測過，還沒有在實機或 Windows 實機上跑過，除非 `docs/ACCEPTANCE.md` 該步驟另有實機紀錄。

## 發布前要做的事

1. 這條 PR 已把版本升到 1.9.0、說明書改成 Revision 1.9，PDF 也已重建。之後再升版時改這幾處：
   - `pyproject.toml`、`src/dexmart/__init__.py`、`tests/test_params_models.py` 裡的版本字串、README 的徽章。
   - `docs/manual/manual.html` 裡每個 `DexmartHMI x.y.z`、Revision 與日期，再用 `/usr/bin/python3 docs/manual/build.py` 重建 PDF（需要 `google-chrome`、`pdfinfo`、`pdftotext`，在 Linux 上做）。
   - `CHANGELOG.md`：把「未發布」改成新版本的標題。
2. 跑 `bash scripts/check.sh`（ruff、格式、型別檢查、全部 mock 測試）。記憶體少於 8 GB 的電腦要分段跑，例如先跑 `tests/test_hmi.py` 以外的檔案，再把 `tests/test_hmi.py` 用 `-k` 分兩半。
3. 實機步驟：`docs/ACCEPTANCE.md` 第 50～65 步是 1.8.0 之後新增的。標「只由操作員執行」的步驟會讓馬達運轉或寫參數，要空載、旁邊開 `candump` 監聽。至少先做擋上線的項目（`docs/GO_LIVE_1.7.0.md` 的「擋上線」欄）。
4. PR 合併進 `master` 後，在合併的 commit 上打 tag `v<版本>` 並推上去。`.github/workflows/release.yml` 會建 Linux 與 Windows 版，在草稿 Release 上只放 `DexmartHMI-<版本>-Windows-Setup.exe`。
   - 如果 job 失敗並寫「Artifact storage quota has been hit」，不用改程式；1.7.1 與 1.8.0 發布時都遇過，隔幾小時後用 `gh run rerun <id> --failed` 重跑。超過一天要整個 workflow 重跑（暫存檔只保留一天）。
5. 下載 Setup.exe，核對 release job 印出的 sha256，再把草稿 Release 改成正式。還有實機項目沒跑時，標成預先發行版（pre-release）。

## 還沒決定的事（要你或公司決定）

- `feat/motor-control-owner`（每顆馬達單一控制出口）是 Ben 本機的分支，沒有推上來、也沒有合併。用 OD 寫 6040h Enable 之後，CiA 402 頁面的 Enable 會被拒，但頁面的速度目標可以借 OD 的控制權送出，要不要分開需要決定。
- Mini-Master 指令清單在 SDK 看門狗送出 FD 之後，仍會繼續送下一行；要不要改成自動停下。
- HWEEP 的位址 3081h 只在 PJI106 上用唯讀讀取確認過，換頁（寫 RAM 09-17）與其他系列都還是 UNKNOWN。
- gs_usb 雙通道轉接器「USB 位置較小的那一半 = 外殼 CH0」是推論，要用 `docs/ACCEPTANCE.md` 第 64 步在 Windows 上確認。

## 去哪裡找

- 功能說明與限制：`docs/manual/manual.html`（PDF 在同一個資料夾）。
- 每一項修改：`CHANGELOG.md`。
- 實機步驟與已知 UNKNOWN：`docs/ACCEPTANCE.md`。
- 開發方式、測試指令：`docs/DEVELOPMENT.md`。
