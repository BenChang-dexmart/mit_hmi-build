"""PyInstaller entry point: dexmart_hmi/__main__.py uses relative imports, which a frozen top-level script
cannot do, so the exe starts here."""

import os
import sys

if getattr(sys, "frozen", False):  # pyusb locates libusb-1.0.dll via PATH: the bundle dir holds it
    bundle = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    os.environ["PATH"] = bundle + os.pathsep + os.environ.get("PATH", "")
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(bundle)

# Tk asks the input method (ibus) on every widget: 20+ s start-up on the bench PC. Numbers need none;
# HMI_IME=1 keeps the desktop setting. (The old Linux .sh launcher did this before 1.1.0.)
if sys.platform.startswith("linux") and os.environ.get("HMI_IME") != "1":
    os.environ["XMODIFIERS"] = "@im=none"

from dexmart_hmi.__main__ import main  # noqa: E402

sys.exit(main())
