@echo off
setlocal DisableDelayedExpansion
"%~dp0runtime\python.exe" -I -B "%~dp0runtime\main.py" %*
exit /b %errorlevel%
