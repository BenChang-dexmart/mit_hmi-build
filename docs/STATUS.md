# 進度（1.0.0 收尾，2026-10-08 更新）

## 版本

- 1.0.0 收尾中（計畫：`docs/superpowers/plans/2026-10-07-release-1.0.0.md`，提交前會刪除開發文件）。
- 功能凍結；只修 bug。

## 已驗證（實機，PJI106 `OMS2MD1V100b 2026070210T11`）

- 2026-10-05～06（node 6，單顆）：MIT、參數讀寫、監控、Configure、Alarm Reset、NMT、通訊逾時、PDO echo、Multi-Drive JG／位置／Net IO／Lite、CiA 402 PV／PP／homing／cyclic／PT、看門狗、set zero、維護功能。結果：`docs/ACCEPTANCE.md` A／B 與第二～七輪。
- 2026-10-08（HMI，唯讀）：最終程式多軸重跑（can0，node 10～12）；連線設定自動偵測通道（Linux can0）。
- 2026-10-08（Windows，人工觀察，無證據檔）：exe 第四版 `DexmartHMI-py313.exe` 偵測到 gs_usb 通道、讀值正常。
- 2026-10-06～07（HMI，唯讀）：單顆 node 6 的參數／監視／診斷／語言切換；多顆 node 10～12 的掃描、連線、總覽、單軸視窗、切換軸、斷電偵測與上電恢復。
- 2026-10-12（SOULDE USB2CAN，`soulde_serial`，node 5、node 6 無連桿）：唯讀、單顆 MIT（CAN1 與 CAN2 各一次）、雙埠模式 `@1+2` 下兩顆同時 MIT 位置移動（`send_mit_many`，操作員執行）。結果與板子的限制：`docs/ACCEPTANCE.md`「SOULDE／DingLAB USB2CAN 序列格式」。`soulde_serial` 已於 2026-11-11 移除（使用者決定），只剩 gs_usb。

## 只在 mock

- 多軸急停（三顆有連桿相連，操作員決定不轉）。
- HMI 的 MIT 控制、參數寫入、Net IO 送出。
- 2026-10-05 全面審查後的競態修正（NMT 前停機、close 順序等）。

## 未驗證

- Windows：py311／py312 exe；Windows 上的寫入、MIT 控制、Net IO 送出、多軸總覽。
- PJI78、PJI57（韌體字串未登記，只能讀）；帶負載；同一條匯流排上多顆同時運轉；兩顆以上的多顆同時運轉。

## 下一版候選

- 多軸運轉上實機（需要沒有連桿相連的馬達）。
- PJI57（OMJ1）device name 登記；PJI78 參數寫入與控制的實機（操作員）。
- HMI 在 ERROR-PASSIVE 時自動重設介面；參數頁在多軸時降低重讀頻率（目前軸占大部分 SDO）。
- 未解決的 UNKNOWN：`docs/ACCEPTANCE.md`「待查」。

## 發布資料夾（2026-10-19）

- `app/`（不在 git，`bash scripts/build_app.sh` 重建）：`DexmartHMI-<ver>-Windows.exe`（Wine＋Python 3.13 建置，**未在 Windows 上跑過**）、`DexmartHMI-<ver>-Linux`（PyInstaller onefile ELF，GNOME Files 可雙擊；舊的自解壓 `.sh` 已移除，因為 Nautilus 43 以後不能雙擊執行腳本）、`driverlist/`（內建的 8 個 A_HMI 檔）、`99-dexmart-gsusb-can.rules`、`README.txt`、`LICENSE`、`SHA256SUMS.txt`。建置後 `dist/`、`build/` 會刪掉。
- 舊的 `../Dexmart_cancontrol/`（1.0.0＋dm_serial，不支援 SOULDE）與 `dist/` 舊建置已於 2026-10-19 依使用者決定刪除。

## 紀錄位置

- 實機結果、待查、已知限制、文件疑點：`docs/ACCEPTANCE.md`；證據：`bench_evidence/`。
- 版本內容：`CHANGELOG.md`。開發與發布流程：`docs/DEVELOPMENT.md`。
- git：全部在本機 `master`，未 push。
