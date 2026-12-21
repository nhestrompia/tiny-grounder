[CmdletBinding()]
param(
    [string]$PublicKeyPath = '',
    [string]$PublicKey = '',
    [switch]$BuildFixture,
    [switch]$PythonDepsOnly
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$VerbosePreference = 'Continue'

function Write-Step {
    param([Parameter(Mandatory = $true)][string]$Message)
    Write-Host "[tiny-grounder] $Message"
}

function Assert-WindowsArm64Administrator {
    if ($env:OS -ne 'Windows_NT') {
        throw 'This bootstrap must run inside Windows, not on the host OS.'
    }
    if ([System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne [System.Runtime.InteropServices.Architecture]::Arm64) {
        throw "This bootstrap is pinned to Windows ARM64; detected $([System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture)."
    }
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [System.Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run this script from an elevated PowerShell session (Run as Administrator).'
    }
}

function Assert-TestDirectory {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (Test-Path -LiteralPath $Path) {
        $item = Get-Item -LiteralPath $Path -Force
        if (-not $item.PSIsContainer) {
            throw "$Path exists and is not a directory; refusing to overwrite it."
        }
        if ([int]($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "$Path is a link or reparse point; refusing to use it as a test directory."
        }
    } else {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

function Invoke-DownloadWithRetry {
    param(
        [Parameter(Mandatory = $true)][string]$Uri,
        [Parameter(Mandatory = $true)][string]$OutFile,
        [int]$Attempts = 4
    )
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        try {
            Write-Verbose "Download attempt $attempt of ${Attempts}: $Uri"
            Invoke-WebRequest -Uri $Uri -OutFile $OutFile -UseBasicParsing -TimeoutSec 180
            return
        } catch {
            if ($attempt -eq $Attempts) {
                throw
            }
            $delay = [Math]::Min(30, 5 * $attempt)
            Write-Warning "Download failed; retrying in $delay seconds: $($_.Exception.Message)"
            Start-Sleep -Seconds $delay
        }
    }
}

function Install-PinnedPython {
    $pythonVersion = '3.12.10'
    # The ARM64 installer uses Python312-arm64 for an all-users install; older notes assumed Python312.
    $pythonCandidates = @('C:\Program Files\Python312-arm64\python.exe', 'C:\Program Files\Python312\python.exe')
    $pythonExe = $pythonCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if (-not $pythonExe) { $pythonExe = $pythonCandidates[0] }
    $needsInstall = $true
    if (Test-Path -LiteralPath $pythonExe) {
        try {
            $versionText = (& $pythonExe --version 2>&1 | Select-Object -First 1)
            if ($versionText -eq "Python $pythonVersion") {
                $needsInstall = $false
            }
        } catch {
            $needsInstall = $true
        }
    }

    if ($needsInstall) {
        $pythonUrl = "https://www.python.org/ftp/python/$pythonVersion/python-$pythonVersion-arm64.exe"
        $pythonSha256 = '377ac8fd478987940088e879441e702a71b53164d2a1e6f1d51ff77a7e470258'
        $installer = Join-Path $env:TEMP "python-$pythonVersion-arm64.exe"
        Write-Step "Downloading pinned Python $pythonVersion ARM64 from python.org"
        Invoke-DownloadWithRetry -Uri $pythonUrl -OutFile $installer
        $actualHash = (Get-FileHash -Path $installer -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -ne $pythonSha256) {
            Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
            throw "Python installer SHA256 mismatch: expected $pythonSha256, got $actualHash."
        }
        Write-Step 'Installing Python for all users'
        $installArgs = @('/quiet', 'InstallAllUsers=1', 'PrependPath=1', 'Include_test=0', 'Include_doc=0')
        $pythonInstall = Start-Process -FilePath $installer -ArgumentList $installArgs -Wait -PassThru
        Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
        if ($pythonInstall.ExitCode -ne 0) {
            throw "Python installer exited with code $($pythonInstall.ExitCode)."
        }
        $pythonExe = $pythonCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
        if (-not $pythonExe) { $pythonExe = $pythonCandidates[0] }
    } else {
        Write-Step "Pinned Python $pythonVersion is already installed"
    }

    if (-not (Test-Path -LiteralPath $pythonExe)) {
        throw "Expected Python executable not found at $pythonExe."
    }

    $expectedPythonPackages = 'pywinauto==0.6.9 comtypes==1.4.10 pywin32==310 six==1.17.0 numpy==2.5.5 pillow==13.0.0 httpx==0.28.1 mcp==1.30.0 rank-bm25==0.2.2'
    $installedPythonPackages = $null
    try {
        $installedPythonPackages = (& $pythonExe -c "import importlib.metadata as m; print(' '.join(n + '==' + m.version(n) for n in ['pywinauto', 'comtypes', 'pywin32', 'six', 'numpy', 'pillow', 'httpx', 'mcp', 'rank-bm25']))" 2>$null | Select-Object -First 1)
    } catch {
        $installedPythonPackages = $null
    }
    if ($installedPythonPackages -ne $expectedPythonPackages) {
        Write-Step 'Installing hash-verified pywinauto, UIA checker runtime and pinned Windows dependencies from PyPI'
        $requirementsText = @'
pywinauto==0.6.9 --hash=sha256:5924b3072864a1d730c5546bbeb17cf4063ba518b618dbc5e43c18276c7c9356
comtypes==1.4.10 --hash=sha256:e078555721ee7ab40648a3363697d420b845b323e5944b55846e96aff97d2534
pywin32==310 --hash=sha256:2349cc906eae872d0663d4d6290d13b90621eaf78964bb1578632ff20e152966
six==1.17.0 --hash=sha256:4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274
annotated-types==0.8.0 --hash=sha256:f072f4d804ea359e4eaf198b1af7a8b0943881a87f31bb764f8bf219bb9419e0
anyio==4.16.0 --hash=sha256:c66ae634e0b8228396b801741beb3294326d4b6102f7bba4041c0dfb58c29026
attrs==26.1.0 --hash=sha256:c647aa4a12dfbad9333ca4e71fe62ddc36f4e63b2d260a37a8b83d2f043ac309
certifi==2026.11.20 --hash=sha256:7422df25243767b9877031a2248cb14d09ddac9beee846f4cef3d5c9191d488f
cffi==2.1.1 --hash=sha256:7bde5e4cc5c10140859842b9d383af292b22639a4dffb725314baf45968cef80
click==8.5.1 --hash=sha256:8bb5376d2006950386f8c6427613334a2acadc5f559cb80e638d00b4df957e37
cryptography==51.0.1 --hash=sha256:4f5bfcf5736c4ab02a0fe25ae0fd1f9fc4153632e52bbe4a6f61a2cdd89d8ebe
h11==0.16.0 --hash=sha256:63cf8bbe7522de3bf65932fda1d9c2772064ffb3dae62d55932da54b31cb6c86
httpcore==1.0.9 --hash=sha256:2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55
httpx==0.28.1 --hash=sha256:d909fcccc110f8c7faf814ca82a9a4d816bc5a6dbfea25d6591d6985b8ba59ad
httpx-sse==0.4.3 --hash=sha256:0ac1c9fe3c0afad2e0ebb25a934a59f4c7823b60792691f779fad2c5568830fc
idna==3.22 --hash=sha256:31a31af1332d71003834bba75d6ace36b5c68932a27e803d745d3fb0e78988e4
jsonschema==4.26.0 --hash=sha256:d489f15263b8d200f8387e64b4c3a75f06629559fb73deb8fdfb525f2dab50ce
jsonschema-specifications==2025.9.1 --hash=sha256:98802fee3a11ee76ecaca44429fda8a41bff98b00a0f2838151b113f210cc6fe
mcp==1.30.0 --hash=sha256:666edb5009503e1047c9d60346a756f94b261f05cc2625f23d41c728ffc484d0
numpy==2.5.5 --hash=sha256:f6622e32cb46c60bee3b2c7dd7f5c22bdc86fcb8630336b4822ec81c3986111a
pillow==13.0.0 --hash=sha256:c3bc8ee0271387e0b1e3ad0ff893645990a656e79bf9c42f4f734a3642b11d51
pycparser==3.12 --hash=sha256:a076f3f489b39b43ed13563a1dafe42447445bec2e294154ec5c57fcdda4c85e
pydantic==2.14.4 --hash=sha256:653a2ad9f6d8858529c77c72717d0ea991d6c6837fe683246b2f4b2bbfc3fadc
pydantic-core==2.50.5 --hash=sha256:2d785ae9ff0ac485567f27f4fc53712268916e04be4a590160e5bf55b096225a
pydantic-settings==2.16.4 --hash=sha256:4847e7bee4579e8cc3c74beb22e462807270811e6aaadb4d07271a481e9daa75
pyjwt==2.15.1 --hash=sha256:42d59d631f7768a1028a64c7ff581a9bf7519804daf91fc5b6c56e30eec5e193
python-dotenv==1.2.4 --hash=sha256:42269a8a5b3fd54ffa6f3d84b18abed50064717576b4ecf03dc4a55d8aa04fdc
python-multipart==0.0.34 --hash=sha256:ebacd224bd686eee2f9aa1066a657affe07435a185834e05e5235e2e59173e91
rank-bm25==0.2.2 --hash=sha256:7bd4a95571adadfc271746fa146a4bcfd89c0cf731e49c3d1ad863290adbe8ae
referencing==0.37.0 --hash=sha256:381329a9f99628c9069361716891d34ad94af76e461dcb0335825aecc7692231
rpds-py==2026.9.1 --hash=sha256:501909f2e4a1e2dee528ef766fe3c469060ebc17e54a8383d404ba07a81a6f02
sse-starlette==3.7.1 --hash=sha256:c1bb3af0508c6c24cd4ab6257047654bbec01456a424bed36b36e8020cd7a37f
starlette==1.10.0 --hash=sha256:478c0ab3b4ced6e82719849c118fa406f0278a3499c1a898cd15cd31bdc38ce4
typing-extensions==4.16.0 --hash=sha256:481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8
typing-inspection==0.4.5 --hash=sha256:bc210535442b39e1bf2805e0c7a17dfd6a4ace760c84c7f7d16245d23a6b1c39
uvicorn==0.56.0 --hash=sha256:978b4f27e7959078085df9213cc290aa1e3eb03de47dbee9dc3522dbd861827d
'@
        $requirementsPath = Join-Path $env:TEMP 'tg-python-requirements.txt'
        [System.IO.File]::WriteAllText($requirementsPath, $requirementsText + "`r`n", [System.Text.ASCIIEncoding]::new())
        try {
            & $pythonExe -m pip install --disable-pip-version-check --no-cache-dir --only-binary=:all: --require-hashes -r $requirementsPath
            if ($LASTEXITCODE -ne 0) {
                throw "hash-verified Python package install exited with code $LASTEXITCODE."
            }
        } finally {
            Remove-Item -LiteralPath $requirementsPath -Force -ErrorAction SilentlyContinue
        }
    } else {
        Write-Step 'Pinned pywinauto and UIA checker runtime dependency set is already installed'
    }
    $script:PinnedPythonExe = $pythonExe
}

function Install-OptionalQuickJs {
    param([Parameter(Mandatory = $true)][string]$PythonExe)
    $installedVersion = $null
    try {
        $installedVersion = (& $PythonExe -c "import importlib.metadata as m; print(m.version('quickjs'))" 2>$null | Select-Object -First 1)
    } catch {
        $installedVersion = $null
    }
    if ($installedVersion -eq '1.19.4') {
        Write-Step 'Pinned quickjs 1.19.4 is already installed'
        return
    }
    # quickjs 1.19.4 publishes win_amd64 wheels but no win_arm64 wheel. Use the pinned source archive
    # only when a C toolchain is already visible; bootstrap must not install a compiler toolchain itself.
    if (-not (Get-Command cl.exe -ErrorAction SilentlyContinue)) {
        Write-Step 'Skipping quickjs: upstream has no win_arm64 wheel and cl.exe is unavailable for the pinned source build'
        return
    }
    Write-Step 'Installing quickjs 1.19.4 from its hash-verified source archive'
    $requirementsPath = Join-Path $env:TEMP 'tg-quickjs-requirements.txt'
    [System.IO.File]::WriteAllText($requirementsPath, "quickjs==1.19.4 --hash=sha256:1205953abc24ff757f4a795304d5d61e4bf1e555c9ef6ec96a132d4b95535484`r`n", [System.Text.ASCIIEncoding]::new())
    try {
        & $PythonExe -m pip install --disable-pip-version-check --no-cache-dir --require-hashes -r $requirementsPath
        if ($LASTEXITCODE -ne 0) {
            throw "hash-verified quickjs install exited with code $LASTEXITCODE."
        }
    } finally {
        Remove-Item -LiteralPath $requirementsPath -Force -ErrorAction SilentlyContinue
    }
}

function Get-FirstPropertyValue {
    param(
        [Parameter(Mandatory = $true)]$InputObject,
        [Parameter(Mandatory = $true)][string[]]$Names
    )
    foreach ($name in $Names) {
        $property = $InputObject.PSObject.Properties[$name]
        if ($null -ne $property) {
            return $property.Value
        }
    }
    return $null
}

function Get-NetworkCidr {
    param(
        [Parameter(Mandatory = $true)][string]$IpAddress,
        [Parameter(Mandatory = $true)][int]$PrefixLength
    )
    if ($PrefixLength -lt 0 -or $PrefixLength -gt 32) {
        throw "Invalid IPv4 prefix length $PrefixLength."
    }
    $ipBytes = [System.Net.IPAddress]::Parse($IpAddress).GetAddressBytes()
    $networkBytes = New-Object byte[] 4
    for ($index = 0; $index -lt 4; $index++) {
        $bits = [Math]::Max(0, [Math]::Min(8, $PrefixLength - (8 * $index)))
        $maskByte = [byte]((256 - [Math]::Pow(2, 8 - $bits)) % 256)
        $networkBytes[$index] = [byte]($ipBytes[$index] -band $maskByte)
    }
    return "$($networkBytes[0]).$($networkBytes[1]).$($networkBytes[2]).$($networkBytes[3])/$PrefixLength"
}

function Get-UtmNetworkFacts {
    $route = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
        Sort-Object -Property RouteMetric |
        Select-Object -First 1
    if ($null -eq $route) {
        throw 'No IPv4 default route found. Finish Windows network setup before running bootstrap.'
    }
    $interfaceIndex = Get-FirstPropertyValue -InputObject $route -Names @('InterfaceIndex', 'ifIndex')
    if ($null -eq $interfaceIndex) {
        throw 'Could not determine the interface index for the default route.'
    }
    $address = Get-NetIPAddress -InterfaceIndex $interfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -ne '127.0.0.1' } |
        Select-Object -First 1
    if ($null -eq $address) {
        throw 'No IPv4 address found on the default-route interface.'
    }
    $cidr = Get-NetworkCidr -IpAddress $address.IPAddress -PrefixLength ([int]$address.PrefixLength)
    return @{
        IpAddress = [string]$address.IPAddress
        Cidr = $cidr
        InterfaceIndex = $interfaceIndex
    }
}

function Install-OpenSshServer {
    Write-Step 'Installing or verifying the Windows OpenSSH Server capability'
    $capability = Get-WindowsCapability -Online |
        Where-Object { $_.Name -like 'OpenSSH.Server*' } |
        Select-Object -First 1
    if ($null -eq $capability) {
        throw 'The OpenSSH.Server optional capability was not found.'
    }
    if ($capability.State -ne 'Installed') {
        Add-WindowsCapability -Online -Name $capability.Name | Out-Null
    }

    Set-Service -Name sshd -StartupType Automatic
}

function Test-SshPublicKey {
    param([AllowNull()][string]$Line)
    if ([string]::IsNullOrWhiteSpace($Line)) {
        return $false
    }
    return $Line.Trim() -match '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256)\s+[A-Za-z0-9+/=]+(\s+\S+)?$'
}

function Get-FirstValidKeyFromFile {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) {
        return $null
    }
    foreach ($line in (Get-Content -LiteralPath $Path -ErrorAction SilentlyContinue)) {
        if (Test-SshPublicKey -Line $line) {
            return $line.Trim()
        }
    }
    return $null
}

function Install-SshPublicKey {
    $sshProgramData = Join-Path $env:ProgramData 'ssh'
    New-Item -ItemType Directory -Path $sshProgramData -Force | Out-Null
    $keyDestination = Join-Path $sshProgramData 'administrators_authorized_keys'

    $keyLine = $null
    if (-not [string]::IsNullOrWhiteSpace($PublicKey)) {
        $keyLine = $PublicKey.Trim()
    } elseif (-not [string]::IsNullOrWhiteSpace($PublicKeyPath)) {
        if (-not (Test-Path -LiteralPath $PublicKeyPath)) {
            throw "Public key file not found: $PublicKeyPath"
        }
        $keyLine = Get-FirstValidKeyFromFile -Path $PublicKeyPath
    } else {
        $candidates = @(
            (Join-Path $PSScriptRoot 'id_ed25519.pub'),
            'C:\tg-bootstrap\id_ed25519.pub',
            'Z:\id_ed25519.pub',
            'Z:\utm\id_ed25519.pub'
        )
        foreach ($candidate in $candidates) {
            $keyLine = Get-FirstValidKeyFromFile -Path $candidate
            if ($null -ne $keyLine) {
                Write-Step "Using SSH public key from $candidate"
                break
            }
        }
        if ($null -eq $keyLine) {
            $keyLine = Get-FirstValidKeyFromFile -Path $keyDestination
        }
    }

    if ($null -eq $keyLine) {
        Write-Host 'No SSH public key file was found.'
        Write-Host 'On the Mac, print it with: bash runs/windows/utm/connect.sh --print-public-key'
        $keyLine = (Read-Host 'Paste the complete one-line ed25519 public key').Trim()
    }
    if (-not (Test-SshPublicKey -Line $keyLine)) {
        throw 'The supplied SSH public key is not a valid one-line OpenSSH public key.'
    }

    $existingKeys = @()
    if (Test-Path -LiteralPath $keyDestination) {
        $existingKeys = @(Get-Content -LiteralPath $keyDestination | Where-Object { Test-SshPublicKey -Line $_ } | ForEach-Object { $_.Trim() })
    }
    $allKeys = @($existingKeys)
    if ($allKeys -notcontains $keyLine) {
        $allKeys += $keyLine
    }
    $oldText = ''
    if (Test-Path -LiteralPath $keyDestination) {
        $oldText = [System.IO.File]::ReadAllText($keyDestination)
    }
    $newText = (($allKeys | Select-Object -Unique) -join "`r`n") + "`r`n"
    if ($oldText -ne $newText) {
        [System.IO.File]::WriteAllText($keyDestination, $newText, [System.Text.ASCIIEncoding]::new())
    }

    & icacls.exe $keyDestination /inheritance:r | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "icacls inheritance reset exited with code $LASTEXITCODE."
    }
    & icacls.exe $keyDestination /grant:r 'Administrators:F' 'SYSTEM:F' | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "icacls grant exited with code $LASTEXITCODE."
    }
    Write-Step 'Installed the Mac SSH public key for administrator sign-in'
}

