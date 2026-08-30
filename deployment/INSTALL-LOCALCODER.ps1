param(
    [string]$InstallDir = "$env:LOCALAPPDATA\Programs\LocalCoder",
    [string]$DataDir = "$env:LOCALAPPDATA\LocalCoder",
    [string]$ModelsDir = "",
    [switch]$DesktopShortcut,
    [switch]$SkipDependencies,
    [switch]$Launch
)
$ErrorActionPreference = "Stop"
$Source = (Split-Path -Parent $PSScriptRoot)
. (Join-Path $PSScriptRoot 'DEPLOYMENT-COMMON.ps1')
if (-not $ModelsDir) { $ModelsDir = Join-Path $DataDir "models" }
$InstallDir = [IO.Path]::GetFullPath($InstallDir)
$DataDir = [IO.Path]::GetFullPath($DataDir)
$ModelsDir = [IO.Path]::GetFullPath($ModelsDir)

Write-Host "=== LocalCoder user install ===" -ForegroundColor Cyan
Write-Host "Program : $InstallDir"
Write-Host "Data    : $DataDir"
Write-Host "Models  : $ModelsDir"
New-Item -ItemType Directory -Force -Path $InstallDir,$DataDir,$ModelsDir | Out-Null

# Copy only product files. projects/, developer state and all reparse points are excluded.
# runtime is allow-listed to OVMS binaries only, so runtime/*.json can never leak into a package.
Copy-LocalCoderProgramFiles -SourceRoot $Source -DestinationRoot $InstallDir -IncludeOvms

$installMeta = @{
    install_type = 'user'
    installed_at = [DateTimeOffset]::Now.ToUnixTimeSeconds()
    install_dir = $InstallDir
    data_dir = $DataDir
    models_dir = $ModelsDir
} | ConvertTo-Json
Set-Content -LiteralPath (Join-Path $InstallDir 'install.json') -Value $installMeta -Encoding UTF8

$launcher = @"
@echo off
setlocal
set "LOCALCODER_DATA_DIR=$DataDir"
set "LOCALCODER_MODELS_DIR=$ModelsDir"
set "LOCALCODER_PORTABLE=0"
set "PYTHONUTF8=1"
cd /d "$InstallDir"
py -3.12 -c "import sys" >nul 2>nul
if not errorlevel 1 (
  py -3.12 -m app.webui --root "$InstallDir" --start-model-server
) else (
  python -m app.webui --root "$InstallDir" --start-model-server
)
if errorlevel 1 pause
"@
Set-Content -LiteralPath (Join-Path $InstallDir 'LocalCoder.cmd') -Value $launcher -Encoding ASCII

# Convenience copies at install root; deployment/ remains the canonical source.
foreach ($name in @('UNINSTALL-LOCALCODER.ps1','FIRST-RUN-SETUP.ps1','UPDATE-LOCALCODER.ps1','BACKUP-LOCALCODER.ps1','RESTORE-LOCALCODER.ps1','DEPLOYMENT-COMMON.ps1')) {
    Copy-Item -LiteralPath (Join-Path $Source ("deployment\" + $name)) -Destination (Join-Path $InstallDir $name) -Force
}

$ws = New-Object -ComObject WScript.Shell
$startDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\LocalCoder'
New-Item -ItemType Directory -Force -Path $startDir | Out-Null
$sc = $ws.CreateShortcut((Join-Path $startDir 'LocalCoder.lnk'))
$sc.TargetPath = Join-Path $InstallDir 'LocalCoder.cmd'; $sc.WorkingDirectory = $InstallDir; $sc.Save()
if ($DesktopShortcut) {
    $desk = [Environment]::GetFolderPath('Desktop')
    $sc = $ws.CreateShortcut((Join-Path $desk 'LocalCoder.lnk'))
    $sc.TargetPath = Join-Path $InstallDir 'LocalCoder.cmd'; $sc.WorkingDirectory = $InstallDir; $sc.Save()
}

if (-not $SkipDependencies) {
    & (Join-Path $InstallDir 'FIRST-RUN-SETUP.ps1') -InstallRecommended -DataDir $DataDir -ModelsDir $ModelsDir
}
Write-Host "설치 완료. 사용자 데이터는 프로그램 폴더와 분리됩니다." -ForegroundColor Green
if ($Launch) { Start-Process -FilePath (Join-Path $InstallDir 'LocalCoder.cmd') }
