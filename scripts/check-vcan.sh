#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
run_test='env -u PYTHONPATH DEXMART_TEST_VCAN=vcan0 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 .venv/bin/python -m pytest -q tests/test_vcan.py'
# Preferred: new user + network namespace, so vcan0 exists only inside it and host CAN is untouched.
if unshare -Urn true 2>/dev/null; then
    exec unshare -Urn sh -c "set -eu; ip link add vcan0 type vcan; ip link set vcan0 up; $run_test"
fi
# Ubuntu with kernel.apparmor_restrict_unprivileged_userns=1 refuses that. Fall back to a host vcan0
# that the operator created: sudo modprobe vcan; sudo ip link add vcan0 type vcan; sudo ip link set vcan0 up
if ip link show vcan0 2>/dev/null | grep -q 'state UNKNOWN\|UP'; then
    echo "unshare not allowed; using host vcan0" >&2
    exec sh -c "$run_test"
fi
echo "vcan not run: unshare refused and no host vcan0 (see comment in $0)" >&2
exit 2
