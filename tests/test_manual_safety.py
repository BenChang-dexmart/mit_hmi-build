"""The manual's safety facts: motion, stops, refusals and recovery. Condensing the manual (2026-12-07) dropped
some of them three review rounds in a row; each phrase below is the shortest wording that carries one fact, so
a rewrite that loses the fact fails here before review. Reword a fact by updating its phrase in the same commit."""

import re
from pathlib import Path

import pytest

MANUAL = Path(__file__).resolve().parents[1] / "docs" / "manual" / "manual.html"

SAFETY_FACTS = {
    "torque_limits_not_checked_against_motor": "這兩個值設得比馬達能承受的大時，程式不會擋",
    "error_passive_recovery": "ERROR-PASSIVE 時先檢查馬達電源與接線",
    "windows_gs_usb_no_interface_state": "Windows 的 gs_usb 讀不到介面狀態",
    "unknown_write_blocks_later_writes": "寫入結果不明時（例如逾時），之後的寫入全部封鎖，需重新連線",
    "readback_failure_reread_first": "出現「已寫入，但讀回失敗」時，先重新讀取再決定下一步",
    "dark_c_after_reconnect_proves_nothing": "C 沒有亮不代表參數已生效",
    "pt_ramps_torque": "力矩以斜坡（1000‰/s）加上去",
    "zero_button_only_drops_torque": "「歸零」只放掉力矩，馬達滑行停下",
    "out_of_range_refused_not_clipped": "數值超出範圍會拒絕，不會自動截斷",
    "multidrive_reply_waits_for_sync": "CAN Lite 在 09-27 為預設值時要等 SYNC 才回覆",
    "multidrive_combined_position": "Data1 = 0、Data2 = −100 是 +65436",
    "multidrive_commands_that_move": "SVON、JG、位置指令、NET-IO、ALM-RST 都可能讓馬達運轉",
    "mit_list_needs_short_delay": "含 MIT 幀的清單，DELAY 必須小於 100 ms",
    "set_zero_refused_during_mit": "MIT 啟用時 Set Zero 會被拒絕：先送 FD",
    "set_zero_is_permanent": "零點永久保留，原零點無法復原",
    "list_pause_does_not_stop_motor": "停止執行暫停清單。不會停止馬達",
    "stop_key_is_not_hardware_estop": "■／Esc 只是送出停止命令，不是硬體急停，必須隨時能切斷馬達電源",
    "quit_reports_pending_stops": "程式會提示尚未回報的停止錯誤與未完成的停止作業",
    "quit_does_not_prove_stop": "視窗消失或沒有警告，都不能證明馬達已停止",
    "mit_multi_axis_speed_range": "速度範圍 ±1.75 rad/s，超出範圍的輸入，該軸維持上一個目標",
    "mode_locked_until_0x07": "6040h 回到 0x07 之前不能改 6060h",
    "no_vmax_reads_607f_each_time": "沒有視窗 vmax 時，速度上限是每次讀取的 607Fh",
    "profile_speed_before_first_command": "6081h 要在第一個 CiA 402 命令物件之前寫",
    "csp_step_limit": "每個 607Ah 與前一個目標的差不能超過速度上限 × 10 ms（0 是位置，不是停止）",
    "no_enable_operation_in_torque_mode": "驅動器在力矩模式（−1、4、10）時，不送 Enable Operation",
    "enabling_controlword_clears_stop": "用的 6040h 會清除先前的停止",
    "readback_mismatch_do_not_resend": "出現「已寫入，但讀回不符」表示寫入已到驅動器，不要當成失敗重送",
    "maintenance_only_known_commands": "300Ah 只接受已知的維護命令",
}


def _text() -> str:
    return " ".join(re.sub(r"<[^>]+>", "", MANUAL.read_text(encoding="utf-8")).split())


@pytest.mark.parametrize("fact", sorted(SAFETY_FACTS))
def test_manual_keeps_the_safety_fact(fact):
    assert SAFETY_FACTS[fact] in _text(), f"docs/manual/manual.html lost a safety fact: {fact}"
