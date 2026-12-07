@echo off
setlocal
set "PYTHONUTF8=1"
if exist "%~dp0.venv\Scripts\python.exe" (
    set "NEMO_PYTHON=%~dp0.venv\Scripts\python.exe"
    goto run
)
if exist "%~dp0.tools\python\python.exe" (
    set "NEMO_PYTHON=%~dp0.tools\python\python.exe"
    goto run
)
where python >nul 2>nul
if errorlevel 1 (
    echo Nemo: Python runtime not found. See README.md for installation instructions. 1>&2
    exit /b 1
)
set "NEMO_PYTHON=python"
:run
"%NEMO_PYTHON%" "%~dp0interfaces\cli.py" %*
exit /b %errorlevel%
