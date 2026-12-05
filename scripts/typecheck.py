"""Type errors in src/ may only go down: compare pyright's errors with scripts/pyright-baseline.json.

The baseline lists each file's errors as "scope: rule: message" (the innermost class or function, no line
numbers), so moving code does not count as a change. A new error fails the run and is printed with its line. A
fixed error also fails until the baseline is rewritten with --update, so the lower count is kept. With --base REF
(CI passes the PR's base branch) the baseline itself may not gain entries, so a new error cannot be accepted by
running --update.

Known limit: within one function, fixing an error and adding another with the same message passes.
"""

import argparse
import ast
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
    dropped = {"PYTHONPATH", "LANGUAGE", "LC_MESSAGES", "VSCODE_NLS_CONFIG"}
    env = {k: v for k, v in os.environ.items() if k not in dropped}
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


def baseline_growth(
    baseline: dict[str, list[str]], ref: str, name: str = "pyright-baseline.json"
) -> list[str]:
    """Entries the baseline has that the one at `ref` lacks: an --update that recorded new errors."""
    known = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=ROOT, capture_output=True
    )
    if known.returncode != 0:
        sys.exit(f"--base {ref}: no such commit here (fetch it first)")
    shown = subprocess.run(["git", "show", f"{ref}:scripts/{name}"], cwd=ROOT, capture_output=True, text=True)
    if shown.returncode != 0:
        print(f"no baseline at {ref}: nothing to compare the baseline with")
        return []

    before = json.loads(shown.stdout)
    # A file that is new since `ref` may take over errors other files lost (a rename, or a split of pages.py).
    # A file that existed at `ref` may not: fixing an error in one module never pays for a new one in another.
    freed = collections.Counter()
    for path, items in before.items():
        freed += collections.Counter(items) - collections.Counter(baseline.get(path, []))
    grown = []
    for path, items in sorted(baseline.items()):
        extra = collections.Counter(items) - collections.Counter(before.get(path, []))
        existed = subprocess.run(["git", "cat-file", "-e", f"{ref}:{path}"], cwd=ROOT, capture_output=True)
        if existed.returncode != 0:
            moved = extra & freed
            freed -= moved
            extra -= moved
        grown += [f"{path}: {item}" for item in sorted(extra.elements())]
    return grown


Position = tuple[int, int]  # (1-based line, 0-based UTF-16 column), as pyright reports a range start


def scopes(path: Path) -> list[tuple[Position, Position, str]]:
    """(start, end, qualified name) of every class, function and lambda in the file. A class or function spans
    whole lines from its first decorator; a lambda spans its own columns, so an error elsewhere on its line
    stays with the enclosing scope. A lambda assigned to a name takes that name."""
    text = path.read_text(encoding="utf-8")
    lines = text.split("\n")  # not splitlines(): ast counts only newlines, not form feeds or U+2028
    found = []

    def at(line: int, byte: int) -> Position:
        # ast counts UTF-8 bytes, pyright UTF-16 units; the HMI's lines carry Chinese text.
        before = (
            lines[line - 1].encode("utf-8")[:byte].decode("utf-8", "replace") if line <= len(lines) else ""
        )
        return line, len(before.encode("utf-16-le")) // 2

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                name = f"{prefix}{child.name}"
                first = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                found.append(((first, 0), (child.end_lineno or child.lineno, 1 << 30), name))
                walk(child, f"{name}.")
            elif isinstance(child, ast.Lambda):
                target = getattr(node, "targets", [getattr(node, "target", None)])
                named = len(target) == 1 and isinstance(target[0], ast.Name)
                name = f"{prefix}{target[0].id if named else '<lambda>'}"
                end = at(child.end_lineno or child.lineno, child.end_col_offset or 0)
                found.append((at(child.lineno, child.col_offset), end, name))
                walk(child, f"{name}.")
            else:
                walk(child, prefix)

    try:
        walk(ast.parse(text), "")
    except SyntaxError:
        return []  # pyright still reports the file's errors; they all key as <module>
    return found


def by_file(errors: list[dict]) -> tuple[dict[str, list[str]], dict[tuple[str, str], list[int]]]:
    """Each file's errors as "scope: rule: message" (the innermost class or function, no line numbers), and the
    lines that carry each of them."""
    found, lines = collections.defaultdict(list), collections.defaultdict(list)
    tables: dict[str, list[tuple[Position, Position, str]]] = {}
    for error in errors:
        file = Path(error["file"]).resolve()
        path = file.relative_to(ROOT).as_posix()
        start = error["range"]["start"]
        line = start["line"] + 1
        where = (line, start["character"])
        if path not in tables:
            tables[path] = scopes(file)
        table = tables[path]
        inner = [(first, name) for first, last, name in table if first <= where < last]
        scope = max(inner)[1] if inner else "<module>"
        key = f"{scope}: {error.get('rule', 'error')}: {error['message']}"
        found[path].append(key)
        lines[path, key].append(line)
    return {path: sorted(items) for path, items in sorted(found.items())}, lines


def compare(
    current: dict[str, list[str]],
    baseline: dict[str, list[str]],
    where_is: dict[tuple[str, str], list[int]],
) -> tuple[list[str], int, int]:
    added, new, fixed = [], 0, 0
    for path in sorted(set(current) | set(baseline)):
        now, before = collections.Counter(current.get(path, [])), collections.Counter(baseline.get(path, []))
        fixed += sum((before - now).values())
        for item, count in sorted((now - before).items()):
            new += count
            lines = sorted(where_is[path, item])
            where = ",".join(map(str, lines))
            extra = f" ({count} new; lines {where} carry this error)" if len(lines) > 1 else ""
            added.append(f"{path}:{where}: {item}{extra}")
    return added, new, fixed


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
    current, where_is = by_file(errors)
    if update:
        BASELINE.write_text(json.dumps(current, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"{BASELINE.relative_to(ROOT)}: {len(errors)} errors in {len(current)} files")
        return 0
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    added, new, fixed = compare(current, baseline, where_is)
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
