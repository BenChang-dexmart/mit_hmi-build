# 進度檢查點（2026-10-06 更新）

## 完成狀態

| 範圍 | 程式 | 審查 | 驗證等級 |
|---|---|---|---|
| 第一版：MIT 控制、SDO | 完成 | Opus 審過，已修正 | mock＋vcan |
| A：A_HMI 參數與監控 | 完成 | Opus 審過，已修正 | mock＋vcan |
| B：NMT、EMCY、心跳 | 完成 | Opus 審過，已修正 | mock＋vcan |
| C：PDO | 完成 | Opus 審過，已修正 | mock＋vcan |
| D：Multi-Drive | 完成 | Opus 審過（2026-10-03），已修正 | mock |
| E：CiA 402 | 完成 | Opus 審過（2026-10-03），Critical 已修正（halt 會 enable） | mock |
| 多馬達（SDK＋HMI，2026-10-07） | 完成 | Opus 審過（reviewer＋reviewer-b），已修正 | mock |

- 全面程式審查（2026-10-05，基準 `b6d990c`）：4 個 Opus reviewer 從頭審查，56 項全部修正並經複審，紀錄在 `docs/REVIEW.md`。之後只需審查 `b6d990c` 之後的 diff。
- 測試（全面審查修正後）：`bash scripts/check.sh` 為 428 passed、1 skipped（mock；skip 是需要 vcan 的測試）。vcan：主機 `kernel.apparmor_restrict_unprivileged_userns=1` 擋 `unshare`，改在主機 vcan0 跑 `tests/test_vcan.py` 為 1 passed（之後已刪除 vcan0）。
- 實機（2026-10-05，PJI106 node 6，操作員執行）：唯讀檢查、12 個操作員步驟、通訊逾時（`timeout-chain`、`timeout-poll`）都已完成。結果與證據路徑見 `docs/ACCEPTANCE.md` A／B 部分實機結果；證據在 `bench_evidence/`。
- 依實機結果修改 SDK（2026-10-05，Opus 審過）：保留列寫入前檢查驅動器自己的 Max／Min（含 `write_many`）；工程監控不存在時丟 `ConfigError`；mock 的 Alarm Reset 不清 0xD、Data01 依 enable 狀態變化；README 記錄通訊逾時行為。

## 下一步（下次實機）

2026-10-05 已跑完 `preop-mit`、模式切換（RAM＋Configure）、PDO echo、Multi-Drive JG（模式 2）、CiA 402 PV（單位 inc/s），結果見 `docs/ACCEPTANCE.md` 第二～四輪。剩下：

1. ~~新安全功能上機~~：2026-10-06 已跑 `watchdog-trip`（FD 在最後一筆 MIT 後 100.6 ms）、`multidrive-jog`（FREE 4 → SVON 7）、`cia402-velocity --max-velocity`、`mode-set` 1／2／5，結果見 `docs/ACCEPTANCE.md` 第五輪。
1b. ~~MIT 運動控制與停機邏輯上機~~：2026-10-06 第六輪已跑 `mit-move`、`mit-velocity`、`mit-torque`、`mit-rate`、`nmt-stopped`、`timeout-disabled`、`resetcomm-mode`、`md-fd-stop`、`md-preop-rpdo`，結果見 `docs/ACCEPTANCE.md` 第六輪。沒上實機的：set zero（操作員決定不測）、CSP／CSV 舊目標值、ALM_RST 後是否恢復運轉、Configure 是否重建 PDO mapping（SDK 都 fail-closed）。
1c. ~~全功能上機~~：2026-10-06 第七輪：MIT 單位、速度上限、±12.5 rad 鎖定、FC、set zero、Multi-Drive 位置命令／Net IO／Lite、CiA 402 PP／homing／cyclic／PT、PDO 寫入、維護功能，見 `docs/ACCEPTANCE.md` 第七輪。仍未測：帶負載、多顆馬達、PJI78／PJI57、可恢復 alarm 的 Alarm Reset、過流過溫等錯誤碼（無法安全製造）。
2. 使用者自己：A_HMI 開 `bench_evidence/20261005-160446-node6/current.PELB`，並與 A_HMI 同時讀值比對。
3. 未規劃：05-30 遮罩位元、PDO 32-bit mapping、其他 alarm 的 Alarm Reset、PJI78／PJI57、多顆同匯流排。

## 仍未解決

離線收斂（2026-10-05 晚）已完成：MIT 看門狗（預設 0.1 秒）、CiA 402 速度上限（呼叫端設定）與力矩上限、Multi-Drive COB-ID 檢查與 prepared 失效、ledgers 全部 Minor、bench 錯誤路徑測試、mock 依實機行為更新、vcan 測試（主機 vcan0）。剩下：

- 零增益時 tau 偏移（停用時平均 0.34 Nm）：確定是量測偏移，來源 UNKNOWN。
- 05-30 這類遮罩列，驅動器比整個 word 還是有效位元：UNKNOWN（SDK 比整個 word）。
- 6071h 力矩的基準電流：6075h 實機 15 A（datasheet 5.2 A），SDK 取較大者當基準；驅動器實際基準 UNKNOWN。
- SDO 遲到 abort 回覆的誤判：既有設計，實機是否發生 UNKNOWN。
- 看門狗、Multi-Drive FREE → SVON 檢查、CiA 402 速度上限已在 2026-10-06 上實機；全面審查的其餘修正（競態、NMT 前停機、close 順序等）只在 mock 驗證。新增的 UNKNOWN 見 `docs/ACCEPTANCE.md` 待查。
- 只驗過 PJI106；PJI78、PJI57 的韌體字串未登記（只能讀）；PJI57 CAN 版精確型號未知。多顆同匯流排未測：多馬達功能（2026-10-07）只在 mock 驗證，需第二顆馬達。

## 待使用者決定

- （無）

## 紀錄位置

- spec：`docs/superpowers/specs/`
- plan：`docs/superpowers/plans/`
- 每個子專案的 ruling 與延後處理的 Minor：`docs/superpowers/ledgers/`
- git：2026-10-05 的修改與 `bench_evidence/` 與離線收斂已 commit（`bd56e49`、`cd120e9` 與其後的離線收斂 commit），未 push。

