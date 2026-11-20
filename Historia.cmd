@echo off
rem Historia launcher: double-click in Explorer.
rem First run installs everything (visible window). Later runs make sure the
rem Python environment matches uv.lock, then open the window without a console.
rem Errors keep this window open so they can be read.

setlocal
cd /d "%~dp0"
title Historia
set "PYW=%~dp0.venv\Scripts\pythonw.exe"

if not exist "%PYW%" goto install
if not exist "%~dp0sidecar\node_modules" goto install
goto sync

:install
echo Setting up Historia for the first time. This takes a few minutes...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1"
if errorlevel 1 goto failed
goto launch

:sync
rem Fast when nothing changed; installs new dependencies after a code update.
rem With an NVIDIA GPU, keep NVIDIA's CUDA libraries (the "cuda" extra) installed:
rem without them transcription cannot use the GPU.
where uv >nul 2>nul
if errorlevel 1 goto launch
set "EXTRA="
where nvidia-smi >nul 2>nul
if not errorlevel 1 set "EXTRA=--extra cuda"
uv sync --frozen --quiet --inexact %EXTRA%
if errorlevel 1 goto failed

:launch
if not exist "%PYW%" goto failed
start "" "%PYW%" -m historia
exit /b 0

:failed
echo.
echo Historia could not start. Read the messages above, then see
echo docs\operator-guide.md (section 9, Troubleshooting).
echo Logs: %LOCALAPPDATA%\Historia\logs\historia.log
echo.
pause
exit /b 1
