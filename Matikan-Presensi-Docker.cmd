@echo off
setlocal
pushd "%~dp0" || exit /b 1
py -3 "%~dp0scripts\windows-docker-edge.py" stop %*
set "RC=%ERRORLEVEL%"
popd
pause
exit /b %RC%
