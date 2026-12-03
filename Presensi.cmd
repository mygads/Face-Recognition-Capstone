@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -File "%~dp0scripts\windows-operator.ps1"
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
