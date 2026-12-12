@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title ULTRON Web
color 0B
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo.
echo   #   # #     #####  ####  #   #
echo   #   # #       #   #   # ##  #
echo   #   # #       #   ####  # # #
echo   #   # #       #   #  #  #  ##
echo    ###  #####   #   #   # #   #
echo.
echo   ULTRON - starting the web server...
echo.

rem --- Already running? Just open it. -----------------------------------------
powershell -NoProfile -Command "try { $null = Invoke-WebRequest -UseBasicParsing 'http://127.0.0.1:8000/' -TimeoutSec 2; exit 0 } catch { exit 1 }"
if not errorlevel 1 (
    start "" "http://127.0.0.1:8000"
    timeout /t 2 >nul
    exit /b 0
)

rem --- Ensure uv -------------------------------------------------------------
where uv >nul 2>nul
if errorlevel 1 (
    echo   Installing uv...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    set "PATH=%USERPROFILE%\.local\bin;%PATH%"
    where uv >nul 2>nul || goto :no_uv
)

rem --- Ensure environment ----------------------------------------------------
if not exist ".venv\Scripts\ultron.exe" (
    echo   First run: installing Python dependencies. This can take a few minutes...
    call uv sync --extra desktop --extra ultron-desktop --extra voice --extra browser --extra inference-google --extra dev --group desktop-native
    if errorlevel 1 goto :failed
)

rem --- Ensure interface build ------------------------------------------------
if not exist "src\ultron\server\static\index.html" (
    where npm.cmd >nul 2>nul || goto :no_node
    pushd frontend
    call npm.cmd install --no-audit --no-fund
    if errorlevel 1 (popd & goto :failed)
    call npm.cmd run build
    if errorlevel 1 (popd & goto :failed)
    popd
)

rem --- Ensure local model ----------------------------------------------------
where ollama >nul 2>nul
if not errorlevel 1 (
    ollama list 2>nul | findstr /C:"qwen3.5:2b" >nul
    if errorlevel 1 ollama pull qwen3.5:2b
)

rem --- Start ----------------------------------------------------------------
call uv run --no-sync ultron stop >nul 2>nul
start "" "http://127.0.0.1:8000"
echo.
echo   ULTRON is live at http://127.0.0.1:8000
echo   Close this window to shut ULTRON down.
echo.
call uv run --no-sync ultron serve --host 127.0.0.1 --port 8000
if errorlevel 1 goto :failed
exit /b 0

:no_uv
echo   [ERROR] Install uv from https://docs.astral.sh/uv/ and retry.
pause
exit /b 1

:no_node
echo   [ERROR] Install Node.js LTS from https://nodejs.org/ and retry.
pause
exit /b 1

:failed
echo.
echo   [ERROR] ULTRON failed to start. Server log: %USERPROFILE%\.openjarvis\server.log
pause
exit /b 1


