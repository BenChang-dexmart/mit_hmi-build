"""PyInstaller entry point: dexmart_hmi/__main__.py uses relative imports, which a frozen top-level script
cannot do, so the exe starts here."""

import os
import sys

if getattr(sys, "frozen", False):  # pyusb locates libusb-1.0.dll via PATH: the bundle dir holds it
    bundle = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    os.environ["PATH"] = bundle + os.pathsep + os.environ.get("PATH", "")
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(bundle)

from dexmart_hmi.__main__ import main  # noqa: E402

sys.exit(main())
