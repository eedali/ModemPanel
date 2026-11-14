@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Paketler ilk açılışta ve requirements.txt değiştiğinde (yeniden) kurulur
fc /b requirements.txt ".venv\.kuruldu" >nul 2>&1
if errorlevel 1 (
  echo Paketler kuruluyor, biraz surebilir...
  if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv 2>nul || python -m venv .venv
  )
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt || (echo Kurulum basarisiz. & pause & exit /b 1)
  copy /y requirements.txt ".venv\.kuruldu" >nul
)
".venv\Scripts\python.exe" server.py %*
pause
