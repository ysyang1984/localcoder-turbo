@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deployment\INSTALL-LOCALCODER.ps1" -DesktopShortcut
if errorlevel 1 pause
