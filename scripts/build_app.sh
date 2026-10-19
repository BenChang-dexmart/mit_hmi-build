#!/usr/bin/env bash
# Build the release folder app/ from the current source: the Windows exe (Wine + Python 3.13), the Linux
# executable, the A_HMI driverlist files, the SOULDE udev rule and README.txt. dist/ and build/ are
# scratch and are removed at the end; app/ is not in git. Not a Windows test: run the exe on Windows.
#   bash scripts/build_app.sh
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
PY_WIN=3.13.16
ver=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/dexmart/__init__.py)

bash scripts/build_linux_smoke.sh
bash scripts/build_windows_exe_wine.sh "$PY_WIN"

rm -rf app
mkdir -p app/driverlist
win="app/DexmartHMI-$ver-Windows.exe"
lin="app/DexmartHMI-$ver-Linux"
cp "dist/windows/DexmartHMI-py$(echo "$PY_WIN" | cut -d. -f1,2 | tr -d .).exe" "$win"
cp dist/linux/DexmartHMI "$lin"  # an ELF: GNOME Files runs it on double-click, a .sh it does not
chmod 755 "$lin"
cp src/dexmart/data/driverlist/*.mdi2 src/dexmart/data/driverlist/*.ddi2 app/driverlist/
cp scripts/99-dexmart-soulde.rules LICENSE packaging/README.txt app/
sed -i "s/@VERSION@/$ver/g" app/README.txt

echo "--- checks"
app/DexmartHMI-"$ver"-Linux --help >/dev/null && echo "linux --help: ok"
set +e
timeout 8 app/DexmartHMI-"$ver"-Linux --backend mock >/dev/null 2>&1
echo "linux mock run exit: $? (124 = window stayed open until timeout)"
set -e
file "$win"
( cd app && sha256sum DexmartHMI-* driverlist/* 99-dexmart-soulde.rules > SHA256SUMS.txt && cat SHA256SUMS.txt )
rm -rf dist build
echo "app/ ready"
