@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "from websockets.asyncio.client import connect; import win32crypt" >nul 2>nul
  if not errorlevel 1 goto start
)
where uv >nul 2>nul
if errorlevel 1 (
  echo Install uv first. See README.md.
  pause
  exit /b 1
)
uv sync --frozen --no-dev --python 3.12
if errorlevel 1 (
  pause
  exit /b 1
)
:start
".venv\Scripts\python.exe" -X utf8 run.py --open %*
if errorlevel 1 pause
