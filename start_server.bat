@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if "%PYTHON%"=="" set PYTHON=python
"%PYTHON%" run_server.py %*
endlocal
