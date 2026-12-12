@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Build AI_Assistant.exe
cd /d "%~dp0"

rem ===============================================================
rem  Сборка AI_Assistant.exe (Windows only)
rem    build.bat             один exe: dist\AI_Assistant.exe
rem    build.bat clean       то же, но с очисткой build\ и dist\
rem    build.bat folder      папка dist\AI_Assistant\ (быстрее старт)
rem    build.bat clean folder
rem ===============================================================

set "CLEAN="
set "PYI_ARG=--onefile"
:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="clean" set "CLEAN=1"
if /i "%~1"=="folder" set "PYI_ARG=--onedir"
if /i "%~1"=="onedir" set "PYI_ARG=--onedir"
if /i "%~1"=="onefile" set "PYI_ARG=--onefile"
shift
goto parse_args
:args_done

echo [1/5] Проверяю Python...
set "PY="
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if not defined PY (
    where python >nul 2>nul
    if not errorlevel 1 set "PY=python"
)
if not defined PY (
    echo.
    echo [ОШИБКА] Python не найден. Установите Python 3.11+:
    echo https://www.python.org/downloads/windows/
    goto :fail
)

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
    echo [ОШИБКА] Нужен Python 3.11 или новее:
    %PY% -V
    goto :fail
)

echo [2/5] Виртуальное окружение...
if not exist ".venv\Scripts\python.exe" (
    echo       Создаю .venv ...
    %PY% -m venv .venv
    if errorlevel 1 goto :fail
)
set "VPY=.venv\Scripts\python.exe"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"

echo [3/5] Зависимости...
"%VPY%" -c "import mss, PIL, pynput, pystray, customtkinter, dotenv" >nul 2>nul
if errorlevel 1 (
    echo       Ставлю requirements.txt ...
    "%VPY%" -m pip install --upgrade pip >nul
    "%VPY%" -m pip install -r requirements.txt
    if errorlevel 1 goto :fail
)
"%VPY%" -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo       Ставлю PyInstaller ...
    "%VPY%" -m pip install pyinstaller
    if errorlevel 1 goto :fail
)

if defined CLEAN (
    echo [4/5] Чищу build\ и dist\ ...
    if exist "build" rmdir /s /q "build"
    if exist "dist" rmdir /s /q "dist"
) else (
    echo [4/5] Без очистки ^(build.bat clean - полная пересборка^).
)

echo [5/5] Собираю exe, это занимает 1-3 минуты ...
echo.
if defined PYI_ARG (
    "%VPY%" build_exe.py %PYI_ARG%
) else (
    "%VPY%" build_exe.py
)
if errorlevel 1 goto :fail

echo.
if /i "%PYI_ARG%"=="--onefile" (
    if exist "dist\AI_Assistant.exe" (
        for %%F in ("dist\AI_Assistant.exe") do echo Готово: %%~fF  ^(%%~zF байт^)
        echo Один файл: dist\AI_Assistant.exe. Рядом автоматически создадутся
        echo config.json, logs\ и history.jsonl при первом запуске.
        start "" explorer "dist"
        exit /b 0
    )
) else (
    if exist "dist\AI_Assistant\AI_Assistant.exe" (
        for %%F in ("dist\AI_Assistant\AI_Assistant.exe") do echo Готово: %%~fF  ^(%%~zF байт^)
        echo Папка dist\AI_Assistant - копируйте её целиком ^(exe + _internal + config.json^).
        echo Запустите dist\AI_Assistant\AI_Assistant.exe.
        start "" explorer "dist\AI_Assistant"
        exit /b 0
    )
)

echo [ОШИБКА] exe не найден в dist\. Смотрите вывод PyInstaller выше.
goto :fail


:fail
echo.
echo Сборка прервана. Частые причины:
echo  * нет интернета для pip;
echo  * проект лежит на сетевой папке ^(Z:\ ^) - скопируйте на C:\ и повторите;
echo  * антивирус удалил результат.
pause
exit /b 1
