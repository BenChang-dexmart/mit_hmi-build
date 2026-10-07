@echo off
rem Build DexmartHMI-py311.exe, -py312.exe and -py313.exe, one per CPython the py launcher finds.
rem requirements-windows.txt / requirements-build-windows.txt pin the wheels (with hashes) for exactly
rem these three versions. Output: dist\DexmartHMI-pyNNN.exe plus their SHA256.
cd /d "%~dp0.."
set BUILT=
set FAILED=
for %%V in (3.11 3.12 3.13) do call :build %%V
if "%BUILT%"=="" (echo No exe built: no CPython 3.11/3.12/3.13 found by the py launcher, or every build failed & exit /b 1)
echo Built:%BUILT%
for %%V in (%BUILT%) do call :hash %%V
if not "%FAILED%"=="" (echo FAILED for:%FAILED% & exit /b 1)
echo Next: run dist\DexmartHMI-pyNNN.exe --backend mock, then with the gs_usb adapter (WinUSB via Zadig).
exit /b 0

:build
py -%1 --version >nul 2>&1 || (echo Python %1 not installed, skipped & exit /b 0)
set TAG=%1
set TAG=%TAG:.=%
if exist dist\DexmartHMI-py%TAG%.exe del dist\DexmartHMI-py%TAG%.exe
if not exist .build-venv-%TAG% py -%1 -m venv .build-venv-%TAG%
call .build-venv-%TAG%\Scripts\activate.bat
python -m pip install --require-hashes -r requirements-windows.txt -r requirements-build-windows.txt || (echo pip failed for %1 & set FAILED=%FAILED% %1& call deactivate & exit /b 0)
set HMI_EXE_NAME=DexmartHMI-py%TAG%
pyinstaller --noconfirm --clean packaging\dexmart_hmi.spec || (echo pyinstaller failed for %1 & set FAILED=%FAILED% %1& call deactivate & exit /b 0)
call deactivate
set BUILT=%BUILT% %1
exit /b 0

:hash
set TAG=%1
set TAG=%TAG:.=%
certutil -hashfile dist\DexmartHMI-py%TAG%.exe SHA256
exit /b 0
