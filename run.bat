@echo off
setlocal EnableExtensions
chcp 65001 >nul
title AI Assistant (test-solver-v2)
cd /d "%~dp0"

rem ===============================================================
rem  AI Assistant - запуск на Windows
rem
rem    run.bat          тихий запуск лаунчера (без окна консоли)
rem    run.bat debug    запуск с консолью и полными логами
rem
rem  Скрипт сам: находит Python 3.11+, создаёт .venv, ставит
rem  зависимости из requirements.txt и кладёт config.json рядом
rem  с исходниками (если его ещё нет).
rem ===============================================================

echo [1/4] Проверяю Python...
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
    echo [ОШИБКА] Python не найден.
    echo Установите Python 3.11+ с https://www.python.org/downloads/windows/
    echo При установке включите галочку "Add python.exe to PATH".
    goto :fail
)

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
    echo.
    echo [ОШИБКА] Нужен Python 3.11 или новее. Найден:
    %PY% -V
    goto :fail
)

echo [2/4] Проверяю виртуальное окружение...
if not exist ".venv\Scripts\python.exe" (
    echo       Создаю .venv ...
    %PY% -m venv .venv
    if errorlevel 1 goto :fail
)
set "VPY=.venv\Scripts\python.exe"
set "VPYW=.venv\Scripts\pythonw.exe"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"

echo [3/4] Проверяю зависимости...
"%VPY%" -c "import mss, PIL, pynput, pystray, customtkinter, dotenv" >nul 2>nul
if errorlevel 1 (
    echo       Устанавливаю пакеты из requirements.txt ^(нужен интернет^) ...
    "%VPY%" -m pip install --upgrade pip >nul
    "%VPY%" -m pip install -r requirements.txt
    if errorlevel 1 goto :fail
)

if not exist "config.json" (
    if exist "config.example.json" (
        copy /y "config.example.json" "config.json" >nul
        echo       Создан config.json из config.example.json.
    )
)

if /i "%~1"=="debug" goto :debug
goto :run


:run
echo [4/4] Запускаю лаунчер...
if exist "%VPYW%" (
    start "" "%VPYW%" gui_launcher.py
) else (
    start "" "%VPY%" gui_launcher.py
)
echo.
echo Готово. Лаунчер открыт в отдельном окне.
echo Вставьте ключ sk-... и нажмите Test API, затем Launch.
echo После Launch приложение живет в трее: правый клик по иконке - Settings / Exit.
echo Повторный запуск не создаст вторую копию - откроет настройки уже запущенной.
echo Логи пишутся в папку logs\ (app.log - всё, error.log - ошибки).
timeout /t 5 >nul
exit /b 0


:debug
echo [4/4] Запуск в режиме отладки, консоль останется открытой...
echo.
"%VPY%" gui_launcher.py
set "RC=%errorlevel%"
echo.
echo Приложение завершено. Код выхода: %RC%
pause
exit /b %RC%


:fail
echo.
echo Запуск прерван из-за ошибки выше.
echo Подробности: logs\error.log и logs\app.log рядом с этим файлом.
pause
exit /b 1
