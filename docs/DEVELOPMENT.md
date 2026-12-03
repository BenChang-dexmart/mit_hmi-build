# 開發說明

給要修改、測試或發布 `dexmart` SDK 與 Dexmart HMI 的工程師。使用方式見 [README.md](../README.md) 與 [GUIDE.md](GUIDE.md)，實機驗證結果與未解決事項見 [ACCEPTANCE.md](ACCEPTANCE.md)，進度見 [STATUS.md](STATUS.md)。

## 架構

```
Controller → Motor → mit.py / sdo.py → Session → Transport
dexmart_hmi (tkinter) → Worker 執行緒 → Controller
```

- `session.py`：持有 transport 與唯一的 RX 執行緒。`0x580+node` 的回覆交給正在進行的那一筆 SDO，其他 ID 交給訂閱的 handler（MIT 回饋 `0x10+motor_id`、EMCY、心跳、TPDO）。RX 失敗會喚醒等待中的呼叫並丟 `TransportError`，之後只剩 `send_best_effort`（送 FD）可用。
- `mit.py`、`sdo.py`、`pdo.py`：純編解碼，沒有狀態。
- `motor.py`：所有安全規則都在這裡：寫參數要有參數檔（或已驗證韌體）；控制（MIT／Multi-Drive／CiA 402 `prepare()`、Net IO X）要同一型號的 `.mdi2` 與 `.ddi2`（檔頭 Model／FW／Version 相同）都在、且 1008h device name 列在該型號的 `device_names`，或韌體在 `verified_firmware`（`_require_control`）；控制前要 `prepare()`（確認 RAM 01-11 = 6，讀 07-23～25 的範圍）；寫參數依參數檔 Max／Min 檢查並讀回；EEP、set zero、Alarm Reset、Configure 要 `confirm=True`；寫入結果未知（非 SDO abort）就封鎖後續寫入；`write_many` 拒絕與 node 不同的 09-19（別台的參數檔）；RPDO 不能映射參數物件（3001h～3027h，Net IO 3014h／301Eh 除外；303Dh～3045h），M1／M2 Multi-Drive 在公開路徑只放行 NULL；tau 前饋超過峰值拒絕；編碼成 `FF×7` 前綴的 MIT 值拒絕。`_op_lock` 串行化 prepare／write／enable／set_zero／send_mit；`disable()` 不加鎖。MIT 合法 ID 只有 0x01～0x0F、0x21～0x2F、0x41～0x4F、0x61～0x6F；其他 node（1～127）只能做 SDO，`disable()` 不送任何 frame（FD 的 ID 會撞到別顆的回饋 ID）。
- MIT 看門狗（預設 0.1 s）：`enable()` 之後沒有 `send_mit` 就由背景執行緒送 FD，之後 `send_mit` 被拒絕直到 `enable()` 或送出 `disable()`。這是 SDK 唯一在背景送的 frame。
- `controller.py`：多顆馬達共用一個 Session。`send_mit_many`／`wait_states` 批次 MIT，`disable_all()` 對每顆送 FD 再跑已註冊的停止指令，`close()` 先 `stop_control()` 再逐顆 FD、frame 停止、SDO 停止。NMT 命令要 `confirm=True`。訂閱 000h：其他主站送的 reset communication 與 `nmt_reset_communication()` 一樣保留 01-11 未生效的鎖定。`Session` 拒絕非有限或 ≤ 0 的 `sdo_timeout`；HMI 的命令列、連線設定、進階設定都用 `theme.sdo_timeout()`（0.05～10 s）與 `theme.bitrate()` 檢查。
- `multidrive.py`（§15 經 RPDO）、`cia402.py`（§17 經 SDO）：停止類指令不經任何閘門；運轉指令要 `confirm=True` 與 `prepare()`；速度上限由呼叫端設定（沒有預設）。
- `driverlist.py`、`catalog.py`：解析隨附的 A_HMI 參數檔（`src/dexmart/data/driverlist/*.mdi2|ddi2`），依韌體字串選檔，Modbus 位址對應到 `0x3000+group`／`0x303C+group`，sub-index 為 item。`catalog.py` 把 `params.json` 的補充（MIT 參數、01-11 的 6 = MIT_Mode、09-19 的 1～15 限制）合併進去。
- `eds.py`：讀公司的 CANopen EDS 檔（`src/dexmart/data/eds/*.eds`，檔名 `<型號>_V<版本>_<日期>_R<n>[_<變體>].eds`），依韌體字串選檔（規則同 DRIVERLIST：型號與版本要相同），`writable_parameter()` 決定 OD 分頁哪些物件可以改（只有 EEP／RAM 參數表裡參數檔有定義、非保留的項目；其他一律不可）。執行檔旁的 `eds/` 資料夾的檔案優先於內建的同型號同版本檔。
- `transport/`：`socketcan.py`（Linux）、`pycan.py`（python-can，Windows gs_usb）、`mock.py`（`MockDrive`、`MockTransport`，一次性故障注入 `drive.inject`）。
- `dexmart_hmi/`：`app.py` 主視窗與連線（多顆 node、目前軸、急停對全部送 FD）、`pages.py` 各頁與視窗（參數、監視、診斷、MIT、Net IO、多軸總覽、單軸監視）、`od_page.py` OD 分頁（只讀物件；寫入一律交給參數頁的 `ParamsPage.edit`，本身沒有 SDO 下載）、`worker.py` 單一工作執行緒（所有 SDK 呼叫都在這裡，依序執行）與 `MitStreamer`、`strings.py` 三語字串表、`theme.py` 版面與設定檔。

