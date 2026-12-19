@echo off
chcp 65001>nul
title Ева — прошивка ESP32 (этап 3 из 3) — прошивка V1.3
setlocal
cd /d "%~dp0"

echo.
echo === ЭТАП 3. Прошивка ESP32-S3 (версия V1.3) ===
echo Нужен готовый файл прошивки: ..\firmware\build\eva-s3.bin
echo И кабель USB к плате (порт вида COM11 — уточните в Диспетчере устройств).
echo.
if not exist "..\firmware\build\eva-s3.bin" goto no_bin
echo Файл прошивки найден: ..\firmware\build\eva-s3.bin
choice /c YN /n /m "Прошить плату сейчас? [Д/Н]: "
if errorlevel 2 goto done

set /p COMPORT=Введите COM-порт платы (например COM11): 
if "%COMPORT%"=="" goto done
echo Прошиваю порт %COMPORT%...
where esptool >nul 2>&1
if not errorlevel 1 goto flash_path
python -c "import esptool" >nul 2>&1
if not errorlevel 1 goto flash_py
echo esptool не найден.
choice /c YN /n /m "Поставить esptool через pip (--user, нужен интернет)? [Д/Н]: "
if errorlevel 2 goto no_esptool
python -m pip install --user esptool
python -c "import esptool" >nul 2>&1
if errorlevel 1 goto no_esptool

:flash_py
python -m esptool --chip esp32s3 -p %COMPORT% -b 460800 write_flash 0x0 "..\firmware\build\eva-s3.bin"
goto flash_done

:flash_path
esptool --chip esp32s3 -p %COMPORT% -b 460800 write_flash 0x0 "..\firmware\build\eva-s3.bin"

:flash_done
if errorlevel 1 goto flash_fail
echo Прошивка V1.3 записана успешно.

:after_flash
choice /c YN /n /m "Запустить сервер «Ева» и открыть панель? [Д/Н]: "
if errorlevel 2 goto done
start "" "%~dp0..\win10\start-windows10.bat"
echo Сервер запускается. Панель: http://127.0.0.1:8003/
echo Проверка: http://127.0.0.1:8003/api/status (должно быть fw_version 1.3, device true)
goto done

:no_esptool
echo esptool недоступен. Установите его: python -m pip install --user esptool
echo или прошейте через ESP-IDF: idf.py -p COM11 flash
goto done

:no_bin
echo Файл ..\firmware\build\eva-s3.bin не найден.
choice /c YN /n /m "Собрать прошивку из исходников (нужен ESP-IDF 5.x)? [Д/Н]: "
if errorlevel 2 goto done
echo Сборка: откройте ESP-IDF и выполните: cd /d ..\firmware ^& idf.py build
echo (кириллица в пути может сломать сборку — копируйте исходники в ASCII-путь)
goto done

:flash_fail
echo Ошибка прошивки. Проверьте COM-порт и кабель, повторите.
pause
exit /b 1

:done
echo.
echo Этап 3 завершён. Установка «Евы» V0.9.0 / прошивка V1.3 на компьютер закончена.
pause
exit /b 0
