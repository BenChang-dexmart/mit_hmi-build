# 進度（1.0.0 收尾，2026-10-07 更新）

## 版本

- 1.0.0 收尾中（計畫：`docs/superpowers/plans/2026-10-07-release-1.0.0.md`，提交前會刪除開發文件）。
- 功能凍結；只修 bug。

## 已驗證（實機，PJI106 `OMS2MD1V100b 2026070210T11`）

- 2026-10-05～06（node 6，單顆）：MIT、參數讀寫、監控、Configure、Alarm Reset、NMT、通訊逾時、PDO echo、Multi-Drive JG／位置／Net IO／Lite、CiA 402 PV／PP／homing／cyclic／PT、看門狗、set zero、維護功能。結果：`docs/ACCEPTANCE.md` A／B 與第二～七輪。
- 2026-10-06～07（HMI，唯讀）：單顆 node 6 的參數／監視／診斷／語言切換；多顆 node 10～12 的掃描、連線、總覽、單軸視窗、切換軸、斷電偵測與上電恢復。

## 只在 mock

- 多顆同時運轉（`send_mit_many`）、多軸急停（三顆有連桿相連，操作員決定不轉）。
- HMI 的 MIT 控制、參數寫入、Net IO 送出。
- 2026-10-05 全面審查後的競態修正（NMT 前停機、close 順序等）。

## 未驗證

- Windows：python-can gs_usb、libusb／WinUSB、exe（`DexmartHMI-py311/312/313.exe` 由使用者在 Windows 建置並測試）。
- PJI78、PJI57（韌體字串未登記，只能讀）；帶負載；多顆同時運轉。

## 下一版候選

- 多軸運轉上實機（需要沒有連桿相連的馬達）。
- PJI78／PJI57 韌體登記與實機。
- HMI 在 ERROR-PASSIVE 時自動重設介面；參數頁在多軸時降低重讀頻率（目前軸占大部分 SDO）。
- 未解決的 UNKNOWN：`docs/ACCEPTANCE.md`「待查」。

## 紀錄位置

- 實機結果、待查、已知限制、文件疑點：`docs/ACCEPTANCE.md`；證據：`bench_evidence/`。
- 版本內容：`CHANGELOG.md`。開發與發布流程：`docs/DEVELOPMENT.md`。
- git：全部在本機 `master`，未 push。
