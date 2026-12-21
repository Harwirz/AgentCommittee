@echo off
setlocal
cd /d "%~dp0"
call scripts\quantum.cmd
if errorlevel 1 (
  echo Could not activate Conda Quantum. Please check your Python installation.
  pause
  exit /b 1
)
start "" "%CONDA_PREFIX%\pythonw.exe" -m committee open
