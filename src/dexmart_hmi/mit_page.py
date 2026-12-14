import tkinter as tk
from tkinter import messagebox, ttk

from dexmart.errors import (
    SafetyError,
)

from . import log, theme
from .fields import mit_range, snap_value, tau_refusal
from .i18n import T
from .page_base import ToolPage
from .worker import JobCancelled, MitStreamer, brief, describe


# --------------------------------------------------------------------------- MIT control
class MitPage(ToolPage):
    # key, label, lo, hi, init, decimals, step. Decimals follow the MIT v7 packet resolution
    # (range / (2^bits - 1) at the default ranges: pos 3.8e-4, vel 0.032, kp 0.12, kd 1.2e-3, tau 8.8e-3);
    # more digits carry no information. Steps: user decision 2026-11-09.
    FIELDS = [
        ("pos", "位置 rad", -12.0, 12.0, 0.0, 4, 0.001),
        ("vel", "速度 rad/s", -1.75, 1.75, 0.0, 2, 0.1),
        ("kp", "Kp", 0.0, 100.0, 0.0, 1, 1.0),
        ("kd", "Kd", 0.0, 5.0, 0.0, 3, 0.01),
        ("tau", "前饋力矩 Nm", -5.0, 5.0, 0.0, 3, 0.01),
    ]

    def __init__(self, master, app):
        super().__init__(master, app)
        top = ttk.Frame(self)
        top.pack(fill="x")
        tk.Button(  # same e-stop as the main toolbar: the MIT window often covers it
            top,
            text="■ " + T("緊急停止 (Esc)"),
            command=app.emergency_stop,
            fg=theme.ON_ACCENT,
            bg=theme.STOP_BG,
            activebackground=theme.STOP_BG,
            activeforeground=theme.ON_ACCENT,
            font=("TkHeadingFont", 12),
            padx=12,
            pady=4,
        ).pack(side="right")
        ttk.Button(top, text="Enable (FC)", style="Accent.TButton", command=self.enable).pack(side="left")
        ttk.Button(top, text="Disable (FD)", command=self.disable).pack(side="left", padx=6)
        ttk.Button(top, text=T("目前位置當目標"), command=self.hold_here).pack(side="left")
        ttk.Button(top, text="Set Zero…", command=self.set_zero).pack(side="left", padx=6)
        # Reserve a separate row so changing status text cannot displace the controls.
        right = ttk.Frame(self)
        right.pack(fill="x", pady=(8, 0))
        ttk.Button(right, text=T("重新檢查"), command=self.recheck).pack(side="left", padx=(0, 12))
        self.stream_btn = ttk.Button(right, text=T("開始連續送出"), command=self.toggle_stream)
        self.stream_btn.pack(side="left")
        ttk.Label(right, text="Hz").pack(side="left", padx=(8, 2))
        self.rate = tk.IntVar(value=200)
        ttk.Spinbox(right, from_=20, to=500, increment=10, textvariable=self.rate, width=5).pack(side="left")
        self.once_btn = ttk.Button(right, text=T("送一幀"), command=self.send_once)
        self.once_btn.pack(side="left", padx=(8, 0))

        ready = ttk.Frame(self)
        ready.pack(fill="x", pady=(4, 0))
        self.ready_dot = tk.Label(ready, text="●", bg=theme.BG, font=("TkDefaultFont", 12))
        self.ready_dot.pack(side="left", anchor="n")
        self.ready_text = ttk.Label(ready, text="", width=1, wraplength=880)
        self.ready_text.pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.ready_text.bind("<Configure>", lambda e: self.ready_text.configure(wraplength=max(1, e.width)))

        grid = ttk.LabelFrame(self, text=T("目標（改動立即套用到連續送出）"), padding=10)
        grid.pack(fill="x", pady=10)
        self.vars = {}
        for r, (key, label, lo, hi, init, digits, step) in enumerate(self.FIELDS):
            var = tk.DoubleVar(value=init)
            self.vars[key] = var
            ttk.Label(grid, text=T(label), width=14).grid(row=r, column=0, sticky="w", pady=3)
            ttk.Label(grid, text=f"{lo:g}", style="Muted.TLabel").grid(row=r, column=1, sticky="e")
            ttk.Scale(  # no keyboard focus: Tab would land on it and End jumps to the range end
                grid,
                from_=lo,
                to=hi,
                variable=var,
                command=self._slid(var, step, digits, lo, hi),
                takefocus=False,
            ).grid(row=r, column=2, sticky="ew", padx=6)
            ttk.Label(grid, text=f"{hi:g}", style="Muted.TLabel").grid(row=r, column=3, sticky="w")
            spin = ttk.Spinbox(
                grid,
                from_=lo,
                to=hi,
                increment=step,
                format=f"%.{digits}f",
                textvariable=var,
                width=9,
                command=self._push,
            )
            spin.grid(row=r, column=4, padx=(10, 0))
            spin.bind("<Return>", lambda _e: self._push())
        grid.columnconfigure(2, weight=1)
        self.range_note = ttk.Label(grid, text="", foreground=theme.DANGER)
        self.range_note.grid(row=len(self.FIELDS), column=0, columnspan=5, sticky="w", pady=(6, 0))

        fb = ttk.LabelFrame(self, text=T("回饋"), padding=10)
        fb.pack(fill="x")
        self.fb_text = tk.StringVar(value="—")
        ttk.Label(fb, textvariable=self.fb_text, font=(app.fonts["mono"], 11)).pack(anchor="w")
        note = T(
            "位置是輸出軸角度（rad）。到達位置範圍的邊界時驅動器會鎖住（error 6），只能用 Reset Drive 解除。\n停止連續送出後 0.1 秒，程式會自動送出 Disable（FD）。"
        )
        ttk.Label(self, text=note, wraplength=theme.em(68), foreground=theme.WARN).pack(
            anchor="w", pady=(10, 0)
        )
        self.streamer: MitStreamer | None = None
        self._enabling = False
        self.visible = False  # set by MitWindow; the check runs only while shown
        self._enabled_gen = None  # app.stop_gen at the last successful Enable; any stop makes it stale
        self._enabled_motor = None
        self._check: tuple[str, str] | None = None  # ("ok" | "fail" | "busy", text) for self.motor
        self.after(100, self._update_feedback)

    def on_disconnected(self):
        self.stop_stream()
        super().on_disconnected()

    _held_pos = None  # the position Enable or 目前位置當目標 put in the field: holding there is not a move

    def _target(self):
        """The five targets. A typed value outside the range shown beside its slider is refused (ValueError),
        never clipped: the spinbox does not limit typed text, and the protocol range is far wider (velocity
        65 rad/s, Kp 500; mit_range gives that one at access level 3). The measured position is accepted as it
        is, outside the slider range too."""
        out, m = [], self.app.motor
        for key, label, lo, hi, *_ in self.FIELDS:
            try:
                value = float(self.vars[key].get())
            except (tk.TclError, ValueError, OverflowError):
                raise ValueError(T("{name} 不是數字，未送出", name=T(label))) from None
            lo, hi = mit_range(key, lo, hi, getattr(m, "limits", None), self.app.unrestricted)
            if not lo <= value <= hi and (key, value) != ("pos", self._held_pos):
                raise ValueError(
                    T(
                        "{name} = {v} 超出 {lo} ~ {hi}，未送出",
                        name=T(label),
                        v=f"{value:g}",
                        lo=f"{lo:g}",
                        hi=f"{hi:g}",
                    )
                )
            out.append(value)
        if m is not None and (refusal := tau_refusal(out[-1], m.limits)):
            raise ValueError(refusal)
        return tuple(out)

    def _checked_target(self):
        """_target(), or None with the reason shown in the window (no box: one would hide the stop button)."""
        try:
            target = self._target()
        except ValueError as exc:
            self.range_note.configure(text=str(exc))
            return None
        self.range_note.configure(text="")
        return target

    def _slid(self, var, step, digits, lo, hi):
        """Scale callback: snap the dragged value to the step so the field shows no long float."""

        def snap(value):
            var.set(snap_value(float(value), step, digits, lo, hi))
            self._push()

        return snap

    def _push(self):
        target = self._checked_target()  # a refused value keeps the last target on the stream
        if self.streamer is not None and target is not None:
            self.streamer.set_target(*target)

    def on_connected(self, motor):
        super().on_connected(motor)
        self._check = None

    def recheck(self):
        if self._check is None or self._check[0] != "busy":
            self._check = None
        self._auto_check()

    def _auto_check(self):
        """Motor.prepare() (reads only: MIT id, control gate, RAM 01-11 = 6, P/V/T ranges) once per motor while
        the window is shown and nothing runs. Its result is the ready line; a failure is not retried by itself."""
        m = self.motor
        if m is None or not self.visible or self.active() or self._check is not None:
            return
        if self.app.mit_group.page.holds(m):  # prepare() holds _op_lock and would block the group's send_mit
            return
        self._check = ("busy", "")

        def done(result):
            if self.motor is not m or isinstance(result, JobCancelled):
                self._check = None
                return
            if isinstance(result, BaseException):
                self._check = ("fail", brief(result))
            else:
                self._check = ("ok", "")

        self.app.worker.submit(m.prepare, done, done)

    def can_send(self) -> bool:
        """MIT frames go out only after an Enable from this window that no stop, FD or watchdog has ended."""
        m = self.motor
        return (
            m is not None
            and self._enabled_motor is m
            and self._enabled_gen == self.app.stop_gen
            and not m.watchdog_tripped
            and not self.app.mit_group.page.holds(m)
        )

    def _ready_state(self) -> tuple[str, str]:
        """(colour, text) for the ready line."""
        m = self.motor
        if m is None:
            return theme.MUTED, T("未連線")
        if self.streamer is not None and self.streamer.running:
            return theme.OK, T("運轉中：連續送出 MIT")
        if self._enabling:
            return theme.WARN, T("Enable 中…")
        if self.can_send():
            return theme.WARN, T("已 Enable，未連續送出")
        if m.watchdog_tripped:
            return theme.DANGER, T("看門狗已送 FD：要再 Enable 才能送出")
        kind, text = self._check or ("busy", "")
        if kind == "fail":
            return theme.DANGER, T("未就緒：{e}", e=text)
        if kind == "busy":
            return theme.MUTED, T("檢查中…")
        if m.limits is None:
            return theme.MUTED, T("參數已變更，按「重新檢查」或直接 Enable")
        lim = m.limits
        return theme.OK, T(
            "就緒：按 Enable 開始。編碼範圍：位置 ±{p} rad、速度 ±{v} rad/s、力矩 ±{t} Nm",
            p=lim.p_max,
            v=lim.v_max,
            t=lim.t_max,
        )

    def active(self) -> bool:
        return self._enabling or (self.streamer is not None and self.streamer.running)

    def enable(self):
        """FC, then streaming starts at once on the worker thread (the 0.1 s watchdog would otherwise send FD
        before a click could start it). The first target is the current position with the gains shown.
        The streamer is registered here, on the Tk thread, so stop/e-stop always reach it; an e-stop while
        this job waits or runs (app.stop_gen changes) cancels it."""
        m = self.app.require_motor()
        if m is None or self.active() or self._checked_target() is None:
            return
        if self.app.mit_group.page.holds(m):
            self.app.warn("Enable", T("Node {n} 由 {w} 控制中，請先停止。", n=m.node, w=T("MIT 多軸控制")))
            return
        if self.app.refuse_beside_minimaster("Enable"):
            return
        if self.app.stopping():
            self.app.warn("Enable", T("已按停止，未送出"))
            return
        refusal = self.app.mit_group.page.bus_refusal(self._rate())
        if refusal:
            self.app.warn("Enable", refusal)
            return
        gen = self.app.stop_gen
        if not self.app.confirm(
            "Enable",
            T(
                "馬達會激磁並出力，請確認軸周圍淨空。\n\n送出 FC（進入 motor mode）並開始連續送出 MIT？\n目標位置會先設成目前位置；Kp {kp}、Kd {kd}、前饋力矩 {tau} Nm。",
                kp=self.vars["kp"].get(),
                kd=self.vars["kd"].get(),
                tau=self.vars["tau"].get(),
            ),
            m,
        ):
            return
        if self.app.stop_gen != gen:  # Esc while the box was open: a stop outranks the yes
            log.info("mit enable cancelled by a stop during the confirm", node=m.node)
            self.app.stop_written_net_io([m])
            return
        if self.app.stopping():
            self.app.warn("Enable", T("已按停止，未送出"))
            return
        if self.app.refuse_beside_minimaster("Enable"):
            return
        target = self._checked_target()  # the range may have been read again while the box was open
        if target is None:
            self.app.warn("Enable", self.range_note.cget("text"))
            return
        self.stop_stream()
        _pos, _vel, kp, kd, tau = target
        streamer = self.streamer = MitStreamer(m, self._rate())
        self._enabling = True

        def cancelled():
            return self.app.stop_gen != gen or streamer is not self.streamer

        pended: list = []

        def pend():
            pended.append(m)
            self.app.pend_net_io_stops([m])

        def go():
            if cancelled():
                pend()
                return None
            if refusal := tau_refusal(tau, m.prepare()):
                raise SafetyError(refusal)
            seq = m.state.seq if m.state else 0
            if cancelled():
                pend()
                return None
            m.enable(stop=cancelled)
            log.info("mit enable", node=m.node, kp=kp, kd=kd, tau=tau)
            pos = m.wait_state(0.3, after_seq=seq).pos
            streamer.set_target(pos, 0.0, kp, kd, tau)
            if not cancelled():
                streamer.start()
            if cancelled():  # a stop landed during the FC: undo
                streamer.stop()
                pend()
                m.disable()
                return None
            return pos

        def stop_net_io():
            try:
                self.app.stop_written_net_io([m])
            finally:
                self.app.end_net_io_stops([m])

        def done(pos):
            self._enabling = False
            if isinstance(pos, JobCancelled):
                return  # dropped by the e-stop, which already sent FD and stopped the streamer
            if isinstance(pos, BaseException):
                if not pended:
                    pend()
                try:
                    self._stop_stream_for_fd(streamer)
                    self._send_fd(m)
                finally:
                    stop_net_io()
                log.error(
                    "mit enable failed", node=m.node, error=brief(pos)
                )  # bench 2026-11-16: left no trace
                self.after(0, lambda: self.app.error("Enable", describe(pos), parent=self))
                return
            if pos is None:
                stop_net_io()
                return
            self._enabled_gen, self._enabled_motor = gen, m
            self._check = ("ok", "")
            self._held_pos = round(pos, 4)
            self.vars["pos"].set(self._held_pos)
            self.vars["vel"].set(0.0)
            self.stream_btn.configure(text=T("停止連續送出"))

        self.app.worker.submit(go, done, done)

    def disable(self):
        self._enabled_gen = None
        self.app.count_stop(self.motor)
        self._stop_stream_for_fd()
        if self.app.mit_group.page.holds(self.motor):  # never one axis of a group: FD to all of them
            self.app.mit_group.page.disable()
            return
        m = self.motor
        if m is None:
            return
        if self._send_fd(m):
            log.info("mit disable", node=m.node)
        self.app.stop_written_net_io([m])

    def _stop_stream_for_fd(self, streamer=None) -> None:
        """Stop streamer (default: the window's stream) before an FD; a failure is logged, never skips the FD."""
        try:
            if streamer is None:
                self.stop_stream()
            else:
                streamer.stop()
        except Exception as exc:
            log.error("mit: stream stop failed", detail=f"{type(exc).__name__}: {exc}")

    def _send_fd(self, m) -> bool:
        """FD to m. A failed send is the one thing the operator must be told at once, in plain words."""
        live = self.app.controller.motors if self.app.controller is not None else {}
        if live.get(m.node) is not m:
            return False
        try:
            m.disable()
            return True
        except Exception as exc:
            log.error("mit disable: FD not sent", node=m.node, detail=f"{type(exc).__name__}: {exc}")
            text = T("停止命令沒有送出，請立即切斷馬達電源！\n（FD 送出失敗：{e}）", e=exc)
            self.after(0, lambda: messagebox.showerror("MIT", text, parent=self))
            return False

    def hold_here(self):
        if self.motor is not None and self.motor.state is not None:
            self._held_pos = round(self.motor.state.pos, 4)
            self.vars["pos"].set(self._held_pos)
            self.vars["vel"].set(0.0)
            self._push()

    def set_zero(self):
        m = self.app.require_motor()
        if m is None:
            return
        if self.active() or self.can_send() or self.app.mit_group.page.holds(m):  # a position step
            self.app.warn("Set Zero", T("請先按 Disable，再設定零點。"), parent=self)
            return
        gen = m.stop_count
        if self.app.confirm(
            "Set Zero",
            T("把目前位置設為零點？\n零點會永久保留（Reset Drive 後仍在），原零點無法復原。\n請先 Disable。"),
            m,
        ):
            self.app.run(lambda: m.set_zero(confirm=True, stop=lambda: m.stop_count != gen), None, "Set Zero")

    def _rate(self) -> int:
        """The Hz spinbox clamped to MitStreamer.RATE_RANGE (typed text is not limited by the spinbox)."""
        try:
            rate = int(self.rate.get())
        except (tk.TclError, ValueError, OverflowError):
            rate = 200
        rate = int(min(MitStreamer.RATE_RANGE[1], max(MitStreamer.RATE_RANGE[0], rate)))
        self.rate.set(rate)
        return rate

    def send_once(self):
        m = self.app.require_motor()
        if m and not self.can_send():
            messagebox.showwarning("MIT", T("請先按 Enable"))
            return
        if self.app.refuse_beside_minimaster("MIT", box=False):
            return
        target = self._checked_target() if m else None
        if target is None:
            return
        gen = self.app.stop_gen

        def send():
            if self.app.stop_gen != gen:  # Disable sends its FD at once, ahead of this queued frame
                raise JobCancelled()
            m.send_mit(*target, stop=lambda: self.app.stop_gen != gen)

        self.app.run(send, None, T("送出 MIT"))

    def toggle_stream(self):
        if self.streamer is not None and self.streamer.running:
            self.stop_stream()
            return
        m = self.app.require_motor()
        if m is None or self._enabling:
            return
        self.stop_stream()
        if not self.can_send() or m.limits is None:
            messagebox.showwarning("MIT", T("請先按 Enable"))
            return
        if self.app.refuse_beside_minimaster("MIT", box=False):
            return
        target = self._checked_target()
        if target is None:
            return
        refusal = self.app.mit_group.page.bus_refusal(self._rate())
        if refusal:
            self.app.warn("MIT", refusal)
            return
        self.streamer = MitStreamer(m, self._rate())
        self.streamer.set_target(*target)
        self.streamer.start()
        self.stream_btn.configure(text=T("停止連續送出"))

    def stop_stream(self):
        if self.streamer is not None:
            self.streamer.stop()
        self.stream_btn.configure(text=T("開始連續送出"))

    def _update_feedback(self):
        self._auto_check()
        colour, text = self._ready_state()
        self.ready_dot.configure(fg=colour)
        self.ready_text.configure(text=text)
        running = self.streamer is not None and self.streamer.running
        self.once_btn.state(["!disabled"] if self.can_send() and not running else ["disabled"])
        self.stream_btn.state(["!disabled"] if running or self.can_send() else ["disabled"])
        m = self.motor
        if m is not None and m.state is not None:
            s = m.state
            line = (
                f"pos {s.pos:+8.4f} rad   vel {s.vel:+6.2f} rad/s   tau {s.tau:+7.3f} Nm\n"
                f"error {s.error_code:#x} {s.error_name}   MOS {s.mos_temp_raw}   motor {s.motor_temp_raw}   "
                f"age {s.age * 1000:5.0f} ms"
            )
            if self.streamer is not None:
                line += f"   sent {self.streamer.sent}"
                if self.streamer.error is not None:
                    line += "\n" + T("停止：{e}", e=self.streamer.error)
                    self.stream_btn.configure(text=T("開始連續送出"))
            if m.watchdog_tripped:
                line += "   " + T("看門狗已送 FD")
            self.fb_text.set(line)
        self.after(100, self._update_feedback)
