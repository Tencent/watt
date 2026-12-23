@echo off
REM ============================================================
REM  WATT Community 0.5 Build Tool
REM  GUI: double-click (pythonw). CLI: build.bat --cli
REM  Default build produces a per-user installer and a portable ZIP.
REM ============================================================
setlocal
cd /d "%~dp0"

set "PY="
if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
    set "PY=%LocalAppData%\Programs\Python\Python312\python.exe"
)
if not defined PY (
    for /f "delims=" %%I in ('where python 2^>nul') do (
        set "PY=%%I"
        goto :found_py
    )
)
:found_py
if not defined PY (
    echo [Error] Python not found. Install Python 3.10+ and retry.
    pause
    exit /b 1
)

if "%~1"=="" (
    set "PYTHONW=%PY:python.exe=pythonw.exe%"
    if exist "%PYTHONW%" (
        start "" "%PYTHONW%" "%~dp0build_tool.py"
        endlocal
        exit /b 0
    )
)

"%PY%" "%~dp0build_tool.py" %*
set "ERR=%ERRORLEVEL%"
endlocal & exit /b %ERR%
