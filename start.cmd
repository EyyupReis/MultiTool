@echo off
rem MultiTool 3.0.0 baslaticisi (Windows)
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (call setup.cmd & exit /b)
".venv\Scripts\python.exe" launch.py %*
if errorlevel 1 pause
