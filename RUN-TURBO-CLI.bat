@echo off
setlocal
cd /d "%~dp0"
set "PROJECT=%~1"
if "%PROJECT%"=="" set "PROJECT=%CD%"

powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp002-START-OVMS.ps1"
if errorlevel 1 (
  echo.
  echo [ERROR] OVMS start failed.
  pause
  exit /b 1
)

echo.
echo Waiting for local model server...
:WAIT
powershell.exe -NoProfile -Command "try { Invoke-RestMethod http://127.0.0.1:8000/v1/models -TimeoutSec 2 ^| Out-Null; exit 0 } catch { exit 1 }"
if errorlevel 1 (
  timeout /t 2 /nobreak >nul
  goto WAIT
)

py -3.12 -m app.cli --root "%PROJECT%" --profile turbo
if errorlevel 1 pause
