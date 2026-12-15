@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
python --version >nul 2>nul
if errorlevel 1 (
  echo Python is unavailable. Run setup.bat first.
  pause
  exit /b 1
)
rem A second process would just reveal the old app. Detect an older running copy first.
python -c "import socket,sys,urllib.request as u; s=socket.socket(); s.settimeout(1); running=s.connect_ex(('127.0.0.1',47820))==0; s.close(); sys.exit(0) if not running else u.urlopen('http://127.0.0.1:47820/studio.css',timeout=2).close()" >nul 2>nul
if errorlevel 1 (
  echo Quit the older Mic Control from its tray icon, then open Studio again.
  pause
  exit /b 1
)
call "%~dp0Mic Control.bat"
exit /b %errorlevel%
