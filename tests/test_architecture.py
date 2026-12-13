import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
CODECS = {"errors", "frame", "mit", "sdo", "pdo", "nmt", "modbus", "params", "busrecord"}
HARDWARE_LIBRARIES = {"serial", "can", "usb", "gs_usb"}
USES_A_SESSION = {"motor", "cia402", "multidrive", "monitor", "catalog", "snapshot"}
ABOVE_TRANSPORT = {"motor", "controller", "session", "multidrive"}
THREAD_OWNERS = {
    "session": "the only RX thread",
    "motor": "the MIT watchdog",
    "listen": "the capture thread; it owns its own adapter",
}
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


def thread_uses(tree: ast.Module) -> list[int]:
    """Lines that use threading.Thread or threading.Timer (call, subclass, alias) outside type annotations and
    `if TYPE_CHECKING:`."""
    modules, names = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {alias.asname or alias.name for alias in node.names if alias.name == "threading"}
        elif isinstance(node, ast.ImportFrom) and node.module == "threading":
            names |= {alias.asname or alias.name for alias in node.names if alias.name in THREAD_NAMES}
    skipped = type_checking_only(tree)
    for node in ast.walk(tree):
        annotations = []
        if isinstance(node, ast.AnnAssign):
            annotations = [node.annotation]
        elif isinstance(node, ast.arg) and node.annotation:
            annotations = [node.annotation]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns:
            annotations = [node.returns]
        skipped |= {id(inner) for annotation in annotations for inner in ast.walk(annotation)}
    return [
        node.lineno
        for node in ast.walk(tree)
        if id(node) not in skipped
        and (
            (
                isinstance(node, ast.Attribute)
                and node.attr in THREAD_NAMES
                and isinstance(node.value, ast.Name)
                and node.value.id in modules
            )
            or (isinstance(node, ast.Name) and node.id in names)
        )
    ]


