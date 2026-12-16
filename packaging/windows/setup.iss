; Dexmart HMI Windows installer (Inno Setup 6). Built by .github/workflows/release.yml:
;   iscc /DAppVersion=1.2.0 /DCertThumb=<sha1> [/DCustomer] packaging\windows\setup.iss
; Two editions (user 2026-12-16): without /DCustomer the internal Dexmart_hmi_setup_internal.exe installs with no
; admin rights; with /DCustomer the customer Dexmart_hmi_setup.exe always asks for admin and installs for all users.
; Expects app\DexmartHMI\ (PyInstaller one-folder build), app\driverlist\, app\eds\, and packaging\windows\driver\ (inf, signed cat, cer).
#ifndef AppVersion
  #error AppVersion is required
#endif
#ifndef CertThumb
  #error CertThumb is required
#endif

[Setup]
AppId={{c2c5a986-8a5d-4dcb-afef-1a359fc6fdff}
AppName=Dexmart HMI
AppVersion={#AppVersion}
VersionInfoVersion={#AppVersion}
AppPublisher=Dexmart
DefaultDirName={autopf}\Dexmart HMI
DefaultGroupName=Dexmart HMI
DisableProgramGroupPage=yes
DisableDirPage=no
#ifdef Customer
PrivilegesRequired=admin
OutputBaseFilename=Dexmart_hmi_setup
#else
; company PCs often have no admin rights (user 2026-12-08): "only for me" needs none and installs under
; %LOCALAPPDATA%\Programs; "all users" (Program Files) asks for admin and is the only mode with the driver
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog commandline
; ask every time: both editions share the AppId, so a customer (all-users) install would otherwise skip the choice
UsePreviousPrivileges=no
OutputBaseFilename=Dexmart_hmi_setup_internal
#endif
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\release
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
; packaging/make_wizard_images.py; Setup picks the size nearest the screen's scaling
WizardImageFile=wizard\large-100.bmp,wizard\large-150.bmp,wizard\large-200.bmp
WizardSmallImageFile=wizard\small-100.bmp,wizard\small-150.bmp,wizard\small-200.bmp
; the welcome page shows the large image and the version, which the file name no longer carries
DisableWelcomePage=no
; 繁體中文／English chosen at start (user 2026-12-02)
ShowLanguageDialog=yes
UninstallDisplayIcon={app}\DexmartHMI.ico
SetupIconFile=DexmartHMI.ico
LicenseFile=..\LICENSE-customer.txt

[Languages]
; Inno ships Traditional Chinese as an unofficial translation, outside its Languages folder, so the
; repo carries the file: issrc tag is-6_7_4 Files/Languages/Unofficial. The first entry is the default
; when Windows' UI language matches neither.
Name: "zh_TW"; MessagesFile: "ChineseTraditional.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
zh_TW.WinUsbTask=安裝 gs_usb 轉接器（InnoMaker／candleLight）的 WinUSB 驅動（不用 Zadig）
en.WinUsbTask=Install the WinUSB driver for gs_usb adapters (InnoMaker / candleLight), no Zadig needed
zh_TW.WinUsbCert=WinUSB 驅動：安裝憑證
en.WinUsbCert=WinUSB driver: certificate
zh_TW.WinUsbInstall=WinUSB 驅動：安裝驅動
en.WinUsbInstall=WinUSB driver: install

[Tasks]
; unchecked: the InnoMaker USB2CAN V3.4.3 gets Microsoft's WinUSB from Windows by itself (2026-12-08);
; the task stays for gs_usb adapters whose firmware does not ask for WinUSB
Name: "winusb"; Description: "{cm:WinUsbTask}"; Flags: unchecked; Check: IsAdminInstallMode
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"

[InstallDelete]
; an upgrade must not keep parameter files that a newer version dropped or renamed: a file left here
; overrides the bundled one, and two files with one header refuse them all (the files now sit in
; series subfolders, so each flat file of an older install would be a second copy)
Type: filesandordirs; Name: "{app}\driverlist\*"
; the same for EDS files: one left here would be used instead of the bundled one of that firmware
Type: files; Name: "{app}\eds\*"
; the bundled copies are scanned too: a renamed .mdi2 left by an older install would be a second file with one header
Type: files; Name: "{app}\_internal\dexmart\data\driverlist\*"
Type: files; Name: "{app}\_internal\dexmart\data\eds\*"

[Files]
Source: "..\..\app\DexmartHMI\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; the shortcuts take their icon from this file, not from the exe: Windows caches a shortcut's icon by the
; target path, so an upgrade over a version without the icon kept showing the old one (1.9.0, 2026-12-02)
Source: "DexmartHMI.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\app\driverlist\*"; DestDir: "{app}\driverlist"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\..\app\eds\*"; DestDir: "{app}\eds"; Flags: ignoreversion
Source: "..\..\app\README.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\..\docs\manual\DexmartHMI-Manual.pdf"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE-customer.txt"; DestDir: "{app}"; DestName: "LICENSE"; Flags: ignoreversion
Source: "..\THIRD-PARTY-NOTICES.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\third-party-sources\*"; DestDir: "{app}\third-party-sources"; Flags: ignoreversion
Source: "driver\*"; DestDir: "{app}\driver"; Flags: ignoreversion

[Icons]
Name: "{group}\Dexmart HMI"; Filename: "{app}\DexmartHMI.exe"; IconFilename: "{app}\DexmartHMI.ico"
Name: "{group}\README"; Filename: "{app}\README.txt"
Name: "{group}\Manual"; Filename: "{app}\DexmartHMI-Manual.pdf"
Name: "{autodesktop}\Dexmart HMI"; Filename: "{app}\DexmartHMI.exe"; IconFilename: "{app}\DexmartHMI.ico"; Tasks: desktopicon

[Run]
Filename: "{sys}\certutil.exe"; Parameters: "-f -addstore Root ""{app}\driver\dexmart_winusb.cer"""; Flags: runhidden waituntilterminated; Tasks: winusb; StatusMsg: "{cm:WinUsbCert}"
Filename: "{sys}\certutil.exe"; Parameters: "-f -addstore TrustedPublisher ""{app}\driver\dexmart_winusb.cer"""; Flags: runhidden waituntilterminated; Tasks: winusb
Filename: "{sys}\pnputil.exe"; Parameters: "/add-driver ""{app}\driver\dexmart_winusb.inf"" /install"; Flags: runhidden waituntilterminated; Tasks: winusb; StatusMsg: "{cm:WinUsbInstall}"
Filename: "{app}\DexmartHMI.exe"; Description: "{cm:LaunchProgram,Dexmart HMI}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; the driver stays in the driver store (Windows keeps using it for the adapter); only the certificate goes
Filename: "{sys}\certutil.exe"; Parameters: "-delstore Root {#CertThumb}"; Flags: runhidden; RunOnceId: "delroot"; Check: IsAdminInstallMode
Filename: "{sys}\certutil.exe"; Parameters: "-delstore TrustedPublisher {#CertThumb}"; Flags: runhidden; RunOnceId: "delpub"; Check: IsAdminInstallMode
