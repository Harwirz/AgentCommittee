@echo off
setlocal
cd /d "%~dp0"
call scripts\quantum.cmd
if errorlevel 1 goto noenv
"%CONDA_PREFIX%\python.exe" -m ruff check committee tests scripts
if errorlevel 1 goto failed
"%CONDA_PREFIX%\python.exe" -m pytest -q --tb=short
if errorlevel 1 goto failed
if not defined COMMITTEE_NONINTERACTIVE pause
exit /b 0
:noenv
echo Cannot activate Conda Quantum. Run from Anaconda Prompt.
:failed
if not defined COMMITTEE_NONINTERACTIVE pause
exit /b 1