def public_names(init: Path) -> dict[str, str]:
    """Names `dexmart/__init__.py` re-exports, mapped to the module that defines them."""
    if not init.exists():
        return {}
    found = {}
    for node in ast.parse(init.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module:
            found |= {alias.asname or alias.name: node.module.split(".")[0] for alias in node.names}
    return found


def layer_findings(src: Path) -> list[str]:
    findings = []
    sdk = src / "dexmart"
    exports = public_names(sdk / "__init__.py")
    for path in sorted(sdk.rglob("*.py")):
        parts = path.relative_to(src).with_suffix("").parts
        name = ".".join(parts[1:])
        tree = ast.parse(path.read_text(encoding="utf-8"))
        used = absolute_imports(tree, ".".join(parts[:-1]))
        own = {m.removeprefix("dexmart.").split(".")[0] for m in used if m.startswith("dexmart.")}
        own = {exports.get(m, m) for m in own}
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
        threads = thread_uses(tree)
        if threads and name not in THREAD_OWNERS:
            owners = ", ".join(f"{module}.py ({why})" for module, why in THREAD_OWNERS.items())
            findings.append(
                f"dexmart/{'/'.join(parts[1:])}.py:{threads[0]} starts a thread: the SDK's threads live in {owners}"
            )
    return findings


def test_sdk_layers_hold():
    findings = layer_findings(SRC)
    assert findings == [], "\n".join(findings)


INIT = "from .controller import Controller\nfrom .motor import Motor\nfrom . import mit\n"


@pytest.mark.parametrize(
    ("module", "text", "finding"),
    [
        ("monitor.py", "import dexmart_hmi.app\n", "monitor.py imports the HMI or tkinter"),
        ("monitor.py", "import tkinter\n", "monitor.py imports the HMI or tkinter"),
        ("nmt.py", "import can\n", "nmt.py imports a hardware library"),
        ("modbus.py", "import serial\n", "modbus.py imports a hardware library"),
        ("catalog.py", "import usb.util\n", "catalog.py imports a hardware library"),
        ("catalog.py", "from gs_usb.gs_usb import GsUsb\n", "catalog.py imports a hardware library"),
        ("mit.py", "from .session import Session\n", "mit.py imports session: a codec is pure"),
        ("motor.py", "from .session import Session\n", "motor.py imports session: these use the Session"),
        ("catalog.py", "from dexmart import controller\n", "catalog.py imports controller: these use"),
        ("catalog.py", "from dexmart import Controller\n", "catalog.py imports controller: these use"),
        ("snapshot.py", "from .transport.socketcan import x\n", "snapshot.py imports transport: these use"),
        (
            "transport/mock.py",
            "from ..controller import Controller\n",
            "imports controller: a transport moves",
        ),
        ("transport/mock.py", "from .. import Motor\n", "transport/mock.py imports motor: a transport moves"),
        ("transport/mock.py", "from ..session import Session\n", "imports session: a transport moves"),
        ("transport/mock.py", "from ..multidrive import x\n", "imports multidrive: a transport moves"),
        (
            "cia402.py",
            "from threading import Thread\nw = Thread(target=print)\n",
            "cia402.py:2 starts a thread",
        ),
        ("multidrive.py", "import threading\nt = threading.Timer(1, print)\n", "multidrive.py:2 starts a"),
        ("transport/pycan.py", "import threading\nr = threading.Thread()\n", "pycan.py:2 starts a thread"),
        ("cia402.py", "import threading\nclass W(threading.Thread):\n    pass\n", "cia402.py:2 starts a"),
        ("cia402.py", "from threading import Thread as Th\nw = Th()\n", "cia402.py:2 starts a thread"),
        ("cia402.py", "import threading as t\nw = t.Timer(1, print)\n", "cia402.py:2 starts a thread"),
    ],
)
def test_each_layer_rule_catches_its_violation(tmp_path, module, text, finding):
    sdk = tmp_path / "dexmart"
    (sdk / "transport").mkdir(parents=True)
    (sdk / "__init__.py").write_text(INIT, encoding="utf-8")
    (sdk / module).write_text(text, encoding="utf-8")
    findings = layer_findings(tmp_path)
    assert len(findings) == 1 and finding in findings[0], findings


def test_allowed_imports_and_threads_pass(tmp_path):
    sdk = tmp_path / "dexmart"
    (sdk / "transport").mkdir(parents=True)
    files = {
        "__init__.py": INIT,
        "errors.py": "",
        "pdo.py": "from .errors import ConfigError\n",
        "motor.py": "import threading\nfrom .mit import encode\nwatchdog = threading.Thread(target=print)\n",
        "session.py": "import threading\nfrom . import sdo\nrx = threading.Thread(target=print)\n",
        "monitor.py": (
            "import threading\nfrom typing import TYPE_CHECKING\nif TYPE_CHECKING:\n"
            "    from .session import Session\n    w: threading.Thread\n    t = threading.Timer(1, print)\n"
        ),
        "catalog.py": (
            "import threading\nimport timeit\nclock = timeit.Timer('pass')\n"
            "def wait(worker: threading.Thread) -> threading.Thread:\n    return worker\n"
        ),
        "transport/mock.py": "from ..cia402 import OBJECTS\nfrom ..frame import Frame\n",
        "transport/socketcan.py": "import socket\nimport can\nfrom .. import mit\n",
    }
    for name, text in files.items():
        (sdk / name).write_text(text, encoding="utf-8")
    assert layer_findings(tmp_path) == []


LISTEN_MODULES = ("dexmart/listen.py", "dexmart/transport/listen_*.py", "dexmart_hmi/listen_mode.py")
SENDERS = {"session", "controller", "motor", "multidrive", "cia402"}
NORMAL_TRANSPORTS = {"socketcan", "modbus_serial", "mock"}
PYTHON_CAN_WITHOUT_A_BUS = {"can.bit_timing", "can.bit_timing.BitTiming"}
TRANSMIT_NAMES = {"send", "sendto", "sendmsg", "sendall", "write", "ctrl_transfer"}
TRANSMIT_NAMES |= {"writelines", "send_break", "break_condition", "rs485_mode", "setRTS", "setDTR"}
MODEM_LINES = {"dtr", "rts"}
LISTEN_ONLY = "GS_CAN_MODE_LISTEN_ONLY"


def imports_by_name(tree: ast.Module) -> tuple[set[str], list[int]]:
    named, computed = set(), []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""
        if name != "import_module":
            continue
        first = node.args[0] if node.args else None
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            named.add(first.value)
        else:
            computed.append(node.lineno)
    return named, computed


def names_in(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)
    }


