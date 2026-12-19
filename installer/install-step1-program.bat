@echo off
chcp 65001>nul
title Ева — установка программы (этап 1 из 3) — версия V0.9.0
setlocal enabledelayedexpansion
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 goto no_python

set UV=uv
where uv >nul 2>&1
if not errorlevel 1 goto have_uv
echo Ставлю менеджер окружений uv...
python -m pip install --quiet --user uv
where uv >nul 2>&1
if not errorlevel 1 goto have_uv
set UV=python -m uv
goto have_uv

:no_python
echo.
echo Python не найден. Установите Python 3.11+ с https://www.python.org/downloads/
echo (обязательно галочка "Add python.exe to PATH") и запустите файл снова.
pause
exit /b 1

:have_uv
echo.
echo === ЭТАП 1. Установка программы «Ева» V0.9.0 на компьютер ===
echo 1) Окружение Python 3.11 в папке server\.venv311
echo 2) Пакеты Python из server\requirements.txt (GigaAM, Silero, Piper, OpenCV, tinytuya, sounddevice...)
echo 3) Голос Piper (запасной вариант)
echo 4) Папка моделей Ollama в проекте: models\ollama и ссылка для ASCII-пути
echo 5) Модели Ollama: qwen2.5:1.5b (ответы) и moondream (зрение камеры)
echo 6) Файлы данных: qa.json (словарь), unknown.json, people.json, plugs.json, config.json
echo.
choice /c YN /n /m "Продолжить установку программы? [Д/Н]: "
if errorlevel 2 goto stop
if errorlevel 1 goto step_env

:step_env
echo.
echo [1/6] Окружение Python 3.11...
if exist "..\server\.venv311\Scripts\python.exe" goto env_ready
%UV% python install 3.11
if errorlevel 1 goto fail
%UV% venv --python 3.11 "..\server\.venv311"
if errorlevel 1 goto fail

:env_ready
echo       Окружение готово: ..\server\.venv311
choice /c YN /n /m "Ставить пакеты Python (долго, нужен интернет)? [Д/Н]: "
if errorlevel 2 goto step_voice
echo [2/6] Пакеты Python (GigaAM, Silero, Piper, OpenCV, tinytuya, sounddevice...)
%UV% pip install --python "..\server\.venv311\Scripts\python.exe" -r "..\server\requirements.txt"
if errorlevel 1 goto fail
goto step_voice

:step_voice
choice /c YN /n /m "Скачать голос Piper (если нужен запасной голос)? [Д/Н]: "
if errorlevel 2 goto step_folders
echo [3/6] Голос Piper...
if not exist "..\server\.venv311\Scripts\python.exe" goto voice_warn
"..\server\.venv311\Scripts\python.exe" "..\win10\fetch_voice.py"
if errorlevel 1 goto voice_warn
goto step_folders

:voice_warn
echo Голос Piper скачать не удалось — не критично: основной голос Silero ставится с пакетами.

:step_folders
echo [4/6] Папки и ссылка для моделей Ollama в проекте.
if not exist "..\models\ollama" mkdir "..\models\ollama"
if not exist "..\server\scratch" mkdir "..\server\scratch"
set "EVAMODELS=%~dp0..\models\ollama\models"
if not exist "%EVAMODELS%" mkdir "%EVAMODELS%"
for %%I in ("%EVAMODELS%") do set "EVAMODELS=%%~fI"
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
set "DRIVE=%ROOT:~0,2%"
set "LINK=%DRIVE%\EvaModels"
set "USE_PATH=%EVAMODELS%"
if not exist "%LINK%" mklink /D "%LINK%" "%EVAMODELS%" >nul 2>&1
if exist "%LINK%" set "USE_PATH=%LINK%"
echo       Папка моделей: %EVAMODELS%
echo       Путь для Ollama: %USE_PATH%
if "%USE_PATH%"=="%EVAMODELS%" echo       (символьная ссылка не создана — нужны права администратора; путь с кириллицей может не подойти Ollama, лучше запустить этот этап от администратора)
choice /c YN /n /m "Прописать OLLAMA_MODELS = %USE_PATH% (рекомендуется)? [Д/Н]: "
if errorlevel 2 goto step_models
setx OLLAMA_MODELS "%USE_PATH%" >nul
echo       OLLAMA_MODELS задана. Перезапустите Ollama, чтобы она её увидела.

:step_models
choice /c YN /n /m "Скачать модели Ollama (qwen2.5:1.5b — ответы, moondream — зрение; нужен интернет)? [Д/Н]: "
if errorlevel 2 goto step_data
echo [5/6] Модели Ollama...
where ollama >nul 2>&1
if errorlevel 1 goto no_ollama
set OLLAMA_MODELS=%USE_PATH%
ollama pull qwen2.5:1.5b
if errorlevel 1 goto model_warn
choice /c YN /n /m "Скачать moondream (зрение через камеру, 1.7 ГБ)? [Д/Н]: "
if errorlevel 2 goto step_data
ollama pull moondream
goto step_data

:no_ollama
echo Ollama не найдена. Установите её с https://ollama.com/download и выполните:
echo    set OLLAMA_MODELS=%USE_PATH%
echo    ollama pull qwen2.5:1.5b
echo    ollama pull moondream
goto step_data

:model_warn
echo Модель не скачалась (нет интернета?). Повторите позже: ollama pull qwen2.5:1.5b

:step_data
echo [6/6] Файлы данных в папке server.
for %%F in (config.json qa.json unknown.json people.json plugs.json) do (
  if exist "..\server\%%F" echo       есть: %%F
)
if not exist "..\server\unknown.json" echo {"items": []}>"..\server\unknown.json"
if not exist "..\server\people.json" echo {"people": []}>"..\server\people.json"
if not exist "..\server\plugs.json" echo {"plugs": []}>"..\server\plugs.json"
echo       Словарь вопросов и ответов — qa.json, непонятные вопросы — unknown.json.
echo.
echo Скопируйте папку проекта целиком на другой компьютер и переходите к этапу 2.
echo.
choice /c YN /n /m "Открыть этап 2 «Сборка платы»? [Д/Н]: "
if errorlevel 2 goto done
start "" "%~dp0install-step2-board.bat"
goto done

:fail
echo.
echo Установка прервана из-за ошибки. Проверьте интернет и повторите.
pause
exit /b 1

:stop
echo Установка остановлена пользователем.
pause
exit /b 0

:done
echo.
echo Этап 1 завершён. Сервер: ..\win10\start-windows10.bat; панель: http://127.0.0.1:8003/
echo Проверка после запуска сервера: http://127.0.0.1:8003/api/status
pause
exit /b 0
