@echo off
setlocal
pushd "%~dp0" || exit /b 1
py -3 "%~dp0scripts\windows-native-edge.py" start
set "RC=%ERRORLEVEL%"
popd
if not "%RC%"=="0" pause
exit /b %RC%
