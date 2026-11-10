@echo off
rem Opens the Sound Modes Player (starts Mic Control in the tray if it is not running).
cd /d "%~dp0"
python --version >nul 2>nul
if errorlevel 1 (
  echo Python is unavailable. Run setup.bat first.
  pause
  exit /b 1
)
start "" pythonw "%~dp0server.py" --player
