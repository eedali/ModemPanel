@echo off
rem ModemPanel: standard launcher name, hands over to baslat.bat.
cd /d "%~dp0"
if defined CALISTIR_DRY goto :dry
call "%~dp0baslat.bat" %*
exit /b %errorlevel%
:dry
echo DRY: call "%~dp0baslat.bat" %*
exit /b 0
