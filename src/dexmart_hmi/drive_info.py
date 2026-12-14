import re
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from dexmart.errors import (
    ConfigError,
    DexmartError,
    PageChangedError,
    SdoAbortError,
)

from . import theme
from .i18n import T
from .worker import brief


class NoteWindow(tk.Toplevel):
    """Read-only notes: a title, then headings with their lines as a bullet list. The text wraps to the
    window, so resizing the window re-flows it. The window opens as tall as its text (up to MAX_LINES) and
    shows the scrollbar only while some text is out of view."""

    MAX_LINES = 30

    def __init__(self, master, title: str, sections):
        super().__init__(master)
        self.title(title)
        self.transient(master.winfo_toplevel())
        outer = ttk.Frame(self, padding=(18, 14))
        outer.pack(fill="both", expand=True)
        ttk.Button(outer, text=T("關閉"), command=self.destroy).pack(side="bottom", anchor="e", pady=(12, 0))
        self._header(outer)
        self.bar = bar = ttk.Scrollbar(outer, orient="vertical")
        self.text = text = tk.Text(
            outer,
            wrap="word",
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            width=60,
            height=8,
            background=theme.BG,
            cursor="arrow",
            font="TkDefaultFont",
            yscrollcommand=self._scrolled,
        )
        text.pack(side="left", fill="both", expand=True)
        bar.configure(command=text.yview)
        family = tkfont.nametofont("TkDefaultFont").actual("family")
        text.tag_configure("title", font=(family, 14, "bold"), spacing3=6)
        text.tag_configure(
            "head", font=(family, 11, "bold"), foreground=theme.SECTION_FG, spacing1=14, spacing3=6
        )
        indent = theme.em(1.6)  # the bullet sits in the margin: wrapped lines start under the first word
        text.tag_configure(
            "item", lmargin1=theme.em(0.5), lmargin2=indent, tabs=(indent,), spacing2=3, spacing3=6
        )
        self._heading = title
        self._fill(sections)
        self.update_idletasks()  # the text has its width now, so the wrapped height can be measured
        pixels = int(self.tk.call(text, "count", "-update", "-ypixels", "1.0", "end"))
        lines = -(-pixels // tkfont.nametofont("TkDefaultFont").metrics("linespace"))
        text.configure(height=min(lines, self.MAX_LINES))
        self.bind("<Escape>", lambda _e: self.destroy())
        self.minsize(theme.em(24), theme.em(14))
        theme.center(self, master.winfo_toplevel())

    def _scrolled(self, first: str, last: str) -> None:
        """The scrollbar is packed only while part of the text is out of view."""
        self.bar.set(first, last)
        if float(first) <= 0.0 and float(last) >= 1.0:
            self.bar.pack_forget()
        elif not self.bar.winfo_ismapped():
            self.bar.pack(side="right", fill="y", before=self.text)

    def _header(self, outer) -> None:
        """Widgets above the text; none here."""

    def _fill(self, sections) -> None:
        text = self.text
        text.configure(state="normal")
        text.delete("1.0", "end")
        text.insert("end", self._heading + "\n", "title")
        for head, lines in sections:
            text.insert("end", head + "\n", "head")
            for line in lines:
                text.insert("end", "•\t" + line + "\n", "item")
        text.configure(state="disabled")


def read_hweep(m) -> tuple[tuple[str, list[str]], int | None]:
    """The HWEEP section of 驅動器資料 and the page the drive showed (None when no row was read)."""
    try:
        info = m.read_hw_info()
    except SdoAbortError as exc:
        return ("HWEEP", [T("不提供") + f" ({exc.index:04X}h:{exc.sub:02X}h 0x{exc.code:08X})"]), None
    except ConfigError:
        return ("HWEEP", [T("不提供")]), None
    except PageChangedError:
        return ("HWEEP", [T("讀取中頁碼改變，請再開一次。")]), None
    except DexmartError as exc:
        return ("HWEEP", [T("讀取失敗：{e}", e=brief(exc))]), None
    return hweep_section(info), info.page


def hweep_section(info) -> tuple[str, list[str]]:
    rows = []
    for r in info.readings:
        row = f"{r.key}　{r.name}：{r.value}" if r.name else f"{r.key}：{r.value}"
        rows.append(f"{row}　{r.description}" if r.description else row)
    return T("HWEEP（第 {page} 頁）", page=info.page), rows


class IdentityWindow(NoteWindow):
    """Read-only drive identity without engineering rows or page controls."""

    def __init__(self, app, motor, text: str):
        self.motor = motor
        super().__init__(app, T("驅動器資料"), [(T("驅動器"), text.splitlines())])
        self.title(f"Node {motor.node} · {self._heading}")


class DriveInfoWindow(NoteWindow):
    """驅動器資料 at access level 3, for one motor: the drive's identity, the HWEEP rows of the page the drive
    shows, and A_HMI's 進階設定 page box and Config. button. A page change writes RAM 09-17
    (Motor.select_hw_page), then asks for Configure as A_HMI does. HWEEP values stay read-only.
    App closes it on an axis switch, a driver-file change, a disconnect and a drop of the access level.
    A page change or Configure runs over several worker and Tk steps; each step checks the one condition
    flow() captured at its confirm, so none of them acts after a stop, an axis switch, a disconnect, a level
    drop or an MIT start on any axis."""

    def __init__(self, app, motor, sections, page: int | None):
        self.app, self.motor, self.shown_page = app, motor, page
        self._identity = sections[0]
        self._closed = False
        super().__init__(app, T("驅動器資料"), sections)
        self.bind("<Destroy>", self._destroyed, add="+")

    def _destroyed(self, event) -> None:
        if event.widget is self:
            self._closed = True

    def _header(self, outer) -> None:
        bar = ttk.Frame(outer)
        bar.pack(side="top", fill="x", pady=(0, 8))
        ttk.Label(bar, text=T("頁碼")).pack(side="left")
        try:
            file_max = self.motor.param_info("09-17").raw_max
        except ConfigError:
            file_max = -1
        # A_HMI 0..Total_Pages: the .mdi2 09-17 Max; a page the .ddi2 does not name reads as unnamed rows
        pages = range(file_max + 1)
        self.page = tk.StringVar(self, value=self._page_name())
        # no page read (no HWEEP on this drive): a page write would leave rows the window cannot show
        self.page_box = ttk.Combobox(
            bar,
            textvariable=self.page,
            values=[f"Page{p}" for p in pages],
            state="disabled" if self.shown_page is None else "readonly",
            width=8,
        )
        self.page_box.pack(side="left", padx=(6, 0))
        self.page_box.bind("<<ComboboxSelected>>", lambda _e: self._page_picked())
        self.configure_button = ttk.Button(bar, text="Configure", command=self._configure_clicked)
        self.configure_button.pack(side="left", padx=(12, 0))

    def flow(self, gen: int):
        """The condition every step of a page change or Configure checks, from its confirm to its last step.
        Attribute reads only, so the worker may call it. False for good once the window is destroyed."""
        app, m = self.app, self.motor
        return lambda: (
            not self._closed
            and app.stop_gen == gen
            and app.controller is not None
            and app.motor is m
            and app.access_level >= 3
            and not app.mit_active()
        )

    def _configure_clicked(self) -> None:
        ok = self.flow(self.app.stop_gen)
        self.app.configure_drive(self.motor, then=lambda: self.reread(ok), valid=ok)

    def _page_name(self) -> str:
        return "" if self.shown_page is None else f"Page{self.shown_page}"

    def _show_page(self) -> None:
        if self.winfo_exists():
            self.page.set(self._page_name())

    def _page_picked(self) -> None:
        page = int(self.page.get()[4:])
        if page == self.shown_page:
            return
        app, m, title = self.app, self.motor, T("驅動器資料")
        gen = app.stop_gen
        ok = self.flow(gen)
        if (
            app.refuse_modal_while_mit(title)
            or app.refuse_while_controlled(title, m, mit_only=True)
            or not app.confirm(title, T("切換到第 {p} 頁：寫入 RAM 09-17 = {p}。繼續？", p=page))
            or not app.still_free_after_confirm(title, m, gen, mit_only=True)
            or not ok()
        ):
            self._show_page()
            return
        app.run(
            lambda: m.select_hw_page(page, stop=lambda: not ok()) if ok() else None,
            lambda info: self._page_selected(info, ok),
            title,
            on_error=lambda exc: self._page_failed(page, exc),
        )

    def _page_selected(self, info, ok) -> None:
        theme.follow_dynamic_page(self.app, self.motor)
        if info is None:
            self._show_page()
            return
        if not self.winfo_exists():
            return
        self._show(hweep_section(info), info.page)
        # a box opened inside the worker's done callback would hold its queue
        self.app.after(0, lambda: self._offer_configure(ok))

    def _page_failed(self, page: int, exc) -> None:
        theme.follow_dynamic_page(self.app, self.motor)
        if not self.winfo_exists():
            return
        if self.motor.dynamic_page == page:  # written, rows not read
            self._show(("HWEEP", [T("讀取失敗：{e}", e=brief(exc))]), page)
        else:
            self._show_page()

    def _offer_configure(self, ok) -> None:
        if self.winfo_exists() and ok():
            question = T("需要傳送 Configure 指令，資料才會對應正確。現在送出 Configure？")
            self.app.configure_drive(self.motor, question=question, then=lambda: self.reread(ok), valid=ok)

    def reread(self, ok) -> None:
        m = self.motor
        if self.winfo_exists() and ok():
            self.app.run(lambda: read_hweep(m) if ok() else None, self._reread_done, T("驅動器資料"))

    def _reread_done(self, result) -> None:
        if result is not None and self.winfo_exists():
            self._show(*result)

    def _show(self, section, page: int | None) -> None:
        self._fill([self._identity, section])
        if page is not None:
            self.shown_page = page
        self._show_page()


def _sentences(text: str) -> list[str]:
    """A note cut into its sentences (full stop of either script), one bullet each."""
    return [part.strip() for part in re.split(r"(?<=。)|(?<=[a-z)]\.)\s+(?=[A-Z])", text) if part.strip()]
