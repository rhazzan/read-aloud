@echo off
setlocal
rem PowerShell alias for read_aloud-start. The bash wrapper lives beside this file.
set "ROOT=%~dp0.."
set "PY=%ROOT%\.venv\Scripts\python.exe"
if not exist "%PY%" (
    where python >nul 2>nul
    if errorlevel 1 (
        echo ReadAloud: no Python found. Run start.bat once to finish setup. >&2
        exit /b 1
    )
    set "PY=python"
)
"%PY%" "%ROOT%\server\launch.py" %*
exit /b %ERRORLEVEL%
