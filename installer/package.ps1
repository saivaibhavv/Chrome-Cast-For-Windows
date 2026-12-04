# Packages a PyInstaller one-folder build into an installer .exe (Inno Setup 6)
# and an .msi (WiX Toolset v5) for one architecture.
#
#   .\installer\package.ps1 -AppDir <dir containing "Chromecast Audio.exe"> -Arch x64|arm64 -Version 1.2.3 -OutDir dist
#
# Requirements: Inno Setup 6 (winget install JRSoftware.InnoSetup) for the .exe,
# .NET SDK + `dotnet tool install --global wix` for the .msi.
param(
    [Parameter(Mandatory)][string]$AppDir,
    [Parameter(Mandatory)][ValidateSet("x64", "arm64")][string]$Arch,
    [Parameter(Mandatory)][string]$Version,
    [string]$OutDir = (Join-Path (Split-Path $PSScriptRoot) "dist"),
    [switch]$NoExe,
    [switch]$NoMsi
)
$ErrorActionPreference = "Continue"
$here = $PSScriptRoot
$AppDir = (Resolve-Path $AppDir).Path
New-Item -ItemType Directory -Force $OutDir | Out-Null
$OutDir = (Resolve-Path $OutDir).Path
$icon = Join-Path (Split-Path $here) "assets\icon.ico"
$failed = $false

if (-not $NoExe) {
    $iscc = @(
        (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source,
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    ) | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
    if ($iscc) {
        & $iscc /Q "/DAppVersion=$Version" "/DArch=$Arch" "/DSourceDir=$AppDir" "/DOutDir=$OutDir" (Join-Path $here "ChromecastAudio.iss")
        if ($LASTEXITCODE -ne 0) { Write-Error "Inno Setup failed"; $failed = $true }
    } else {
        Write-Warning "Inno Setup 6 not found - skipping the setup .exe (winget install JRSoftware.InnoSetup)"
    }
}

if (-not $NoMsi) {
    $wix = (Get-Command wix -ErrorAction SilentlyContinue).Source
    if (-not $wix -and (Test-Path "$env:USERPROFILE\.dotnet\tools\wix.exe")) { $wix = "$env:USERPROFILE\.dotnet\tools\wix.exe" }
    # A per-user .NET install (dotnet-install.ps1) isn't on PATH; tell the wix tool where it is.
    if (-not $env:DOTNET_ROOT -and (Test-Path "$env:LOCALAPPDATA\Microsoft\dotnet\dotnet.exe")) {
        $env:DOTNET_ROOT = "$env:LOCALAPPDATA\Microsoft\dotnet"
    }
    if ($wix) {
        & $wix extension add -g WixToolset.Util.wixext/5.0.2 | Out-Null
        $msi = Join-Path $OutDir "ChromecastAudio-$Version-$Arch.msi"
        & $wix build -arch $Arch -ext WixToolset.Util.wixext `
            -d "Version=$Version" -d "SourceDir=$AppDir" -d "IconFile=$icon" `
            -o $msi (Join-Path $here "ChromecastAudio.wxs")
        if ($LASTEXITCODE -ne 0) { Write-Error "WiX build failed"; $failed = $true }
        Remove-Item (Join-Path $OutDir "*.wixpdb") -ErrorAction SilentlyContinue
    } else {
        Write-Warning "WiX not found - skipping the .msi (dotnet tool install --global wix --version 5.0.2)"
    }
}
if ($failed) { exit 1 }
