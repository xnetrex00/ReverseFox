<#
Builds dist\SourceFinder\SourceFinder.exe and dist\SourceFinder-Setup-<version>.exe.

    powershell -ExecutionPolicy Bypass -File packaging\build.ps1

Needs uv (winget install astral-sh.uv) and Inno Setup 6 (winget install JRSoftware.InnoSetup).
uv downloads Python and all libraries into .venv.
#>
param([switch]$SkipTests)

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot)

function Invoke-Step([string]$Name, [scriptblock]$Command) {
    Write-Host "== $Name"
    $global:LASTEXITCODE = 0
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$Name failed with exit code $LASTEXITCODE" }
}

$iscc = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw 'Inno Setup 6 is missing: winget install JRSoftware.InnoSetup' }

Invoke-Step 'Install libraries' { uv sync --locked --extra onnx --extra dev }
Invoke-Step 'Install PyInstaller' {
    uv pip install --quiet 'pyinstaller==6.22.3' 'pyinstaller-hooks-contrib==2026.11'
}
if (-not $SkipTests) {
    Invoke-Step 'Tests' { uv run --no-sync python -m pytest -q }
}
Invoke-Step 'SourceFinder.exe' {
    uv run --no-sync pyinstaller --noconfirm --clean --log-level WARN packaging\sourcefinder.spec
}
$version = uv run --no-sync python -c 'import sourcefinder; print(sourcefinder.__version__)'
Invoke-Step 'Installer' { & $iscc /Qp "/DAppVersion=$version" packaging\installer.iss }

$size = (Get-ChildItem dist\SourceFinder -Recurse -File | Measure-Object Length -Sum).Sum
$setup = Get-Item "dist\SourceFinder-Setup-$version.exe"
Write-Host ('Done: {0} ({1:N0} MB, {2:N0} MB installed)' -f $setup.FullName, ($setup.Length / 1MB), ($size / 1MB))
