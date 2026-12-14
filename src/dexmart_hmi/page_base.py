import re
from tkinter import ttk

from dexmart.driverlist import FileSet

from .i18n import T
from .worker import brief

_PID = re.compile(r"\d\d-\d\d")
_PID_TOKEN = re.compile(r"(?<![0-9A-Za-z-])\d\d-\d\d(?![0-9A-Za-z-])")


def _stripe(tree):
    """Zebra rows; section rows keep their own colour."""
    n = 0
    for iid in tree.get_children():
        tags = [t for t in tree.item(iid, "tags") if t != "odd"]
        if "section" in tags:
            n = 0
        else:
            if n % 2:
                tags.append("odd")
            n += 1
        tree.item(iid, tags=tags)


class Page(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=(2, 4, 2, 2))
        self.app = app
        self.motor = None

    def on_connected(self, motor):
        self.motor = motor

    def on_disconnected(self):
        self.motor = None

    def shown(self) -> bool:
        """The selected tab, or a page in a window of its own (AxisMonitorWindow) while that window is shown."""
        top = self.winfo_toplevel()
        if top is not self.app:
            return top.state() != "withdrawn"
        return str(self.app.notebook.select()) == str(self)


def _group_title(groups: dict[int, str], group: int) -> str:
    return groups.get(group) or f"P{group}"


def apply_notice(apply: str, target: str) -> str | None:
    """A_HMI's NeedConfigNotice / NeedRePowerNotice after a value or RAM write; none for a limit table. A D row
    written to RAM only gets none: power-on reloads RAM from EEP."""
    kind = apply.strip().upper()
    if kind == "C" and target in ("eep", "ram"):
        return T("請按 C (Configure) 生效")
    if kind == "D" and target == "eep":
        return T("請重新上電後生效")
    return None


def offline_files() -> tuple[dict[str, FileSet], str]:
    """Parameter files for the offline view: {label: FileSet}, plus a problem text ("" when none).
    Reads the folders only; no interface is opened."""
    from dexmart.driverlist import is_published, scan_files

    try:
        found = scan_files()
    except Exception as exc:  # a duplicate file set raises; the offline view then shows why
        return {}, brief(exc)
    labels = {}
    for (model, fw, version), fs in sorted(found.files.items()):
        where = T("內建") if fs.origin == "bundled" else T("外部") if is_published(fs) else T("外部，未驗證")
        labels[f"{model}{fw} V{version:04d}（{where}）"] = fs
    return labels, ""


def _desc_box(parent):
    label = ttk.Label(
        parent, text=T("說明"), style="Desc.TLabel", anchor="nw", justify="left", wraplength=900
    )
    label.bind("<Configure>", lambda e: label.configure(wraplength=max(200, e.width - 16)))
    return label


# --------------------------------------------------------------------------- 參數 (A_HMI §3)


_UNKNOWN = "？"
_OBJECT_MISSING = 0x06020000


def _shown_driver(page):
    return page.motor.driver if page.motor else page.app.pages["params"].offline_driver


def _no_data_file(tree, driver, columns) -> bool:
    """True (and one message row in the given columns) when the driver file has no .ddi2: nothing is read."""
    if driver is not None and driver.has_ddi2:
        return False
    if not tree.exists("no-ddi2"):
        tree.delete(*tree.get_children())
        values = [""] * len(tree["columns"])
        for c in columns:
            values[c] = T("沒有 .ddi2 資料檔：監視／診斷不可用")
        tree.insert("", "end", iid="no-ddi2", values=values, tags=("section",))
    return True


class ToolPage(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=12)
        self.app = app
        self.motor = None

    def on_connected(self, motor):
        self.motor = motor

    def on_disconnected(self):
        self.motor = None
