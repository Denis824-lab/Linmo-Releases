@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo  Сборка приложения "Lingo" в .exe
echo ============================================================
echo.

set ICON=
if exist "%~dp0icon.ico" set ICON=--icon "%~dp0icon.ico"
if not exist "%~dp0icon.ico" (
    echo [подсказка] Файл icon.ico не найден - exe будет со стандартной иконкой.
    echo            Нарисуйте icon.png и запустите "Сделать иконку.bat".
    echo.
)

"%~dp0venv\Scripts\python.exe" -m PyInstaller ^
    --noconfirm ^
    --windowed ^
    --name "Lingo" ^
    %ICON% ^
    --collect-all keyboard ^
    --add-data "%~dp0assets;assets" ^
    "%~dp0main.py"

echo.
if exist "%~dp0dist\Lingo\Lingo.exe" (
    echo ============================================================
    echo  Готово! Приложение здесь:
    echo  %~dp0dist\Lingo\Lingo.exe
    echo.
    echo  Можно создать ярлык этого файла на рабочем столе
    echo  (правой кнопкой по exe - Отправить - Рабочий стол).
    echo ============================================================
) else (
    echo Сборка завершилась с ошибкой. Прокрутите вывод выше.
)
echo.
pause
