"""Slop in src/ and tests/ may only go down: ruff findings and file lengths against the baselines in scripts/.

- lint: the ruff rules in RULES (bugbear, complexity, simplify, return). scripts/ruff-baseline.json lists each file's findings as "scope: rule: message" (no line
  numbers). A new finding fails the run; a fixed one fails until --update rewrites the baseline.
- length: a file in src/ over MAX_LINES may not grow, and no other file may pass MAX_LINES.
  scripts/length-baseline.json holds the files that are over it today.

With --base REF neither baseline may gain entries or lines, so --update cannot accept a new violation.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import typecheck

ROOT = typecheck.ROOT
LINT_BASELINE = "ruff-baseline.json"
LENGTH_BASELINE = "length-baseline.json"
RULES = "B,C901,SIM,RET"
LINT_PATHS = ("src", "tests")
RUFF_VERSION = "0.16.9"
MAX_LINES = 1000
LENGTH_TREE = "src"
FIXES = {
    "B023": "a closure made in a loop sees the last item: bind it as a default argument (lambda c=call: c())",
    "B904": "inside `except`, write `raise NewError(...) from exc` (or `from None`), or drop the rewrap",
    "B905": "write zip(..., strict=True) when the lengths must match, strict=False when they may differ",
    "B": "bugbear: .venv/bin/ruff rule <CODE> shows the bug it stands for",
    "C901": "the function has too many branches: pull a branch out into a named helper",
    "SIM105": "use contextlib.suppress(Error) instead of try/except/pass",
    "SIM": "simplify: .venv/bin/ruff rule <CODE> shows the shorter form",
    "RET": "return: make every path return a value, or none; drop a redundant else or return None",
}


def run_ruff() -> list[dict]:
    ruff = shutil.which("ruff", path=f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    if ruff is None:
        sys.exit(f"ruff not found: python -m pip install ruff=={RUFF_VERSION}")
    version = subprocess.run([ruff, "--version"], capture_output=True, text=True).stdout.split()[-1:]
    if version != [RUFF_VERSION]:
        sys.exit(f"ruff {' '.join(version)} found, {RUFF_VERSION} needed: the baseline is per version")
    out = subprocess.run(
        [ruff, "check", "--select", RULES, "--output-format", "json", "--no-cache", *LINT_PATHS],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    if out.returncode not in {0, 1}:
        sys.exit(f"ruff failed (exit {out.returncode}): {out.stderr.strip() or out.stdout.strip()[:500]}")
    return json.loads(out.stdout)


def as_pyright(findings: list[dict]) -> list[dict]:
    shaped = []
    lines: dict[str, list[str]] = {}
    for found in findings:
        file = found["filename"]
        text = lines.setdefault(file, Path(file).read_text(encoding="utf-8").split("\n"))
        row, column = found["location"]["row"], found["location"]["column"]
        before = text[row - 1][: column - 1] if row <= len(text) else ""
        message = found["message"]
        if found["code"] == "C901":
            message = re.sub(r" \(\d+ > \d+\)$", "", message)
        shaped.append(
            {
                "file": file,
                "range": {"start": {"line": row - 1, "character": len(before.encode("utf-16-le")) // 2}},
                "rule": found["code"],
                "message": message,
            }
        )
    return shaped


def line_counts() -> dict[str, int]:
    return {
        path.relative_to(ROOT).as_posix(): len(path.read_text(encoding="utf-8").splitlines())
        for path in sorted((ROOT / LENGTH_TREE).rglob("*.py"))
    }


def length_problems(counts: dict[str, int], baseline: dict[str, int]) -> tuple[list[str], list[str]]:
    broke, stale = [], []
    for path, count in counts.items():
        limit = baseline.get(path, MAX_LINES)
        if count > limit:
            fix = "split it" if path not in baseline else f"it was {limit}; move code out instead of adding"
            broke.append(f"{path}: {count} lines, the limit is {limit} ({fix})")
        elif path in baseline and count < limit:
            stale.append(f"{path}: {count} lines, the baseline says {limit}")
    stale += [f"{path}: gone, still in the baseline" for path in baseline if path not in counts]
    return broke, stale


def length_growth(baseline: dict[str, int], ref: str) -> list[str]:
    shown = subprocess.run(
        ["git", "show", f"{ref}:scripts/{LENGTH_BASELINE}"], cwd=ROOT, capture_output=True, text=True
    )
    if shown.returncode != 0:
        return []
    before = json.loads(shown.stdout)
    return [
        f"{path}: {count} lines, {ref} allows {before.get(path, MAX_LINES)}"
        for path, count in sorted(baseline.items())
        if count > before.get(path, MAX_LINES)
    ]


def write_json(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--update", action="store_true", help="write the current state as the new baselines")
    parser.add_argument("--base", metavar="REF", help="also fail if a baseline gained entries against REF's")
    options = parser.parse_args(argv)
    lint_file, length_file = ROOT / "scripts" / LINT_BASELINE, ROOT / "scripts" / LENGTH_BASELINE

    if options.base and not options.update:
        grown = typecheck.baseline_growth(
            json.loads(lint_file.read_text("utf-8")), options.base, LINT_BASELINE
        )
        grown += length_growth(json.loads(length_file.read_text("utf-8")), options.base)
        if grown:
            print(f"the baselines gained {len(grown)} entries that {options.base} does not have; fix them:")
            print("\n".join(grown))
            return 1

    findings = run_ruff()
    current, where_is = typecheck.by_file(as_pyright(findings))
    over = {path: count for path, count in line_counts().items() if count > MAX_LINES}
    if options.update:
        write_json(lint_file, current)
        write_json(length_file, over)
        print(
            f"ruff baseline: {len(findings)} findings in {len(current)} files; length baseline: {len(over)} files"
        )
        return 0

    added, new, fixed = typecheck.compare(current, json.loads(lint_file.read_text("utf-8")), where_is)
    broke, stale = length_problems(line_counts(), json.loads(length_file.read_text("utf-8")))
    failed = False
    if added:
        failed = True
        print(f"{new} new ruff findings (rules {RULES}); fix them, do not add them to the baseline:")
        print("\n".join(added))
        codes = {m.group(1) for line in added if (m := re.search(r": ([A-Z]+\d+): ", line))}
        for code in sorted(codes):
            print(f"{code}: {FIXES.get(code) or FIXES[code.rstrip('0123456789')]}")
    if broke:
        failed = True
        print(
            f"files over their length limit ({MAX_LINES} lines, or the baseline for a file that was longer):"
        )
        print("\n".join(broke))
    if (fixed or stale) and not failed:
        failed = True
        print(f"{fixed} findings and {len(stale)} file lengths fewer than the baselines:")
        print("\n".join(stale))
        print("run python scripts/ratchet.py --update and commit scripts/*-baseline.json")
    if failed:
        return 1
    print(f"ratchet: {len(findings)} ruff findings and {len(over)} long files, none new")
    return 0


if __name__ == "__main__":
    sys.exit(main())
