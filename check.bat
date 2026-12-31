@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (echo Run start.bat once first, it installs what is needed. & pause & exit /b 1)
".venv\Scripts\python.exe" check.py %*
pause
