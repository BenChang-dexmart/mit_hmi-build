# 全面程式審查基準（2026-10-05）

- 基準：commit `b6d990c`。之後只需審查這個 commit 之後的 diff，並回頭確認下表「狀態」欄。
- 方法：4 個 Opus reviewer 各負責一區，從頭讀全部程式（不是 diff）；主 session 抽查。只讀程式、跑 mock，沒有送任何 CAN。
- 驗證等級：全部是 mock／離線。重現腳本放在 session scratchpad，沒有進 repo。
- 測試：`bash scripts/check.sh` 340 passed、1 skipped（vcan）。
- 修正（2026-10-05，未上實機）：下表全部 56 項（必修 2、應修 26、可選 28）已修，狀態欄「已修（mock）」= 只在 mock／離線驗證。修正後又經 4 輪 Opus 複審，各輪發現的新問題也已修：
  - 第 1 輪：RAM 01-11 寫入與 `prepare()` 的競態、reset communication 不解除 pending、NMT stop 前對 CiA 402 送 Disable voltage、`_stop_down` 較低狀態分支仍會遺失停機、CSP／CSV／CST 舊目標值、jog 的 SVON 檢查改為 FREE（4）→ SVON（7）、`alarm_reset` 要 confirm。
  - 第 2 輪：`send_rpdo` 與停機的競態（送出後重送停機字）、reset communication 旗標在送出前設定、`nmt()` 先送所有 FREE 再送 SDO 停機、60B0h。
  - 第 3 輪：停機重送改走有狀態檢查的入口（halt 字經 `halt()`、0x06／0x07 經 `_stop_down`），避免從較低狀態把狀態機往上推；Multi-Drive 的運轉命令若與停機競態，送出後補送停機。
  - 第 4 輪：第 3 輪的重送要先讀 6041h，但 statusword 何時反映剛送的寫入是 UNKNOWN，讀到舊狀態可能什麼都不送；改為重送不讀狀態：shutdown 以 disable voltage 重送，halt／disable operation 以 quick stop 重送（不會往上推狀態機；代價是 halt 被升級成 quick stop）。shutdown／disable operation 在較低狀態時改送 disable voltage，不再只記錄（6041h 可能還沒反映剛送出的 enable）。Multi-Drive 先讀計數再讀停機名稱。
  - 審查流程自第 4 輪起改為：一輪全審，加最多一輪只核對原清單的複審，修完即結束；剩下的列在「已知限制」，不再追查。
  - 修正後 `check.sh`：422 passed、1 skipped（mock）。
- 使用者決定（2026-10-05）：全部修；NMT 前先送 FREE；JG 上限由呼叫端設定；`--yes` 只能搭配 `--mock`。CSP／CSV／CST enable 前清零（CSP 設為目前位置）由 Claude 依 fail-closed 決定，可再調整。
- 下次審查：只看 `b6d990c` 之後的 diff（含本次修正的 commit）。

| 區 | 範圍 |
|---|---|
| 核心 | `motor.py`（MIT、看門狗、閘門、鎖）、`mit.py`、`session.py`、`controller.py`、`frame.py`、`errors.py`、`transport/socketcan.py` |
| 參數 | `sdo.py`、`driverlist.py`、`catalog.py`、`params.py`、`models.py`、`snapshot.py`、`monitor.py`、`data/*.json`、`motor.py` 參數路徑 |
| CANopen | `nmt.py`、`pdo.py`、`multidrive.py`、`cia402.py`、`motor.py` PDO／EMCY 路徑、`controller.close()` |
| 腳本與測試 | `transport/mock.py`、`scripts/*`、`tests/` |

「核對」欄：**重現** = 主 session 在 mock 跑過重現腳本；**證據** = 主 session 對照實機 `bench_evidence/` 或程式碼確認；空白 = 只有 reviewer 的結論。

## 🔴 必修

| # | 位置 | 問題 | 核對 | 狀態 |
|---|---|---|---|---|
| R1 | `motor.py:222-240`、`session.py:108` | 被閘門管的 SDO download：`_check_writable()` 與實際送出不是同一步，`close()` 的 stop_control 和 FD 可插在中間，download 排在 FD 之後送出（mock：RAM 09-17 被寫成 1）。最壞是 Net IO（可觸發 SERVO-ON），之後 session 已關閉。 | 重現 | 已修（mock） |
| R2 | `cia402.py:230,259,264,272` 對照 `:290-293` | 停機方法在 `_stop_lock` 外設 `_stopped`，再送停機字；`enable_operation` 在鎖內清除 `_stopped`。兩者交錯時停機被蓋掉（mock：controlword `06,07,0F,10F,0F`，halt 被 0x0F 解除）。 | 重現 | 已修（mock） |

