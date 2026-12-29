# Builds dist\lyricam\ (PyInstaller), dist\lyricam-<version>-portable.zip and dist\lyricam-<version>-x64.msi
# Run from anywhere in a PowerShell prompt, with Python 3.10-3.13 (64-bit) and the .NET SDK installed.
# WiX 7 needs its EULA accepted once:  .\build.ps1 -AcceptEula wix7
param([switch]$SkipExe, [switch]$SkipMsi, [switch]$Validate, [string]$AcceptEula = "")
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
Set-Location $root

$version = (Select-String -Path "src\lyricam\__init__.py" -Pattern '__version__ = "(.+)"').Matches[0].Groups[1].Value
Write-Host "Building lyricam $version"

if (-not $SkipExe) {
    python -m pip install --upgrade pip
    python -m pip install -e ".[build]"
    pyinstaller packaging\lyricam.spec --noconfirm --clean
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
    Compress-Archive -Path "dist\lyricam" -DestinationPath "dist\lyricam-$version-portable.zip" -Force
}

if (-not $SkipMsi) {
    if (-not (Get-Command wix -ErrorAction SilentlyContinue)) {
        dotnet tool install --global wix
        $env:PATH += ";$env:USERPROFILE\.dotnet\tools"
    }
    $appDir = Join-Path $root "dist\lyricam"
    if (-not (Test-Path (Join-Path $appDir "lyricam.exe"))) { throw "$appDir\lyricam.exe not found - build the exe first (run without -SkipExe)" }
    $msi = Join-Path $root "dist\lyricam-$version-x64.msi"
    $eula = @()
    if ($AcceptEula) { $eula = @("-acceptEula", $AcceptEula) }
    # `wix build` doesn't run MSI validation (and so has no -sice / -sval switches); see -Validate below.
    # Absolute paths on purpose: WiX resolves relative ones against the .wxs file's folder.
    wix build @eula "$root\packaging\windows\lyricam.wxs" -arch x64 `
        -wx `
        -d Version=$version -d AppDir="$appDir" -d IconFile="$root\packaging\windows\lyricam.ico" `
        -o $msi
    if ($LASTEXITCODE -ne 0) { throw "wix build failed" }

    if ($Validate) {
        # ICE38/64/91 only complain about per-user installs, which is what this package is.
        wix msi validate $msi -sice ICE38 -sice ICE64 -sice ICE91
        if ($LASTEXITCODE -ne 0) { throw "MSI validation failed" }
    }
}
Write-Host "Done. See the dist folder."
Write-Host "Console build for live output: dist\lyricam\lyricam-console.exe --debug"
