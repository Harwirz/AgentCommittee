@echo off
setlocal
cd /d "%~dp0..\.."
call scripts\quantum.cmd
if errorlevel 1 exit /b 1
"%CONDA_PREFIX%\python.exe" -m committee sidecar
exit /b %ERRORLEVEL%
