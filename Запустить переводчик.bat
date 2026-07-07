@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Запускаю переводчик...
"%~dp0venv\Scripts\pythonw.exe" "%~dp0main.py"
if errorlevel 1 (
    echo.
    echo Что-то пошло не так. Запускаю в режиме с сообщениями об ошибках:
    "%~dp0venv\Scripts\python.exe" "%~dp0main.py"
    pause
)
