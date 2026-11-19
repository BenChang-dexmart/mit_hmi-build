"""Type errors in src/ may only go down: compare pyright's errors with scripts/pyright-baseline.json.

The baseline lists each file's errors as "rule: message" without line numbers, so moving code does not count as
a change. A new error fails the run and is printed with its line. A fixed error also fails until the baseline is
rewritten with --update, so the lower count is kept. With --base REF (CI passes the PR's base branch) the
baseline itself may not gain entries, so a new error cannot be accepted by running --update.

Known limit: within one file, fixing an error and adding another with the same message passes.
"""

import argparse
import collections
import json
import os
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts" / "pyright-baseline.json"
PYRIGHT_VERSION = "1.1.414"
PYTHON_VERSION = "3.11"


def run_pyright() -> list[dict]:
    pyright = shutil.which(
        "pyright", path=f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    )
    if pyright is None:
        sys.exit(f"pyright not found: python -m pip install pyright=={PYRIGHT_VERSION}")
    # The messages depend on the locale, the target platform and any PYTHONPATH: fix all three.
    env = {k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "LANGUAGE", "LC_MESSAGES"}}
    env |= {"LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}
    with tempfile.TemporaryDirectory() as empty:
        # No third-party packages, the same as CI: an installed pyserial or python-can changes the errors.
        venv.create(empty, with_pip=False)
        python = Path(empty) / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
        out = subprocess.run(
            [pyright, "--outputjson", "--pythonversion", PYTHON_VERSION, "--pythonplatform", "Linux"]
            + ["--pythonpath", str(python), "src"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
    if out.returncode not in {0, 1}:
        sys.exit(f"pyright failed (exit {out.returncode}): {out.stderr.strip() or out.stdout.strip()[:500]}")
    report = json.loads(out.stdout)
    if report.get("version") != PYRIGHT_VERSION:
        sys.exit(
            f"pyright {report.get('version')} ran, {PYRIGHT_VERSION} needed: the baseline is per version"
        )
    if not report["summary"]["filesAnalyzed"]:
        sys.exit("pyright analysed no file: check that it runs from the repository root")
    return [d for d in report["generalDiagnostics"] if d["severity"] == "error"]


def baseline_growth(baseline: dict[str, list[str]], ref: str) -> list[str]:
    """Entries the baseline has that the one at `ref` lacks: an --update that recorded new errors."""
    shown = subprocess.run(
        ["git", "show", f"{ref}:scripts/pyright-baseline.json"], cwd=ROOT, capture_output=True, text=True
    )
    if shown.returncode != 0:
        print(f"no baseline at {ref}: nothing to compare the baseline with")
        return []
    before = json.loads(shown.stdout)
    grown = []
    for path, items in sorted(baseline.items()):
        extra = collections.Counter(items) - collections.Counter(before.get(path, []))
        grown += [f"{path}: {item}" for item in sorted(extra.elements())]
    return grown


def by_file(errors: list[dict]) -> dict[str, list[str]]:
    found = collections.defaultdict(list)
    for error in errors:
        path = Path(error["file"]).resolve().relative_to(ROOT).as_posix()
        found[path].append(f"{error.get('rule', 'error')}: {error['message']}")
    return {path: sorted(items) for path, items in sorted(found.items())}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true", help="write the current errors as the new baseline")
    parser.add_argument(
        "--base", metavar="REF", help="also fail if the baseline has entries that REF's lacks"
    )
    options = parser.parse_args()
    update = options.update
    if options.base and not update:
        grown = baseline_growth(json.loads(BASELINE.read_text(encoding="utf-8")), options.base)
        if grown:
            print(
                f"the baseline gained {len(grown)} errors that {options.base} does not have; fix them instead:"
            )
            print("\n".join(grown))
            return 1
    errors = run_pyright()
    current = by_file(errors)
    if update:
        BASELINE.write_text(json.dumps(current, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{BASELINE.relative_to(ROOT)}: {len(errors)} errors in {len(current)} files")
        return 0
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    added, new, fixed = [], 0, 0
    for path in sorted(set(current) | set(baseline)):
        now, before = collections.Counter(current.get(path, [])), collections.Counter(baseline.get(path, []))
        fixed += sum((before - now).values())
        for item, count in sorted((now - before).items()):
            new += count
            rule, _, message = item.partition(": ")
            lines = sorted(
                e["range"]["start"]["line"] + 1
                for e in errors
                if e["message"] == message and Path(e["file"]).resolve() == ROOT / path
            )
            where = ",".join(map(str, lines))
            extra = f" ({count} new; lines {where} carry this message)" if len(lines) > 1 else ""
            added.append(f"{path}:{where}: {rule}: {message}{extra}")
    if added:
        print(
            f"{new} new type errors (pyright {PYRIGHT_VERSION}); fix them, do not add them to the baseline:"
        )
        print("\n".join(added))
        return 1
    if fixed:
        print(
            f"{fixed} type errors fewer than the baseline: run python scripts/typecheck.py --update and commit it"
        )
        return 1
    print(f"type check: {len(errors)} errors, none new (baseline {BASELINE.relative_to(ROOT)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
