"""Offer SocketCAN recovery before opening the controller, only with operator consent."""

import re
import subprocess
from tkinter import messagebox

from . import detect, log
from .i18n import T
from .worker import JobCancelled


def _passive(channel):
    if not re.fullmatch(r"can[0-9]+", channel):
        return False
    try:
        details = subprocess.run(
            ["/usr/sbin/ip", "-details", "link", "show", "dev", channel],
            capture_output=True,
            text=True,
            timeout=1,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "link/can " in details and "LISTEN-ONLY" not in details and "state ERROR-PASSIVE" in details


def offer(settings):
    if settings["backend"] != "socketcan":
        return ""
    channel = detect.normalize_channel("socketcan", str(settings["channel"]))
    if not _passive(channel):
        return ""
    answer = messagebox.askyesnocancel(
        T("修復 CAN 介面"),
        T(
            "{c} 仍是 ERROR-PASSIVE。要重新啟動介面嗎？這會中斷所有使用此介面的程式。請先確認所有軸已停止、無負載且沒有其他程式使用。選「否」可直接連線。",
            c=channel,
        ),
        default="cancel",
    )
    return None if answer is None else channel if answer else ""


def recover(channel):
    if channel is None:
        raise JobCancelled("connect cancelled")
    if not channel or not _passive(channel):
        return
    commands = f"link set dev {channel} down\nlink set dev {channel} up\n"
    result = subprocess.run(
        ["/usr/bin/pkexec", "/usr/sbin/ip", "-batch", "-"],
        input=commands,
        capture_output=True,
        text=True,
        timeout=90,
    )
    state = detect.can_state(channel)
    log.info("CAN recovery", channel=channel, state=state, result=result.returncode)
    if result.returncode or state != "ERROR-ACTIVE":
        raise OSError(f"{channel} {state}: {result.stderr.strip()}")
