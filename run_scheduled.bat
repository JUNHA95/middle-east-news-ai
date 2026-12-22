@echo off
setlocal
cd /d "%~dp0" || exit /b 1
"%~dp0.venv-minicheck\Scripts\python.exe" -X utf8 -B "%~dp0run_scheduled.py"
exit /b %ERRORLEVEL%