function Set-SshdConfigOption {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Keyword,
        [Parameter(Mandatory = $true)][string]$Value
    )
    $lines = @()
    if (Test-Path -LiteralPath $Path) {
        $lines = @(Get-Content -LiteralPath $Path)
    }
    $pattern = "^\s*$Keyword\s+"
    $matchSeen = $false
    $preMatchCount = 0
    $preMatchCorrect = $false
    $postMatchActive = $false
    foreach ($line in $lines) {
        if ($line -match '^\s*Match\s+') {
            $matchSeen = $true
        }
        if ($line -match $pattern) {
            if ($matchSeen) {
                $postMatchActive = $true
            } else {
                $preMatchCount += 1
                if ($line.Trim() -eq "$Keyword $Value") {
                    $preMatchCorrect = $true
                }
            }
        }
    }
    if ($preMatchCount -eq 1 -and $preMatchCorrect -and -not $postMatchActive) {
        return $false
    }

    $kept = @($lines | Where-Object { $_ -notmatch $pattern })
    $out = @()
    $inserted = $false
    foreach ($line in $kept) {
        if (-not $inserted -and $line -match '^\s*Match\s+') {
            $out += "$Keyword $Value"
            $inserted = $true
        }
        $out += $line
    }
    if (-not $inserted) {
        $out += "$Keyword $Value"
    }
    $changed = (($lines -join "`n") -ne ($out -join "`n"))
    if ($changed) {
        [System.IO.File]::WriteAllLines($Path, $out, [System.Text.ASCIIEncoding]::new())
    }
    return $changed
}

