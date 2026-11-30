# 1.7.0 上線驗收清單

給操作員做最後驗收與上線。程式碼已完成；在模擬（mock）下通過的不算驗收。結果記在 `docs/ACCEPTANCE.md` 各步驟下，證據放 `bench_evidence/`。

2026-11-19：1.7.0 先以預先發行版發布（使用者決定），1.6.1 仍是正式版。A 表第 6、7 項（自動搜尋、參數搜尋）已在 Linux 實機驗收，見步驟 43 (o)(p)；深度搜尋的詢問框與 8N1 以外的資料格式沒有測。A 表其餘各項與 B 表全部還沒有跑過，通過後才改成正式版。

2026-11-19 下午：A 表第 1～3 項與第 4 項的 (h)(i)(j) 已由操作員在 Linux 實機跑過（兩顆 PJI106 空載，node 1 韌體 V101b、node 6 韌體 V100b），日誌與 candump 的佐證和限制見步驟 42 (p)(q)。還開著的：第 4 項的 (k)(l)；(h) 要求的「介面全程 ERROR-ACTIVE」不成立（can0 全程 ERROR-PASSIVE，原因未查明，建議量終端電阻）；第 5、8 項；B 表全部。這次驗收發現的缺口（01-11 寫入 EEP 後沒有重新上電就能按 Enable）已修正並在實機確認（步驟 42 (r)）。使用者決定跳過 1.7.0（只有 tag，沒有安裝檔），改發含這個修正的 1.7.1 預先發行版；本清單剩下的項目通過後，才把 1.7.x 改成正式版。

1.7.x 相對 1.6.1 的內容見 `CHANGELOG.md`「1.7.1」與「1.7.0」：連線設定的自動搜尋、參數頁搜尋、MIT 多軸控制視窗（含拉桿）、MIT Enable 確認框開著時按 Esc 不再激磁（單軸也有這個問題）、開程式不自動連線、英文參數檔、Mini-Master 指令清單、Homing 逾時與行程上限等。

## A. 實機（Linux，兩顆 PJI106 node 3、6，空載）

步驟 42 (n) 已在 2026-11-18 讀過：can0 為 1 Mbps，程式讀得到（`bench_evidence/20261118-can0-bitrate.txt`）。

開始前另開一個終端機只聽匯流排，存證據：

```bash
candump -l can0
```

| 順序 | 步驟 | 內容 | 擋上線 |
|---|---|---|---|
| 1 | 步驟 42 (a)～(g) | 多軸 Enable、送出目標、Disable、Esc、占用拒絕、拔電跳脫、關窗 | 是 |
| 2 | 步驟 42 (o) | 拉桿：只動選取的那一軸，Enter 只套用該列 | 是 |
| 3 | 步驟 42 (m) | 確認框開著時按 Esc 再按「是」：不激磁（多軸、單軸各一次） | 是 |
| 4 | 步驟 42 (h)～(l) | 500 Hz、20 Hz 30 秒、Kp 150 拒絕、換驅動器型號拒絕、狀態列訊息 | 是 |
| 5 | 步驟 41 | Mini-Master 指令清單（只送讀取） | 是 |
| 6 | 步驟 43 (a)(c)～(g)(i)～(l) | 自動搜尋：UART 從錯的設定找到驅動器（含改過站號）、SocketCAN 的說明與 Node 1～127 批次詢問、停止、選擇框、找到後連線、站號 33～254 的詢問框 | 是 |
| 7 | 步驟 44 (a)～(d)、(f) | 參數頁搜尋，含在搜尋欄按 Esc 仍會急停 | 是 |
| 8 | 步驟 39、40 | Homing 補測、Net IO 其他功能代碼 | 否，補強覆蓋 |

步驟 42 的 UNKNOWN（掉幀、回授延遲、MIT 回授錯誤欄、Multi-Drive 在 01-11 = 6 的行為）請照實記錄，不論結果如何。

## B. Windows（真實電腦）

| 項目 | 內容 | 擋上線 |
|---|---|---|
| 自動搜尋（gs_usb） | 步驟 43 (b)(k)：轉接器設成不同速率時找得到驅動器、搜尋結束後能直接連線 | 是 |
| 自動搜尋（COM 埠） | 步驟 43 (i)(l)：Windows 的 USB 轉 RS-485 找得到驅動器、找到後能直接連線 | 是 |
| 參數搜尋顏色 | 步驟 44 (e) | 否 |
| Setup.exe | 安裝、WinUSB 自動綁定、開程式、✔ 連線、讀參數 | 是 |
| 確認框的 Esc | MIT 控制視窗 Enable 確認框開著時按 Esc：馬達不激磁；記錄對話框是否關閉、日誌有沒有 `emergency stop`。Windows 原生對話框可能吃掉 Esc，這只能在 Windows 上確認 | 是 |
| 步驟 35 (a)(c)(g) | USB 轉 RS-485 的 UART 連線、寫入、拔線後的日誌 `link` 行 | 否（1.6.1 起就待測） |
| 縮放 | 100%／125%／150% 下多軸視窗的拉桿與表格是否完整 | 否 |

## C. 驗收通過後的發布步驟

依 `docs/DEVELOPMENT.md`「發布流程」。

1. 版本改成 1.7.0：`pyproject.toml` 的 `version`、`src/dexmart/__init__.py` 的 `__version__`。
2. 說明書頁尾 Revision 與日期，`/usr/bin/python3 docs/manual/build.py` 重建 PDF。
3. `CHANGELOG.md` 的「未發布」改成「1.7.0 — 日期」，`docs/STATUS.md` 更新版本段落。
4. 全部測試：`bash scripts/check.sh`。
5. commit、`git tag -a v1.7.0`。push 與否由專案負責人決定；push tag 後 `release.yml` 建 Linux 與 Windows 版並開 Release 草稿。
6. Release 說明：產品介紹、功能、快速開始，不貼整份 CHANGELOG。

## D. 已知、不擋上線

- `tests/test_hmi.py` 整份執行偶發失敗（每次不同的測試，單獨重跑都通過；2026-11-18 記在 `docs/STATUS.md`）。
- `docs/COMPANY_QUESTIONS.md` 待公司回覆的問題。
- PJI57、帶負載、Windows 程式碼簽章。
