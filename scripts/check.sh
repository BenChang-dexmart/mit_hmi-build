#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
# Each run keeps its whole output in its own file, so parallel runs never share a log.
log="${TMPDIR:-/tmp}/mit_hmi-check-$(date -u +%Y%m%dT%H%M%SZ)-$$.log"
main() {
    set -o pipefail
    .venv/bin/ruff check src tests
    .venv/bin/ruff format --check src tests
    display=()
    if command -v xvfb-run >/dev/null; then display=(xvfb-run -a); fi # Tk windows stay off the operator's desktop
    run() { "${display[@]}" env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q "$@"; }
    if [ $# -gt 0 ]; then
        run "$@"
        return
    fi
    # The whole suite: one pytest per idle core (CHECK_JOBS=n to choose), each with its own Xvfb.
    env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python scripts/check_shards.py
}
echo "check.sh log: $log" | tee "$log"
set +o pipefail # so the exit code is main's (PIPESTATUS), not tee's; main still stops at its first error
main "$@" 2>&1 | tee -a "$log"
rc=${PIPESTATUS[0]}
echo "check.sh log: $log (exit $rc)" | tee -a "$log"
exit "$rc"