## 🟡 應修

### 核心

| # | 位置 | 問題 | 核對 | 狀態 |
|---|---|---|---|---|
| C1 | `motor.py:780-799` | `enable()` 先 arm 看門狗、後送 FC；`disable()` 落在兩步中間會解除看門狗，之後 FC 才送出：驅動器 enable、看門狗沒計時。建議 FC 送出後再設一次 deadline。 | 重現 | 已修（mock） |
| C2 | `motor.py:761-767`、`multidrive.py:96`、`cia402.py:195` | `prepare()` 只讀 RAM 01-11，但 RAM 值要 Configure 後才生效（ACCEPTANCE 第二～四輪）。RAM 寫了沒 Configure 時，`prepare()` 可能誤判模式。 | 證據 | 已修（mock） |

### 參數

| # | 位置 | 問題 | 核對 | 狀態 |
|---|---|---|---|---|
| P1 | `sdo.py:97-100`、`tests/test_sdo.py:77` | abort 不比對 mux。實機 candump 6 筆 abort 都原樣帶回請求 mux，所以 §4.4 範例是文件錯誤。遲到或別人的 abort 會讓已執行的寫入被當成「被拒」而不封鎖。建議 mux 不符改拋 `SdoProtocolError`（封鎖寫入）。 | 證據 | 已修（mock） |
| P2 | `catalog.py:79-82`、`motor.py:729` | 檔案保留、沒有 overlay 的 06-27、09-25 範圍被鎖成 0..0；實機值 50、8736（Max 99、65535）。PJI106 自己的快照無法用 `write_many` 寫回。建議這類列也走 `check_drive_range`。 | 證據 | 已修（mock） |

### CANopen

| # | 位置 | 問題 | 核對 | 狀態 |
|---|---|---|---|---|
| N1 | `cia402.py:201,263-281` | close 停機只在 `prepare()` 註冊；沒 prepare 就 `quick_stop()` 再 `close()`，不送 disable voltage（mock 重現）。 | 重現 | 已修（mock） |
| N2 | `multidrive.py:152-154`、`controller.py:66-84` | Multi-Drive 唯一停機是 RPDO FREE；NMT pre-op／stop 後 PDO 不被處理（mock）。實機行為 UNKNOWN。`motion_sent` 時 `nmt()` 先送 FREE（使用者決定）。 | 重現 | 已修（mock） |
| N3 | `controller.py:113-120` | `close()` 逐台處理；第 1 台 CiA 402 的 SDO 停機逾時時，第 2 台的 FD／FREE 延後約 1 s。建議先對所有馬達送 best-effort 幀，再跑 SDO 停機。 | | 已修（mock） |
| N4 | `motor.py:316-322`、`multidrive.py:112-136`、`cia402.py:198-224` | `configure()` 在 download 後、鎖外才 invalidate；`prepared` 在 `_op_lock` 外檢查；`prepare()` 的比對與設定不是原子。多執行緒時 JG 可能送到已換模式的驅動器。 | | 已修（mock） |
| N5 | `motor.py:423-430` | `_invalidate_modes` 不清 PDO mapping 快取；Configure 是否重建 mapping：UNKNOWN。建議 fail-closed 一起清。 | | 已修（mock） |
| N6 | `motor.py:44-50,526-533,649` | TPDO 有號欄位只取自 ddi2；CiA 402 物件（6064h、606Ch 等）當無號解碼：位置 −1 變 4294967295。 | 重現 | 已修（mock） |
| N7 | `cia402.py:371-393,413-418` | `move_to`、`start_homing` 不檢查速度上限，速度由驅動器現有的 6081h／6099h 決定。 | | 已修（mock） |
| N8 | `cia402.py:283-323` | `enable_operation` 不清零也不檢查 60FFh／6071h；`set_mode` 在 operation_enabled 下也可切換。舊目標值可能在 enable 後立即生效（CiA 402 語意推測，實機 UNKNOWN）。 | | 已修（mock） |
| N9 | `cia402.py:246-247` | `switch_on()` 公開、不需 confirm、不設 `enabled`；transition 3 會接通功率段，`close()` 也不送 disable voltage。 | 證據 | 已修（mock） |
| N10 | `multidrive.py:185-188` | JG rpm 只檢查 int16，沒有呼叫端上限（CiA 402 有 `set_velocity_limit`）。Lite Duty 也沒範圍檢查。 | | 已修（mock） |
| N11 | `motor.py:664-683` | 直接用 `send_rpdo` 做 CSP／CSV／CST：沒有上限、不註冊 CiA 402 停機，`close()` 只送 MIT FD。 | | 已修（mock） |

