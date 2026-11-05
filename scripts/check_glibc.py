"""Highest GLIBC symbol version a PyInstaller onefile needs (bootloader + every bundled .so); exit 1 above --max.
   python scripts/check_glibc.py dist/linux/DexmartHMI --max 2.35
Run with the interpreter that built it (PyInstaller importable). A build on a new distro needs a new glibc."""

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


def versions(path: Path) -> set[tuple[int, ...]]:
    out = subprocess.run(["objdump", "-T", str(path)], capture_output=True, text=True).stdout
    return {tuple(map(int, v.split("."))) for v in re.findall(r"GLIBC_([0-9.]+)\)?\s", out)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary", type=Path)
    ap.add_argument("--max", default="2.35")
    a = ap.parse_args()
    limit = tuple(map(int, a.max.split(".")))
    found = {a.binary.name: versions(a.binary)}
    arc = CArchiveReader(str(a.binary))
    with tempfile.TemporaryDirectory() as tmp:
        for name in arc.toc:
            if name.endswith(".so") or ".so." in name:
                p = Path(tmp) / name.replace("/", "__")
                p.write_bytes(arc.extract(name))
                found[name] = versions(p)
    worst = max((max(v), n) for n, v in found.items() if v)
    bad = sorted(n for n, v in found.items() if v and max(v) > limit)
    print(f"highest GLIBC needed: {'.'.join(map(str, worst[0]))} ({worst[1]}); limit {a.max}")
    for n in bad:
        print(f"  over the limit: {n} needs {'.'.join(map(str, max(found[n])))}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
