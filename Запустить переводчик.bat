@echo off
setlocal EnableExtensions
cd /d "%~dp0" || (
    echo ERROR: Cannot open the application directory.
    exit /b 1
)

set "PYTHONW=%~dp0venv\Scripts\pythonw.exe"
set "PYTHON=%~dp0venv\Scripts\python.exe"
set "APP=%~dp0main.py"

if not exist "%PYTHONW%" (
    echo ERROR: Virtual-environment Python was not found.
    echo Expected: "%PYTHONW%"
    pause
    exit /b 1
)

echo Starting Lingo...
"%PYTHONW%" "%APP%"
if errorlevel 1 (
    echo.
    echo ERROR: Lingo did not start. Running with the console visible:
    "%PYTHON%" "%APP%"
    pause
)
endlocal
