@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" goto install
where uv >nul 2>nul
if errorlevel 1 (
  echo Install uv first. See README.md.
  pause
  exit /b 1
)
uv sync --frozen --no-dev --python 3.12
if errorlevel 1 goto failed
:install
if exist "models\llama\llama-server.exe" goto weights
".venv\Scripts\python.exe" -X utf8 tools\fetch_runtime.py
if errorlevel 1 goto failed
:weights
".venv\Scripts\python.exe" -X utf8 tools\fetch_weights.py
if errorlevel 1 goto failed
echo Model ready. Start Personal.cmd or Everything.cmd.
pause
exit /b 0
:failed
echo Model installation failed. See README.md.
pause
exit /b 1
