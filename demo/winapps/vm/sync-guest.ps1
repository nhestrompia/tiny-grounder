[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$ArchivePath,
    [Parameter(Mandatory = $true)][string]$TargetRoot
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if ($env:OS -ne 'Windows_NT') {
    throw 'sync-guest.ps1 must run inside Windows.'
}
if (-not (Test-Path -LiteralPath $ArchivePath)) {
    throw "Sync archive not found at $ArchivePath."
}

function Assert-FixedDirectory {
    param([Parameter(Mandatory = $true)][string]$Path)
    if (Test-Path -LiteralPath $Path) {
        $item = Get-Item -LiteralPath $Path -Force
        if (-not $item.PSIsContainer) {
            throw "$Path exists and is not a directory; refusing to use it."
        }
        if ([int]($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "$Path is a link or reparse point; refusing to use it."
        }
    } else {
        New-Item -ItemType Directory -Path $Path -Force | Out-Null
    }
}

$resolvedTarget = [System.IO.Path]::GetFullPath($TargetRoot).TrimEnd('\')
if (-not $resolvedTarget.Equals('C:\tg', [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Refusing to sync into unexpected target '$resolvedTarget'; only C:\tg is allowed."
}
Assert-FixedDirectory -Path 'C:\tg-scratch'
Assert-FixedDirectory -Path $resolvedTarget

$managedChildren = @('grounder', 'grounder_tool', 'tools', 'pyproject.toml', 'LICENSE')
$stage = Join-Path 'C:\tg-scratch' ("tg-stage-" + [System.Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage -Force | Out-Null
try {
    Push-Location $stage
    try {
        & tar.exe -xzf $ArchivePath
        if ($LASTEXITCODE -ne 0) {
            throw "tar extraction exited with code $LASTEXITCODE."
        }
    } finally {
        Pop-Location
    }

    $required = @(
        'grounder\extract\uia.py',
        'grounder_tool\server\uia.py',
        'tools\uia_live_check.py',
        'grounder\extract\windows\Fixtures\GrounderFixture\GrounderFixture.csproj'
    )
    foreach ($relative in $required) {
        $path = Join-Path $stage $relative
        if (-not (Test-Path -LiteralPath $path)) {
            throw "Sync archive verification failed before install; missing $relative."
        }
    }

    $stageLinks = @(Get-ChildItem -LiteralPath $stage -Recurse -Force | Where-Object {
        [int]($_.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0
    })
    if ($stageLinks.Count -ne 0) {
        throw "Sync archive contains a link or reparse point at $($stageLinks[0].FullName); refusing to install it."
    }

    $fixtureOutput = Join-Path $resolvedTarget 'grounder\extract\windows\Fixtures\GrounderFixture\bin'
    $preservedFixtureOutput = Join-Path 'C:\tg-scratch' ("fixture-bin-" + [System.Guid]::NewGuid().ToString('N'))
    $preserveFixtureOutput = Test-Path -LiteralPath $fixtureOutput
    if ($preserveFixtureOutput) {
        Move-Item -LiteralPath $fixtureOutput -Destination $preservedFixtureOutput
    }
    try {
        foreach ($child in $managedChildren) {
            $path = Join-Path $resolvedTarget $child
            if (Test-Path -LiteralPath $path) {
                $item = Get-Item -LiteralPath $path -Force
                if ([int]($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                    throw "Managed path $path is a link or reparse point; refusing to remove or replace it automatically."
                }
                Remove-Item -LiteralPath $path -Recurse -Force
            }
        }
        foreach ($child in @(Get-ChildItem -LiteralPath $stage -Force)) {
            Move-Item -LiteralPath $child.FullName -Destination (Join-Path $resolvedTarget $child.Name)
        }
        if ($preserveFixtureOutput) {
            $fixtureParent = Split-Path -Parent $fixtureOutput
            New-Item -ItemType Directory -Path $fixtureParent -Force | Out-Null
            Move-Item -LiteralPath $preservedFixtureOutput -Destination $fixtureOutput
        }
    } finally {
        if (Test-Path -LiteralPath $preservedFixtureOutput) {
            Remove-Item -LiteralPath $preservedFixtureOutput -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
} finally {
    if (Test-Path -LiteralPath $stage) {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
}

foreach ($relative in $required) {
    $path = Join-Path $resolvedTarget $relative
    if (-not (Test-Path -LiteralPath $path)) {
        throw "Sync verification failed after install; missing $path."
    }
}
$fileCount = @(Get-ChildItem -LiteralPath $resolvedTarget -Recurse -File).Count
Write-Host "tiny-grounder sync complete: $fileCount files in C:\tg"
