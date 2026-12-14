"""A modal box opened while MIT streams hides the stop button: HMI code opens boxes through the App methods
that send the text to the status bar instead. The test counts direct tkinter.messagebox references per file and
fails when a file goes above its baseline."""

import ast
from pathlib import Path

HMI = Path(__file__).resolve().parents[1] / "src" / "dexmart_hmi"

BASELINE = {
    "app.py": 22,
    "settings_dialogs.py": 2,
    "minimaster.py": 2,
    "mit_group_window.py": 1,
    "multidrive_window.py": 3,
    "pages.py": 2,
    "mit_page.py": 3,
}


def _is_box(name: str) -> bool:
    return name.startswith(("show", "ask"))


def _is_messagebox(node: ast.expr, modules: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in modules
    return isinstance(node, ast.Attribute) and node.attr == "messagebox"


def direct_boxes(source: str) -> int:
    """References to tkinter.messagebox show*/ask* functions, called or passed on, under any import form."""
    tree = ast.parse(source)
    modules, functions = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "tkinter":
            modules |= {a.asname or a.name for a in node.names if a.name == "messagebox"}
        elif isinstance(node, ast.ImportFrom) and node.module == "tkinter.messagebox":
            functions |= {a.asname or a.name for a in node.names if _is_box(a.name)}
        elif isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == "tkinter.messagebox" and a.asname}
    count = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and _is_box(node.attr) and _is_messagebox(node.value, modules):
            count += 1
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in functions:
            count += 1
    return count


def over_baseline(sources: dict[str, str], baseline: dict[str, int]) -> list[str]:
    errors = []
    for name, source in sorted(sources.items()):
        count, allowed = direct_boxes(source), baseline.get(name, 0)
        if count > allowed:
            errors.append(
                f"src/dexmart_hmi/{name}: {count} direct tkinter.messagebox calls, baseline {allowed}. "
                "A box must not open while MIT streams: use App.warn, App.ask, App.info or App.error, which send "
                "the text to the status bar then. Only the deliberate modal boxes stay direct (FD not sent / cut "
                "power, CiA 402 stop not confirmed, the axis-switch and language-change refusals)."
            )
    return errors


def test_the_counter_sees_every_import_form():
    source = """
import tkinter.messagebox as mb
from tkinter import messagebox
from tkinter import messagebox as box
from tkinter.messagebox import showinfo, askyesno as yes
import tkinter

messagebox.showwarning("t", "x")
box.askokcancel("t", "x")
mb.showerror("t", "x")
tkinter.messagebox.askquestion("t", "x")
showinfo("t", "x")
yes("t", "x")
after(0, lambda: messagebox.showinfo("t", "x"))
after(0, messagebox.showerror)
messagebox._show("t", "x")
"""
    assert direct_boxes(source) == 8


def test_direct_message_boxes_do_not_grow():
    sources = {p.name: p.read_text(encoding="utf-8") for p in HMI.glob("*.py")}
    assert "pages.py" in sources
    assert not over_baseline(sources, BASELINE), "\n".join(over_baseline(sources, BASELINE))
