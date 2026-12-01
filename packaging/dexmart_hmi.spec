# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the Dexmart HMI, shared by scripts/build_windows_exe.bat (one exe per CPython, named
# through HMI_EXE_NAME) and scripts/build_linux_smoke.sh (packaging check only). Run from the repo root:
#   pyinstaller --noconfirm --clean packaging/dexmart_hmi.spec
import importlib.util
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

SRC = os.path.join(SPECPATH, "..", "src")
sys.path.insert(0, SRC)  # collect_data_files imports dexmart from the source tree

hiddenimports = []
binaries = []
if importlib.util.find_spec("can"):  # python-can with the gs_usb backend (Windows runtime)
    hiddenimports += ["can.interfaces.gs_usb", *collect_submodules("can.interfaces.gs_usb")]
if importlib.util.find_spec("serial"):  # pyserial: UART (Modbus RTU) link
    hiddenimports += ["serial", "serial.tools.list_ports"]
if importlib.util.find_spec("gs_usb"):
    hiddenimports.append("gs_usb")
if importlib.util.find_spec("usb"):
    hiddenimports.append("usb.backend.libusb1")
if importlib.util.find_spec("libusb"):
    binaries += collect_dynamic_libs("libusb")  # keeps the libusb package layout
    # pyusb finds libusb-1.0.dll through ctypes.util.find_library (PATH / exe dir), not inside the libusb
    # package: put the Windows x86_64 DLL at the bundle root too (Windows test 2026-10-07: "No backend
    # available" without it). hmi_entry.py adds the bundle dir to PATH.
    for root in importlib.util.find_spec("libusb").submodule_search_locations:
        dll = os.path.join(root, "_platform", "windows", "x86_64", "libusb-1.0.dll")
        if os.path.exists(dll):
            binaries.append((dll, "."))

# exact lists: a glob such as "data/driverlist/*" would also ship untracked notes left in those folders
DEXMART_DATA = ["data/models.json", "data/params.json", "data/driverlist/*.mdi2", "data/driverlist/*.ddi2"]
DEXMART_DATA += ["data/eds/*.eds"]
DEXMART_DATA += ["data/driverlist-trusted.txt"]
HMI_DATA = ["assets/logo-28.png", "assets/logo-56.png", "assets/icon-32.png", "assets/icon-256.png"]

a = Analysis(
    [os.path.join(SPECPATH, "hmi_entry.py")],
    pathex=[SRC],
    binaries=binaries,
    datas=collect_data_files("dexmart", includes=DEXMART_DATA) + collect_data_files("dexmart_hmi", includes=HMI_DATA),
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

ONEDIR = bool(os.environ.get("HMI_ONEDIR"))  # scripts/build_linux_smoke.sh inspects the bundled files
exe = EXE(
    pyz,
    a.scripts,
    *([] if ONEDIR else [a.binaries, a.datas]),
    [],
    exclude_binaries=ONEDIR,
    name=os.environ.get("HMI_EXE_NAME", "DexmartHMI"),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(SPECPATH, "windows", "DexmartHMI.ico"),
)
if ONEDIR:
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="DexmartHMI")
