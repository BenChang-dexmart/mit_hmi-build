@echo off
rem Dexmart HMI on Windows (gs_usb USB-CAN adapter through python-can).
rem First time: py -m pip install --require-hashes -r requirements-windows.txt  (CPython 3.11, 3.12 or 3.13)
rem The adapter needs the WinUSB driver (Zadig) and libusb-1.0.dll next to python.exe or on PATH.
rem Extra arguments pass through, e.g. hmi_windows.bat --channel 1 --node 6
cd /d "%~dp0.."
set PYTHONPATH=src
py -m dexmart_hmi --backend gs_usb %*
if errorlevel 1 pause
