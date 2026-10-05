# SDD ledger — plan: mit_sdk/docs/superpowers/plans/2026-10-02-dexmart-sdk-b-nmt-emcy.md
Setup: same rulings as plan A (no worktree, no commits, scratchpad ledger).
Task 1: complete (see check)
Task 2: complete (199 passed, 1 skipped)
Task 3: complete (203 passed, 1 skipped; vcan 1 passed)
Task 4: complete (bench scripts + docs; 205 passed, 1 skipped)
Final review: reviewer agent (Opus).
Final: fixed NMT commands leaving stale prepare() ranges (reset reloads RAM from EEP) — Controller.nmt locks affected motors and calls _forget_drive_state; boot-up heartbeat does the same — test_nmt_reset_clears_prepare_and_blocks_control, test_every_nmt_command_clears_prepare, test_boot_up_heartbeat_clears_prepare RED→GREEN, suite 225/225
Final: fixed nmt_* defaulting to broadcast — node now required — test_nmt_node_is_required RED→GREEN
Final: fixed reset-node evidence taking any heartbeat — loops with after_seq until state 00h — test_reset_node_records_boot_up
Final: fixed nmt-cycle stale heartbeats and unsafe finally — waits for new heartbeats, best-effort pre-op then 1017h restore, each recorded
Final: fixed 1017h power-on value (09-29) in docs and mock; mock now sends producer heartbeats per 1017h — test_power_cycle_loads_heartbeat_time_from_09_29 RED→GREEN
Final: also from advisor: bench configure/eep-readback refuse when RAM and EEP differ outside 09-17 — test_configure_refuses_when_ram_and_eep_differ
Final: minor (deferred): wait_emcy returns the newest event, not the first after after_seq
Final: minor (deferred): set_heartbeat_time does not read back 1017h
Final: minor (deferred): mock answers MIT while NMT Stopped and accepts non-zero 1003h:00 writes
Final: minor (deferred): malformed heartbeat frames log a full traceback each time (log spam)
Final: minor (deferred): NMT range test does not assert that no frame was sent (now covered by test_nmt_node_is_required)
Resolved 2026-10-05 (offline): wait_emcy returns the first event after after_seq; set_heartbeat_time reads 1017h back; malformed EMCY/heartbeat frames are counted (Motor.malformed_frames) and warned once; mock rejects non-zero 1003h:00 writes; MIT while Stopped documented as UNKNOWN in the mock; NMT range test already asserts no frame (test_nmt_node_is_required).
