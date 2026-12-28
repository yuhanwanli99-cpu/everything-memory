@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run Everything.cmd first to prepare Python.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -X utf8 tools\check_go.py
pause
