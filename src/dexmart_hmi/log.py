"""HMI log file: one file per day next to settings.json, the SDK loggers included, kept for 14 days.

`setup()` never raises: an unwritable directory (read-only home, a file in the path) returns None and the HMI runs
without a log file. `install_crash_handlers()` sends uncaught exceptions on the Tk thread, worker threads and
the main thread to the log and to one dialog, instead of a silent death in the console-less exe."""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
import traceback
from pathlib import Path

KEEP_DAYS = 14
_LOGGERS = ("dexmart", "dexmart_hmi")
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

log = logging.getLogger("dexmart_hmi")
_handler: logging.FileHandler | None = None
path: Path | None = None  # the current log file, None when logging to a file failed
session_start: float | None = None  # time.time() set at successful connect, None before


def log_dir() -> Path:
    base = os.environ.get("APPDATA") if sys.platform == "win32" else os.environ.get("XDG_CONFIG_HOME")
    return Path(base or Path.home() / ".config") / "dexmart_hmi" / "logs"


def setup(directory: Path | None = None) -> Path | None:
    """Attach today's file in `directory` (default `log_dir()`) to the SDK and HMI loggers; None detaches."""
    global _handler, path
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        if _handler is not None:
            logger.removeHandler(_handler)
        logger.setLevel(logging.INFO)
    if _handler is not None:
        _handler.close()
    _handler = path = None
    if directory is None:
        return None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _prune(directory)
        file = directory / time.strftime("hmi-%Y%m%d.log")
        handler = logging.FileHandler(file, encoding="utf-8")
    except OSError:
        return None
    handler.setFormatter(logging.Formatter(_FORMAT))
    for name in _LOGGERS:
        logging.getLogger(name).addHandler(handler)
    _handler, path = handler, file
    return file


def _prune(directory: Path) -> None:
    limit = time.strftime("hmi-%Y%m%d.log", time.localtime(time.time() - KEEP_DAYS * 86400))
    for old in directory.glob("hmi-*.log"):
        try:
            if old.name < limit:  # the date in the name, not mtime: a copied file keeps its day
                old.unlink()
        except OSError:
            pass


def info(msg: str, **fields) -> None:
    """`info("scan", channel="can0")` → `scan channel='can0'`."""
    log.info(_line(msg, fields))


def error(msg: str, **fields) -> None:
    log.error(_line(msg, fields))


def _line(msg: str, fields: dict) -> str:
    return " ".join([msg, *(f"{k}={v!r}" for k, v in fields.items())])


def install_crash_handlers(root, show) -> None:
    """Log the traceback of any uncaught exception, then `show(text)` once on the Tk thread.

    root: the Tk root (its report_callback_exception is replaced); show: a function given the dialog text."""

    def report(exc_type, exc, tb):
        log.error("uncaught exception\n%s", "".join(traceback.format_exception(exc_type, exc, tb)).rstrip())
        text = f"{exc_type.__name__}: {exc}" + (f"\n\n{path}" if path else "")
        try:
            if threading.current_thread() is threading.main_thread():
                show(text)
            else:
                root.after(0, lambda: show(text))
        except Exception:  # root already destroyed
            pass

    root.report_callback_exception = report
    sys.excepthook = report
    threading.excepthook = lambda args: report(args.exc_type, args.exc_value, args.exc_traceback)
