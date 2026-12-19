@echo off
chcp 65001>nul
title Ева — установка для Windows 10
echo Запускаю основной установщик «Евы» (этап 1 «Программа»): installer\install-eva.bat
echo.
call "%~dp0..\installer\install-eva.bat"
exit /b %errorlevel%
