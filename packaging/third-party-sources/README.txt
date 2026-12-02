第三方元件原始碼（LGPL）

Windows 版程式（Setup.exe 安裝的 DexmartHMI.exe 與 _internal\；1.9.0 以前另有免安裝的 DexmartHMI-<版本>-Windows.exe）內含下面兩個以 LGPL 授權的元件。
依其授權條款，這裡附上與程式內版本相同的原始碼，皆為原作者發布的原始檔案，未經修改。
授權全文與其他元件的授權聲明見上一層的 THIRD-PARTY-NOTICES.txt。Linux 版不含這兩個元件。

1. python-can 4.6.1
   授權：LGPL-3.0-only
   檔案：python_can-4.6.1.tar.gz
   來源：https://pypi.org/project/python-can/4.6.1/
   SHA256：290fea135d04b8504ebff33889cc6d301e2181a54099116609f940825ffe5005
   用途：CAN 通訊介面，經 gs_usb 轉接器收發。

2. libusb 1.0.30
   授權：LGPL-2.1-or-later
   檔案：libusb-1.0.30.tar.bz2
   來源：https://github.com/libusb/libusb/releases/tag/v1.0.30
   SHA256：fea36f34f9156400209595e300840767ab1a385ede1dc7ee893015aea9c6dbaf
   用途：USB 收發（libusb-1.0.dll）。程式內的 libusb-1.0.dll 取自 libusb 1.0.30 的 PyPI 套件，
         該套件另附的 Linux、macOS 版函式庫也在程式內，Windows 上不使用。

------------------------------------------------------------------------------
Third-party source code (LGPL)

The Windows program (DexmartHMI.exe and _internal\ installed by Setup.exe; up to 1.9.0 also the
stand-alone DexmartHMI-<version>-Windows.exe) contains the two LGPL components below. As their licenses require, the unmodified source
archives of the same versions, as published by their authors, are provided here. License
texts and the notices of all other components: THIRD-PARTY-NOTICES.txt one folder up.
The Linux program does not contain these components.

1. python-can 4.6.1, LGPL-3.0-only, python_can-4.6.1.tar.gz
   https://pypi.org/project/python-can/4.6.1/
   SHA256 290fea135d04b8504ebff33889cc6d301e2181a54099116609f940825ffe5005

2. libusb 1.0.30, LGPL-2.1-or-later, libusb-1.0.30.tar.bz2
   https://github.com/libusb/libusb/releases/tag/v1.0.30
   SHA256 fea36f34f9156400209595e300840767ab1a385ede1dc7ee893015aea9c6dbaf
   The bundled libusb-1.0.dll comes from the libusb 1.0.30 PyPI package; the Linux and macOS
   libraries of that package are in the program too and are not used on Windows.
