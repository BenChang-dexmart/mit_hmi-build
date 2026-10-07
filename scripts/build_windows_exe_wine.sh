#!/usr/bin/env bash
# Build DexmartHMI-py311/312/313.exe on Linux with Wine and the official Windows Python installers
# (what scripts/build_windows_exe.bat does on Windows). The result is a real Windows PE; it is NOT a Windows
# test: run the exe on Windows with the gs_usb adapter before calling it verified.
#   bash scripts/build_windows_exe_wine.sh            # all three
#   bash scripts/build_windows_exe_wine.sh 3.12.10    # one version
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
export WINEPREFIX="${WINEPREFIX:-$PWD/.wine-build}" WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
VERSIONS=("${@:-3.11.9 3.12.10 3.13.16}")  # last 3.11/3.12 releases with Windows installers (2026-10)
[ -d "$WINEPREFIX" ] || wineboot -i >/dev/null 2>&1
mkdir -p .wine-build/installers dist/windows
for v in ${VERSIONS[@]}; do
    t=$(echo "$v" | cut -d. -f1,2 | tr -d .)
    inst=".wine-build/installers/python-$v-amd64.exe"
    [ -f "$inst" ] || curl -fsSL -o "$inst" "https://www.python.org/ftp/python/$v/python-$v-amd64.exe"
    sha256sum "$inst"
    [ -f "$WINEPREFIX/drive_c/py$t/python.exe" ] || wine "$inst" /quiet InstallAllUsers=0 PrependPath=0 \
        Include_test=0 Include_doc=0 Include_launcher=0 TargetDir="C:\\py$t" >/dev/null 2>&1
    wine "C:\\py$t\\python.exe" -c "import tkinter, sys; print('python', sys.version.split()[0], 'tk', tkinter.TkVersion)"
    wine "C:\\py$t\\python.exe" -m pip install -q --require-hashes --no-warn-script-location \
        -r requirements-windows.txt -r requirements-build-windows.txt
    rm -f "dist/windows/DexmartHMI-py$t.exe"
    HMI_EXE_NAME="DexmartHMI-py$t" wine "C:\\py$t\\python.exe" -m PyInstaller --noconfirm --clean \
        --distpath dist/windows packaging/dexmart_hmi.spec > "dist/windows/build-py$t.log" 2>&1
    file "dist/windows/DexmartHMI-py$t.exe"
done
( cd dist/windows && sha256sum DexmartHMI-py*.exe | tee SHA256SUMS.txt )