function Set-SshdKeyOnlyConfiguration {
    $configPath = Join-Path $env:ProgramData 'ssh\sshd_config'
    if (-not (Test-Path -LiteralPath $configPath)) {
        $initialConfig = @(
            'Match Group administrators',
            '    AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys'
        )
        [System.IO.File]::WriteAllLines($configPath, $initialConfig, [System.Text.ASCIIEncoding]::new())
    }
    $configChanged = $false
    if (Set-SshdConfigOption -Path $configPath -Keyword 'PubkeyAuthentication' -Value 'yes') {
        $configChanged = $true
    }
    if (Set-SshdConfigOption -Path $configPath -Keyword 'PasswordAuthentication' -Value 'no') {
        $configChanged = $true
    }

    $service = Get-Service -Name sshd
    if ($service.Status -ne 'Running') {
        Start-Service -Name sshd
    } elseif ($configChanged) {
        Restart-Service -Name sshd -Force
    }

    $sshdExe = 'C:\Windows\System32\OpenSSH\sshd.exe'
    if (Test-Path -LiteralPath $sshdExe) {
        $validation = (& $sshdExe -t 2>&1 | Out-String)
        if ($LASTEXITCODE -ne 0) {
            throw "OpenSSH configuration validation failed: $validation"
        }
    }
    Write-Step 'OpenSSH is running with public-key authentication enabled and password authentication disabled'
}

