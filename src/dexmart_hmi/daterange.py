"""Month calendar for picking a date range by clicking days (log export)."""

import calendar
import re
import tkinter as tk
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

from . import theme
from .i18n import T

LOG_NAME = re.compile(r"hmi-(\d{4})(\d{2})(\d{2})\.log$")
WEEKDAYS = ("週日", "週一", "週二", "週三", "週四", "週五", "週六")  # Sunday first
MONTHS = tuple(f"{n} 月" for n in range(1, 13))


class RangePick:
    """A day range chosen by clicks. One click makes a one-day range and waits for a second click, which
    closes the range (earlier than the first swaps them); the next click starts over."""

    def __init__(self, start: date, end: date):
        self.set(start, end)

    def set(self, start: date, end: date) -> None:
        self.start, self.end = min(start, end), max(start, end)
        self._open = False

    def click(self, day: date) -> None:
        if self._open:
            self.set(self.start, day)
        else:
            self.start = self.end = day
            self._open = True

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end

    def text(self) -> str:
        return f"{self.start.isoformat()} – {self.end.isoformat()}"


def logged_days(directory: Path) -> set[date]:
    """Days that have an hmi-YYYYMMDD.log in `directory`."""
    days: set[date] = set()
    try:
        names = [p.name for p in directory.iterdir()]
    except OSError:
        return days
    for name in names:
        m = LOG_NAME.match(name)
        if m:
            try:
                days.add(date(*map(int, m.groups())))
            except ValueError:
                pass
    return days


class MonthCalendar(ttk.Frame):
    """One month, Sunday first, with previous and next month buttons. Clicks go to `pick`; days with a log
    are bold, days without one dim; `on_change` runs after each click."""

    def __init__(self, master, pick: RangePick, logged: set[date], on_change: Callable[[], None]):
        super().__init__(master)
        self.pick, self.logged, self.on_change = pick, logged, on_change
        self.month = pick.end.replace(day=1)
        self.buttons: dict[date, tk.Button] = {}
        base = tkfont.nametofont("TkDefaultFont")
        self._plain = base.copy()
        self._bold = base.copy()
        self._bold.configure(weight="bold")
        head = ttk.Frame(self)
        head.grid(row=0, column=0, columnspan=7, sticky="ew", pady=(0, 4))
        ttk.Button(head, text="◀", width=3, command=lambda: self._shift(-1)).pack(side="left")
        ttk.Button(head, text="▶", width=3, command=lambda: self._shift(1)).pack(side="right")
        self.title = ttk.Label(head, anchor="center")
        self.title.pack(side="left", fill="x", expand=True)
        for col, name in enumerate(WEEKDAYS):
            ttk.Label(self, text=T(name), anchor="center", style="Muted.TLabel").grid(row=1, column=col)
        for col in range(7):
            self.columnconfigure(col, uniform="day")
        self._cells: list[tk.Widget] = []
        self.redraw()

    def show_month(self, day: date) -> None:
        self.month = day.replace(day=1)
        self.redraw()

    def _shift(self, step: int) -> None:
        target = self.month + timedelta(days=31 if step > 0 else -1)
        self.show_month(target)

    def _clicked(self, day: date) -> None:
        self.pick.click(day)
        self.redraw()
        self.on_change()

    def redraw(self) -> None:
        for w in self._cells:
            w.destroy()
        self._cells.clear()
        self.buttons.clear()
        self.title.configure(text=T("{y} 年 {m}", y=self.month.year, m=T(MONTHS[self.month.month - 1])))
        weeks = calendar.Calendar(firstweekday=6).monthdayscalendar(self.month.year, self.month.month)
        for row, week in enumerate(weeks, start=2):
            for col, num in enumerate(week):
                if not num:
                    continue
                day = self.month.replace(day=num)
                chosen = day in (self.pick.start, self.pick.end)
                inside = self.pick.contains(day)
                has_log = day in self.logged
                bg = theme.ACCENT if chosen else theme.SECTION_BG if inside else theme.BG
                fg = theme.ON_ACCENT if chosen else theme.SECTION_FG if inside else theme.MUTED
                if has_log and not chosen:
                    fg = theme.SECTION_FG if inside else theme.TEXT
                b = tk.Button(
                    self,
                    text=str(num),
                    width=3,
                    relief="flat",
                    borderwidth=0,
                    font=self._bold if has_log else self._plain,
                    background=bg,
                    foreground=fg,
                    activebackground=theme.BORDER,
                    command=lambda d=day: self._clicked(d),
                )
                b.grid(row=row, column=col, padx=1, pady=1, sticky="nsew")
                self.buttons[day] = b
                self._cells.append(b)
