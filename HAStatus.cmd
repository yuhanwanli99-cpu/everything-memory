@echo off
setlocal
cd /d "%~dp0"
".venv\Scripts\python.exe" -B -X utf8 -m deploy.ha_status
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
