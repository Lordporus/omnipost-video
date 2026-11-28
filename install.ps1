<#
.SYNOPSIS
  1-Line Windows Installer for OmniPost Video (`omnipost` CLI).
.EXAMPLE
  irm https://raw.githubusercontent.com/Lordporus/omnipost-video/main/install.ps1 | iex
#>
$ErrorActionPreference = "Stop"

$RepoUrl = "https://github.com/Lordporus/omnipost-video.git"
$TargetDir = if (Test-Path "pyproject.toml") { (Get-Location).Path } else { Join-Path (Get-Location).Path "omnipost-video" }

Write-Host "`n=== OmniPost Video Installer (Windows) ===" -ForegroundColor Cyan

if (-not (Test-Path (Join-Path $TargetDir "pyproject.toml"))) {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw "git is required to clone $RepoUrl. Or download the ZIP and run .\install.ps1 inside it."
    }
    Write-Host "[1/4] Cloning repository into $TargetDir ..."
    git clone $RepoUrl $TargetDir
}
Set-Location $TargetDir

$Python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $Python) { throw "Python 3.10+ not found on PATH." }

if (-not (Test-Path ".venv")) {
    Write-Host "[2/4] Creating .venv ..."
    & $Python -m venv .venv
}
$VenvPy = Join-Path $TargetDir ".venv\Scripts\python.exe"
$VenvPip = Join-Path $TargetDir ".venv\Scripts\pip.exe"

Write-Host "[3/4] Installing dependencies & omnipost CLI ..."
& $VenvPy -m pip install --upgrade pip setuptools wheel --quiet
& $VenvPip install -r requirements.txt --quiet
& $VenvPip install -e . --no-deps --no-build-isolation --quiet

if (-not (Test-Path "config.json") -and (Test-Path "config.example.json")) { Copy-Item "config.example.json" "config.json" }
if (-not (Test-Path ".env") -and (Test-Path ".env.example")) { Copy-Item ".env.example" ".env" }
if (-not (Test-Path "state.json")) { Set-Content -Path "state.json" -Value '{"schema_version":"4.0","posts":[],"videos":[]}' -Encoding UTF8 }

Write-Host "[4/4] Running diagnostics (omnipost doctor) ..."
$OmnipostExe = Join-Path $TargetDir ".venv\Scripts\omnipost.exe"
& $OmnipostExe doctor

Write-Host "`nReady! Run:" -ForegroundColor Green
Write-Host "  .\omnipost.bat          # Interactive OmniPost CLI shell (stays open)"
Write-Host "  .\omnipost.bat --help   # View all categorized commands & processes"