### 腳本、mock 與測試

| # | 位置 | 問題 | 核對 | 狀態 |
|---|---|---|---|---|
| S1 | `bench_operator.py:654` | jog 的 SVON 檢查接受 Data01 ∈ {0,1,2,7}；實機模式 2 Configure 後已是 7，這道檢查一定會過。 | 證據 | 已修（mock） |
| S2 | `test_bench_scripts.py:213-220`、`mock.py:63,92` | mock 開機 Data01 一律 6，與實機模式 0（0）、模式 2（7）不同；`test_jog_refused_when_svon_has_no_effect` 靠錯的理由通過。 | | 已修（mock） |
| S3 | `mock.py:258-261`、`test_multidrive.py:71-72` | mock echo 是指令執行**後**的狀態，實機是**前**；測試斷言 JG echo = 60，實機會回 0。 | 證據 | 已修（mock） |
| S4 | `bench_operator.py:549-572` | `mode-set` 結束不檢查 Data01；`--mode 2` 後 Data01 = 7 仍 exit 0。 | | 已修（mock） |
| S5 | `bench_operator.py:117-133` | `comm-timeout` 用 SDO 輪詢，而 SDO 會重置 05-23 計時，設計上不可能觸發；已被 `timeout-chain`／`timeout-poll` 取代。 | | 已修（mock） |
| S6 | `bench_operator.py:60-114,481-493` | `enable-zero`、`hold`、`preop-mit` 在 disable 後不確認停止生效；`enable-zero` 沒有 try/finally。 | | 已修（mock） |
| S7 | `bench_operator.py:304-305,516-522` | timeout 步驟 reset node 後仍有 alarm 只印 WARNING、exit 0；`reset-node` 沒看到 boot-up 也 exit 0。 | | 已修（mock） |
| S8 | `mock.py`、`test_bench_scripts.py:27-58` | mock 沒有 05-23 逾時模型；timeout 步驟的觸發、Alarm Reset、reset node 還原等分支沒有測試。 | | 已修（mock） |
| S9 | `tests/test_vcan.py:10` | `DEXMART_TEST_VCAN` 不檢查是 vcan；設成 `can0` 會對實機送 FC 與 kp = 10 的 MIT。 | 證據 | 已修（mock） |
| S10 | `bench_operator.py:791,797` | `--yes` 說明是「rehearsal only」，但沒強制要 `--mock`；實機加 `--yes` 會略過 YES 確認。 | 證據 | 已修（mock） |
| S11 | `bench_operator.py:705` | `set_velocity_limit(abs(args.velocity))`：上限等於輸入值，打錯數字會直接送出。 | | 已修（mock） |

## 🟢 可選

