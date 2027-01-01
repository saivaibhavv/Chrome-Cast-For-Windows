# Builds Chromecast Audio for this PC's architecture (x64 or arm64) into .\dist:
#   ChromecastAudio-<arch>-setup.exe     installer (Inno Setup 6)
#   ChromecastAudio-<arch>.msi           MSI package (WiX Toolset v5)
#   ChromecastAudio-<arch>-portable.exe  single file, no install
# File names carry no version, so .../releases/latest/download/<name> links never go stale.
#
#   .\build.ps1                       # venv in %LOCALAPPDATA%\ChromecastAudio\venv (outside any synced folder)
#   .\build.ps1 -Venv .venv           # e.g. in CI
#   .\build.ps1 -NoInstallers         # only the PyInstaller builds
param(
    [string]$Venv = (Join-Path $env:LOCALAPPDATA "ChromecastAudio\venv"),
    [string]$WorkDir = (Join-Path $env:TEMP "ChromecastAudio-build"),
    [switch]$NoInstallers,
    [switch]$NoPortable
)
# Exit codes are checked explicitly: PyInstaller logs to stderr, which
# Windows PowerShell 5.1 would otherwise treat as a failure.
$ErrorActionPreference = "Continue"
$root = $PSScriptRoot
$dist = Join-Path $root "dist"
$work = $WorkDir
$py = Join-Path $Venv "Scripts\python.exe"

function Assert-Ok($what) { if ($LASTEXITCODE -ne 0) { Write-Error "$what failed"; exit 1 } }

if (-not (Test-Path $py)) {
    Write-Host "Creating virtual environment in $Venv"
    python -m venv $Venv; Assert-Ok "venv"
}
& $py -m pip install --upgrade pip -q
& $py -m pip install -r (Join-Path $root "requirements-dev.txt") -q; Assert-Ok "pip install"

$version = (& $py -c "import sys; sys.path.insert(0, r'$root'); from chromecast_audio import __version__; print(__version__)").Trim()
$machine = (& $py -c "import platform; print(platform.machine())").Trim()
$arch = if ($machine -match "ARM64|aarch64") { "arm64" } else { "x64" }
Write-Host "Building Chromecast Audio $version for $arch"

New-Item -ItemType Directory -Force $work, $dist | Out-Null
$versionFile = Join-Path $work "version_info.txt"
& $py (Join-Path $root "tools\version_info.py") $versionFile; Assert-Ok "version info"

# The one-folder app (thousands of files) is built outside the repo.
$appDir = Join-Path $work "app-$arch"
$common = @(
    "--noconfirm", "--clean", "--windowed",
    "--icon", (Join-Path $root "assets\icon.ico"),
    "--version-file", $versionFile,
    "--add-data", "$(Join-Path $root 'assets\icon.ico');assets",
    "--add-data", "$(Join-Path $root 'assets\icon.png');assets",
    "--add-data", "$(Join-Path $root 'assets\picode-logo.png');assets",
    "--add-data", "$(Join-Path $root 'assets\now-playing.jpg');assets",
    "--add-data", "$(Join-Path $root 'assets\fonts');assets\fonts",
    "--collect-data", "qtawesome",
    "--exclude-module", "tkinter",
    "--exclude-module", "PySide6.QtNetwork",
    "--exclude-module", "PySide6.QtQml",
    "--exclude-module", "PySide6.QtQuick",
    "--exclude-module", "PySide6.QtOpenGL",
    "--exclude-module", "PySide6.QtPdf",
    "--collect-submodules", "pychromecast",
    "--collect-all", "av",
    "--specpath", $work
)

& $py -m PyInstaller @common --distpath $appDir --onedir --name "Chromecast Audio" `
    --workpath (Join-Path $work "onedir-$arch") (Join-Path $root "app.py")
Assert-Ok "PyInstaller (one-folder)"

if (-not $NoPortable) {
    & $py -m PyInstaller @common --distpath $dist --onefile --name "ChromecastAudio-$arch-portable" `
        --workpath (Join-Path $work "onefile-$arch") (Join-Path $root "app.py")
    Assert-Ok "PyInstaller (portable)"
}

if (-not $NoInstallers) {
    & (Join-Path $root "installer\package.ps1") -AppDir (Join-Path $appDir "Chromecast Audio") `
        -Arch $arch -Version $version -OutDir $dist
    Assert-Ok "Installers"
}

Write-Host "`nBuilt in ${dist}:"
Get-ChildItem $dist -File | Where-Object { $_.Name -like "*-$arch*" } |
    ForEach-Object { Write-Host ("  {0}  ({1:N0} MB)" -f $_.Name, ($_.Length / 1MB)) }
Write-Host "One-folder app: $(Join-Path $appDir 'Chromecast Audio')"
