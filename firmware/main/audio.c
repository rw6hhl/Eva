#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "audio.h"
#include "eva_config.h"
#include "driver/i2s_std.h"
#include "esp_log.h"

static const char *TAG = "eva_audio";
static i2s_chan_handle_t s_tx;
static i2s_chan_handle_t s_rx;

esp_err_t eva_audio_init(void)
{
    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    chan_cfg.dma_desc_num = 8;
    chan_cfg.dma_frame_num = 1024;
    chan_cfg.auto_clear = true;
    ESP_ERROR_CHECK(i2s_new_channel(&chan_cfg, &s_tx, &s_rx));

    i2s_std_config_t std_cfg = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(EVA_AUDIO_RATE),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO),
        .gpio_cfg = {
            .mclk = I2S_GPIO_UNUSED,
            .bclk = EVA_PIN_I2S_BCLK,
            .ws = EVA_PIN_I2S_WS,
            .dout = EVA_PIN_SPK_DIN,
            .din = EVA_PIN_MIC_SD,
            .invert_flags = {
                .mclk_inv = false,
                .bclk_inv = false,
                .ws_inv = false,
            },
        },
    };
    std_cfg.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT;

    ESP_ERROR_CHECK(i2s_channel_init_std_mode(s_tx, &std_cfg));
    ESP_ERROR_CHECK(i2s_channel_init_std_mode(s_rx, &std_cfg));
    ESP_ERROR_CHECK(i2s_channel_enable(s_tx));
    ESP_ERROR_CHECK(i2s_channel_enable(s_rx));

    ESP_LOGI(TAG, "I2S %d Гц (full-duplex): BCLK=%d WS=%d SD_микрофона=%d DIN_усилителя=%d",
             EVA_AUDIO_RATE, EVA_PIN_I2S_BCLK, EVA_PIN_I2S_WS, EVA_PIN_MIC_SD, EVA_PIN_SPK_DIN);
    return ESP_OK;
}

esp_err_t eva_audio_read_mic(int16_t *out, size_t max_samples, size_t *got_samples, int timeout_ms)
{
    int32_t raw[EVA_MIC_FRAME_SAMPLES];
    size_t want = max_samples > EVA_MIC_FRAME_SAMPLES ? EVA_MIC_FRAME_SAMPLES : max_samples;
    size_t bytes_read = 0;
    *got_samples = 0;
    esp_err_t err = i2s_channel_read(s_rx, raw, want * sizeof(int32_t), &bytes_read, pdMS_TO_TICKS(timeout_ms));
    if (err != ESP_OK) {
        return err;
    }
    size_t frames = bytes_read / sizeof(int32_t);
    if (frames > want) {
        frames = want;
    }
    for (size_t i = 0; i < frames; i++) {
        out[i] = (int16_t)(raw[i] >> 16);
    }
    *got_samples = frames;
    return ESP_OK;
}

esp_err_t eva_audio_write_spk(const int16_t *samples, size_t count)
{
    int32_t raw[EVA_SPK_CHUNK];
    while (count > 0) {
        size_t n = count > EVA_SPK_CHUNK ? EVA_SPK_CHUNK : count;
        for (size_t i = 0; i < n; i++) {
            raw[i] = ((int32_t)samples[i]) << 16;
        }
        size_t written = 0;
        esp_err_t err = i2s_channel_write(s_tx, raw, n * sizeof(int32_t), &written, pdMS_TO_TICKS(1000));
        if (err != ESP_OK) {
            return err;
        }
        samples += n;
        count -= n;
    }
    return ESP_OK;
}
