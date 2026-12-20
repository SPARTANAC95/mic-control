@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
start "" pythonw "%~dp0server.py" --browser
