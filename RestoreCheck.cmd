@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Missing project environment. See deploy\BACKUP.md.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -B -X utf8 -m deploy.restore_backup --summary
set "OUTCOME=%ERRORLEVEL%"
pause
exit /b %OUTCOME%
