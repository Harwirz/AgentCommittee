@echo off
setlocal
cd /d "%~dp0.."
call scripts\quantum.cmd
if errorlevel 1 goto noenv
"%CONDA_PREFIX%\python.exe" -m pip install --disable-pip-version-check -r dev\dependencies\requirements-dev.lock
if errorlevel 1 goto failed
"%CONDA_PREFIX%\python.exe" -m pip check
if errorlevel 1 goto failed
echo Agent Committee is ready. Double-click AgentCommittee.cmd.
if not defined COMMITTEE_NONINTERACTIVE pause
exit /b 0
:noenv
echo Cannot activate Conda Quantum. Run from Anaconda Prompt.
:failed
if not defined COMMITTEE_NONINTERACTIVE pause
exit /b 1
