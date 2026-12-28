@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo Missing Everything development environment. See integrations\README.md.
  exit /b 1
)
".venv\Scripts\python.exe" -IB -X utf8 "integrations\check_longhun.py"
set "STATUS=%ERRORLEVEL%"
if /i not "%~1"=="--no-pause" pause
exit /b %STATUS%
