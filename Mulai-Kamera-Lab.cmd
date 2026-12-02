@echo off
setlocal
cd /d "%~dp0"
py -3 scripts\restart-windows-edge.py --lab-camera
set "PRESENSI_EXIT=%errorlevel%"
if not "%PRESENSI_EXIT%"=="0" pause
exit /b %PRESENSI_EXIT%
