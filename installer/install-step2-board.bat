@echo off
chcp 65001>nul
title Ева — сборка платы (этап 2 из 3) — прошивка V1.3
setlocal
cd /d "%~dp0"

echo.
echo === ЭТАП 2. Сборка платы: ESP32-S3 + микрофон + усилитель + двигатели ===
echo Прошивка V1.3 (голос, светодиод, 2 сервопривода MG90S, усиление PCM с лимитером).
echo.
echo   ESP32-S3 (YD-ESP32-S3 N16R8, 16 МБ Flash, 8 МБ PSRAM)  — плата-мозг
echo   INMP441 (микрофон I2S)   SCK-GPIO1  WS-GPIO2  SD-GPIO38  L/R-GND  VDD-3.3V  GND-GND
echo   MAX98357A (усилитель)    BCLK-GPIO1  LRC-GPIO2  DIN-GPIO39  VIN-5V  GND-GND  + динамик 4-8 Ом 3 Вт
echo   MG90S поворот            сигнал-GPIO4, +5V от отдельного БП 5 В, земля общая
echo   MG90S наклон             сигнал-GPIO5, +5V от отдельного БП 5 В, земля общая
echo   WS2812                   DIN-GPIO48 (перемычка RGB на плате замкнута)
echo   USB-камера               — в USB-порт компьютера-сервера (не в плату)
echo   Питание платы            — USB 5 В; перемычка IN-OUT на плате замкнута
echo   Дисплей ST7789           — НЕ подключается (исключён из прошивки)
echo.
echo ВАЖНО: не используйте GPIO 19/20 (USB), 33-37 (PSRAM), 43/44 (UART0).
echo.
choice /c YN /n /m "Начинаем сборку? [Д/Н]: "
if errorlevel 2 goto done
echo.

echo Шаг 1 из 6: микрофон INMP441 (SCK=GPIO1, WS=GPIO2, SD=GPIO38, L/R=GND, VDD=3.3 В)
choice /c YN /n /m "Подключили микрофон INMP441? [Д/Н]: "
if errorlevel 2 echo   Пропустили микрофон — без него Ева не услышит голос.
if not errorlevel 2 echo   Микрофон: OK

echo Шаг 2 из 6: усилитель MAX98357A (BCLK=GPIO1, LRC=GPIO2, DIN=GPIO39, VIN=5 В, динамик)
choice /c YN /n /m "Подключили усилитель MAX98357A с динамиком? [Д/Н]: "
if errorlevel 2 echo   Пропустили усилитель — без него Ева не сможет говорить.
if not errorlevel 2 echo   Усилитель: OK

echo Шаг 3 из 6: сервоприводы MG90S (поворот=GPIO4, наклон=GPIO5, отдельное питание 5 В)
choice /c YN /n /m "Подключили сервоприводы MG90S? [Д/Н]: "
if errorlevel 2 echo   Пропустили сервоприводы — камера не будет поворачиваться.
if not errorlevel 2 echo   Сервоприводы: OK

echo Шаг 4 из 6: светодиод WS2812 (DIN=GPIO48, перемычка RGB на плате замкнута)
choice /c YN /n /m "Подключили светодиод WS2812? [Д/Н]: "
if errorlevel 2 echo   Пропустили светодиод.
if not errorlevel 2 echo   Светодиод: OK

echo Шаг 5 из 6: USB-камера в USB-порт компьютера
choice /c YN /n /m "Подключили USB-камеру к компьютеру? [Д/Н]: "
if errorlevel 2 echo   Пропустили камеру — зрение и фото/видео ответы работать не будут.
if not errorlevel 2 echo   Камера: OK

echo Шаг 6 из 6: проверка соединений
echo   Проверьте: все GND соединены в одну точку, питание сервоприводов не от ESP32,
echo   общая шина I2S: BCLK=GPIO1, WS=GPIO2 у микрофона и усилителя общие.
choice /c YN /n /m "Все соединения проверены? [Д/Н]: "
if errorlevel 2 echo   Вернитесь к проверке соединений позже.
echo.
choice /c YN /n /m "Переходим к прошивке ESP32 (этап 3)? [Д/Н]: "
if errorlevel 2 goto done
echo.
choice /c YN /n /m "Открыть этап 3 «Прошивка ESP32»? [Д/Н]: "
if errorlevel 2 goto done
start "" "%~dp0install-step3-flash.bat"
goto done

:done
echo.
echo Этап 2 завершён.
pause
exit /b 0
