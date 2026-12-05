#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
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
    env -u PYTHONPATH .venv/bin/python scripts/typecheck.py # whole runs only: about 15 s
    env -u PYTHONPATH .venv/bin/python scripts/ratchet.py
    env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python scripts/check_shards.py
}
echo "check.sh log: $log" | tee "$log"
set +o pipefail # with pipefail, set -e would exit on main's failure before the closing log line
main "$@" 2>&1 | tee -a "$log"
rc=${PIPESTATUS[0]}
echo "check.sh log: $log (exit $rc)" | tee -a "$log"
exit "$rc"
