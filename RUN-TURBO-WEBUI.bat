@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"

REM 인자를 주지 않으면 웹 UI가 마지막에 쓰던 작업 폴더를 그대로 복원한다.
REM 폴더는 실행 후에도 웹 UI의 [변경] 버튼으로 언제든 바꿀 수 있다.
set "PROJECT=%~1"
if "%PROJECT%"=="" set "PROJECT=."

REM 웹 UI를 먼저 띄우고 OVMS는 백그라운드에서 시작한다.
REM 이후 시작/중지/재시작/포트 변경은 상단 서버 제어 패널에서 할 수 있다.
echo.
echo Starting Web UI (model server state is shown in the UI header)...
py -3 -m app.webui --root "%PROJECT%" --start-model-server
if errorlevel 1 pause
