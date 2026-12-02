@echo off
rem MultiTool 3.0.0 kurucusu (Windows). Secenekler: -Reinstall -Offline -NoBrowser
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
pause
