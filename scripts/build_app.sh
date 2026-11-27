#!/usr/bin/env bash
# Build the release folder app/ from the current source: the Windows exe (Wine + Python 3.13), the Linux
# executable, the A_HMI driverlist files, the gs_usb udev rule and README.txt. dist/ and build/ are
# scratch and are removed at the end; app/ is not in git. Not a Windows test: run the exe on Windows.
#   bash scripts/build_app.sh [--allow-unreviewed]
# Refuses to build while a code commit since origin/master has no review verdict (scripts/check_reviewed.sh).
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
bash scripts/check_reviewed.sh "$@"
PY_WIN=3.13.16
ver=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/dexmart/__init__.py)

bash scripts/build_linux_smoke.sh
bash scripts/build_windows_exe_wine.sh "$PY_WIN"

bash scripts/assemble_app.sh "dist/windows/DexmartHMI-py$(echo "$PY_WIN" | cut -d. -f1,2 | tr -d .).exe" dist/linux/DexmartHMI
win="app/DexmartHMI-$ver-Windows.exe"

echo "--- checks"
app/DexmartHMI-"$ver"-Linux --help >/dev/null && echo "linux --help: ok"
set +e
timeout 8 app/DexmartHMI-"$ver"-Linux --backend mock >/dev/null 2>&1
echo "linux mock run exit: $? (124 = window stayed open until timeout)"
set -e
file "$win"
rm -rf dist build
echo "app/ ready"
