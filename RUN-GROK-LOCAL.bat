@echo off
setlocal
cd /d "%~dp0"
set "PACKAGE=%CD%"
set "PROJECT=%~1"
if "%PROJECT%"=="" set "PROJECT=%CD%"

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%PACKAGE%\02-START-OVMS.ps1"
if errorlevel 1 (
  echo [ERROR] OVMS start failed.
  pause
  exit /b 1
)

:WAIT
powershell.exe -NoProfile -Command "try { Invoke-RestMethod http://127.0.0.1:8000/v1/models -TimeoutSec 2 ^| Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
  timeout /t 2 /nobreak >nul
  goto WAIT
)

cd /d "%PROJECT%"
grok -m local-qwen-coder
if errorlevel 1 pause
