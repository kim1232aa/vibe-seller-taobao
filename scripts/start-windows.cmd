@echo off
setlocal
pushd "%~dp0.." || exit /b 1
set "PY=.venv\Scripts\python.exe"
set "PORT=%~1"
if not defined PORT set "PORT=7777"
set "DEV="
if /I "%~2"=="--dev" set "DEV=--dev"
if not exist "%PY%" goto :missing
set "PYTHONUTF8=1"
"%PY%" -m app.desktop_launcher start "%PORT%" %DEV%
set "RESULT=%errorlevel%"
popd
if not "%RESULT%"=="0" pause
exit /b %RESULT%

:missing
echo [x] Missing %PY% in this checkout. 1>&2
popd
pause
exit /b 1
