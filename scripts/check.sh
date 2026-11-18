#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
display=()
if command -v xvfb-run >/dev/null; then display=(xvfb-run -a); fi # Tk windows stay off the operator's desktop
run() { "${display[@]}" env -u PYTHONPATH PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q "$@"; }
if [ $# -gt 0 ]; then
    run "$@"
    exit
fi
# The whole suite took 10 min 40 s in one process (2026-11-16). Two processes: the HMI window tests, and the
# rest (the bench-script rehearsals are most of it). Only one of them opens Tk windows.
out=$(mktemp)
run tests/test_hmi.py >"$out" 2>&1 &
hmi=$!
rc=0
run --ignore=tests/test_hmi.py || rc=$?
wait "$hmi" || rc=$?
cat "$out"
rm -f "$out"
exit "$rc"
