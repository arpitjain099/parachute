@echo off
rem Parachute command line on Windows. First time: powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
setlocal
set "DIR=%~dp0"
set "PY=%DIR%.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Parachute isn't installed yet. Run: powershell -ExecutionPolicy Bypass -File "%DIR%scripts\setup.ps1"
  exit /b 1
)
cd /d "%DIR%"
"%PY%" -m prototype %*
