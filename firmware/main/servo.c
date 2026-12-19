#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/ledc.h"
#include "nvs.h"
#include "esp_log.h"

#include "eva_config.h"
#include "servo.h"

static const char *TAG = "eva_servo";

#define SERVO_FREQ_HZ 50
#define SERVO_RES LEDC_TIMER_14_BIT
#define SERVO_DUTY_MAX ((1u << 14) - 1u)
#define SERVO_MIN_DEG 0
#define SERVO_MAX_DEG 180
#define SERVO_US_MIN 600
#define SERVO_US_MAX 2400
#define SERVO_STEP_DEG 2
#define SERVO_TICK_MS 20
#define SERVO_SETTLE_MS 250

static volatile int s_cur_pan = 90;
static volatile int s_cur_tilt = 90;
static volatile int s_tgt_pan = 90;
static volatile int s_tgt_tilt = 90;
static volatile bool s_attached = false;

static uint32_t angle_to_duty(int deg)
{
    if (deg < SERVO_MIN_DEG) {
        deg = SERVO_MIN_DEG;
    }
    if (deg > SERVO_MAX_DEG) {
        deg = SERVO_MAX_DEG;
    }
    uint32_t us = SERVO_US_MIN + (uint32_t)deg * (SERVO_US_MAX - SERVO_US_MIN) / SERVO_MAX_DEG;
    return (uint32_t)(((uint64_t)us * SERVO_DUTY_MAX) / 20000u);
}

static void servo_write(ledc_channel_t ch, int deg)
{
    ledc_set_duty(LEDC_LOW_SPEED_MODE, ch, angle_to_duty(deg));
    ledc_update_duty(LEDC_LOW_SPEED_MODE, ch);
}

static void servo_release(void)
{
    ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, 0);
    ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0);
    ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_1, 0);
    ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_1);
    s_attached = false;
}

static void servo_load_nvs(int *pan, int *tilt)
{
    nvs_handle_t h;
    int32_t v = 0;
    if (nvs_open("eva", NVS_READONLY, &h) != ESP_OK) {
        return;
    }
    if (nvs_get_i32(h, "pan", &v) == ESP_OK && v >= SERVO_MIN_DEG && v <= SERVO_MAX_DEG) {
        *pan = (int)v;
    }
    if (nvs_get_i32(h, "tilt", &v) == ESP_OK && v >= SERVO_MIN_DEG && v <= SERVO_MAX_DEG) {
        *tilt = (int)v;
    }
    nvs_close(h);
}

static void servo_save_nvs(int pan, int tilt)
{
    nvs_handle_t h;
    if (nvs_open("eva", NVS_READWRITE, &h) != ESP_OK) {
        return;
    }
    nvs_set_i32(h, "pan", pan);
    nvs_set_i32(h, "tilt", tilt);
    nvs_commit(h);
    nvs_close(h);
}

static void servo_task(void *arg)
{
    TickType_t settle_tick = 0;
    while (1) {
        int cp = s_cur_pan;
        int ct = s_cur_tilt;
        int tp = s_tgt_pan;
        int tt = s_tgt_tilt;
        bool changed = false;
        if (cp != tp) {
            int d = tp - cp;
            if (d > SERVO_STEP_DEG) {
                d = SERVO_STEP_DEG;
            }
            if (d < -SERVO_STEP_DEG) {
                d = -SERVO_STEP_DEG;
            }
            cp += d;
            s_cur_pan = cp;
            servo_write(LEDC_CHANNEL_0, cp);
            changed = true;
        }
        if (ct != tt) {
            int d = tt - ct;
            if (d > SERVO_STEP_DEG) {
                d = SERVO_STEP_DEG;
            }
            if (d < -SERVO_STEP_DEG) {
                d = -SERVO_STEP_DEG;
            }
            ct += d;
            s_cur_tilt = ct;
            servo_write(LEDC_CHANNEL_1, ct);
            changed = true;
        }
        if (changed) {
            s_attached = true;
            settle_tick = 0;
        } else if (s_attached && s_cur_pan == s_tgt_pan && s_cur_tilt == s_tgt_tilt) {
            if (settle_tick == 0) {
                settle_tick = xTaskGetTickCount();
            } else if ((xTaskGetTickCount() - settle_tick) >= pdMS_TO_TICKS(SERVO_SETTLE_MS)) {
                servo_release();
                ESP_LOGI(TAG, "Серво MG90S доехали, импульсы сняты (%d°, %d°)", s_cur_pan, s_cur_tilt);
            }
        }
        vTaskDelay(pdMS_TO_TICKS(SERVO_TICK_MS));
    }
}

void eva_servo_init(void)
{
    ledc_timer_config_t timer = {
        .speed_mode = LEDC_LOW_SPEED_MODE,
        .duty_resolution = SERVO_RES,
        .timer_num = LEDC_TIMER_0,
        .freq_hz = SERVO_FREQ_HZ,
        .clk_cfg = LEDC_AUTO_CLK,
    };
    ESP_ERROR_CHECK(ledc_timer_config(&timer));

    int pan = 90;
    int tilt = 90;
    servo_load_nvs(&pan, &tilt);
    s_cur_pan = s_tgt_pan = pan;
    s_cur_tilt = s_tgt_tilt = tilt;

    ledc_channel_config_t ch_pan = {
        .gpio_num = EVA_PIN_SERVO_PAN,
        .speed_mode = LEDC_LOW_SPEED_MODE,
        .channel = LEDC_CHANNEL_0,
        .timer_sel = LEDC_TIMER_0,
        .duty = angle_to_duty(pan),
        .hpoint = 0,
    };
    ledc_channel_config_t ch_tilt = {
        .gpio_num = EVA_PIN_SERVO_TILT,
        .speed_mode = LEDC_LOW_SPEED_MODE,
        .channel = LEDC_CHANNEL_1,
        .timer_sel = LEDC_TIMER_0,
        .duty = angle_to_duty(tilt),
        .hpoint = 0,
    };
    ESP_ERROR_CHECK(ledc_channel_config(&ch_pan));
    ESP_ERROR_CHECK(ledc_channel_config(&ch_tilt));
    s_attached = true;

    xTaskCreate(servo_task, "eva_servo", 3072, NULL, 3, NULL);
    ESP_LOGI(TAG, "Серво MG90S: поворот GPIO%d=%d°, наклон GPIO%d=%d°, шкала %d–%d мкс",
             EVA_PIN_SERVO_PAN, pan, EVA_PIN_SERVO_TILT, tilt, SERVO_US_MIN, SERVO_US_MAX);
}

void eva_servo_set_target(int pan, int tilt)
{
    if (pan < SERVO_MIN_DEG) {
        pan = SERVO_MIN_DEG;
    }
    if (pan > SERVO_MAX_DEG) {
        pan = SERVO_MAX_DEG;
    }
    if (tilt < SERVO_MIN_DEG) {
        tilt = SERVO_MIN_DEG;
    }
    if (tilt > SERVO_MAX_DEG) {
        tilt = SERVO_MAX_DEG;
    }
    s_tgt_pan = pan;
    s_tgt_tilt = tilt;
    servo_save_nvs(pan, tilt);
    ESP_LOGI(TAG, "Цель: поворот %d°, наклон %d°", pan, tilt);
}

void eva_servo_get(int *pan, int *tilt)
{
    if (pan) {
        *pan = s_cur_pan;
    }
    if (tilt) {
        *tilt = s_cur_tilt;
    }
}
