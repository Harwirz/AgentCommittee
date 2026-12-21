@echo off
setlocal
cd /d "%~dp0.."
call scripts\quantum.cmd
if errorlevel 1 (
  echo Could not activate Conda Quantum.
  exit /b 1
)
"%CONDA_PREFIX%\python.exe" -m dev.tools.package %*
set "status=%ERRORLEVEL%"
if not defined COMMITTEE_NONINTERACTIVE pause
exit /b %status%
