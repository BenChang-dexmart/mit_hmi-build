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

- 全面程式審查（2026-10-05，基準 `b6d990c`）：4 個 Opus reviewer 從頭審查，56 項全部修正並經複審，紀錄在 `docs/REVIEW.md`。之後只需審查 `b6d990c` 之後的 diff。
- 測試（全面審查修正後）：`bash scripts/check.sh` 為 422 passed、1 skipped（mock；skip 是需要 vcan 的測試）。vcan：主機 `kernel.apparmor_restrict_unprivileged_userns=1` 擋 `unshare`，改在主機 vcan0 跑 `tests/test_vcan.py` 為 1 passed（之後已刪除 vcan0）。
- 實機（2026-10-05，PJI106 node 6，操作員執行）：唯讀檢查、12 個操作員步驟、通訊逾時（`timeout-chain`、`timeout-poll`）都已完成。結果與證據路徑見 `docs/ACCEPTANCE.md` A／B 部分實機結果；證據在 `bench_evidence/`。
- 依實機結果修改 SDK（2026-10-05，Opus 審過）：保留列寫入前檢查驅動器自己的 Max／Min（含 `write_many`）；工程監控不存在時丟 `ConfigError`；mock 的 Alarm Reset 不清 0xD、Data01 依 enable 狀態變化；README 記錄通訊逾時行為。

## 下一步（下次實機）

2026-10-05 已跑完 `preop-mit`、模式切換（RAM＋Configure）、PDO echo、Multi-Drive JG（模式 2）、CiA 402 PV（單位 inc/s），結果見 `docs/ACCEPTANCE.md` 第二～四輪。剩下：

1. 下次上機先跑一輪新安全功能（都只在 mock 驗證過）：看門狗、`multidrive-jog`（新的 FREE → SVON 檢查）、`cia402-velocity --velocity 2000 --max-velocity 2000`、`mode-set`。操作指令變化：實機每一步都要打 YES（`--yes` 只能搭配 `--mock`）；`comm-timeout` 已停用，改用 `timeout-chain`／`timeout-poll`；`mode-set --mode 2` 與 `multidrive-jog` 分開跑。
2. 使用者自己：A_HMI 開 `bench_evidence/20261005-160446-node6/current.PELB`，並與 A_HMI 同時讀值比對。
3. 未規劃：05-30 遮罩位元、PDO 32-bit mapping、其他 alarm 的 Alarm Reset、PJI78／PJI57、多顆同匯流排。

## 仍未解決

離線收斂（2026-10-05 晚）已完成：MIT 看門狗（預設 0.1 秒）、CiA 402 速度上限（呼叫端設定）與力矩上限、Multi-Drive COB-ID 檢查與 prepared 失效、ledgers 全部 Minor、bench 錯誤路徑測試、mock 依實機行為更新、vcan 測試（主機 vcan0）。剩下：

- 零增益時 tau 偏移（停用時平均 0.34 Nm）：確定是量測偏移，來源 UNKNOWN。
- 05-30 這類遮罩列，驅動器比整個 word 還是有效位元：UNKNOWN（SDK 比整個 word）。
- 6071h 力矩的基準電流：UNKNOWN（可讀 6075h 比對）。
- SDO 遲到 abort 回覆的誤判：既有設計，實機是否發生 UNKNOWN。
- 看門狗、CiA 402 上限、Multi-Drive 檢查與全面審查的修正都只在 mock 驗證，未上實機。新增的 UNKNOWN 見 `docs/ACCEPTANCE.md` 待查。
- 只驗過 PJI106；PJI78、PJI57 的韌體字串未登記（只能讀）；PJI57 CAN 版精確型號未知。多顆同匯流排未測。

## 待使用者決定

- （無）

## 紀錄位置

- spec：`docs/superpowers/specs/`
- plan：`docs/superpowers/plans/`
- 每個子專案的 ruling 與延後處理的 Minor：`docs/superpowers/ledgers/`
- git：2026-10-05 的修改與 `bench_evidence/` 與離線收斂已 commit（`bd56e49`、`cd120e9` 與其後的離線收斂 commit），未 push。

