@echo off
setlocal
set "PYTHONIOENCODING=utf-8"
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Skill Python environment is not ready.
  echo Run: powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap.ps1"
  exit /b 3
)
"%~dp0.venv\Scripts\python.exe" "%~dp0scripts\dv.py" %*
exit /b %ERRORLEVEL%