資料而非程式：`src/dexmart/data/models.json`（型錄值、`device_names`、`verified_firmware`；見上方控制規則）、`params.json`（補充參數、可寫白名單）、`data/driverlist/`（A_HMI 原始參數檔，不改內容）、`data/eds/`（公司的 EDS 檔，不改內容）。

協定依據：`tech file/parsed/*.md`（CANopen 說明 v8、OMX MIT Mode v7、PJI 型錄；不在 git）與 `bench_evidence/` 的實機紀錄。文件與實機不一致的地方列在 `ACCEPTANCE.md`「已知文件疑點」。不確定的驅動器行為一律標 UNKNOWN，不猜。

## 測試

```bash
bash scripts/check.sh                                  # ruff check + format check + pytest（全部 mock，約 5 分鐘）
bash scripts/check.sh tests/test_motor.py::test_name   # 單一測試
bash scripts/check-vcan.sh                             # 真實 SocketCAN 路徑，在 vcan0 上
bash scripts/check_reviewed.sh                         # 建 app/ 前：每個程式 commit 都有審查紀錄（見發布流程）
.venv/bin/ruff format src tests scripts                # 先格式化再跑 check.sh
```

- 一律經 `.venv/bin`，並用 `env -u PYTHONPATH` 與 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`（腳本已包含）：本機的 ROS 環境會干擾 pytest。測試直接從 `src/` 匯入（pytest `pythonpath`），不需安裝。
- `check.sh` 與 `check-vcan.sh` 每次執行都把完整輸出另存一份到自己的檔案 `${TMPDIR:-/tmp}/mit_hmi-check-<UTC 時間>-<pid>.log`（vcan 為 `mit_hmi-check-vcan-…`），第一行與最後一行印出路徑，最後一行附結束碼。不必再自己導向到檔案；同時跑好幾個也不會互相覆蓋（2026-11-27 以前多個 agent 選了同一個檔名）。結束碼與參數不變。
- `check-vcan.sh` 優先用獨立的 user／network namespace；本機 `kernel.apparmor_restrict_unprivileged_userns=1` 擋 `unshare`，就改用主機上已建好的 `vcan0`（`sudo modprobe vcan; sudo ip link add vcan0 type vcan; sudo ip link set vcan0 up`，用完刪掉）。兩者都不行時結束碼 2：記錄為「vcan 未跑」。
- HMI 測試（`tests/test_hmi.py`）會開真的 Tk 視窗（隱藏），沒有顯示器會 skip。等待一律用 `_until(window, cond, timeout)`，不要用固定秒數：機器忙時固定等待會讓測試偶發失敗（2026-10-07）。
- mock 的行為以 2026-10-05～07 的實機為準（見 `transport/mock.py` docstring）；mock 或 vcan 通過**不是**實機驗證。
- CI：`.github/workflows/check.yml` 在每次 push／PR 跑 `ruff check`、`ruff format --check` 與全部 pytest（Python 3.11、3.13，`xvfb-run` 讓 HMI 測試真的開 Tk）。`release.yml` 在 `v*` tag 時建 Linux（ubuntu-22.04，glibc 舊、相容多）與 Windows exe（真 Windows runner，mock 開 10 秒確認不閃退），只把 Windows Setup.exe 掛到 Release 草稿（2026-11-30 起；Linux 與 `.deb` 仍會建置、不上傳，`scripts/assemble_app.sh` 留給本機 `build_app.sh`）；tag 與 `__version__` 不符就失敗。
- HMI 日誌（`src/dexmart_hmi/log.py`）：`App.__init__` 呼叫 `log.setup(log.log_dir())`，把 `dexmart` 與 `dexmart_hmi` 兩個 logger 接到 `~/.config/dexmart_hmi/logs/hmi-<日期>.log`（Windows `%APPDATA%`），依檔名日期保留 14 天；`App.run(fn, done, what)` 自動記錄 `what` 的成功或失敗，所以操作員動作不用各自寫日誌，只有 MIT Enable／Disable（`worker.submit`）與 CiA 402（`_logged`）另外記。`install_crash_handlers` 接管 `report_callback_exception`、`sys.excepthook`、`threading.excepthook`，對話框由 `App._show_crash` 顯示：MIT 執行中只寫狀態列（modal 會蓋住停止鈕，與 `App.run` 同規則），一次只開一個。日誌呼叫一律放在 FD／停止送出之後：`FileHandler` 在呼叫端同步寫檔，網路磁碟或防毒卡住時不能拖慢停止。CI 的 ruff 釘在 `.venv` 的版本（0.16.9）：新版 ruff 可能改排版讓 `format --check` 失敗，升級時兩邊一起改。測試在 `tests/test_hmi.py` 最後一段（fixture 把 `XDG_CONFIG_HOME` 指到 `tmp_path`）。

## 實機 bench

- 分工：Claude（或任何自動流程）只做讀取與監聽：SDO 讀取、`candump`、`bench_readonly.py`、`hmi_readonly_check.py`、設定 CAN 介面。會讓馬達運轉或出力的動作（enable、MIT 命令、set zero、參數寫入、Net IO、CiA 402／Multi-Drive 運轉、NMT）只由操作員在自己的終端機執行。
- 介面：`sudo ip link set can0 type can bitrate 1000000 && sudo ip link set can0 up`。拔插馬達電源時轉接器可能進入 `ERROR-PASSIVE`（2026-10-07 兩次），`ip link set can0 down && up` 復原。
- 全程錄封包：`candump -td -L can0 > bench_evidence/$(date +%Y%m%d-%H%M%S)-candump.log`。
- 唯讀：`env -u PYTHONPATH .venv/bin/python scripts/bench_readonly.py --channel can0 --node 6 --model PJI106`（身分、五組參數、監控、履歷、診斷、Net IO；另存 `current.PELB`）；HMI 唯讀：`scripts/hmi_readonly_check.py --channel can0 --node 6`。
- 操作員步驟：`scripts/bench_operator.py <step>`，每步印出即將送出的內容、輸入 `YES` 才送，結果存成 JSON。`--mock --yes` 只能在 mock 上預演（沒有 `--mock` 時 `--yes` 被拒）。`watchdog-trip` 的 `--trip-watchdog` 預設 0.1 s（SDK 預設），mock 預演用 0.5 s。
- 證據全部放 `bench_evidence/`（JSON、candump、PELB），結果與 UNKNOWN 更新到 `ACCEPTANCE.md`；報告時分清「實機」「mock」「未驗證」。
- 寫新的 bench 或檢查腳本時，變數與檔名避免用 `motion`／`MOTION`：本機的 CAN guard 會把它當成操作員專屬動作擋下。

## 發布流程（1.0.0 起）

1. 版本：`pyproject.toml` 的 `version`、`src/dexmart/__init__.py` 的 `__version__`（HMI 的版本字串由它產生）。`tests/test_params_models.py::test_versions_agree` 會檢查一致。
2. Windows 相依套件鎖定（`requirements-windows.txt`、`requirements-build-windows.txt`，含 CPython 3.11／3.12／3.13 的 win_amd64 wheel 雜湊）。重產：
   ```bash
   for py in 3.11 3.12 3.13; do
     .venv/bin/pip download -d /tmp/wheels/$py --platform win_amd64 --python-version $py --only-binary=:all: \
       python-can==4.6.1 gs_usb==0.3.1 pyusb==1.3.1 libusb==1.0.30 pyinstaller==6.22.3
     .venv/bin/pip download --no-deps -d /tmp/wheels/$py --platform win_amd64 --python-version $py \
       --only-binary=:all: pefile pywin32-ctypes colorama   # Windows-only 相依：在 Linux 解析時 marker 不成立，要明列
   done
   .venv/bin/pip hash /tmp/wheels/*/*.whl      # 同一套件的三個雜湊都列在同一行（執行用與建置用分兩個檔）
   .venv/bin/pip-audit -r requirements-windows.txt -r requirements-build-windows.txt --disable-pip
   ```
3. 發布 zip：`.gitattributes` 的 `export-ignore` 決定不進 zip 的路徑（tests、bench_evidence、開發文件、CLAUDE.md、bench 腳本）。`git archive --format=zip --prefix=dexmart-hmi-<ver>/ -o dist/dexmart-hmi-<ver>.zip v<ver>`，再 `sha256sum` 寫進 `dist/SHA256SUMS.txt`。
4. 發布資料夾：`bash scripts/build_app.sh` 先跑 `scripts/check_reviewed.sh`（見下方「審查紀錄」），沒過就不建；過了才一次建好 `app/`（組裝步驟在 `scripts/assemble_app.sh`，CI 也用它）（Linux 執行檔、Windows exe（Wine、3.13）、`driverlist/<系列>/<檔案>`（`scripts/layout_driverlist.sh`，`.deb` 與 Setup.exe 用同一個腳本；系列是檔名 `_V` 前面的部分；程式只讀一層子資料夾）、`eds/`、udev 規則、`packaging/README.txt`），結束時刪掉 `dist/`、`build/`。以下是它呼叫的個別步驟。Windows exe：`packaging/dexmart_hmi.spec` 兩平台共用。Windows 上執行 `scripts\build_windows_exe.bat`，對 py launcher 找得到的 3.11／3.12／3.13 各建一個 `dist\DexmartHMI-pyNNN.exe` 並印 SHA256。沒有 Windows 機器時，Linux 上 `bash scripts/build_windows_exe_wine.sh` 用 Wine 跑官方 Windows Python 安裝檔（3.11.9、3.12.10、3.13.16，3.11／3.12 之後的版本只有原始碼）做同樣的事，產出真正的 Windows PE 到 `dist/windows/`（1.0.0 就是這樣建的）；這仍不是 Windows 驗證，exe 要在 Windows 接 gs_usb 跑過才算。Wine 下要看中文：把 `NotoSansCJK-Regular.ttc` 放進 `$WINEPREFIX/drive_c/windows/Fonts/`，原生選單列另需 `wine reg add 'HKCU\Software\Wine\Fonts\Replacements' /v Tahoma /d "Noto Sans CJK TC"`（MS Shell Dlg、Segoe UI 同樣）；真正的 Windows 不需要。exe 內的 `libusb-1.0.dll` 要在 bundle 根目錄且目錄在 PATH 上，否則 pyusb 報 `No backend available`（2026-10-07 Windows 實測）。`scripts/build_linux_smoke.sh` 用同一 spec 建 Linux 版，只證明打包設定（資料檔、hidden import）正確。
5. tag：`git tag -a v<ver> -m "..."`；push 與否由專案負責人決定。

### 審查紀錄（`.audit/verdicts.tsv`）

GitHub 暫停期間，完成的分支在本機合進發布候選分支，再由 `build_app.sh` 建 `app/`。曾有分支最後一個 head 沒經審查就進了 `app/`，所以建置前改由腳本檢查（2026-11-27）。

- 紀錄檔：主 checkout 的 `.audit/verdicts.tsv`（不進 git；任何 worktree 都經 `git rev-parse --git-common-dir` 找到同一份）。一行一個 verdict，以 tab 分隔：完整 sha、種類（`reviewer`／`codex`／`gemini`／`deslop`）、結果（`PASS`／`PASS+NOTES`／`FAIL`）、日期、verdict 第一行。
- 記錄：每次審查後在該 repo 裡跑 `bash scripts/record_verdict.sh <sha> <kind> '<第一行>'`。第一行要寫 `head <sha7>`，而且要跟 `<sha>` 是同一個 commit；結果取最後一個冒號後面的字，只接受上面三種，所以只是提到 FAIL 的回覆不會被記成 verdict；最後一個冒號前面若出現 PASS 或 FAIL、`head` 後面的 sha 接著別的英數字，或第一行含 tab、換行、CR，都拒絕。補記以前的審查用 `--date YYYY-MM-DD`。帳本裡已有的 PASS 重跑不再寫入（重跑不是新的審查，不能清掉之後記的 FAIL）；FAIL 只在跟最後一行相同時略過，所以在 PASS 之後再記一次的 FAIL 仍會擋下。
- 檢查：`bash scripts/check_reviewed.sh [--allow-unreviewed]`，檢查目前所在的 repo 的 HEAD。`origin/master..HEAD` 裡每個改到 `src/`、`scripts/` 或 `packaging/` 的非 merge commit，都要有一筆 `reviewer` 的 `PASS` 或 `PASS+NOTES`，指向它自己，或同一條分支上（first-parent 那條線）更新、仍在範圍內的 commit。merge commit 的審查不算涵蓋從第二個 parent 合進來的分支，因為審查者通常只看了那次 merge 的 diff。只改文件或測試的 commit 不用審查。範圍內任何 commit（包括 merge 與只改文件的 commit）上任何種類的 `FAIL` 都擋下，直到帳本裡排在它後面、指向同一條 first-parent 線上更新 commit 的 `reviewer` `PASS` 或 `PASS+NOTES` 把它清掉；在 FAIL 之後只加 commit、不重新審查不算（2026-11-27 reviewer 在 ceb934d 找到的漏洞）。帳本裡第二次出現、內容完全相同的 reviewer PASS 不算（重試、同時寫入或手改都一樣），所以不能清掉兩次之間記的 FAIL。建置用的是工作目錄，所以 `src/`、`scripts/`、`packaging/` 底下還沒 commit 的變更（含未追蹤檔，不受 `status.showUntrackedFiles` 影響）也擋下；比對 merge 時不經過 textconv 或外部 diff。從子目錄執行也檢查整個 repo。2026-11-27 15:00（+0800，committer date）以後的程式 commit 另外要有一筆 `deslop` 的 `PASS` 或 `PASS+NOTES`（跑過 `/deslop` 與 `/no-comments`，第一行如 `deslop+no-comments (head <sha7>): PASS`），涵蓋方式同上；它不能代替 `reviewer`。沒過時列出每個 commit（sha7 與標題）並以 1 結束；檢查依賴的任何 git 指令失敗時印出那個指令並以 2 結束，不當成空結果放行；`--allow-unreviewed` 只印警告、照樣繼續，`build_app.sh` 也接受這個參數。
