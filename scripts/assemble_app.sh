#!/usr/bin/env bash
# Assemble the release folder app/ from a built Windows exe and Linux executable: driverlist files, EDS files
# (every variant: the customer's CANopen master takes the one for its PDO mapping), udev rule,
# README.txt (version filled in), the manual PDF, LICENSE, THIRD-PARTY-NOTICES.txt, third-party-sources/, SHA256SUMS.txt. Used by build_app.sh and .github/workflows/release.yml.
#   bash scripts/assemble_app.sh <DexmartHMI.exe> <DexmartHMI-linux>
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
win_src=$1 lin_src=$2
ver=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/dexmart/__init__.py)

rm -rf app
mkdir -p app/eds
cp "$win_src" "app/DexmartHMI-$ver-Windows.exe"
cp "$lin_src" "app/DexmartHMI-$ver-Linux"  # an ELF: GNOME Files runs it on double-click, a .sh it does not
chmod 755 "app/DexmartHMI-$ver-Linux"
bash scripts/layout_driverlist.sh app/driverlist
cp src/dexmart/data/eds/*.eds app/eds/
cp scripts/99-dexmart-gsusb-can.rules scripts/install-linux.sh packaging/README.txt docs/manual/DexmartHMI-Manual.pdf app/
cp packaging/LICENSE-customer.txt app/LICENSE  # customers get the customer terms; the repo LICENSE covers the source
cp packaging/THIRD-PARTY-NOTICES.txt app/
( cd packaging/third-party-sources && sha256sum --quiet -c SHA256SUMS.txt )  # LGPL sources of the Windows exe, unmodified upstream archives
cp -r packaging/third-party-sources app/
sed -i "s/@VERSION@/$ver/g" app/README.txt
( cd app && sha256sum DexmartHMI-* $(find driverlist -type f | sort) eds/* 99-dexmart-*.rules $(find third-party-sources -type f | sort) > SHA256SUMS.txt && cat SHA256SUMS.txt )
echo "app/ ready ($ver)"
