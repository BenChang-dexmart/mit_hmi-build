# 進度檢查點（2026-10-03 更新）

## 完成狀態

| 範圍 | 程式 | 審查 | 驗證等級 |
|---|---|---|---|
| 第一版：MIT 控制、SDO | 完成 | Opus 審過，已修正 | mock＋vcan |
| A：A_HMI 參數與監控 | 完成 | Opus 審過，已修正 | mock＋vcan |
| B：NMT、EMCY、心跳 | 完成 | Opus 審過，已修正 | mock＋vcan |
| C：PDO | 完成 | Opus 審過，已修正 | mock＋vcan |
| D：Multi-Drive | 完成 | Opus 審過（2026-10-03），已修正 | mock |
| E：CiA 402 | 完成 | Opus 審過（2026-10-03），Critical 已修正（halt 會 enable） | mock |

- 測試：`bash scripts/check.sh` 為 293 passed、1 skipped；`bash scripts/check-vcan.sh` 為 1 passed。
- 實機：全部尚未驗證。

## 下一步

1. D 與 E 審查已做，修正後待 reviewer 複審；Minor 記在 ledgers/D.md、E.md。
2. 星期一實機驗收：依 `docs/MONDAY_RUNBOOK.md` 執行。核心是第 1～3 步：唯讀檢查、登記韌體、12 個操作員步驟。
3. 依實機結果，消化 `docs/ACCEPTANCE.md` 的 UNKNOWN 清單。

## 待使用者決定

- 是否在 `models.json` 登記實機讀到的韌體字串。登記之前，所有寫入與控制都會被拒絕。
- 選做步驟（PDO echo、Multi-Drive、CiA 402）需要把 01-11 從 6 改成 0、2 或 5：
  - 星期一要不要改？
  - 改完是否改回 6？可能寫進 EEP。
  - PJI106 是否和機器狗共用？
- PJI57 CAN 版的精確型號與韌體字串。

## 紀錄位置

- spec：`docs/superpowers/specs/`
- plan：`docs/superpowers/plans/`
- 每個子專案的 ruling 與延後處理的 Minor：`docs/superpowers/ledgers/`
- git：`mit_sdk/` 尚未 commit。
