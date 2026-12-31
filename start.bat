@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Packages are installed at the first start and again whenever requirements.txt changes
fc /b requirements.txt ".venv\.installed" >nul 2>&1
if errorlevel 1 (
  echo Installing packages, this can take a minute...
  if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv 2>nul || py -3 -m venv .venv 2>nul || python -m venv .venv
  )
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || (echo Installation failed. Python 3.11 or later is needed. & pause & exit /b 1)
  copy /y requirements.txt ".venv\.installed" >nul
)
".venv\Scripts\python.exe" server.py %*
pause
