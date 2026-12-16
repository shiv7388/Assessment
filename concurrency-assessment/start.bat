@echo off
setlocal EnableExtensions
title Support Bot - launcher
cd /d "%~dp0"

rem ==================================================================
rem  Starts the backend API and the React frontend on this computer.
rem  First run: creates a Python virtual environment and installs
rem  dependencies (needs internet, takes a few minutes).
rem  Later runs: starts straight away.
rem  To stop: close the two server windows.
rem ==================================================================

set "ROOT=%~dp0"
set "BACKEND=%ROOT%backend"
set "FRONTEND=%ROOT%frontend"
set "API_PORT=8000"
set "WEB_PORT=5173"
set "WORKERS=3"
set "APP_URL=http://127.0.0.1:%WEB_PORT%"

echo.
echo  ==================================================
echo    Support Bot - Concurrency Lab  ^|  local start
echo  ==================================================
echo.

rem ---------------------------------------------------- checks --
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY (
    echo [ERROR] Python 3.11 or newer was not found.
    echo         Install it from https://www.python.org/downloads/
    echo         and tick "Add python.exe to PATH" during setup.
    goto :fail
)

where npm >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Node.js was not found.
    echo         Install the LTS version from https://nodejs.org/
    goto :fail
)

set "HAVE_CURL=0"
where curl >nul 2>&1 && set "HAVE_CURL=1"

rem ------------------------------------------- backend set-up --
if not exist "%BACKEND%\.venv\Scripts\python.exe" (
    echo [1/4] Creating Python virtual environment...
    %PY% -m venv "%BACKEND%\.venv"
    if errorlevel 1 goto :fail
) else (
    echo [1/4] Python virtual environment found.
)

if not exist "%BACKEND%\.venv\.deps-installed" (
    echo [2/4] Installing backend packages - first run only, please wait...
    "%BACKEND%\.venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
    "%BACKEND%\.venv\Scripts\python.exe" -m pip install -r "%BACKEND%\requirements.txt"
    if errorlevel 1 goto :fail
    echo installed> "%BACKEND%\.venv\.deps-installed"
) else (
    echo [2/4] Backend packages already installed.
)

rem ------------------------------------------ frontend set-up --
if not exist "%FRONTEND%\node_modules" (
    echo [3/4] Installing frontend packages - first run only, please wait...
    pushd "%FRONTEND%"
    call npm install --no-audit --no-fund
    if errorlevel 1 (
        popd
        goto :fail
    )
    popd
) else (
    echo [3/4] Frontend packages already installed.
)

rem ------------------------------------------------- start API --
echo [4/4] Starting servers...
call :is_listening %API_PORT%
if "%LISTENING%"=="1" (
    echo       Port %API_PORT% is already in use - assuming the API is already running.
) else (
    start "Support Bot API - port %API_PORT% - close to stop" /D "%BACKEND%" cmd /k .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port %API_PORT% --workers %WORKERS%
)

rem -------------------------------------------- start frontend --
rem Vite forwards /api calls to the backend. 127.0.0.1 avoids the
rem localhost / IPv6 mix-up that Node can hit on Windows.
set "VITE_API_TARGET=http://127.0.0.1:%API_PORT%"
call :is_listening %WEB_PORT%
if "%LISTENING%"=="1" (
    echo       Port %WEB_PORT% is already in use - assuming the frontend is already running.
) else (
    start "Support Bot Frontend - port %WEB_PORT% - close to stop" /D "%FRONTEND%" cmd /k npm run dev -- --host 127.0.0.1 --port %WEB_PORT% --strictPort
)

rem ------------------------------------------ wait and open UI --
echo       Waiting for the API on port %API_PORT%...
call :wait_for "http://127.0.0.1:%API_PORT%/api/v1/health" 60
echo       Waiting for the frontend on port %WEB_PORT%...
call :wait_for "%APP_URL%" 60

start "" "%APP_URL%"

echo.
echo  --------------------------------------------------
echo    App:       %APP_URL%
echo    API docs:  http://127.0.0.1:%API_PORT%/docs
echo    Backend:   %WORKERS% worker processes, SQLite in backend\data
echo.
echo    To stop: close the "Support Bot API" and
echo    "Support Bot Frontend" windows.
echo  --------------------------------------------------
echo.
pause
exit /b 0

rem ============================================== subroutines ==
:is_listening
set "LISTENING=0"
netstat -ano | findstr /R /C:":%~1 .*LISTENING" >nul 2>&1 && set "LISTENING=1"
exit /b 0

:wait_for
rem %1 = url, %2 = max seconds
if "%HAVE_CURL%"=="0" (
    timeout /t 10 /nobreak >nul
    exit /b 0
)
set /a "_tries=0"
:wait_loop
curl -s -f -o nul "%~1" >nul 2>&1 && exit /b 0
set /a "_tries+=1"
if %_tries% geq %~2 (
    echo       [WARN] %~1 did not answer after %~2 seconds - check the server windows for errors.
    exit /b 1
)
timeout /t 1 /nobreak >nul
goto :wait_loop

:fail
echo.
echo [FAILED] Setup did not complete. Read the messages above, fix the problem, then run start.bat again.
echo.
pause
exit /b 1
