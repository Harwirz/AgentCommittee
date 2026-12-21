@echo off
setlocal
cd /d "%~dp0..\.."
call scripts\quantum.cmd
if errorlevel 1 (
  echo Cannot activate Conda Quantum. Run from Anaconda Prompt.
) else (
  "%CONDA_PREFIX%\python.exe" -m committee lab-review
)
if not defined COMMITTEE_NONINTERACTIVE pause
