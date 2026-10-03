#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
# New user + network namespace: vcan0 exists only inside it. Host CAN interfaces are untouched.
exec unshare -Urn sh -c '
    set -eu
    ip link add vcan0 type vcan
    ip link set vcan0 up
    env -u PYTHONPATH DEXMART_TEST_VCAN=vcan0 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 \
        .venv/bin/python -m pytest -q tests/test_vcan.py
'
