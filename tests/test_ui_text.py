import ast
import re
from pathlib import Path

from dexmart_hmi.search import MOCK_BACKENDS

HMI = Path(__file__).resolve().parents[1] / "src" / "dexmart_hmi"
NOT_FOR_CUSTOMERS = re.compile(
    r"20\d\d(?:[-/.]\d{1,2}[-/.]\d{1,2}|\s*年\s*\d{1,2}\s*月)|(?<![A-Za-z])(?i:mock)(?![A-Za-z])|UNKNOWN"
)


def interface_text_findings(folder: Path) -> list[str]:
    findings = []
    for path in sorted(folder.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owners = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, owners) and node.body and isinstance(node.body[0], ast.Expr)
        }
        shown = {
            id(inner)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "T"
            for value in [*node.args, *(keyword.value for keyword in node.keywords)]
            for inner in ast.walk(value)
        }
        for node in ast.walk(tree):
            if (
                not isinstance(node, ast.Constant)
                or not isinstance(node.value, str)
                or id(node) in docstrings
            ):
                continue
            found = NOT_FOR_CUSTOMERS.search(node.value)
            if found and (node.value not in MOCK_BACKENDS or id(node) in shown):
                findings.append(f"{path.name}:{node.lineno}: {found.group(0)!r} in {node.value[:80]!r}")
    return findings


def test_interface_text_has_no_date_mock_or_unknown():
    findings = interface_text_findings(HMI)
    assert findings == [], (
        "customers read the interface, so it carries no date, 'mock' or UNKNOWN; move the note to "
        "docs/manual/manual.html, docs/ACCEPTANCE.md or a code comment:\n" + "\n".join(findings)
    )


def test_unknown_write_result_is_distinct_from_a_refused_write():
    from dexmart.errors import SafetyError, SdoTimeoutError
    from dexmart_hmi import worker

    timeout = SdoTimeoutError("write timed out, result unknown")
    refused = SafetyError("an earlier write ended with its result unknown")
    assert worker.brief(timeout).startswith("寫入結果不明，請勿重試")
    assert "這次寫入已被拒絕" in worker.describe(refused)


def test_the_scan_sees_text_in_every_shape(tmp_path):
    (tmp_path / "page.py").write_text(
        '"""Module note: verified on the mock, 2026-11-12, UNKNOWN on hardware."""\n'
        "def build(T, box):\n"
        '    """A docstring may say mock."""\n'
        '    box.title = T("已在實機驗證（2026-11-12）")\n'
        '    box.rows = ["模式 UNKNOWN", f"Mock drive {box.node}"]\n'
        '    box.backend = "mock"\n'
        '    box.note = "Unknown firmware"\n'
        '    box.hint = T("已在mock上驗證，2026年11月12日")\n'
        '    box.tip = "mocked, mockup"\n'
        '    box.since = T("2026年11月12日起")\n'
        '    box.mode = T("MOCK mode")\n'
        '    box.label = T("mock")\n'
        '    box.link = T("{mode}", mode="mock")\n'
        '    box.state = T("mock" if box.offline else "CAN")\n',
        encoding="utf-8",
    )
    assert sorted(interface_text_findings(tmp_path)) == [
        "page.py:10: '2026年11月' in '2026年11月12日起'",
        "page.py:11: 'MOCK' in 'MOCK mode'",
        "page.py:12: 'mock' in 'mock'",
        "page.py:13: 'mock' in 'mock'",
        "page.py:14: 'mock' in 'mock'",
        "page.py:4: '2026-11-12' in '已在實機驗證（2026-11-12）'",
        "page.py:5: 'Mock' in 'Mock drive '",
        "page.py:5: 'UNKNOWN' in '模式 UNKNOWN'",
        "page.py:8: 'mock' in '已在mock上驗證，2026年11月12日'",
    ]
