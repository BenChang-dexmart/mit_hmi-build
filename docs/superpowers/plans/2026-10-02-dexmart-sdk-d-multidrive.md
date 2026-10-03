# 子專案 D：Multi-Drive Implementation Plan（精簡版）

**Spec:** `docs/superpowers/specs/2026-10-02-dexmart-sdk-d-multidrive-design.md`
**Ruling:** 為趕上星期一實機驗收，本 plan 只記錄介面、測試與規則，程式碼直接寫在原始檔，不在 plan 裡再抄一份。測試先寫並確認 RED（`ImportError: cannot import name 'multidrive'`），之後才實作。

## 介面

- `dexmart.multidrive`：
  - 指令碼表 `MULTI_DRIVE`、`LITE`，以及 `NOECHO_OFFSET = 100`
  - 指令分類 `STOPS`、`MOTION`
  - mapping：`MULTI_DRIVE_MAPPING`、`LITE_MAPPING`
  - 函式：`code(name, echo, lite)`、`split32(value)`
  - 類別：`MultiDrive(motor, lite=False)`
- `MultiDrive` 的方法：
  - `prepare() -> rpdo number`
  - 不需要 `confirm`：`null()`、`alarm_reset()`
  - 停止類，走 best-effort 路徑，不受任何閘門限制：`free()`、`istop()`、`svoff()`、`brake()`
  - 需要 `confirm=True`：`svon()`、`jog()`、`net_io()`、`move_absolute()`、`move_relative()`、`interrupt_move()`、`set_position()`、`set_origin()`
  - `wait_echo(timeout, after_seq)`
- `Motor` 新增：`multidrive()`、`multidrive_lite()`、`_register_stop(action)`、`run_stop_actions()`
- `Controller.close()`：對每顆 motor 先送 FD（如果曾 enable），再執行 `run_stop_actions()`；只要送過運轉類指令，就送 FREE。
- Mock 的 `on_rpdo`：模擬 Multi-Drive 對 3046h:01、05、17h 的最小影響，只用來驗證打包與流程。

## 測試（`tests/test_multidrive.py`，共 12 個）

- §15 指令碼與 NoEcho 碼
- 32-bit 拆分（-1、-2、0x12345678、0xFFFF）
- MIT 模式下 `prepare()` 拒絕
- 找到預設的 RPDO1 與 RPDO4
- 自訂 mapping 時 `prepare()` 拒絕
- 指令流程與 echo
- 位置指令的拆分與 NoEcho
- Lite
- 寫入被封鎖時，停止指令仍送得出去（advisor 第 2 點）
- `close()` 會送 FREE
- 未 `prepare()` 時拒絕

## Review Focus

1. 寫入被封鎖、或 `close()` 期間：停止指令仍能送出；運轉指令一律拒絕。
2. RPDO mapping 不是 §16.1 的預設時：`prepare()` 拒絕，不會用錯誤 mapping 打包。
3. 32-bit 負值的拆分要與 §15.1 的「上位、下位」一致。
4. Lite 只有一個 DATA，也沒有 NoEcho 碼。
