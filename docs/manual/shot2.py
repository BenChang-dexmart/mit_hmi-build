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
from dexmart_hmi import detect

# the connect shot shows a plugged-in adapter whether or not one is on this machine: a fake /sys/class/net
fake_net = os.path.join(tmp, "net", "can0")
os.makedirs(fake_net)
for name, text in (("type", detect.ARPHRD_CAN), ("operstate", "up")):
    with open(os.path.join(fake_net, name), "w") as f:
        f.write(text)
_channels = detect.channels
detect.channels = lambda backend, **kw: _channels(backend, sys_net=os.path.dirname(fake_net), **kw)

from tkinter import messagebox
for f in ("showinfo","showwarning","showerror"): setattr(messagebox,f,lambda *a,**k: print("box",a))
for f in ("askyesno","askokcancel"): setattr(messagebox,f,lambda *a,**k: True)
set_lang("zh_TW")
settings = {"backend": "mock", "channel": "can0", "bitrate": 1000000, "nodes": "6-7", "current": None,
            "model": "Auto", "sdo_timeout": 0.5, "lang": "zh_TW"}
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
pump(1)
st=dict(app.settings, backend="socketcan", channel="can0")
d = ConnectDialog(app, st); d.geometry("+80+80"); grab(d, "connect", 2); d.destroy()
app.connect(); pump(3)
from dexmart_hmi.pages import ChartWindow
import math
cw = ChartWindow(app.pages["monitor"], "Data05", "Data05  M1: 當前轉速")
for i in range(200): cw.add(60*math.sin(i/15))
grab(cw, "chart", 1.5)
app._quit(); print("ok")
