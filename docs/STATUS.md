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

2026-10-05 已跑完 `preop-mit`、模式切換（RAM＋Configure）、PDO echo、Multi-Drive JG（模式 2）、CiA 402 PV（單位 inc/s），結果見 `docs/ACCEPTANCE.md` 第二～四輪。剩下：

1. 使用者自己：A_HMI 開 `bench_evidence/20261005-160446-node6/current.PELB`，並與 A_HMI 同時讀值比對。
2. 未規劃：05-30 遮罩位元、PDO 32-bit mapping、其他 alarm 的 Alarm Reset、PJI78／PJI57、多顆同匯流排。

## 仍未解決

- 零增益時 tau 偏移（停用時平均 0.34 Nm）：確定是量測偏移，來源 UNKNOWN。
- 05-30 這類遮罩列，驅動器比整個 word 還是有效位元：UNKNOWN（SDK 比整個 word）。
- SDO 遲到 abort 回覆的誤判：既有設計，實機是否發生 UNKNOWN。
- 安全改善尚未動手：SDK 沒有控制迴圈看門狗工具（驅動器逾時保護會被 SDO 重置）；CiA 402 速度／力矩無上限；Multi-Drive `prepare()` 不檢查 RPDO COB-ID。
- 延後處理的 Minor 約 25 項：`docs/superpowers/ledgers/*.md`。
- bench 腳本的錯誤路徑（mode-set 拒絕、SVON 無效拒絕、FREE 重試）只有 happy path 的 mock 測試，未補單元測試。
- 只驗過 PJI106；PJI78、PJI57 的韌體字串未登記（只能讀）；PJI57 CAN 版精確型號未知。多顆同匯流排未測。

## 待使用者決定

- （無）

## 紀錄位置

- spec：`docs/superpowers/specs/`
- plan：`docs/superpowers/plans/`
- 每個子專案的 ruling 與延後處理的 Minor：`docs/superpowers/ledgers/`
- git：2026-10-05 的修改與 `bench_evidence/` 已 commit（`bd56e49`），未 push。

