@echo off
rem Starts Mic Control without a console window; closing the window keeps it in the tray.
cd /d "%~dp0"
python --version >nul 2>nul
if errorlevel 1 (
  echo Python is unavailable. Run setup.bat first.
  pause
  exit /b 1
)
start "" pythonw "%~dp0server.py"
