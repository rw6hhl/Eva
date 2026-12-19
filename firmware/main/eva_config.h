#pragma once

#define EVA_PIN_I2S_BCLK 1
#define EVA_PIN_I2S_WS 2
#define EVA_PIN_MIC_SD 38
#define EVA_PIN_SPK_DIN 39

#define EVA_AUDIO_RATE 16000
#define EVA_MIC_FRAME_SAMPLES 512
#define EVA_SPK_CHUNK 256
#define EVA_RB_SIZE (192 * 1024)
#define EVA_RB_FALLBACK_SIZE (64 * 1024)

#define EVA_PIN_LED 48
#define EVA_LED_BRIGHTNESS 56

// Программное усиление PCM для MAX98357A
#define EVA_VOLUME_DEFAULT 4
#define EVA_VOLUME_MAX 31

// Два сервопривода MG90S напрямую от ESP32-S3 (ШИМ 50 Гц, 600–2400 мкс)
#define EVA_PIN_SERVO_PAN 4
#define EVA_PIN_SERVO_TILT 5