| # | 位置 | 問題 | 狀態 |
|---|---|---|---|
| g1 | `motor.py:899-901` | 看門狗在 send 前就被餵；送出失敗也算餵食。 | 已修（mock） |
| g2 | `motor.py:855-866` | 看門狗第一次 FD 前不檢查 latch，可能抵銷剛送的 enable（偏安全）。 | 已修（mock） |
| g3 | `controller.py:117`、`motor.py:870` | 只捕捉 `DexmartError`；transport 拋非 OSError 時 close 跳過其餘馬達、看門狗執行緒結束。 | 已修（mock） |
| g4 | `session.py:64-67` | MIT feedback 長度錯誤每幀 `log.exception`，可能洗版；EMCY／心跳已改計數。 | 已修（mock） |
| g5 | `motor.py:129-141` | 心跳在 `_multidrive` 等欄位建立前就訂閱。 | 已修（mock） |
| g6 | `controller.py:21-31` | `load_params()` 失敗時 socket 沒有明確關閉。 | 已修（mock） |
| g7 | `motor.py:887-901` | 沒 enable 也會 arm 看門狗；觸發訊息叫人「enable() again」會誤導。 | 已修（mock） |
| g8 | `motor.py:219,546,889` | `read_pdo`、寫入、`prepare` 持有 `_op_lock` 期間擋住 `send_mit`，SDO 逾時會觸發看門狗。需寫進文件。 | 已修（mock） |
| g9 | `motor.py:892` | tau 上限只限制前饋 τff，不是總力矩。需寫進文件。 | 已修（mock） |
| g10 | `motor.py:225`、`cia402.py:157` | 直接讀 `Session._control_stopped`。 | 已修（mock） |
| g11 | `tests/test_motor.py:38` | unverified firmware 只測了 `prepare`、`write_param`，其他閘門路徑沒有測試。 | 已修（mock） |
| g12 | `sdo.py:13-40` | `ABORT_CODES` 少 0x06040041、0x06040042。 | 已修（mock） |
| g13 | `sdo.py:139` | client abort 錯誤碼靠例外訊息字串 `"toggle"` 判斷。 | 已修（mock） |
| g14 | `catalog.py:87` | `Entry.default` 是檔案預設值，與實機 default 表有 12 列不同；需寫進 docstring。 | 已修（mock） |
| g15 | `driverlist.py:13,192-195` | `parse_firmware` 忽略修訂字母，docstring 卻寫「Exact match only」。 | 已修（mock） |
| g16 | `motor.py:383-386` | `_dynamic_lock` 擋不住同時寫 09-17。 | 已修（mock） |
| g17 | `snapshot.py:28-38` 等 | 格式錯誤拋 `ValueError`／`KeyError` 等，不是 `ConfigError`。 | 已修（mock） |
| g18 | `motor.py:311-314`、`multidrive.py:138-166` | `alarm_reset()` 與 ALM_RST 不需 confirm；解除後是否恢復運轉 UNKNOWN。 | 已修（mock） |
| g19 | `cia402.py:231-240` | `_stop_down` 讀不到狀態時照送 0x07，可能觸發 transition 3；建議改送 DISABLE_VOLTAGE。 | 已修（mock） |
| g20 | `motor.py:562-571` | COB-ID 讀取 abort 時仍快取 mapping。 | 已修（mock） |
| g21 | `multidrive.py:218-221` | `wait_echo` 沒註明 echo 是處理指令前的狀態。 | 已修（mock） |
| g22 | `test_bench_scripts.py:19-24` | readonly 測試沒斷言「只送 SDO 讀取」；mock 預設有 3049h，實機沒有。 | 已修（mock） |
| g23 | `mock.py:1-10,200-229` | docstring 沒寫：模式 0 下 JG 會轉、Configure 不讓 Apply C 生效、reset 不重置 6041h／6061h。 | 已修（mock） |
| g24 | `test_bench_scripts.py:27-43` | rehearsal 漏了 `disabled-mit`、`comm-timeout`、`eep-readback`、`dynamic`（mock 實跑都 exit 0）。 | 已修（mock） |
| g25 | `bench_operator.py:815-823` | Ctrl-C 或 identity 讀取失敗不寫 evidence JSON。 | 已修（mock） |
| g26 | `bench_operator.py:604,629` | `pdo-echo`／`multidrive-jog` 用 RAM 01-11 判斷模式（同 C2）。 | 已修（mock） |
| g27 | `tests/test_motor.py:218,226` | 「沒解碼」用 sleep 後否定斷言，RX 變慢時會誤過。 | 已修（mock） |
| g28 | `tests/test_motor.py:456-457` | `enable()` 後才 `set_watchdog(2.0)`，負載高時可能 flaky。 | 已修（mock） |

## 審過且沒有問題的部分（摘要）

