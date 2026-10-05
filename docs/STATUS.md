# 進度檢查點（2026-10-05 更新）

## 完成狀態

| 範圍 | 程式 | 審查 | 驗證等級 |
|---|---|---|---|
| 第一版：MIT 控制、SDO | 完成 | Opus 審過，已修正 | mock＋vcan |
| A：A_HMI 參數與監控 | 完成 | Opus 審過，已修正 | mock＋vcan |
| B：NMT、EMCY、心跳 | 完成 | Opus 審過，已修正 | mock＋vcan |
| C：PDO | 完成 | Opus 審過，已修正 | mock＋vcan |
| D：Multi-Drive | 完成 | Opus 審過（2026-10-03），已修正 | mock |
| E：CiA 402 | 完成 | Opus 審過（2026-10-03），Critical 已修正（halt 會 enable） | mock |

- 測試（2026-10-05 收尾）：`bash scripts/check.sh` 為 302 passed、2 skipped（mock）。`bash scripts/check-vcan.sh` 這次沒跑成（`unshare: write failed /proc/self/uid_map`），記為未執行。
- 實機（2026-10-05，PJI106 node 6，操作員執行）：唯讀檢查、12 個操作員步驟、通訊逾時（`timeout-chain`、`timeout-poll`）都已完成。結果與證據路徑見 `docs/ACCEPTANCE.md` A／B 部分實機結果；證據在 `bench_evidence/`。
- 依實機結果修改 SDK（2026-10-05，Opus 審過）：保留列寫入前檢查驅動器自己的 Max／Min（含 `write_many`）；工程監控不存在時丟 `ConfigError`；mock 的 Alarm Reset 不清 0xD、Data01 依 enable 狀態變化；README 記錄通訊逾時行為。

## 下一步（下次實機）

前置：`can0` 1 Mbps、另開 candump 錄全程。指令前綴 `P="env -u PYTHONPATH .venv/bin/python scripts/bench_operator.py --node 6 --model PJI106"`。

1. `$P preop-mit`：pre-op 下 MIT 是否可用（已審過，可直接跑）。
2. D／E（使用者 2026-10-05 決定：只改 RAM＋Configure，EEP 維持 6；馬達軸空，可轉）。步驟已改寫並通過 Opus 複審（2026-10-05）；未測的只有 mock 無法模擬的部分（週期 TPDO1、各模式下的 Data01）：
   1. `$P mode-set --mode 0`：先驗證 Configure 是否讓 01-11 生效（未實測）。
   2. `$P pdo-echo`
   3. `$P multidrive-jog`（會轉 ±60 rpm 各 1 秒）
   4. `$P mode-set --mode 5`
   5. `$P cia402-velocity --velocity 10`（單位未知，10 在 rpm 或 inc/s 都安全；看 6064h 變化推單位）
   6. `$P reset-node`，再確認 RAM 01-11 回到 6。
3. 使用者自己：A_HMI 開 `bench_evidence/20261005-160446-node6/current.PELB`，並與 A_HMI 同時讀值比對。

## 仍未解決

- 零增益時 tau 偏移（停用時平均 0.34 Nm）：確定是量測偏移，來源 UNKNOWN。
- 05-30 這類遮罩列，驅動器比整個 word 還是有效位元：UNKNOWN（SDK 比整個 word）。
- SDO 遲到 abort 回覆的誤判：既有設計，實機是否發生 UNKNOWN。
- 安全改善尚未動手：SDK 沒有控制迴圈看門狗工具（驅動器逾時保護會被 SDO 重置）；CiA 402 速度／力矩無上限；Multi-Drive `prepare()` 不檢查 RPDO COB-ID。
- 延後處理的 Minor 約 25 項：`docs/superpowers/ledgers/*.md`。
- bench 腳本的錯誤路徑（mode-set 拒絕、SVON 無效拒絕、FREE 重試）只有 happy path 的 mock 測試，未補單元測試。
- 只驗過 PJI106；PJI78、PJI57 的韌體字串未登記（只能讀）；PJI57 CAN 版精確型號未知。多顆同匯流排未測。

## 待使用者決定

- 今天的修改要不要 commit；`bench_evidence/` 要不要進 git。

## 紀錄位置

- spec：`docs/superpowers/specs/`
- plan：`docs/superpowers/plans/`
- 每個子專案的 ruling 與延後處理的 Minor：`docs/superpowers/ledgers/`
- git：已 commit 到 `50029ae`；2026-10-05 的修改尚未 commit。

