@echo off
setlocal DisableDelayedExpansion
set "account=%LOCALAPPDATA%\AgentCommittee\main"
if not exist "%account%\client.cmd" set "account=%LOCALAPPDATA%\AgentCommittee\demo"
if not exist "%account%\client.cmd" goto missing
if /I "%~1"=="listen" goto listen
if /I "%~1"=="hint" goto hint
exit /b 1
:listen
"%account%\client.cmd" listen
:hint
if not exist "%account%\hint-*.json" goto missing
"%account%\client.cmd" hint
:missing
if /I "%~1"=="hint" echo {}
exit /b 0
