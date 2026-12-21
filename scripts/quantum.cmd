@echo off
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONIOENCODING=utf-8"
if defined CONDA_PREFIX for %%D in ("%CONDA_PREFIX%") do if /I "%%~nxD"=="Quantum" if exist "%CONDA_PREFIX%\python.exe" if exist "%CONDA_PREFIX%\conda-meta\history" exit /b 0

rem Conda's cmd activator uses RANDOM for its temp file. Concurrent shells can share a seed.
if not defined TEMP exit /b 1
set "_AC_TEMP=%TEMP%"
set "_AC_TMP=%TMP%"
set "_AC_TRIES=0"
:allocate
set /a _AC_TRIES+=1 >nul
if %_AC_TRIES% GTR 16 exit /b 1
set "_AC_DIR=%_AC_TEMP%\AgentCommittee-activate-%RANDOM%-%RANDOM%"
mkdir "%_AC_DIR%" 2>nul
if errorlevel 1 goto allocate
set "TEMP=%_AC_DIR%"
set "TMP=%_AC_DIR%"
if defined _CONDA_ROOT if exist "%_CONDA_ROOT%\condabin\conda.bat" (
    call "%_CONDA_ROOT%\condabin\conda.bat" activate Quantum
    goto verify
)
rem Explorer and plugin processes may not inherit the Conda shell hook.
if exist "%USERPROFILE%\.conda\environments.txt" (
    for /f "usebackq delims=" %%D in ("%USERPROFILE%\.conda\environments.txt") do (
        if exist "%%D\condabin\conda.bat" if exist "%%D\Scripts\conda.exe" if exist "%%D\conda-meta\history" (
            call "%%D\condabin\conda.bat" activate Quantum
            goto verify
        )
    )
)
call conda activate Quantum
:verify
set "_AC_STATUS=%ERRORLEVEL%"
set "TEMP=%_AC_TEMP%"
set "TMP=%_AC_TMP%"
rem Remove only our own newly created directory, and only if empty.
rmdir "%_AC_DIR%" 2>nul
if not "%_AC_STATUS%"=="0" exit /b 1
if not defined CONDA_PREFIX exit /b 1
for %%D in ("%CONDA_PREFIX%") do if /I not "%%~nxD"=="Quantum" exit /b 1
if not exist "%CONDA_PREFIX%\python.exe" exit /b 1
if not exist "%CONDA_PREFIX%\conda-meta\history" exit /b 1
exit /b 0
