@echo off
setlocal
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"
set "PORT=8765"

if exist "%PY%" goto checkdeps

echo.
echo  ReadAloud - first run setup
echo  ---------------------------
echo  Creating a local Python environment (one time only)...
echo.

where uv >nul 2>nul
if %errorlevel%==0 (
    uv venv .venv --python 3.14
    if errorlevel 1 uv venv .venv
    if errorlevel 1 goto noenv
    uv pip install --python "%PY%" fastapi uvicorn pypdf python-docx python-multipart
    goto checkdeps
)

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -m venv .venv
    if errorlevel 1 goto noenv
) else (
    where python >nul 2>nul
    if errorlevel 1 goto nopython
    python -m venv .venv
    if errorlevel 1 goto noenv
)
"%PY%" -m pip install --upgrade pip
"%PY%" -m pip install fastapi uvicorn pypdf python-docx python-multipart
if errorlevel 1 goto nodeps

:checkdeps
"%PY%" -c "import fastapi, uvicorn, pypdf, docx, multipart" >nul 2>nul
if errorlevel 1 (
    echo  Installing missing Python packages...
    "%PY%" -m pip install fastapi uvicorn pypdf python-docx python-multipart
    if errorlevel 1 goto nodeps
)

echo.
echo  Starting ReadAloud on http://127.0.0.1:%PORT%
echo  Keep this window open. Close it to stop the reader.
echo.

start "" "http://127.0.0.1:%PORT%"
"%PY%" -m uvicorn server.main:app --host 127.0.0.1 --port %PORT%
goto end

:noenv
echo.
echo  Could not create the Python environment.
echo  Install Python 3.11+ from https://python.org and run this file again.
echo.
pause
exit /b 1

:nodeps
echo.
echo  Could not install the Python packages. Check your internet connection once,
echo  then run this file again. Everything after this point works offline.
echo.
pause
exit /b 1

:nopython
echo.
echo  Python was not found.
echo  Install it from https://python.org (tick "Add Python to PATH") and run this file again.
echo.
pause
exit /b 1

:end
echo.
echo  ReadAloud stopped.
pause
