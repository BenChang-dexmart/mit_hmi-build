"""The list of published DRIVERLIST files (src/dexmart/data/driverlist-trusted.txt).

An external DRIVERLIST file is trusted only when its content hash is in this list (user 2026-11-30). Every
bundled file must be listed, so a customer who copies a bundled file next to the exe keeps full use of it.
Files the company publishes outside a release are added with --add <file>...

  --check          exit 1 when a bundled file is missing from the list
  --update         add every bundled file that is missing
  --add FILE...    add these files (a new firmware's .mdi2/.ddi2 sent to customers)
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dexmart.driverlist import TRUSTED_LIST, content_hash  # noqa: E402

DATA = ROOT / "src" / "dexmart" / "data"
LIST = DATA / TRUSTED_LIST
HEADER = "# sha256 of the decoded text, then the file name; see scripts/driverlist_trusted.py\n"


def bundled() -> list[Path]:
    return sorted(p for p in (DATA / "driverlist").iterdir() if p.suffix.lower() in (".mdi2", ".ddi2"))


def read_list() -> dict[str, str]:
    if not LIST.exists():
        return {}
    rows = [line.split(maxsplit=1) for line in LIST.read_text(encoding="utf-8").splitlines()]
    return {row[0]: row[1] for row in rows if row and not row[0].startswith("#")}


def write_list(entries: dict[str, str]) -> None:
    lines = sorted(f"{digest}  {name}" for digest, name in entries.items())
    LIST.write_text(HEADER + "\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--update", action="store_true")
    mode.add_argument("--add", nargs="+", type=Path, metavar="FILE")
    args = parser.parse_args()
    entries = read_list()
    if args.add:
        for path in args.add:
            entries[content_hash(path)] = path.name
        write_list(entries)
        return 0
    missing = {content_hash(p): p.name for p in bundled() if content_hash(p) not in entries}
    if args.update:
        write_list({**entries, **missing})
        print(f"{len(missing)} added, {len(entries) + len(missing)} listed")
        return 0
    for name in sorted(missing.values()):
        print(f"not in {LIST.relative_to(ROOT)}: {name} (run scripts/driverlist_trusted.py --update)")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
