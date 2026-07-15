@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set /p APP_VERSION=<"%~dp0VERSION"
if "%APP_VERSION%"=="" (
    echo [Ошибка] Файл VERSION пуст. Укажите версию beta-сборки.
    exit /b 1
)

if not exist "%~dp0dist\Lingo\Lingo.exe" (
    echo [Ошибка] Сначала соберите приложение: "Собрать приложение.bat".
    exit /b 1
)

set ISCC=
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC (
    for /f "delims=" %%I in ('where ISCC.exe 2^>nul') do if not defined ISCC set "ISCC=%%I"
)
if not defined ISCC (
    echo [Ошибка] Не найден Inno Setup 6. Установите его с https://jrsoftware.org/isinfo.php
    echo Затем снова запустите этот файл.
    exit /b 1
)

if not exist "%~dp0release" mkdir "%~dp0release"
echo Собираем Lingo %APP_VERSION%...
"%ISCC%" /Qp /DAppVersion="%APP_VERSION%" "%~dp0installer\Lingo.iss"
if errorlevel 1 (
    echo [Ошибка] Inno Setup не смог собрать инсталлятор.
    exit /b 1
)

set "SETUP=%~dp0release\Lingo-Setup-%APP_VERSION%.exe"
echo.
echo Готово: %SETUP%
echo SHA-256:
certutil -hashfile "%SETUP%" SHA256
endlocal
pause
