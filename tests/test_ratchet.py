import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import ratchet  # noqa: E402
import typecheck  # noqa: E402

CLEAN = "def f():\n    return 1\n"
LATE_BINDING = "def f(items):\n    calls = []\n    for item in items:\n        calls.append(lambda: item)\n    return calls\n"
RAISE_IN_EXCEPT = (
    "def g(path):\n    try:\n        return open(path).read()\n    except OSError as exc:\n"
    "        raise ValueError(str(exc))\n"
)


@pytest.fixture
def tree(tmp_path, monkeypatch):
    for name in ("src", "tests", "scripts"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(ratchet, "ROOT", tmp_path)
    monkeypatch.setattr(typecheck, "ROOT", tmp_path)
    (tmp_path / "src" / "mod.py").write_text(CLEAN, encoding="utf-8")
    assert ratchet.main(["--update"]) == 0
    return tmp_path


def baseline(tree: Path) -> dict:
    return json.loads((tree / "scripts" / "ruff-baseline.json").read_text(encoding="utf-8"))


def test_clean_tree_passes(tree, capsys):
    assert ratchet.main([]) == 0
    assert "none new" in capsys.readouterr().out


def test_new_finding_fails_and_names_the_rule_and_line(tree, capsys):
    (tree / "src" / "mod.py").write_text(CLEAN + RAISE_IN_EXCEPT, encoding="utf-8")
    assert ratchet.main([]) == 1
    out = capsys.readouterr().out
    assert "src/mod.py:7: g: B904" in out
    assert "B904: inside `except`, write `raise NewError(...) from exc`" in out


def test_baselined_finding_passes_when_its_code_moves(tree):
    (tree / "src" / "mod.py").write_text(LATE_BINDING, encoding="utf-8")
    assert ratchet.main(["--update"]) == 0
    assert list(baseline(tree)["src/mod.py"]) == [
        "f.<lambda>: B023: Function definition does not bind loop variable `item`"
    ]
    (tree / "src" / "mod.py").write_text("\n\n" + LATE_BINDING, encoding="utf-8")
    assert ratchet.main([]) == 0


def test_fixed_finding_fails_until_update(tree, capsys):
    (tree / "src" / "mod.py").write_text(LATE_BINDING, encoding="utf-8")
    assert ratchet.main(["--update"]) == 0
    (tree / "src" / "mod.py").write_text(CLEAN, encoding="utf-8")
    assert ratchet.main([]) == 1
    assert "--update" in capsys.readouterr().out
    assert ratchet.main(["--update"]) == 0
    assert ratchet.main([]) == 0


def test_a_message_that_quotes_code_like_a_rule_code_still_reports(tree, capsys):
    ternary = 'def f(c):\n    if c:\n        x = ": A1: "\n    else:\n        x = "b"\n    return x\n'
    (tree / "src" / "mod.py").write_text(ternary, encoding="utf-8")
    assert ratchet.main([]) == 1
    assert "SIM108" in capsys.readouterr().out


def test_tests_are_covered_too(tree):
    (tree / "tests" / "test_x.py").write_text(RAISE_IN_EXCEPT, encoding="utf-8")
    assert ratchet.main([]) == 1


def test_new_file_over_the_limit_fails(tree, capsys):
    (tree / "src" / "big.py").write_text("x = 1\n" * (ratchet.MAX_LINES + 1), encoding="utf-8")
    assert ratchet.main([]) == 1
    assert "src/big.py: 1001 lines, the limit is 1000 (split it)" in capsys.readouterr().out


def test_long_file_may_shrink_but_not_grow(tree, capsys):
    big = tree / "src" / "big.py"
    big.write_text("x = 1\n" * 1200, encoding="utf-8")
    assert ratchet.main(["--update"]) == 0
    assert json.loads((tree / "scripts" / "length-baseline.json").read_text("utf-8")) == {"src/big.py": 1200}
    big.write_text("x = 1\n" * 1201, encoding="utf-8")
    assert ratchet.main([]) == 1
    assert "it was 1200" in capsys.readouterr().out
    big.write_text("x = 1\n" * 1100, encoding="utf-8")
    assert ratchet.main([]) == 1
    assert ratchet.main(["--update"]) == 0
    big.write_text("x = 1\n" * 900, encoding="utf-8")
    assert ratchet.main([]) == 1
    assert ratchet.main(["--update"]) == 0
    assert json.loads((tree / "scripts" / "length-baseline.json").read_text("utf-8")) == {}


def test_complexity_is_keyed_without_its_number(tree):
    branches = "".join(f"    if x == {n}:\n        return {n}\n" for n in range(12))
    (tree / "src" / "mod.py").write_text(f"def h(x):\n{branches}    return 0\n", encoding="utf-8")
    assert ratchet.main(["--update"]) == 0
    assert baseline(tree)["src/mod.py"] == ["h: C901: `h` is too complex"]


def test_new_complexity_fails_with_a_hint(tree, capsys):
    branches = "".join(f"    if x == {n}:\n        return {n}\n" for n in range(12))
    (tree / "src" / "mod.py").write_text(f"def h(x):\n{branches}    return 0\n", encoding="utf-8")
    assert ratchet.main([]) == 1
    assert "C901: the function has too many branches" in capsys.readouterr().out


def test_length_growth_against_a_base(monkeypatch):
    shown = type("R", (), {"returncode": 0, "stdout": json.dumps({"src/big.py": 1100})})
    monkeypatch.setattr(ratchet.subprocess, "run", lambda *a, **k: shown)
    grown = ratchet.length_growth({"src/big.py": 1200, "src/new.py": 1001}, "origin/master")
    assert grown == [
        "src/big.py: 1200 lines, origin/master allows 1100",
        "src/new.py: 1001 lines, origin/master allows 1000",
    ]