function Set-UtmFirewallRule {
    param([Parameter(Mandatory = $true)][string]$RemoteCidr)
    $builtIn = Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue
    if ($null -ne $builtIn -and $builtIn.Enabled -eq 'True') {
        Disable-NetFirewallRule -Name 'OpenSSH-Server-In-TCP'
    }
    $ruleName = 'tiny-grounder-ssh-utm'
    $rule = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
    if ($null -eq $rule) {
        New-NetFirewallRule -Name $ruleName -DisplayName 'tiny-grounder SSH from UTM host subnet' `
            -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 -RemoteAddress $RemoteCidr -Profile Any | Out-Null
    } else {
        Set-NetFirewallRule -Name $ruleName -Enabled True -Direction Inbound -Protocol TCP -Action Allow -LocalPort 22 -RemoteAddress $RemoteCidr -Profile Any
    }
    Write-Step "Firewall allows inbound SSH only from the UTM host subnet $RemoteCidr"
}

function Install-PinnedDotNetAndBuildFixture {
    $fixtureSource = 'C:\tg\grounder\extract\windows\Fixtures\GrounderFixture'
    if (-not (Test-Path -LiteralPath (Join-Path $fixtureSource 'GrounderFixture.csproj'))) {
        throw "Fixture source not found at $fixtureSource. Run bash runs/windows/utm/sync.sh on the Mac first."
    }

    $sdkVersion = '8.0.428'
    $dotnetExe = 'C:\Program Files\dotnet\dotnet.exe'
    $sdkInstalled = $false
    if (Test-Path -LiteralPath $dotnetExe) {
        $sdkLines = @(& $dotnetExe --list-sdks 2>$null)
        $sdkInstalled = @($sdkLines | Where-Object { $_ -like "$sdkVersion *" }).Count -gt 0
    }
    if (-not $sdkInstalled) {
        $dotnetUrl = "https://builds.dotnet.microsoft.com/dotnet/Sdk/$sdkVersion/dotnet-sdk-$sdkVersion-win-arm64.exe"
        $dotnetSha512 = '2463e1384646e4b4f7f2cdd9f3bbeb0055dd54e4ed73f4bf4907293bce27e2cacf50729391a988a62144e335a425e2b9a4078b65f00164f114d40ae841a101e4'
        $installer = Join-Path $env:TEMP "dotnet-sdk-$sdkVersion-win-arm64.exe"
        Write-Step "Downloading pinned Microsoft .NET SDK $sdkVersion ARM64"
        Invoke-DownloadWithRetry -Uri $dotnetUrl -OutFile $installer
        $actualHash = (Get-FileHash -Path $installer -Algorithm SHA512).Hash.ToLowerInvariant()
        if ($actualHash -ne $dotnetSha512) {
            Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
            throw ".NET SDK installer SHA512 mismatch: expected $dotnetSha512, got $actualHash."
        }
        $install = Start-Process -FilePath $installer -ArgumentList @('/install', '/quiet', '/norestart') -Wait -PassThru
        Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
        if ($install.ExitCode -ne 0) {
            throw ".NET SDK installer exited with code $($install.ExitCode)."
        }
    } else {
        Write-Step "Pinned .NET SDK $sdkVersion is already installed"
    }

    Write-Step 'Building the repository-owned WinForms fixture'
    Push-Location $fixtureSource
    try {
        & $dotnetExe build .\GrounderFixture.csproj --configuration Release --nologo
        if ($LASTEXITCODE -ne 0) {
            throw "dotnet build exited with code $LASTEXITCODE."
        }
    } finally {
        Pop-Location
    }
    $fixtureExe = Join-Path $fixtureSource 'bin\Release\net8.0-windows\GrounderFixture.exe'
    if (-not (Test-Path -LiteralPath $fixtureExe)) {
        throw "Fixture executable was not produced at $fixtureExe."
    }
    Write-Step "Fixture built at $fixtureExe"
}

Assert-WindowsArm64Administrator
Assert-TestDirectory -Path 'C:\tg-scratch'
Assert-TestDirectory -Path 'C:\tg'

$fixedBootstrapPath = 'C:\tg-bootstrap\bootstrap.ps1'
if (-not [string]::IsNullOrWhiteSpace($PSCommandPath)) {
    $sourceBootstrap = [System.IO.Path]::GetFullPath($PSCommandPath)
    $fixedDirectory = 'C:\tg-bootstrap'
    if (-not (Test-Path -LiteralPath $fixedDirectory)) {
        New-Item -ItemType Directory -Path $fixedDirectory -Force | Out-Null
    }
    if (-not $sourceBootstrap.Equals([System.IO.Path]::GetFullPath($fixedBootstrapPath), [System.StringComparison]::OrdinalIgnoreCase)) {
        Copy-Item -LiteralPath $sourceBootstrap -Destination $fixedBootstrapPath -Force
        Write-Step "Copied bootstrap to $fixedBootstrapPath for later idempotent runs"
    }
}

$transcriptStarted = $false
try {
    Start-Transcript -Path 'C:\tg-scratch\bootstrap.log' -Append | Out-Null
    $transcriptStarted = $true
} catch {
    Write-Warning "Could not start transcript: $($_.Exception.Message)"
}

try {
    Write-Step 'Starting tiny-grounder UTM bootstrap'
    $network = Get-UtmNetworkFacts
    Write-Step "Detected VM IPv4 address $($network.IpAddress) on interface $($network.InterfaceIndex)"

    Install-PinnedPython
    Install-OptionalQuickJs -PythonExe $script:PinnedPythonExe
    if (-not $PythonDepsOnly) {
        Install-OpenSshServer
        Install-SshPublicKey
        Set-UtmFirewallRule -RemoteCidr $network.Cidr
        Set-SshdKeyOnlyConfiguration
    }

    if ($BuildFixture -and -not $PythonDepsOnly) {
        Install-PinnedDotNetAndBuildFixture
    } else {
        Write-Step 'Skipping optional fixture build; rerun with -BuildFixture after the first sync to enable it'
    }

    $accountName = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    $userName = ($accountName -split '\\')[-1]
    $configText = @"
VM_NAME=
VM_IP=$($network.IpAddress)
VM_USER=$userName
VM_PORT=22
"@
    [System.IO.File]::WriteAllText('C:\tg-scratch\connection.env', $configText + "`r`n", [System.Text.ASCIIEncoding]::new())

    Write-Host ''
    Write-Host 'Bootstrap completed successfully.'
    Write-Host 'Copy these values into runs/windows/utm/vm.env on the Mac:'
    Write-Host $configText
    Write-Host "VM IP address: $($network.IpAddress)"
    exit 0
} catch {
    Write-Error $_
    exit 1
} finally {
    if ($transcriptStarted) {
        Stop-Transcript | Out-Null
    }
}
