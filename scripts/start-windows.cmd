@echo off
rem Start vibe-seller on Windows (double-click, or a desktop shortcut).
rem
rem   start-windows.cmd           start on 7777 and open the browser
rem   start-windows.cmd 8080      use another port
rem   start-windows.cmd 7777 --dev   DEBUG logs
rem
rem The macOS/Linux entrypoint is start.sh; this file is the same launch
rem without bash, so the desktop shortcut has something to point at.
setlocal enabledelayedexpansion
chcp 65001 >nul
set "SCRIPT_DIR=%~dp0"
set "REPO_DIR=%SCRIPT_DIR%.."
pushd "%REPO_DIR%" || exit /b 1

set "PORT=%~1"
if "%PORT%"=="" set "PORT=7777"
set "DEV_MODE="
if /I "%~2"=="--dev" set "DEV_MODE=1"

set "PY=%REPO_DIR%\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [x] .venv not found: %PY%
    echo     Create it first with install.sh / uv venv --python ">=3.11" .venv
    pause
    exit /b 1
)

rem Already running? Just open the UI instead of starting a second copy.
powershell -NoProfile -Command "if((Test-NetConnection -ComputerName 127.0.0.1 -Port %PORT% -InformationLevel Quiet -WarningAction SilentlyContinue)){exit 0}else{exit 1}" >nul 2>&1
if not errorlevel 1 (
    echo vibe-seller is already running on port %PORT% - opening it.
    start "" "http://127.0.0.1:%PORT%/"
    exit /b 0
)

rem Build the SPA only when it is missing: a rebuild on every launch would
rem make the shortcut feel broken for a minute.
if not exist "%REPO_DIR%\frontend\dist\index.html" (
    echo Building frontend ...
    where pnpm >nul 2>&1 && (pushd frontend & call pnpm install & call pnpm build & popd)
)
if not exist "%REPO_DIR%\frontend\dist\index.html" (
    echo [!] frontend/dist is missing; the API will work but the UI will not load.
)

if not exist "%REPO_DIR%\logs" mkdir "%REPO_DIR%\logs"
set "LOG=%REPO_DIR%\logs\backend_stdout_%PORT%.log"
if defined DEV_MODE (
    set "LOG_LEVEL=DEBUG"
    set "AGENT_DEBUG=1"
    echo Dev mode: LOG_LEVEL=DEBUG, AGENT_DEBUG=1
)

echo Starting vibe-seller on port %PORT% ...
set "LOG_DIR=%REPO_DIR%\logs"
set "BACKEND_PORT=%PORT%"
start "" /b "%PY%" -m uvicorn app.main:app --host 0.0.0.0 --port %PORT% >> "%LOG%" 2>&1

rem Poll /api/health (loopback probe; --noproxy so a proxy env cannot
rem hijack 127.0.0.1).
set "HEALTHY="
for /L %%i in (1,1,40) do (
    curl -fsS --noproxy "*" -o nul --max-time 2 "http://127.0.0.1:%PORT%/api/health" >nul 2>&1
    if not errorlevel 1 (
        set "HEALTHY=1"
        goto :healthy
    )
    ping -n 2 127.0.0.1 >nul
)

echo [x] Server did not become healthy on :%PORT%.
echo     Last 20 lines of %LOG%:
powershell -NoProfile -Command "Get-Content -Tail 20 '%LOG%'"
pause
exit /b 1

:healthy
echo vibe-seller is running: http://127.0.0.1:%PORT%/
echo Logs: %LOG%
rem ping, not `timeout`: a coreutils timeout.exe earlier on PATH
rem would be picked instead of the Windows one.
ping -n 3 127.0.0.1 >nul
start "" "http://127.0.0.1:%PORT%/"
