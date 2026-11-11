"""Mock HMI screenshots for the manual. Mock backend only: no CAN interface is opened."""
import ctypes, os, sys, tempfile, time, traceback, threading

out = sys.argv[1]
tmp = tempfile.mkdtemp()
for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "APPDATA"):
    os.environ[k] = tmp
os.environ["XMODIFIERS"] = "@im=none"
sys.path.insert(0, "src")
from PIL import Image
from dexmart_hmi.app import App, ConnectDialog, AdvancedDialog
from dexmart_hmi.i18n import set_lang

from tkinter import messagebox
for f in ("showinfo","showwarning","showerror"): setattr(messagebox,f,lambda *a,**k: print("box",a))
for f in ("askyesno","askokcancel"): setattr(messagebox,f,lambda *a,**k: True)
set_lang("zh_TW")
settings = {"backend": "mock", "channel": "can0", "bitrate": 1000000, "nodes": "6-7", "current": None,
            "model": "PJI106", "sdo_timeout": 0.5, "lang": "zh_TW"}
app = App(dict(settings))
app.report_callback_exception = lambda *a: (traceback.print_exception(*a), os._exit(5))
threading.excepthook = lambda a: (traceback.print_exception(a.exc_type, a.exc_value, a.exc_traceback), os._exit(6))
sys.excepthook = sys.__excepthook__

def pump(s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        app.update(); time.sleep(0.02)

class XImage(ctypes.Structure):
    _fields_ = [(n, ctypes.c_int) for n in ("width", "height", "xoffset", "format")] + [("data", ctypes.c_void_p)] + \
        [(n, ctypes.c_int) for n in ("byte_order", "bitmap_unit", "bitmap_bit_order", "bitmap_pad", "depth", "bytes_per_line", "bits_per_pixel")]
x11 = ctypes.cdll.LoadLibrary("libX11.so.6")
x11.XOpenDisplay.restype = ctypes.c_void_p
x11.XGetImage.restype = ctypes.c_void_p
x11.XGetImage.argtypes = [ctypes.c_void_p, ctypes.c_ulong] + [ctypes.c_int] * 2 + [ctypes.c_uint] * 2 + [ctypes.c_ulong, ctypes.c_int]

def grab(w, name, wait=0.8):
    w.lift(); pump(wait)
    dpy = x11.XOpenDisplay(os.environ["DISPLAY"].encode())
    width, height = w.winfo_width(), w.winfo_height()
    img = x11.XGetImage(dpy, w.winfo_id(), 0, 0, width, height, 0xFFFFFFFF, 2)
    xi = ctypes.cast(img, ctypes.POINTER(XImage)).contents
    raw = ctypes.string_at(xi.data, xi.bytes_per_line * height)
    Image.frombuffer("RGB", (width, height), raw, "raw", "BGRX", xi.bytes_per_line, 1).save(f"{out}/{name}.png")
    x11.XCloseDisplay(dpy)
    print("shot", name)

app.geometry("1200x720+40+40")
pump(2)
grab(app, "offline")
d = ConnectDialog(app, app.settings); d.geometry("+80+80"); grab(d, "connect"); d.destroy()
d = AdvancedDialog(app, app); grab(d, "advanced"); d.destroy()
app.connect(); pump(4)
grab(app, "params")
from dexmart_hmi.pages import CalcDialog, FileWindow, ChartWindow
d = CalcDialog(app, "03-05", {"eep": 1000, "ram": 1000}); grab(d, "calc"); d.destroy()
from dexmart.snapshot import load_pelb
cols = load_pelb("tests/data/106.PELB")
fw = FileWindow(app, "106.PELB", cols); grab(fw, "file", 2); fw.compare(); pump(3); grab(fw, "file-compare", 1)
for w in app.winfo_children():
    if w.winfo_class() == "Toplevel" and w is not fw and str(w).startswith(".!toplevel"): pass
fw.destroy()
nb = app.notebook
nb.select(1); pump(3); grab(app, "monitor")
mp = app.pages["monitor"]
key = next(iter(getattr(mp, "rows", {}) or {}), None)
print("monitor rows attr", [a for a in vars(mp) if "row" in a or "tree" in a])
nb.select(2); pump(3); grab(app, "diag")
nb.select(0); pump(1)
for key, win in (("mit", app.mit), ("cia402", app.cia402), ("netio", app.netio)):
    getattr(app, f"open_{key}")(); win.geometry("+60+60"); pump(2); grab(win, key)
    if hasattr(win, "_close"): win._close()
    else: win.withdraw()
app.open_overview(); pump(3); grab(app.overview, "overview")
from dexmart_hmi.copy_params import CopyDialog
d = CopyDialog(app); grab(d, "copy"); d.destroy()
app._quit()
print("ok")
