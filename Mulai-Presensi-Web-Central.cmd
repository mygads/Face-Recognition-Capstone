@echo off
cd /d "%~dp0"
py -3 scripts/start-local.py --profile web-central
pause
