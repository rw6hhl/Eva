#pragma once

#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"

esp_err_t eva_audio_init(void);
esp_err_t eva_audio_read_mic(int16_t *out, size_t max_samples, size_t *got_samples, int timeout_ms);
esp_err_t eva_audio_write_spk(const int16_t *samples, size_t count);
