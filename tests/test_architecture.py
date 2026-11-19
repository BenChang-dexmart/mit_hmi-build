import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
CODECS = {"errors", "frame", "mit", "sdo", "pdo", "nmt", "modbus", "params"}
HARDWARE_LIBRARIES = {"serial", "can", "usb", "gs_usb"}
USES_A_SESSION = {"motor", "cia402", "multidrive", "monitor", "catalog", "snapshot"}
ABOVE_TRANSPORT = {"motor", "controller", "session", "multidrive"}
THREAD_OWNERS = {"session": "the only RX thread", "motor": "the MIT watchdog"}
THREAD_NAMES = {"Thread", "Timer"}


def type_checking_only(tree: ast.Module) -> set[int]:
    """ids of the import nodes under `if TYPE_CHECKING:`: they run only in a type checker."""
    skipped = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        name = test.id if isinstance(test, ast.Name) else test.attr if isinstance(test, ast.Attribute) else ""
        if name == "TYPE_CHECKING":
            skipped |= {id(inner) for stmt in node.body for inner in ast.walk(stmt)}
    return skipped


def absolute_imports(tree: ast.Module, package: str) -> set[str]:
    found = set()
    skipped = type_checking_only(tree)
    for node in ast.walk(tree):
        if id(node) in skipped:
            continue
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = package.split(".")[: len(package.split(".")) - (node.level - 1)] if node.level else []
            module = ".".join([*base, *([node.module] if node.module else [])])
            found.add(module)
            found |= {f"{module}.{alias.name}" for alias in node.names}
    return found


def layer_findings(src: Path) -> list[str]:
    findings = []
    sdk = src / "dexmart"
    for path in sorted(sdk.rglob("*.py")):
        parts = path.relative_to(src).with_suffix("").parts
        name = ".".join(parts[1:])
        tree = ast.parse(path.read_text(encoding="utf-8"))
        used = absolute_imports(tree, ".".join(parts[:-1]))
        own = {m.removeprefix("dexmart.").split(".")[0] for m in used if m.startswith("dexmart.")}
        tops = {m.split(".")[0] for m in used}

        def refuse(what: str, instead: str) -> None:
            findings.append(f"dexmart/{'/'.join(parts[1:])}.py imports {what}: {instead}")

        if tops & {"dexmart_hmi", "tkinter"}:
            refuse("the HMI or tkinter", "the SDK runs without a display; put window code in src/dexmart_hmi")
        if tops & HARDWARE_LIBRARIES and parts[1] != "transport":
            refuse(
                "a hardware library", "only dexmart/transport/ talks to adapters; the SDK core is stdlib only"
            )
        if name in CODECS and own - {"errors"}:
            refuse(
                ", ".join(sorted(own - {"errors"})), "a codec is pure: it takes and returns bytes and values"
            )
        reaches_down = own & {"session", "controller", "transport"}
        if name in USES_A_SESSION and reaches_down:
            refuse(", ".join(sorted(reaches_down)), "these use the Session that Controller hands them")
        if parts[1] == "transport" and own & ABOVE_TRANSPORT:
            refuse(
                ", ".join(sorted(own & ABOVE_TRANSPORT)),
                "a transport moves frames and knows nothing above them",
            )
        threads = [
            node.lineno
            for node in ast.walk(tree)
            if (isinstance(node, ast.Attribute) and node.attr in THREAD_NAMES)
            or (isinstance(node, ast.Name) and node.id in THREAD_NAMES)
        ]
        if threads and name not in THREAD_OWNERS:
            owners = ", ".join(f"{module}.py ({why})" for module, why in THREAD_OWNERS.items())
            findings.append(
                f"dexmart/{'/'.join(parts[1:])}.py:{threads[0]} starts a thread: the SDK's threads live in {owners}"
            )
    return findings


def test_sdk_layers_hold():
    findings = layer_findings(SRC)
    assert findings == [], "\n".join(findings)


def test_each_layer_rule_catches_its_violation(tmp_path):
    sdk = tmp_path / "dexmart"
    (sdk / "transport").mkdir(parents=True)
    files = {
        "errors.py": "",
        "catalog.py": "from dexmart import controller\n",
        "cia402.py": "from threading import Thread\nworker = Thread(target=print)\n",
        "mit.py": "from .errors import ConfigError\nfrom .session import Session\n",
        "modbus.py": "import serial\n",
        "monitor.py": "import tkinter\n",
        "motor.py": (
            "import threading\nfrom typing import TYPE_CHECKING\nfrom .mit import encode\n"
            "if TYPE_CHECKING:\n    from .session import Session\nwatchdog = threading.Thread(target=print)\n"
        ),
        "multidrive.py": "import threading\nfrom . import session\nstop = threading.Timer(1, print)\n",
        "nmt.py": "import can\n",
        "pdo.py": "from .errors import ConfigError\n",
        "session.py": "import threading\nfrom . import sdo\nrx = threading.Thread(target=print)\n",
        "snapshot.py": "from .transport.socketcan import open_bus\n",
        "transport/__init__.py": "from ..frame import Frame\n",
        "transport/mock.py": "from ..cia402 import OBJECTS\nfrom ..frame import Frame\n",
        "transport/pycan.py": "import can\nimport threading\nreader = threading.Thread(target=print)\n",
        "transport/socketcan.py": "import socket\nfrom ..frame import Frame\nfrom ..motor import Motor\n",
    }
    for name, text in files.items():
        (sdk / name).write_text(text, encoding="utf-8")
    owners = "session.py (the only RX thread), motor.py (the MIT watchdog)"
    assert layer_findings(tmp_path) == [
        "dexmart/catalog.py imports controller: these use the Session that Controller hands them",
        f"dexmart/cia402.py:2 starts a thread: the SDK's threads live in {owners}",
        "dexmart/mit.py imports session: a codec is pure: it takes and returns bytes and values",
        "dexmart/modbus.py imports a hardware library: only dexmart/transport/ talks to adapters; the SDK core is stdlib only",
        "dexmart/monitor.py imports the HMI or tkinter: the SDK runs without a display; put window code in src/dexmart_hmi",
        "dexmart/multidrive.py imports session: these use the Session that Controller hands them",
        f"dexmart/multidrive.py:3 starts a thread: the SDK's threads live in {owners}",
        "dexmart/nmt.py imports a hardware library: only dexmart/transport/ talks to adapters; the SDK core is stdlib only",
        "dexmart/snapshot.py imports transport: these use the Session that Controller hands them",
        f"dexmart/transport/pycan.py:3 starts a thread: the SDK's threads live in {owners}",
        "dexmart/transport/socketcan.py imports motor: a transport moves frames and knows nothing above them",
    ]
