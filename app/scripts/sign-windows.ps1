# Called by Tauri (bundle.windows.signCommand) for each file to sign: the app exe, the sidecar and the installer.
# Needs WINDOWS_CERTIFICATE_PATH (.pfx) and WINDOWS_CERTIFICATE_PASSWORD in the environment. Prints no secrets.
param([Parameter(Mandatory = $true)][string]$File)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path $env:WINDOWS_CERTIFICATE_PATH)) { throw "certificate file missing" }
$signtool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" |
  Sort-Object FullName -Descending | Select-Object -First 1
if (-not $signtool) { throw "signtool.exe not found (install the Windows SDK)" }
& $signtool.FullName sign /f $env:WINDOWS_CERTIFICATE_PATH /p $env:WINDOWS_CERTIFICATE_PASSWORD `
  /fd sha256 /tr http://timestamp.digicert.com /td sha256 /q $File
if ($LASTEXITCODE -ne 0) { throw "signtool failed on $File" }
Write-Host "signed $(Split-Path $File -Leaf)"
