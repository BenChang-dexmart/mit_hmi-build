"""Read-only SocketCAN status, independent of SDO replies and of the control worker."""

import threading

from . import detect, log, theme
from .i18n import T
from .worker import FINE, READY


class _Probe(threading.Thread):
    """The ip timeout never holds the control queue. Only Tk reads the finished result."""

    def __init__(self, channel: str):
        super().__init__(name="hmi-can-status", daemon=True)
        self.channel = channel
        self.state = ""

    def run(self):
        self.state = detect.can_state(self.channel)


class CanHealth:
    def __init__(self, app):
        self.app = app
        self.last_status = READY
        self._controller = None
        self._probe: _Probe | None = None
        self.channel = ""
        self.state = ""
        self.stale = False

    def reset(self):
        self._controller = self._probe = None
        self.channel = self.state = ""
        self.stale = False
        self.render()

    @property
    def visible(self) -> bool:
        return bool(self.channel) and (self.state != "ERROR-ACTIVE" or self.stale)

    def advice(self):
        return T("請檢查 CAN 介面") if self.state or self.stale else ""

    def render(self):
        text = ""
        if self.visible:
            name = self.state or T("狀態查詢中")
            if self.stale:
                name = T("{s}（未更新）", s=self.state) if self.state else T("介面狀態不明")
            text = f"{self.channel} {name}"
        self.app.can_label.configure(text=text, fg=self.colour)

    @property
    def colour(self):
        return theme.DANGER if self.state in ("BUS-OFF", "STOPPED") else theme.WARN

    def check(self):
        app = self.app
        if app.controller is None or app._quitting:
            return
        settings = getattr(app, "connected_with", {})
        if settings.get("backend") != "socketcan":
            return
        channel = str(settings["channel"])
        if app.controller is not self._controller or channel != self.channel:
            self.reset()
            self._controller, self.channel = app.controller, channel
            self.render()
        if self._probe is not None:
            return

        self._probe = probe = _Probe(channel)
        try:
            probe.start()
        except RuntimeError:
            self._collect(probe)
        else:
            app.after(50, self._collect, probe)

    def _collect(self, probe: _Probe):
        app = self.app
        if self._probe is not probe or app._quitting:
            return
        if app.controller is not self._controller or str(app.connected_with["channel"]) != probe.channel:
            self.reset()
            return
        if probe.is_alive():
            app.after(50, self._collect, probe)
            return
        self._probe = None
        previous = self.state, self.stale
        self.state, self.stale = probe.state or self.state, not probe.state
        if previous != (self.state, self.stale):
            log.info("CAN interface", channel=probe.channel, state=self.state, stale=self.stale)
            self.render()
            if self.last_status == FINE:
                app._set_status(FINE, None)