- **MIT 編解碼**：位元排列、截斷、預設範圍、NaN／Inf／超範圍拒絕與 OMX MIT v7 一致；實機 hold 的 kp／kd raw 與手算相符。FF×7 拒送條件正確。
- **閘門**：verified firmware、`prepare()`、各 `confirm`、未知結果封鎖寫入都在所有路徑上（R1 的時間窗除外）。鎖順序 dynamic → op → node 沒有死鎖；RX 執行緒只拿 `_cond`。
- **Session**：單一 RX 執行緒；RX 失敗喚醒等待中的 exchange；`send` 的檢查與送出在 `_control_lock` 下是原子的；`close` 可重複呼叫。
- **SDO**：expedited／segmented、toggle、size、client abort 格式符合 §4；位址對應（EEP、RAM、default、max、min）符合 §8.2、§14.3。
- **資料**：`models.json` 三個機種的規格與 parsed datasheet 一致；`params.json` 與 MIT v7 §6 一致；PELB 格式與 `106.PELB` 一致。
- **NMT／EMCY／PDO**：NMT 指令、EMCY 解碼（與實機 `086#0081100000001500` 一致）、PDO COB-ID、MapEntry 編碼、pack／unpack 符號處理都正確。
- **Multi-Drive**：指令碼與 §15.1、§15.2 一致，`split32` 與實機 `206#0A00003C00` 一致；停機不受閘門限制。
- **CiA 402**：controlword、statusword 遮罩、PP 握手、homing bit 與 §17 一致；啟用流程與 fault 拒絕正確。
- **bench 腳本**：所有 Refused 前置條件都在送動作幀前檢查；hold、timeout、preop-mit、jog、cia402-velocity 都有 finally 停止；`bench_readonly --mock` 實測只送 SDO upload。
- **mock**：與 ACCEPTANCE 實機結果一致的部分已逐項對照（差異見 S2、S3、S8、g23）。

## 2026-10-06 Opus 補審（基準 `5a9adc9`）

Workflow：3 個 Opus finder（只找單執行緒、正常呼叫順序的問題）＋每項 1 個 Sonnet 在 mock 寫重現腳本。4 項全部重現，全修（mock）。之前同樣範圍的 Sonnet 掃描回報 0 項。

| # | 位置 | 問題 | 嚴重度 | 狀態 |
|---|---|---|---|---|
| O1 | `motor.py` `set_watchdog` | `watchdog=None` 下 enable／send_mit 後再 `set_watchdog(0.1)` 不會開始計時，控制迴圈停了也不送 FD。複審補：`enable()` 送出 FC 後也設旗標（disable 插在 arm 與 FC 之間時）。 | 🔴 | 已修（mock） |
| O2 | `motor.py` `_write_locked` | RAM 01-11 寫入被 abort（沒寫入）仍標成 pending，`prepare()` 被擋到 configure／reset。 | 🟡 | 已修（mock） |
| O3 | `motor.py` `send_rpdo` | 直接用 `send_rpdo` 送 Multi-Drive 命令會略過速度上限、NMT 前與 `close()` 的 FREE；現在只允許 NULL（data 0；NoEcho NULL 199 不允許）。 | 🟡 | 已修（mock） |
| O4 | `cia402.py` `_stop_down` | 在 quick_stop_active 呼叫 `shutdown()`／`disable_operation()` 送 0x06／0x07，沒有對應轉換；現在送 disable voltage（transition 12）。 | 🟡 | 已修（mock） |

修正後 `check.sh`：427 passed、1 skipped（mock）。

## 已知限制（不修，等上機）

- quick stop 重送依賴 605Ah：若實機 605Ah 為 5～8，驅動器停在 quick_stop_active 並保持激磁，之後再收到 0x0F 會經 transition 16 重新 enable。605Ah 量到 5～8 時，halt／disable operation 的重送要改成 disable voltage。（2026-10-06：PJI106 實機 605Ah = 2，不成立；其他型號未讀。）
- 同步型 RPDO：SDK 不檢查 RPDO transmission type，`Controller.send_sync` 也不檢查停機紀錄；同步型 RPDO 在下一個 SYNC 才生效，會晚於停機重送。RPDO 預設 transmission type 是 UNKNOWN。（2026-10-06：PJI106 預設 RPDO1～4 都是 FEh 非同步，預設設定下不成立。）
- Multi-Drive 停機計數：計數在送出停機幀之前增加，兩個停機同時執行時 `+1` 不是原子操作；依 §15，FREE／ISTOP／SVOFF／BRAKE 都不會激磁，實機行為 UNKNOWN。

## 未檢查

- 所有實機行為。標 UNKNOWN 的項目：pre-op 下是否處理 RPDO、FD 在模式 0／2／5 能否停機、Configure 是否重建 PDO mapping、60FFh／6071h 在 disable 後是否保留、Alarm Reset 後是否恢復運轉、遲到的 SDO 回覆是否會出現。
- vcan 測試（這次沒跑）。
- OMJ1／OMS1 驅動器自己的 Max／Min 表。
- A_HMI 能否開啟 SDK 產生的 PELB。
- `docs/MONDAY_RUNBOOK.md`（已標為歷史文件）。
