# CI only (Windows runner): catalog for dexmart_winusb.inf, signed by a fresh self-signed code-signing
# certificate whose private key never leaves the runner (non-exportable, discarded with the VM).
# Writes packaging\windows\driver\{dexmart_winusb.inf,.cat,.cer} and prints the certificate thumbprint.
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$drv = Join-Path $here "driver"
New-Item -ItemType Directory -Force $drv | Out-Null
Copy-Item (Join-Path $here "dexmart_winusb.inf") $drv
$kits = "${env:ProgramFiles(x86)}\Windows Kits\10\bin"
$inf2cat = Get-ChildItem $kits -Recurse -Filter Inf2Cat.exe | Select-Object -First 1
$signtool = Get-ChildItem $kits -Recurse -Filter signtool.exe | Where-Object FullName -match "\\x64\\" | Sort-Object FullName -Descending | Select-Object -First 1
if (-not $inf2cat) { throw "Inf2Cat.exe not found (WDK missing on this runner)" }
if (-not $signtool) { throw "signtool.exe not found" }
& $inf2cat.FullName /driver:$drv /os:10_X64,Server10_X64 | Write-Host
if ($LASTEXITCODE -ne 0) { throw "Inf2Cat failed: $LASTEXITCODE" }
$cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=Dexmart HMI WinUSB driver (self-signed)" `
  -CertStoreLocation Cert:\CurrentUser\My -KeyExportPolicy NonExportable -NotAfter (Get-Date).AddYears(30)
Export-Certificate -Cert $cert -FilePath (Join-Path $drv "dexmart_winusb.cer") | Out-Null
& $signtool.FullName sign /fd sha256 /sha1 $cert.Thumbprint /s My (Join-Path $drv "dexmart_winusb.cat") | Write-Host
if ($LASTEXITCODE -ne 0) { throw "signtool failed: $LASTEXITCODE" }
Write-Output $cert.Thumbprint