def adapter_findings(tree: ast.Module) -> list[str]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else func.id
                if isinstance(func, ast.Name)
                else ""
            )
            arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
            if name == "start" and not any(LISTEN_ONLY in names_in(argument) for argument in arguments):
                found.append(
                    f":{node.lineno} calls start( without {LISTEN_ONLY}: the adapter would join the bus"
                )
        if isinstance(node, ast.Attribute) and node.attr in TRANSMIT_NAMES:
            found.append(f":{node.lineno} uses .{node.attr}: a listener never writes to its link")
    return found + serial_port_findings(tree)


def is_constant(node: ast.AST, value: object) -> bool:
    return isinstance(node, ast.Constant) and node.value is value


def serial_port_findings(tree: ast.Module) -> list[str]:
    """pyserial opens a port named in Serial() at once, with DTR and RTS on, and either line can be what
    switches a USB to RS-485 adapter's driver on."""
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "Serial":
            closed = not node.args and any(
                k.arg == "port" and is_constant(k.value, None) for k in node.keywords
            )
            if not closed:
                found.append(
                    f":{node.lineno} calls Serial( without port=None: the port would open with DTR and RTS on"
                )
        if isinstance(node, ast.Assign) and not is_constant(node.value, False):
            found += [
                f":{node.lineno} sets .{target.attr} to something other than False: the line may drive the bus"
                for target in node.targets
                if isinstance(target, ast.Attribute) and target.attr in MODEM_LINES
            ]
    return found


def listener_findings(src: Path) -> list[str]:
    findings = []
    exports = public_names(src / "dexmart" / "__init__.py")
    for path in sorted(p for pattern in LISTEN_MODULES for p in src.glob(pattern)):
        parts = path.relative_to(src).with_suffix("").parts
        where = "/".join(parts) + ".py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        named, computed = imports_by_name(tree)
        used = absolute_imports(tree, ".".join(parts[:-1])) | named
        own = [m.split(".") for m in used if m.startswith("dexmart.")]
        senders = {exports.get(m[1], m[1]) for m in own} & SENDERS
        transports = {m[2] for m in own if m[1] == "transport" and len(m) > 2}
        from_pycan = {m[3] for m in own if m[1:3] == ["transport", "pycan"] and len(m) > 3}
        buses = {m for m in used if m.split(".")[0] == "can"} - PYTHON_CAN_WITHOUT_A_BUS - {"can"}
        if "can" in used and not any(m.startswith("can.") for m in used):
            buses.add("can")
        if senders:
            findings.append(
                f"{where} imports {', '.join(sorted(senders))}: a listener holds nothing that can send"
            )
        if transports & NORMAL_TRANSPORTS:
            findings.append(
                f"{where} imports transport.{', transport.'.join(sorted(transports & NORMAL_TRANSPORTS))}: "
                "a normal transport has send"
            )
        if "pycan" in transports and from_pycan != {"gs_usb_scan"}:
            findings.append(
                f"{where} imports transport.pycan beyond gs_usb_scan: PyCanTransport starts the adapter in "
                "normal mode"
            )
        if buses:
            findings.append(
                f"{where} imports python-can's {', '.join(sorted(buses))}: its buses start the adapter in "
                "normal mode; only can.bit_timing is allowed"
            )
        if parts[0] != "dexmart" and {m.split(".")[0] for m in used} & HARDWARE_LIBRARIES:
            findings.append(f"{where} imports a hardware library: the adapter is opened by dexmart.listen")
        findings += [f"{where}:{line} imports a computed module name" for line in computed]
        if parts[:2] == ("dexmart", "transport"):
            findings += [where + found for found in adapter_findings(tree)]
    return findings


def test_listener_modules_cannot_transmit():
    findings = listener_findings(SRC)
    assert findings == [], "\n".join(findings)
    checked = {p.name for pattern in LISTEN_MODULES for p in SRC.glob(pattern)}
    assert checked >= {
        "listen.py",
        "listen_mock.py",
        "listen_gsusb.py",
        "listen_socketcan.py",
        "listen_uart.py",
        "listen_mode.py",
    }


