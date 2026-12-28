@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "from websockets.asyncio.client import connect; import win32crypt, segno" >nul 2>nul
  if not errorlevel 1 goto start
)
uv sync --frozen --no-dev --python 3.12
if errorlevel 1 (
  pause
  exit /b 1
)
:start
if exist "data\server.json" (
  ".venv\Scripts\python.exe" -X utf8 run.py --personal --open-qq
  if errorlevel 1 pause
  exit /b
)
".venv\Scripts\python.exe" -X utf8 -m everything.qq_config
if errorlevel 1 pause
