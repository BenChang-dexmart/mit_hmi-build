# SDD ledger — plan: mit_sdk/docs/superpowers/plans/2026-10-02-dexmart-sdk-d-multidrive.md
Setup: Ruling: compact plan (interfaces/tests/rules, code in source) to meet the Monday bench deadline — cost: plan is not a standalone recipe.
Task 1: tests RED (ImportError) → multidrive.py, Motor.multidrive/_register_stop/run_stop_actions, Controller.close runs stop actions, mock on_rpdo → 250 passed.
Task 2: Ruling: bench JSON could not serialise (index, sub) keys — _key() renders '3046h:05h' — cost: none.
Task 2: complete (multidrive-jog step + rehearsal test; 251 passed)
Review (Opus, 2026-10-03): D+E reviewed together.
Review: fixed Multi-Drive data words accepted 0x8000..0xFFFF (jog(40000) went out as -25536 r/min) — _int16 is now signed16; net_io takes a 0..0xFFFF bitmask and converts — test_data_words_are_signed_16, test_net_io_bitmask_is_sent_as_its_signed_word RED→GREEN.
Review: fixed RPDO mapping changed after prepare() packed motion values into another object — Motor.send_rpdo(expect_mapping=) compares inside _op_lock — test_motion_refused_when_the_rpdo_mapping_changed_after_prepare RED→GREEN.
Review: declined _stop() fallback to default RPDO when never prepared — a stop frame to a guessed RPDO could be read through a different mapping; a prepared object (the only one that sent motion) already stops through send_best_effort after RX failure — cost if wrong: free()/istop() on an unprepared object raises instead of sending.
Review: minor (deferred): prepare() does not check RPDO COB-ID is default / valid bit clear (a disabled RPDO makes stops silently ineffective).
Review: minor (deferred): prepared/rpdo not invalidated on boot-up or a 01-11 write (MIT limits are).
Review: minor (deferred): ALM_RST does not set motion_sent; whether the drive resumes after alarm reset is UNKNOWN.
Resolved 2026-10-05 (offline): prepare() refuses an invalid or non-default RPDO COB-ID; `prepared` is cleared by reset, boot-up, configure and 01-11 writes (stops keep the RPDO); ALM_RST sets motion_sent. Bench: JG needs 01-11 = 2 on the encoder motor; echo shows the state before the command.