def test_the_listener_rule_fails_on_the_normal_gs_usb_transport(tmp_path):
    """python-can's gs_usb bus and PyCanTransport start the adapter in normal mode: the code a listener must
    never become."""
    transport = tmp_path / "dexmart" / "transport"
    transport.mkdir(parents=True)
    source = (SRC / "dexmart" / "transport" / "pycan.py").read_text(encoding="utf-8")
    (transport / "listen_gsusb.py").write_text(source, encoding="utf-8")
    findings = "\n".join(listener_findings(tmp_path))
    assert "imports python-can's can" in findings
    assert f"calls start( without {LISTEN_ONLY}" in findings
    assert "uses .send" in findings


@pytest.mark.parametrize(
    ("module", "text", "finding"),
    [
        ("dexmart/listen.py", "from .session import Session\n", "listen.py imports session"),
        ("dexmart/listen.py", "from . import Controller\n", "listen.py imports controller"),
        ("dexmart/listen.py", "from .transport.mock import MockTransport\n", "imports transport.mock"),
        ("dexmart/transport/listen_gsusb.py", "from .. import Motor\n", "listen_gsusb.py imports motor"),
        ("dexmart/transport/listen_gsusb.py", "from .pycan import PyCanTransport\n", "beyond gs_usb_scan"),
        ("dexmart/transport/listen_gsusb.py", "from . import pycan\n", "beyond gs_usb_scan"),
        ("dexmart/transport/listen_gsusb.py", "import dexmart.transport.pycan\n", "beyond gs_usb_scan"),
        ("dexmart/transport/listen_gsusb.py", "import can\n", "imports python-can's can"),
        ("dexmart/transport/listen_gsusb.py", "from can import Bus\n", "imports python-can's can.Bus"),
        (
            "dexmart/transport/listen_gsusb.py",
            "import importlib\nb = importlib.import_module('can.interfaces.gs_usb')\n",
            "imports python-can's can.interfaces.gs_usb",
        ),
        (
            "dexmart/transport/listen_gsusb.py",
            "import importlib\ndef load(name):\n    return importlib.import_module(name)\n",
            "listen_gsusb.py:3 imports a computed module name",
        ),
        ("dexmart/transport/listen_gsusb.py", "def go(dev):\n    dev.start()\n", ":2 calls start( without"),
        (
            "dexmart/transport/listen_gsusb.py",
            "def go(dev):\n    dev.start(GS_CAN_MODE_HW_TIMESTAMP)\n",
            ":2 calls start( without",
        ),
        (
            "dexmart/transport/listen_gsusb.py",
            "def go(dev):\n    dev.start(flags=0)\n",
            ":2 calls start( without",
        ),
        ("dexmart/transport/listen_gsusb.py", "def go(dev):\n    dev.write(0x02, b'')\n", ":2 uses .write"),
        (
            "dexmart/transport/listen_gsusb.py",
            "def go(dev):\n    dev.ctrl_transfer(0x41, 2, 0, 0, b'')\n",
            ":2 uses .ctrl_transfer",
        ),
        ("dexmart/transport/listen_socketcan.py", "def go(sock):\n    sock.send(b'')\n", ":2 uses .send"),
        (
            "dexmart/transport/listen_socketcan.py",
            "from .socketcan import SocketCanTransport\n",
            "imports transport.socketcan",
        ),
        ("dexmart/transport/listen_uart.py", "def go(port):\n    port.write(b'')\n", ":2 uses .write"),
        (
            "dexmart/transport/listen_uart.py",
            "def go(port):\n    port.writelines([])\n",
            ":2 uses .writelines",
        ),
        ("dexmart/transport/listen_uart.py", "def go(port):\n    port.send_break()\n", ":2 uses .send_break"),
        (
            "dexmart/transport/listen_uart.py",
            "def go(port):\n    port.break_condition = True\n",
            ":2 uses .break_condition",
        ),
        (
            "dexmart/transport/listen_uart.py",
            "def go(port, settings):\n    port.rs485_mode = settings\n",
            ":2 uses .rs485_mode",
        ),
        ("dexmart/transport/listen_uart.py", "def go(port):\n    port.setRTS(False)\n", ":2 uses .setRTS"),
        ("dexmart/transport/listen_uart.py", "def go(port):\n    port.rts = True\n", ":2 sets .rts"),
        ("dexmart/transport/listen_uart.py", "def go(port, level):\n    port.dtr = level\n", ":2 sets .dtr"),
        (
            "dexmart/transport/listen_uart.py",
            "def go(serial, name):\n    return serial.Serial(name, 115200)\n",
            ":2 calls Serial( without port=None",
        ),
        (
            "dexmart/transport/listen_uart.py",
            "def go(serial, name):\n    return serial.Serial(port=name)\n",
            ":2 calls Serial( without port=None",
        ),
        (
            "dexmart/transport/listen_uart.py",
            "from .modbus_serial import ModbusSerialTransport\n",
            "imports transport.modbus_serial",
        ),
        ("dexmart_hmi/listen_mode.py", "from dexmart import Controller\n", "imports controller"),
        ("dexmart_hmi/listen_mode.py", "import usb.core\n", "imports a hardware library"),
        (
            "dexmart_hmi/listen_mode.py",
            "from dexmart.transport.pycan import gs_usb_scan, PyCanTransport\n",
            "beyond gs_usb_scan",
        ),
    ],
)
def test_the_listener_rule_catches_its_violation(tmp_path, module, text, finding):
    for package in ("dexmart/transport", "dexmart_hmi"):
        (tmp_path / package).mkdir(parents=True)
    (tmp_path / "dexmart" / "__init__.py").write_text(INIT, encoding="utf-8")
    (tmp_path / module).write_text(text, encoding="utf-8")
    findings = listener_findings(tmp_path)
    assert len(findings) == 1 and finding in findings[0], findings


