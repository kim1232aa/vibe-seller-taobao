@echo off
rem Stop the vibe-seller server listening on PORT (default 7777).
rem Only the process that owns the LISTENING socket is stopped; an
rem unrelated program on another port is never touched.
setlocal enabledelayedexpansion
set "PORT=%~1"
if "%PORT%"=="" set "PORT=7777"

set "PID="
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /R /C:":%PORT% .*LISTENING"') do (
    set "PID=%%p"
    goto :found
)

:found
if "%PID%"=="" (
    echo Nothing is listening on port %PORT%.
    exit /b 0
)
echo Stopping PID %PID% (port %PORT%) ...
taskkill /PID %PID% /F >nul 2>&1
if errorlevel 1 (
    echo [x] Could not stop PID %PID% - run this as the same user, or check Task Manager.
    exit /b 1
)
echo Stopped.
