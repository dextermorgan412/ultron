<#
.SYNOPSIS
    Install ULTRON on Windows: dependencies, shortcuts and optional autostart.

.DESCRIPTION
    Run this once after cloning the repository. It installs the Python
    environment, creates Desktop and Start Menu shortcuts, and can register
    ULTRON to start automatically when you sign in.

.PARAMETER Autostart
    Start ULTRON automatically when this Windows user signs in.

.PARAMETER NoStart
    Do not launch ULTRON when the installer finishes.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File "scripts\Install ULTRON.ps1"

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File "scripts\Install ULTRON.ps1" -Autostart
#>
[CmdletBinding()]
param(
    [switch]$Autostart,
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

Write-Host ""
Write-Host "  ULTRON installer" -ForegroundColor Cyan
Write-Host "  ----------------" -ForegroundColor DarkCyan
Write-Host "  Installing into: $RepoRoot"
Write-Host ""

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is required. Install it from https://docs.astral.sh/uv/getting-started/installation/ and run this script again."
}

Write-Host "[1/4] Installing Python dependencies (this can take a few minutes)..." -ForegroundColor Yellow
& uv sync --extra desktop --extra ultron-desktop --extra voice --extra browser `
    --extra inference-google --extra pdf --extra dev --group desktop-native
if ($LASTEXITCODE -ne 0) {
    throw "uv sync failed with exit code $LASTEXITCODE."
}

Write-Host "[2/4] Installing the browser engine used by automation..." -ForegroundColor Yellow
& uv run --no-sync playwright install chromium
if ($LASTEXITCODE -ne 0) {
    Write-Warning "Playwright browser install failed. Browser automation will be unavailable until you run: uv run playwright install chromium"
}

function New-UltronShortcut {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][string]$Target,
        [string]$Arguments = "",
        [string]$Icon = "",
        [int]$WindowStyle = 1
    )
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = $Target
    if ($Arguments) { $shortcut.Arguments = $Arguments }
    $shortcut.WorkingDirectory = $RepoRoot
    if ($Icon -and (Test-Path $Icon)) { $shortcut.IconLocation = $Icon }
    $shortcut.WindowStyle = $WindowStyle
    $shortcut.Description = "ULTRON desktop assistant"
    $shortcut.Save()
}

Write-Host "[3/4] Creating shortcuts..." -ForegroundColor Yellow
$launcher = Join-Path $RepoRoot "Start Ultron.cmd"
if (-not (Test-Path $launcher)) {
    throw "Launcher not found: $launcher"
}
$icon = Join-Path $RepoRoot "frontend\src-tauri\icons\icon.ico"
$desktop = [Environment]::GetFolderPath("Desktop")
$startMenu = Join-Path ([Environment]::GetFolderPath("Programs")) "ULTRON"
New-Item -ItemType Directory -Force -Path $startMenu | Out-Null

New-UltronShortcut -Path (Join-Path $desktop "ULTRON.lnk") -Target $launcher -Icon $icon
New-UltronShortcut -Path (Join-Path $startMenu "ULTRON.lnk") -Target $launcher -Icon $icon
Write-Host "      Desktop:    $(Join-Path $desktop 'ULTRON.lnk')"
Write-Host "      Start Menu: $(Join-Path $startMenu 'ULTRON.lnk')"

$startupShortcut = Join-Path ([Environment]::GetFolderPath("Startup")) "ULTRON.lnk"
if ($Autostart) {
    New-UltronShortcut -Path $startupShortcut -Target $launcher -Icon $icon -WindowStyle 7
    Write-Host "      Autostart:  enabled"
} elseif (Test-Path $startupShortcut) {
    Remove-Item $startupShortcut -Force
    Write-Host "      Autostart:  disabled"
}

Write-Host "[4/4] Finishing..." -ForegroundColor Yellow
Write-Host ""
Write-Host "  ULTRON is installed." -ForegroundColor Green
Write-Host "  Double-click the ULTRON shortcut whenever you want to start it."
if ($Autostart) {
    Write-Host "  It will also start automatically when you sign in."
}
Write-Host ""

if (-not $NoStart) {
    Start-Process -FilePath $launcher -WorkingDirectory $RepoRoot
    Write-Host "  Starting ULTRON now..." -ForegroundColor Cyan
}
