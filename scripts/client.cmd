@echo off
setlocal
cd /d "%~dp0.."
call scripts\quantum.cmd <nul >nul 2>&1
if errorlevel 1 exit /b 1
if /I "%~1"=="hint" goto hint
if /I "%~1"=="listen" goto listen
exit /b 1
:hint
"%CONDA_PREFIX%\python.exe" -m committee hint
exit /b %ERRORLEVEL%
:listen
"%CONDA_PREFIX%\python.exe" -m committee listen
exit /b %ERRORLEVEL%
