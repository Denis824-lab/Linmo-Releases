@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo  Сборка приложения "Lingo" в .exe
echo ============================================================
echo.

echo [Brand] Generating Windows icon from assets\Icon.svg...
"%~dp0venv\Scripts\python.exe" "%~dp0make_icon.py"
if errorlevel 1 exit /b 1

set ICON=
set TESSERACT_ARGS=
if exist "%~dp0assets\icon.ico" set ICON=--icon "%~dp0assets\icon.ico"
if exist "%~dp0runtime\tesseract\tesseract.exe" set TESSERACT_ARGS=--add-binary "%~dp0runtime\tesseract\*;runtime\tesseract"
if not exist "%~dp0runtime\tesseract\tesseract.exe" (
    echo [OCR] Staging the local Tesseract runtime...
    "%~dp0venv\Scripts\python.exe" "%~dp0tools\stage_tesseract_runtime.py"
    if errorlevel 1 exit /b 1
    set TESSERACT_ARGS=--add-binary "%~dp0runtime\tesseract\*;runtime\tesseract"
)
if not exist "%~dp0assets\icon.ico" (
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
    %TESSERACT_ARGS% ^
    --add-data "%~dp0assets;assets" ^
    --add-data "%~dp0lingo\i18n\locales;lingo\i18n\locales" ^
    --add-data "%~dp0VERSION;." ^
    "%~dp0main.py"

echo.
if exist "%~dp0dist\Lingo\Lingo.exe" (
    echo ============================================================
    echo  Готово! Приложение здесь:
    echo  %~dp0dist\Lingo\Lingo.exe
    echo.
    echo  Можно создать ярлык этого файла на рабочем столе
    echo  ^(правой кнопкой по exe - Отправить - Рабочий стол^).
    echo ============================================================
) else (
    echo Сборка завершилась с ошибкой. Прокрутите вывод выше.
)
echo.
pause
