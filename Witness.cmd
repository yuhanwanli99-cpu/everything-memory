@echo off
setlocal
cd /d "%~dp0"
if /i "%~1"=="start" goto launch
if /i "%~1"=="stop" goto pausehint
".venv\Scripts\python.exe" -IB -X utf8 deploy\ha_companion.py status
echo.
echo [1] Start / resume     [2] Pause     [3] Exit
choice /C 123 /N /M "Everything HA > "
if errorlevel 3 exit /b 0
if errorlevel 2 goto pausehint
:launch
".venv\Scripts\python.exe" -IB -X utf8 deploy\ha_companion.py start
exit /b %ERRORLEVEL%
:pausehint
".venv\Scripts\python.exe" -IB -X utf8 deploy\ha_companion.py stop
exit /b %ERRORLEVEL%
