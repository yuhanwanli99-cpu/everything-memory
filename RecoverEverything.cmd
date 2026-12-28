@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Missing project environment. See deploy\RECOVERY.md.
  pause
  exit /b 1
)
if exist "data\ha.json" (
  ".venv\Scripts\python.exe" -B -X utf8 -m deploy.ha_status
) else (
  ".venv\Scripts\python.exe" -B -X utf8 -m deploy.dr_windows --activate
)
set "OUTCOME=%ERRORLEVEL%"
pause
exit /b %OUTCOME%
