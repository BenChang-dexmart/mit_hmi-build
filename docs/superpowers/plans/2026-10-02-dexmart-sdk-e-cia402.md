# 子專案 E：CiA 402 Implementation Plan（精簡版）

**Spec:** `docs/superpowers/specs/2026-10-02-dexmart-sdk-e-cia402-design.md`
**Ruling:** 與 D 相同，plan 只記錄介面、測試與規則。測試先寫，確認 RED（`ImportError: cannot import name 'cia402'`）後才實作。
**Ruling:** spec 列出的 `cyclic_send` 不另外包一層。同步模式直接使用 C 的 `read_pdo`／`send_rpdo` 與 `Controller.send_sync`，以免多一層只是轉手的 API。

## 介面

- `dexmart.cia402`：
  - 模式常數：`PROFILE_POSITION`、`PROFILE_VELOCITY`、`PROFILE_TORQUE`、`HOMING`、`CSP`、`CSV`、`CST`
  - 控制字常數：`SHUTDOWN`、`SWITCH_ON`、`ENABLE_OPERATION`、`DISABLE_VOLTAGE`、`QUICK_STOP`、`FAULT_RESET`
  - 物件型別表：`OBJECTS`（大小與正負號）、`FACTORS`
  - 函式：`decode_state()`、`to_raw()`、`from_raw()`、`homing_status()`
  - 類別：`Cia402(motor)`
- `Cia402` 的方法：
  - 準備與讀取：`prepare()`（要求 RAM 01-11 = 5）、`read_object()`、`statusword()`、`state()`
  - 狀態機，經寫入閘門：`shutdown()`、`switch_on()`、`disable_operation()`、`fault_reset()`
  - 停止類，直接寫 SDO，不經任何閘門：`disable_voltage()`、`quick_stop()`、`halt()`
  - 需要 `confirm=True`：`enable_operation()`（每一步都讀狀態字確認，逾時就停止）、`set_mode()`、`set_profile()`、`move_to()`（PP 握手）、`set_velocity()`、`set_torque()`、`start_homing()`、`write_factor()`
  - 其他讀取：`target_reached()`、`homing_status()`、`position()`、`velocity()`、`torque()`、`following_error()`、`read_factors()`
- 清理：`close()` 時，曾 enable 的 Cia402 物件直接以 SDO 寫控制字 0x0000。
- Mock：§17 物件與狀態機（含 PP 握手、HM 完成旗標、PV 實際速度跟隨目標），只用來驗證 SDK 的流程順序。

## 測試（`tests/test_cia402.py`，共 19 個）

- 狀態字編碼表的 8 個狀態，加上高位元干擾的情況
- 物件型別轉換
- 01-11 不是 5 時 `prepare()` 拒絕
- 狀態機逐步轉換與控制字順序
- Fault 狀態下拒絕 enable，`fault_reset()` 可恢復
- 驅動器不回應時逾時
- PP 握手（絕對與相對）
- PV、PT 與模式不符的情況
- HM
- 停止指令不受寫入封鎖影響，`close()` 會送 Disable voltage
- Factor group

## Review Focus

1. 寫入被封鎖或 `close()` 期間：`quick_stop`、`disable_voltage`、`halt` 仍送得出去。
2. `enable_operation` 任一步逾時：拋 `StaleStateError`，不重試，也不自動 fault reset。
3. 模式與目標值不符（例如 PV 模式下呼叫 `move_to`）：拒絕。
4. 6071h 型別衝突（u16 與 i16）：採 i16，負值要能正確轉換。
