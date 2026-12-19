#include <string.h>

#include "esp_log.h"
#include "led_strip.h"
#include "eva_config.h"
#include "led.h"

static const char *TAG = "eva_led";
static led_strip_handle_t s_strip;

void eva_led_init(void)
{
    led_strip_config_t strip_config = {
        .strip_gpio_num = EVA_PIN_LED,
        .max_leds = 1,
        .led_pixel_format = LED_PIXEL_FORMAT_GRB,
        .led_model = LED_MODEL_WS2812,
        .flags = {
            .invert_out = false,
        },
    };
    led_strip_rmt_config_t rmt_config = {
        .clk_src = RMT_CLK_SRC_DEFAULT,
        .resolution_hz = 10 * 1000 * 1000,
        .mem_block_symbols = 64,
        .flags = {
            .with_dma = false,
        },
    };
    esp_err_t err = led_strip_new_rmt_device(&strip_config, &rmt_config, &s_strip);
    if (err != ESP_OK) {
        ESP_LOGW(TAG, "WS2812 недоступен (%s). Проверьте перемычку RGB на плате.", esp_err_to_name(err));
        s_strip = NULL;
        return;
    }
    led_strip_clear(s_strip);
    ESP_LOGI(TAG, "WS2812 на GPIO%d готов", EVA_PIN_LED);
}

void eva_led_set(uint8_t r, uint8_t g, uint8_t b)
{
    if (!s_strip) {
        return;
    }
    led_strip_set_pixel(s_strip, 0,
                        (uint8_t)((r * EVA_LED_BRIGHTNESS) / 255),
                        (uint8_t)((g * EVA_LED_BRIGHTNESS) / 255),
                        (uint8_t)((b * EVA_LED_BRIGHTNESS) / 255));
    led_strip_refresh(s_strip);
}
