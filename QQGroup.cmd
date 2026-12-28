@echo off
setlocal
cd /d "%~dp0"
start "" "%~dp0.venv\Scripts\pythonw.exe" -B -X utf8 "%~dp0integrations\server-qq\login.py"
