# 星期一實機驗收流程（PJI106）

> **已於 2026-10-05 執行完畢，本檔只留作紀錄。** 結果見 `docs/ACCEPTANCE.md`（A／B 部分實機結果與第二～四輪），後續步驟見 `docs/STATUS.md`。之後新增的步驟（`timeout-chain`、`timeout-poll`、`preop-mit`、`mode-set`）不在本檔；`ram-write` 已改用 09-17；Multi-Drive JG 要 01-11 = 2，不是 0。

所有指令都在 `mit_sdk/` 下執行。輸出存到 `bench_evidence/`。

- **我（Claude）可以做的**：只讀與監聽，也就是 SDO 讀取與 candump。
- **只由你在自己的終端機執行的**：任何會讓馬達運轉、出力或改設定的步驟。

## 0. 前置（你）

1. 確認馬達沒有負載、周圍淨空，並準備好能隨時斷電的開關。
2. 接上 CAN adapter，設定介面：
   ```bash
   sudo ip link set can0 type can bitrate 1000000
   sudo ip link set can0 up
   ip -details -statistics link show can0
   ```
3. 另開一個終端機錄全程封包，整個驗收期間都不要關：
   ```bash
   mkdir -p bench_evidence && candump -L can0 > bench_evidence/$(date +%Y%m%d-%H%M%S)-candump.log
   ```

## 1. 唯讀檢查（我可以直接跑，約 1 分鐘）

```bash
env -u PYTHONPATH .venv/bin/python scripts/bench_readonly.py --channel can0 --node 6 --model PJI106
```

這一步會產生兩個檔案：
- `readonly.json`：身分、對應的參數檔、五組參數各 288 項、監控資料、履歷、診斷、Net IO。
- `current.PELB`：可以直接用 A_HMI 開啟比對。

要確認的事：
- `identity.firmware_version` 的完整字串。
- `driver_file` 是否為 `OMS2MD1_V0100`。
- 有沒有任何段落顯示 `ERROR`。

## 2. 開放寫入與控制（你決定）

把 `identity.firmware_version` 的完整字串加進 `src/dexmart/data/models.json` 中 PJI106 的 `verified_firmware`。

- 沒加之前，第 3 步每一項都會在送出任何封包前停止。
- 你同意的話，我可以幫你改這個檔案。

## 3. 操作員步驟（你，依序執行）

每一步都會先印出即將送出的內容，輸入 `YES` 才會送。每步結果存成一個 JSON 檔。

| 順序 | 指令（加在 `env -u PYTHONPATH .venv/bin/python scripts/bench_operator.py --node 6 --model PJI106` 後面） | 驗證什麼 | 會出力嗎 |
|---|---|---|---|
| 1 | `prepare` | 範圍讀取正確（只讀） | 否 |
| 2 | `disabled-mit` | 未 enable 時送 MIT，驅動器會不會回覆或動作 | 增益為 0 |
| 3 | `enable-zero` | enable、零增益 MIT、disable 的回饋與錯誤碼 | 增益為 0 |
| 4 | `hold --kp 5 --kd 0.5 --seconds 2 --rate 100` | 2 秒內維持在原位置 | **是**，小增益 |
| 5 | `comm-timeout --seconds 2` | 停止送 MIT 後，通訊逾時保護（0xD）多久觸發 | 否（零增益） |
| 6 | `ram-write` | RAM 07-23 寫入與讀回，最後還原 | 否 |
| 7 | `configure` | Configure 對 RAM／EEP 的實際作用（用 09-17 測試，最後還原）。送出前會比對 RAM 與 EEP 全部參數，09-17 以外有任何差異（例如只在 RAM 設成 MIT 的 01-11）就拒絕執行 | 否，但可能改變控制模式，所以有預先檢查 |
| 8 | `eep-readback` | 寫 EEP 後立即讀回是否反映（最後還原）。有與 configure 相同的預先檢查 | 否 |
| 9 | `dynamic` | Dynamic 分頁 0～3（最後還原 09-17） | 否 |
| 10 | `alarm-reset` | Alarm Reset 前後的 alarm 狀態 | 否 |
| 11 | `nmt-cycle` | NMT 狀態切換與心跳（暫時開啟 100 ms 心跳，最後還原） | 否 |
| 12 | `reset-node` | NMT 重開機與上線報文（**馬達會失去出力**） | 否 |

任何一步出現異常就停下來，先把 `bench_evidence/` 給我看再繼續。第 4 步之後可以手動摸一下關節，確認確實有保持力，並記下觀察。

## 3b. 選做：需要改控制模式的步驟

PDO echo、Multi-Drive、CiA 402 都要把 01-11 從 6（MIT）改成 0、1、2 或 5。01-11 的 Apply 為 C，所以修改可能需要 Configure 或重新上電，也可能寫進 EEP。PJI106 若和機器狗共用，請先決定可不可以這樣改，以及改完是否要改回 6。目前這幾項只在 mock 上驗證過。

| 指令 | 驗證什麼 | 前提 |
|---|---|---|
| `pdo-echo` | RPDO1 送出 Multi-Drive NULL，收到 TPDO1 echo | 01-11 ∈ {0, 1, 2} |
| `cia402-velocity --velocity N` | CiA 402 PV：enable → +N → −N（各 1 秒）→ 0 → disable voltage。N 的單位取決於 Factor group，唯讀檢查會一併列出 6096h（**馬達會轉**） | 01-11 = 5 |
| `multidrive-jog` | NULL → SVON → JG +60 → JG −60（各 1 秒）→ ISTOP → FREE，記錄每個 echo（**馬達會轉**） | 01-11 ∈ {0, 2} |

## 4. 收尾

1. 停止 candump。
2. 把 `bench_evidence/` 整個資料夾給我。我會比對預期結果，更新 `docs/ACCEPTANCE.md` 的 UNKNOWN 清單與 SDK。
3. 如果 A_HMI 也在這台機器上，請用它開啟 `current.PELB` 和你的 A_HMI 存檔，確認兩者格式相容。

## 預期結果（mock 演練值，僅供參考，不代表實機）

| 項目 | 預期 |
|---|---|
| 驅動器名稱 | `01-OMS2C-N015RE`（2026-09-29 capture） |
| 韌體 | `OMS2MD1V100b 2026070210T11`（2026-09-29 capture） |
| RAM 01-11 | 6（MIT 模式） |
| RAM 07-23 | 32（3.2 rad，2026-09-29 capture 的 EEP 值） |
| RAM 07-25 | 600（60.0 Nm，2026-09-29 capture 的 EEP 值） |
