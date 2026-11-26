#!/usr/bin/env bash
# Copy the bundled A_HMI files into <dest>/<series>/<file>, the series being the file name before "_V"
# (OMS2MD1_V0100_Note_CH.mdi2 -> OMS2MD1/). The program reads one level of subfolders (driverlist._entries).
# Used by assemble_app.sh, packaging/linux/build_deb.sh and .github/workflows/release.yml.
#   bash scripts/layout_driverlist.sh <dest>
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
dest=$1
src=src/dexmart/data/driverlist
for f in "$src"/*.mdi2 "$src"/*.ddi2; do
  name=${f##*/}
  case $name in
    ?*_V*) ;;
    *) echo "no _V in $name: cannot tell its series" >&2; exit 1 ;;
  esac
  mkdir -p "$dest/${name%%_V*}"  # mkdir + cp, not install -D: the Windows release job runs this in Git Bash
  cp "$f" "$dest/${name%%_V*}/$name"
done
want=$(find "$src" -maxdepth 1 -name '*.?di2' | wc -l)
n=$(find "$dest" -mindepth 2 -maxdepth 2 -type f -name '*.?di2' | wc -l)
[ "$n" -eq "$want" ] || { echo "driverlist layout has $n files, source has $want" >&2; exit 1; }
echo "driverlist: $n files in $(find "$dest" -mindepth 1 -maxdepth 1 -type d | wc -l) series folders"
