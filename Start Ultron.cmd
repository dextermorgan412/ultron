@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title ULTRON
set "PYTHONUTF8=1"

rem --- First-run setup --------------------------------------------------------
if not exist ".venv\Scripts\pythonw.exe" (
    echo   First run: installing ULTRON dependencies. This can take a few minutes...
    where uv >nul 2>nul
    if errorlevel 1 (
        echo   Installing uv...
        powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
        set "PATH=%USERPROFILE%\.local\bin;%PATH%"
    )
    call uv sync --extra desktop --extra ultron-desktop --extra voice --extra browser --extra inference-google --extra dev --group desktop-native
    if errorlevel 1 goto :failed

    if not exist "src\ultron\server\static\index.html" (
        where npm.cmd >nul 2>nul || goto :no_node
        pushd frontend
        call npm.cmd install --no-audit --no-fund
        if errorlevel 1 (popd & goto :failed)
        call npm.cmd run build
        if errorlevel 1 (popd & goto :failed)
        popd
    )

    where ollama >nul 2>nul
    if not errorlevel 1 (
        ollama list 2>nul | findstr /C:"qwen3.5:2b" >nul
        if errorlevel 1 (
            echo   Downloading the local model qwen3.5:2b ^(one time, ~2.7 GB^)...
            ollama pull qwen3.5:2b
        )
    )
)

rem --- Launch the ULTRON desktop app (tray + floating orb + HUD) --------------
rem Starts the background server first if it is not running.
start "" ".venv\Scripts\pythonw.exe" -m ultron.ultron_desktop --open
exit /b 0

:no_node
echo.
echo   [ERROR] Node.js / npm is required to build the interface.
echo   Install Node.js LTS from https://nodejs.org/ and run this file again.
pause
exit /b 1

:failed
echo.
echo   [ERROR] ULTRON setup failed. The message above shows why.
pause
exit /b 1


