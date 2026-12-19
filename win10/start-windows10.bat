@echo off
chcp 65001>nul
title Ева — сервер (Windows 10)
setlocal
cd /d "%~dp0\..\server"
if not exist ".venv311\Scripts\python.exe" goto no_env
echo Запускаю сервер «Ева». Панель управления откроется в браузере: http://127.0.0.1:8003/
echo Остановить сервер — Ctrl+C в этом окне.
".venv311\Scripts\python.exe" eva_server.py --mode ws --open
pause
exit /b 0

:no_env
echo Окружение не найдено. Сначала запустите install-windows10.bat
pause
exit /b 1
