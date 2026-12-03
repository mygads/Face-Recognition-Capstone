@echo off
setlocal
pushd "%~dp0" || exit /b 1
py -3 "%~dp0scripts\windows-docker-edge.py" setup %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" goto finish
py -3 "%~dp0scripts\windows-docker-edge.py" start
set "RC=%ERRORLEVEL%"
:finish
popd
pause
exit /b %RC%
