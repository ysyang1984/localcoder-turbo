param(
    [string]$Output = "",
    [switch]$IncludeOvms,
    [switch]$IncludeModels
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'DEPLOYMENT-COMMON.ps1')
$Version = (Get-Content (Join-Path $Root 'VERSION') -Raw).Trim()
if (-not $Output) { $Output = Join-Path $Root ("dist\LocalCoder-Portable-v$Version.zip") }
$stage = Join-Path $env:TEMP ("localcoder-portable-" + [guid]::NewGuid().ToString('N'))
$dest = Join-Path $stage 'LocalCoder'
New-Item -ItemType Directory -Force -Path $dest | Out-Null

Copy-LocalCoderProgramFiles -SourceRoot $Root -DestinationRoot $dest -IncludeOvms:([bool]$IncludeOvms) -IncludeModels:([bool]$IncludeModels) -Portable
New-Item -ItemType File -Force -Path (Join-Path $dest 'portable.flag') | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $dest 'data') | Out-Null
@'
@echo off
setlocal
set "LOCALCODER_PORTABLE=1"
set "PYTHONUTF8=1"
cd /d "%~dp0"
if not exist "%~dp0runtime\ovms" powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deployment\FIRST-RUN-SETUP.ps1" -InstallRecommended -DataDir "%~dp0data" -ModelsDir "%~dp0data\models"
if errorlevel 1 exit /b %errorlevel%
py -3.12 -c "import sys" >nul 2>nul
if not errorlevel 1 (py -3.12 -m app.webui --root "%~dp0" --start-model-server) else (python -m app.webui --root "%~dp0" --start-model-server)
if errorlevel 1 pause
'@ | Set-Content -LiteralPath (Join-Path $dest 'LocalCoder-Portable.cmd') -Encoding ASCII
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Output) | Out-Null
Compress-Archive -Path $dest -DestinationPath $Output -Force
Remove-Item $stage -Recurse -Force
Write-Host "Portable package: $Output" -ForegroundColor Green
