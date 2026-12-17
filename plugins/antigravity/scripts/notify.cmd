@echo off
setlocal
if not exist "%LOCALAPPDATA%\AgentCommittee\demo\client.cmd" goto missing
if /I "%~1"=="listen" goto listen
if /I "%~1"=="hint" goto hint
exit /b 1
:listen
"%LOCALAPPDATA%\AgentCommittee\demo\client.cmd" listen
:hint
if not exist "%LOCALAPPDATA%\AgentCommittee\demo\hint-*.json" goto missing
"%LOCALAPPDATA%\AgentCommittee\demo\client.cmd" hint
:missing
if /I "%~1"=="hint" echo {}
exit /b 0
