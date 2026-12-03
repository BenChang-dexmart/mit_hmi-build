#!/usr/bin/env bash
# Packaging check on Linux with the same spec as Windows: dist/linux/DexmartHMI (onefile) and
# dist/linux-dir/DexmartHMI/ (onedir, to inspect the bundled data files). Not a Windows verification.
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
[ -x .build-venv/bin/pyinstaller ] || {
    python3 -m venv .build-venv
    env -u PYTHONPATH .build-venv/bin/pip install -q "pyinstaller==$(sed -n 's/^pyinstaller==\([^ ]*\).*/\1/p' requirements-build-windows.txt)"
}
env -u PYTHONPATH .build-venv/bin/pyinstaller --noconfirm --clean --distpath dist/linux packaging/dexmart_hmi.spec
env -u PYTHONPATH HMI_ONEDIR=1 .build-venv/bin/pyinstaller --noconfirm --clean --distpath dist/linux-dir packaging/dexmart_hmi.spec
echo "--- checks"
dist/linux/DexmartHMI --help >/dev/null && echo "help: ok"
n=$(find dist/linux-dir/DexmartHMI/_internal/dexmart/data/driverlist -name '*.?di2' | wc -l)
want=$(find src/dexmart/data/driverlist -name '*.?di2' | wc -l)
echo "driverlist files bundled: $n (source has $want)"
[ "$n" -eq "$want" ] || { echo "driverlist files missing from the bundle"; exit 1; }
cmp src/dexmart/data/driverlist-trusted.txt dist/linux-dir/DexmartHMI/_internal/dexmart/data/driverlist-trusted.txt \
  || { echo "driverlist-trusted.txt missing from the bundle"; exit 1; }
n=$(find dist/linux-dir/DexmartHMI/_internal/dexmart/data/eds -name '*.eds' | wc -l)
want=$(find src/dexmart/data/eds -name '*.eds' | wc -l)
echo "EDS files bundled: $n (source has $want)"
[ "$n" -eq "$want" ] || { echo "EDS files missing from the bundle"; exit 1; }
for size in 28 56; do
    [ -f "dist/linux-dir/DexmartHMI/_internal/dexmart_hmi/assets/logo-$size.png" ] || { echo "logo-$size.png missing from the bundle"; exit 1; }
done
echo "logo: bundled"
notes=$(find dist/linux-dir/DexmartHMI -name '*.md')
[ -z "$notes" ] || { echo "notes bundled: $notes"; exit 1; }
echo "no .md files bundled"
set +e
timeout 8 env XMODIFIERS=@im=none dist/linux/DexmartHMI --backend mock; rc=$?
echo "mock run exit: $rc (124 = window stayed open until timeout)"
