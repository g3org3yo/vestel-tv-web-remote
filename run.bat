@echo off
title Vestel TV Web Remote
cd /d "%~dp0"

set PY=
where python >nul 2>&1 && set PY=python
if not defined PY where py >nul 2>&1 && set PY=py
if not defined PY (
    echo.
    echo  [ERROR] Python 3.9+ not found in PATH.
    echo  Install it from https://www.python.org/downloads/ and run this again.
    echo.
    pause
    exit /b 1
)

%PY% -c "import websockets" >nul 2>&1
if errorlevel 1 (
    echo Installing the one dependency ^(websockets^)...
    %PY% -m pip install --quiet --disable-pip-version-check websockets
)

echo.
echo  Starting the remote - the browser opens by itself.
echo  Keep this window open; closing it stops the remote.
echo.

%PY% vestel_remote.py --open

echo.
echo  Remote stopped. Press any key to close.
pause >nul
