@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set "PY_EXE="
if exist "E:\conda\python.exe" set "PY_EXE=E:\conda\python.exe"
if not defined PY_EXE (
    for /f "delims=" %%I in ('where python 2^>nul') do if not defined PY_EXE set "PY_EXE=%%I"
)
if not defined PY_EXE (
    echo [ERROR] Python 3 not found. Please install Python 3 + Pillow.
    pause
    exit /b 1
)

echo Starting TC4 External Research Solver...
"%PY_EXE%" "%~dp0main.py" %*
if errorlevel 1 (
    echo.
    echo [ERROR] Program exited with code %errorlevel%
    pause
)