def test_what_a_listener_needs_passes_the_rule(tmp_path):
    for package in ("dexmart/transport", "dexmart_hmi"):
        (tmp_path / package).mkdir(parents=True)
    files = {
        "dexmart/__init__.py": INIT,
        "dexmart/listen.py": (
            "import threading\nfrom .busrecord import BusRecord\n"
            "def run(f):\n    threading.Thread(target=print).start()\n    f.write('line')\n"
            "def source():\n    from .transport import listen_gsusb\n    return listen_gsusb\n"
        ),
        "dexmart/transport/listen_gsusb.py": (
            "import importlib\nfrom ..listen import ListenRefused\nfrom .pycan import gs_usb_scan\n"
            "GS_CAN_MODE_LISTEN_ONLY = 1\n"
            "def go(dev, extra):\n"
            "    timing = importlib.import_module('can.bit_timing').BitTiming\n"
            "    importlib.import_module('gs_usb.gs_usb_frame')\n"
            "    dev.start(GS_CAN_MODE_LISTEN_ONLY | extra)\n    dev.stop()\n    return dev.read(1, 1)\n"
        ),
        "dexmart/transport/listen_socketcan.py": "import socket\ndef go(sock):\n    return sock.recvmsg(16)\n",
        "dexmart/transport/listen_uart.py": (
            "from ..serialrecord import RtuSplitter\n"
            "def go(name):\n    import serial\n    port = serial.Serial(port=None, timeout=0.05)\n"
            "    port.dtr = False\n    port.rts = False\n    port.port = name\n    port.open()\n"
            "    return port.read(port.in_waiting or 1)\n"
        ),
        "dexmart_hmi/listen_mode.py": (
            "from dexmart.listen import Capture\n"
            "class ListenMode:\n    def set(self, on):\n        self.start()\n"
            "    def start(self):\n        pass\n    def zip_into(self, z):\n        z.write('a', 'b')\n"
        ),
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert listener_findings(tmp_path) == []


def stop_gen_writes(source: str) -> list[tuple[str, int]]:
    """(enclosing function, line) of each assignment to an attribute named stop_gen."""
    found = []

    def visit(node: ast.AST, function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        else:
            targets = []
        for target in targets:
            if any(isinstance(t, ast.Attribute) and t.attr == "stop_gen" for t in ast.walk(target)):
                found.append((function, node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(ast.parse(source), "")
    return found


def test_every_hmi_stop_says_which_axis_it_is_for():
    """App.count_stop is the one place that moves App.stop_gen. A stop that bumps it directly is missing from
    App.stops_for: an OD write it overlaps would not be followed by its stop."""
    writes = {
        (path.name, function)
        for path in sorted((SRC / "dexmart_hmi").glob("*.py"))
        for function, _line in stop_gen_writes(path.read_text(encoding="utf-8"))
    }
    assert writes == {("app.py", "__init__"), ("app.py", "count_stop")}


def test_a_direct_bump_of_the_stop_count_is_found():
    source = "class Page:\n    def disable(self):\n        self.app.stop_gen += 1\n"
    assert stop_gen_writes(source) == [("disable", 3)]


def _sends_a_stop(call: ast.Call) -> bool:
    name = call.func.attr if isinstance(call.func, ast.Attribute) else ""
    if name in ("send_best_effort", "send_stop"):
        return True
    if name not in ("write_u16", "_download", "download") or len(call.args) < 3:
        return False
    index, value = call.args[0], call.args[2]
    if isinstance(index, ast.Constant) and index.value == 0x6040:
        return True
    is_net_io = isinstance(index, ast.Name) and index.id == "NET_IO_X"
    return is_net_io and isinstance(value, ast.Constant) and value.value == 0


def uncounted_stop_senders(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            calls = [call for call in ast.walk(node) if isinstance(call, ast.Call)]
            counts = any(isinstance(c.func, ast.Attribute) and c.func.attr == "_count_stop" for c in calls)
            if any(_sends_a_stop(call) for call in calls) and not counts:
                found.append(node.name)
    return found


def test_every_stop_frame_the_sdk_sends_counts_for_its_motor():
    senders = {
        (path.name, function)
        for path in sorted((SRC / "dexmart").glob("*.py"))
        for function in uncounted_stop_senders(path.read_text(encoding="utf-8"))
    }
    assert senders == {("controller.py", "probe_nodes"), ("session.py", "sdo_send")}


def test_a_stop_frame_sent_without_counting_is_found():
    source = "class Motor:\n    def disable(self):\n        self._session.send_best_effort(frame)\n"
    assert uncounted_stop_senders(source) == ["disable"]


@pytest.mark.parametrize(
    "call, found",
    [
        ("self._sdo.write_u16(NET_IO_X, 0, 0)", True),
        ("m._sdo.write_u16(0x6040, 0, word)", True),
        ("self._download(NET_IO_X, 0, x, 'what')", False),
        ("self._sdo.write_u16(0x3045, 0x11, 0)", False),
    ],
)
def test_an_sdo_stop_sent_without_counting_is_found(call, found):
    source = f"class Motor:\n    def clear(self):\n        {call}\n"
    assert uncounted_stop_senders(source) == (["clear"] if found else [])


PIP_NAMES = {"serial": "pyserial", "can": "python-can", "usb": "pyusb", "gs_usb": "gs-usb"}


def skipped_on_ci(tests: Path, workflow: str) -> list[str]:
    """Tests that pytest.importorskip a hardware library the CI workflow does not install: they skip there and
    the run stays green."""
    installed = {word.partition("==")[0] for word in workflow.split() if "==" in word}
    found = []
    for path in sorted(tests.glob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and names_in(node.func) & {"importorskip"} and node.args):
                continue
            module = node.args[0]
            if not (isinstance(module, ast.Constant) and isinstance(module.value, str)):
                continue
            package = PIP_NAMES.get(module.value.split(".")[0])
            if package is not None and package not in installed:
                found.append(f"{path.name}:{node.lineno} needs {package}")
    return found


@pytest.mark.parametrize("name", ["check.yml", "release.yml"])
def test_ci_installs_every_hardware_library_a_test_would_skip_without(name):
    root = SRC.parent
    workflow = (root / ".github" / "workflows" / name).read_text(encoding="utf-8")
    test_job = workflow.split("\n  test:", 1)[1].split("\n  linux:", 1)[0]
    assert skipped_on_ci(root / "tests", test_job) == []


def test_a_test_that_would_skip_on_ci_is_found(tmp_path):
    (tmp_path / "test_adapter.py").write_text(
        'import pytest\n\npytest.importorskip("usb.core")\ncan = pytest.importorskip("can")\n',
        encoding="utf-8",
    )
    workflow = '      - run: python -m pip install -q "pytest>=8" ruff==0.16.9 gs-usb==0.3.1 pyusb==1.3.1\n'
    assert skipped_on_ci(tmp_path, workflow) == ["test_adapter.py:4 needs python-can"]
