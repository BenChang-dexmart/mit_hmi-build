# SDD ledger — plan: mit_sdk/docs/superpowers/plans/2026-10-02-dexmart-sdk-c-pdo.md
Setup: same rulings as plan A.
Task 1: complete (215 passed)
Task 2: complete (228 passed)
Task 3: Ruling: PDO mapping cache cleared only on reset node/comm and boot-up (state transitions keep mappings); MIT limits cleared on every NMT command (B fix) — cost if wrong: a non-reset NMT command that did change mappings would leave a stale cache. Task 3: complete
Task 4: complete (bench + docs)
Final review: reviewer agent (Opus).
Final: fixed PDO mapping cache race (reset/mapping change during read) — _pdo_gen + read_pdo under _op_lock — test_reset_during_read_pdo_does_not_resurrect_old_mapping RED→GREEN
Final: fixed stop commands gated by send_rpdo — resolved in sub-project D (best-effort stop path); ACCEPTANCE UNKNOWN on FD vs RPDO motion; send_rpdo docstring
Final: fixed pdo-echo (mapping check, nmt_start inside try, final pre-op recorded, after_seq) — test_pdo_echo_rehearses_in_position_mode
Final: Ruling: reviewer item "check.sh red" was transient (sub-project D tests written before code during the review) — green after D — cost: none.
Final: minor (deferred): set_pdo_mapping abort mid-way leaves count 0 without saying so in the error
Final: minor (deferred): PdoMapping.pack accepts the union of signed and unsigned ranges
Final: minor (deferred): read_pdo failure does not drop an older cached mapping
Final: minor (deferred): non-default (29-bit) COB-IDs read back are not compared with default_cob_id
Final: minor (deferred): Controller.nmt does not forget drive state when send raises
Final: minor (deferred): bench configure only restores RAM 09-17 (EEP may change if Configure is RAM->EEP)
Final: minor (deferred): mock does not check RPDO length, allows mapping edits in Operational, has no event-timer TPDOs
Resolved 2026-10-05 (offline): set_pdo_mapping failure adds a note that the PDO may be left disabled; PdoMapping.pack checks signedness when the caller passes it (Multi-Drive does); a failed read_pdo drops the cached mapping; a non-default COB-ID is logged and never cached; Controller.nmt forgets drive state even when the send raises; the bench configure step is moot (Configure does not write EEP, bench 2026-10-05); mock checks RPDO length (rpdo_errors), refuses mapping edits in Operational, and has no event-timer TPDOs (matches the bench).
