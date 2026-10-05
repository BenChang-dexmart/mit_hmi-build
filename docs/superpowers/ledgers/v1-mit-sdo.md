# SDD ledger — plan: mit_sdk/docs/superpowers/plans/2026-10-02-dexmart-motor-sdk.md
Setup: Ruling: no worktree, no commits, ledger in session scratchpad — mit_sdk/ is git-untracked and the user's rules forbid commits unless asked — cost if wrong: no git history per task; ledger lost at session end.
Pre-flight: interfaces checked while writing the plan (Frame/errors -> all; mit -> mock/motor; sdo -> session/motor/mock; params/models -> motor/controller; Session -> Motor; Motor -> Controller; MockTransport/serve -> tests, vcan). No conflicts found.
Task 1: deletion confirmed by user 2026-10-02; deleted per plan list.
Task 1: note: techfile/ absent after deletion; rm list did not include it (it duplicated 2 PDFs of 'tech file/').
Task 1: complete (tests: bash scripts/check.sh → 8 passed)
Task 2: complete (tests: bash scripts/check.sh → 25 passed)
Task 3: complete (tests: bash scripts/check.sh → 40 passed)
Task 4: complete (tests: bash scripts/check.sh → 54 passed)
Task 5: complete (tests: bash scripts/check.sh → 61 passed)
Task 6: Ruling: Session.close joined RX thread and closed transport outside _close_lock, so a concurrent second close() returned before the transport was closed (test_close_wakes_pending_sdo_call_and_is_idempotent RED) — moved the whole close sequence under _close_lock — cost if wrong: a second close() blocks up to ~1 s while the first finishes.
Task 6: complete (tests: bash scripts/check.sh → 70 passed; test_session.py 5 reruns 9/9)
Task 7: Ruling: test_enable_mit_feedback tolerance widened to 2 quantization steps — the value is quantized twice (command encode, then mock feedback encode) — cost if wrong: test would miss a 1-step codec drift (codec has its own tests).
Task 7: Ruling: added ("03-05", 50.0, SafetyError, "not writable") case — user made 03-05 read-only — cost if wrong: none.
Task 7: complete (tests: bash scripts/check.sh → 94 passed)
Task 8: complete (tests: bash scripts/check.sh → 101 passed)
Task 9: Ruling: test_vcan and test_public_api_round_trip raced — the mock answers enable with feedback, so wait_state(1.0) could return the enable feedback (pos 0) instead of the MIT one (vcan failed 5/8) — tests now wait for the enable feedback first and pass after_seq; product code unchanged — cost if wrong: none (test-only).
Task 9: complete (tests: bash scripts/check-vcan.sh → 10/10 runs 1 passed; bash scripts/check.sh ×3 → 101 passed, 1 skipped)
Task 10: complete (README example ran; bash scripts/check.sh → 101 passed, 1 skipped; check-vcan → 1 passed)
Final review: reviewer agent (Opus), whole tree.
Final: fixed send_mit could encode FF×7 FE (set zero) bypassing confirm — test_send_mit_refuses_frames_that_look_like_commands RED→GREEN, suite 106/106
Final: fixed write result unknown on non-timeout errors not blocking writes — test_write_protocol_error_blocks_further_writes RED→GREEN (+ test_write_abort_does_not_block guard), suite 106/106
Final: fixed prepare/write_param and send_mit TOCTOU races — per-motor RLock; test_prepare_cannot_interleave_with_write RED→GREEN, suite 106/106
Final: fixed close() window allowing re-enable after disable — Session.stop_control under a send lock; test_close_refuses_new_control_frames_once_started RED→GREEN, suite 106/106, vcan 3/3
Final: minor (deferred): Session docstring overstates "one SDO transaction" (segmented upload releases the lock between segments)
Final: minor (deferred): no client SDO abort sent when a segmented upload fails mid-way
Final: minor (deferred): test_feedback_ignored_before_prepare_and_after_write lacks a positive control
Final: minor (deferred): Controller builds Session before load_params(); a JSON error leaks the transport
Final: minor (deferred): transport.close() raising inside Session.close can mask the user's exception
Resolved 2026-10-05 (offline): Session docstring corrected (node_lock keeps segmented transfers atomic); client SDO abort sent when a segmented upload fails or is oversize; the feedback test has a positive control; Controller loads params before building the Session; Session.close logs a transport.close error instead of raising. Added: MIT watchdog, default 0.1 s (user decision).
