# Builds wasapi-helper.exe next to this script with the .NET Framework C# compiler that ships with Windows 10 and 11
# (nothing to install). Running the helper opens the default communications microphone and speaker.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$csc = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { $csc = Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe" }
if (-not (Test-Path $csc)) { throw "no .NET Framework csc.exe under $env:WINDIR\Microsoft.NET" }
& $csc /nologo /optimize+ /platform:anycpu /target:exe /out:wasapi-helper.exe main.cs
if ($LASTEXITCODE -ne 0) { throw "csc failed ($LASTEXITCODE)" }
Write-Output "built $PSScriptRoot\wasapi-helper.exe"
