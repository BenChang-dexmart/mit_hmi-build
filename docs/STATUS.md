# 進度（1.0.0 收尾，2026-10-08 更新）

## 版本

- 1.0.0 收尾中（計畫：`docs/superpowers/plans/2026-10-07-release-1.0.0.md`，提交前會刪除開發文件）。
- 功能凍結；只修 bug。

## 已驗證（實機，PJI106 `OMS2MD1V100b 2026070210T11`）

- 2026-10-05～06（node 6，單顆）：MIT、參數讀寫、監控、Configure、Alarm Reset、NMT、通訊逾時、PDO echo、Multi-Drive JG／位置／Net IO／Lite、CiA 402 PV／PP／homing／cyclic／PT、看門狗、set zero、維護功能。結果：`docs/ACCEPTANCE.md` A／B 與第二～七輪。
- 2026-10-08（HMI，唯讀）：最終程式多軸重跑（can0，node 10～12）；連線設定自動偵測通道（Linux can0）。
- 2026-10-08（Windows，人工觀察，無證據檔）：exe 第四版 `DexmartHMI-py313.exe` 偵測到 gs_usb 通道、讀值正常。
- 2026-10-06～07（HMI，唯讀）：單顆 node 6 的參數／監視／診斷／語言切換；多顆 node 10～12 的掃描、連線、總覽、單軸視窗、切換軸、斷電偵測與上電恢復。
- 2026-10-12（SOULDE USB2CAN，`soulde_serial`，node 5、node 6 無連桿）：唯讀、單顆 MIT（CAN1 與 CAN2 各一次）、雙埠模式 `@1+2` 下兩顆同時 MIT 位置移動（`send_mit_many`，操作員執行）。結果與板子的限制：`docs/ACCEPTANCE.md`「SOULDE／DingLAB USB2CAN 序列格式」。

## 只在 mock

- 多軸急停（三顆有連桿相連，操作員決定不轉）。
- HMI 的 MIT 控制、參數寫入、Net IO 送出。
- 2026-10-05 全面審查後的競態修正（NMT 前停機、close 順序等）。

## 未驗證

- Windows：py311／py312 exe；Windows 上的寫入、MIT 控制、Net IO 送出、多軸總覽。
- PJI78、PJI57（韌體字串未登記，只能讀）；帶負載；同一條匯流排上多顆同時運轉；兩顆以上的多顆同時運轉。

## 下一版候選

- 多軸運轉上實機（需要沒有連桿相連的馬達）。
- PJI78／PJI57 韌體登記與實機。
- HMI 在 ERROR-PASSIVE 時自動重設介面；參數頁在多軸時降低重讀頻率（目前軸占大部分 SDO）。
- 未解決的 UNKNOWN：`docs/ACCEPTANCE.md`「待查」。

## 發布資料夾（2026-10-08）

- `../Dexmart_cancontrol/`（不在 git）：2026-10-08 15:16 改為含 dm_serial 的第五版（dm_serial 已於 2026-10-12 從原始碼移除，改為 `soulde_serial`；這個 exe 尚未重建，對 SOULDE 板無效）（`f7d0ec7`＋py-utlx 改鎖 2.5.3）：`Dexmart-cancontrol_windows.exe`（= `DexmartHMI-py313.exe`，sha256 `ee59bed2…`，**尚未在 Windows 上跑過**；Wine 下 mock 啟動、`--sdo-timeout nan` exit 2、pyserial 與 libusb DLL 已打包）。Windows 重測過的第四版（`0fcca5d9…`）與舊 .sh 備份在 `dist/release-1.0.0-backup/`（不在 git）、`Dexmart_cancontrol_linux.sh`（自解壓 shell header＋`dist/linux/DexmartHMI` onefile，解到 `~/.cache/dexmart_cancontrol/`）、`README.txt`、`LICENSE`。
- Linux 檔在本機測過 `--help`、mock 啟動、cache 重用與損壞修復、symlink／`sh`／`bash` 啟動（mock）；包成 .sh 後的實機連線未測。重建：`scripts/build_linux_smoke.sh` 的 onefile 指令，再 `sed "s/@SHA@/<payload sha256>/" packaging/linux_sh_header.sh` 並在後面接上執行檔。

## 紀錄位置

- 實機結果、待查、已知限制、文件疑點：`docs/ACCEPTANCE.md`；證據：`bench_evidence/`。
- 版本內容：`CHANGELOG.md`。開發與發布流程：`docs/DEVELOPMENT.md`。
- git：全部在本機 `master`，未 push。
