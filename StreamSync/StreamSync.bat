@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo First run: setting things up...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
    pause
)
start "" ".venv\Scripts\pythonw.exe" "%~dp0streamsync.py"
