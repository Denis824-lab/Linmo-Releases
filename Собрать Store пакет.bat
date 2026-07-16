@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

if not exist "%~dp0dist\Lingo\Lingo.exe" (
    echo [Ошибка] Сначала запустите «Собрать приложение.bat».
    exit /b 1
)

"%~dp0venv\Scripts\python.exe" "%~dp0tools\build_store_package.py"
if errorlevel 1 (
    echo.
    echo Сборка Store-пакета завершилась с ошибкой.
    exit /b 1
)

echo.
echo Готово. Файл находится в release\store\
endlocal
pause
