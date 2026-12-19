#include <math.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/ringbuf.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_sntp.h"
#include "nvs_flash.h"
#include "cJSON.h"

#include "eva_config.h"
#include "eva.h"
#include "wifi.h"
#include "audio.h"
#include "ws_client.h"
#include "led.h"
#include "servo.h"

static const char *TAG = "eva";
eva_runtime_t g_eva = {0};

#define UI_IDLE 0
#define UI_LISTENING 1
#define UI_THINKING 2
#define UI_SPEAKING 3
#define UI_OFFLINE 4

static RingbufHandle_t s_rb;
static volatile bool s_playing = false;
static volatile bool s_end_pending = false;

static volatile int s_ui_state = UI_IDLE;
static volatile int s_led_blink_left = 0;
static volatile uint8_t s_led_br = 0;
static volatile uint8_t s_led_bg = 0;
static volatile uint8_t s_led_bb = 0;
static int s_servo_pan = 90;
static int s_servo_tilt = 90;
static volatile bool s_img_mode = false;
static volatile int s_volume = EVA_VOLUME_DEFAULT;

static void volume_load_nvs(void)
{
    nvs_handle_t h;
    int32_t v = 0;
    if (nvs_open("eva", NVS_READONLY, &h) == ESP_OK) {
        if (nvs_get_i32(h, "vol", &v) == ESP_OK && v >= 0 && v <= EVA_VOLUME_MAX) {
            s_volume = (int)v;
        }
        nvs_close(h);
    }
}

void eva_volume_set(int vol)
{
    if (vol < 0) {
        vol = 0;
    }
    if (vol > EVA_VOLUME_MAX) {
        vol = EVA_VOLUME_MAX;
    }
    s_volume = vol;
    nvs_handle_t h;
    if (nvs_open("eva", NVS_READWRITE, &h) == ESP_OK) {
        nvs_set_i32(h, "vol", vol);
        nvs_commit(h);
        nvs_close(h);
    }
    ESP_LOGI(TAG, "Громкость: %d (из %d, x%.1f)", vol, EVA_VOLUME_MAX, 1.0f + (float)vol / 4.0f);
}

static inline int16_t soft_limit(float x)
{
    const float knee = 26000.0f;
    const float lim = 32767.0f;
    float sign = (x < 0.0f) ? -1.0f : 1.0f;
    float a = fabsf(x);
    if (a > lim) {
        a = lim;
    }
    if (a > knee) {
        a = knee + (lim - knee) * tanhf((a - knee) / (lim - knee));
    }
    return (int16_t)(sign * a);
}

static void apply_gain(int16_t *buf, size_t samples)
{
    int vol = s_volume;
    if (vol <= 0) {
        return;
    }
    float g = 1.0f + (float)vol / 4.0f;
    for (size_t i = 0; i < samples; i++) {
        buf[i] = soft_limit((float)buf[i] * g);
    }
}

bool eva_image_mode_active(void)
{
    return s_img_mode;
}

void eva_playback_begin(void)
{
    size_t len = 0;
    void *item;
    while ((item = xRingbufferReceive(s_rb, &len, 0)) != NULL) {
        vRingbufferReturnItem(s_rb, item);
    }
    s_end_pending = false;
    s_playing = true;
}

void eva_playback_feed(const uint8_t *data, size_t len)
{
    if (!s_playing) {
        return;
    }
    size_t off = 0;
    while (off + 2 <= len) {
        size_t part = len - off;
        if (part > 2048) {
            part = 2048;
        }
        if (part & 1) {
            part--;
        }
        if (xRingbufferSend(s_rb, data + off, part, pdMS_TO_TICKS(200)) != pdTRUE) {
            ESP_LOGW(TAG, "Буфер воспроизведения переполнен, часть аудио отброшена");
            break;
        }
        off += part;
    }
}

void eva_playback_end(void)
{
    s_end_pending = true;
}

void eva_playback_stop(void)
{
    s_end_pending = false;
    s_playing = false;
}

void eva_on_disconnected(void)
{
    eva_playback_stop();
    s_ui_state = UI_OFFLINE;
}

static void playback_task(void *arg)
{
    int16_t buf[1024];
    while (1) {
        if (!s_playing) {
            vTaskDelay(pdMS_TO_TICKS(20));
            continue;
        }
        size_t len = 0;
        uint8_t *item = (uint8_t *)xRingbufferReceive(s_rb, &len, pdMS_TO_TICKS(100));
        if (item == NULL) {
            if (s_end_pending) {
                s_end_pending = false;
                s_playing = false;
                ESP_LOGI(TAG, "Воспроизведение завершено");
            }
            continue;
        }
        size_t samples = len / 2;
        if (samples > 1024) {
            samples = 1024;
        }
        memcpy(buf, item, samples * 2);
        vRingbufferReturnItem(s_rb, item);
        apply_gain(buf, samples);
        eva_audio_write_spk(buf, samples);
    }
}

static void mic_task(void *arg)
{
    int16_t frame[EVA_MIC_FRAME_SAMPLES];
    size_t got = 0;
    while (1) {
        if (eva_audio_read_mic(frame, EVA_MIC_FRAME_SAMPLES, &got, 200) != ESP_OK || got == 0) {
            continue;
        }
        if (!g_eva.ws_connected || g_eva.speaking) {
            continue;
        }
        eva_ws_send_audio(frame, got * sizeof(int16_t));
    }
}

static void led_task(void *arg)
{
    int last_led_state = -1;
    while (1) {
        int st = s_ui_state;
        if (s_led_blink_left > 0) {
            int n = s_led_blink_left--;
            if (n & 1) {
                eva_led_set(s_led_br, s_led_bg, s_led_bb);
            } else {
                eva_led_set(0, 0, 0);
            }
        } else if (st != last_led_state) {
            switch (st) {
            case UI_LISTENING:
                eva_led_set(0, 0, 255);
                break;
            case UI_THINKING:
                eva_led_set(255, 120, 0);
                break;
            case UI_SPEAKING:
                eva_led_set(0, 255, 0);
                break;
            case UI_OFFLINE:
                eva_led_set(255, 0, 0);
                break;
            default:
                eva_led_set(0, 0, 0);
                break;
            }
            last_led_state = st;
        }
        vTaskDelay(pdMS_TO_TICKS(100));
    }
}

static int state_to_ui(const char *st)
{
    if (strcmp(st, "listening") == 0) {
        return UI_LISTENING;
    }
    if (strcmp(st, "thinking") == 0) {
        return UI_THINKING;
    }
    if (strcmp(st, "speaking") == 0) {
        return UI_SPEAKING;
    }
    return UI_IDLE;
}

void eva_handle_server_text(const char *json)
{
    cJSON *root = cJSON_Parse(json);
    if (!root) {
        ESP_LOGW(TAG, "Некорректный JSON от сервера");
        return;
    }
    const cJSON *type = cJSON_GetObjectItemCaseSensitive(root, "type");
    if (cJSON_IsString(type)) {
        const char *t = type->valuestring;
        if (strcmp(t, "hello") == 0) {
            const cJSON *rin = cJSON_GetObjectItemCaseSensitive(root, "rate_in");
            const cJSON *rout = cJSON_GetObjectItemCaseSensitive(root, "rate_out");
            ESP_LOGI(TAG, "Сервер «Ева» найден: вход %d Гц, выход %d Гц",
                     cJSON_IsNumber(rin) ? rin->valueint : 0,
                     cJSON_IsNumber(rout) ? rout->valueint : 0);
            s_ui_state = UI_IDLE;
        } else if (strcmp(t, "state") == 0) {
            const cJSON *st = cJSON_GetObjectItemCaseSensitive(root, "state");
            if (cJSON_IsString(st)) {
                g_eva.speaking = (strcmp(st->valuestring, "speaking") == 0);
                s_ui_state = state_to_ui(st->valuestring);
                ESP_LOGI(TAG, "Состояние: %s", st->valuestring);
            }
        } else if (strcmp(t, "image_start") == 0) {
            ESP_LOGI(TAG, "Картинка от сервера пропущена (дисплей отключён)");
            s_img_mode = true;
        } else if (strcmp(t, "image_end") == 0) {
            s_img_mode = false;
        } else if (strcmp(t, "tts_start") == 0) {
            ESP_LOGI(TAG, "Ответ «Евы» (начало)");
            eva_playback_begin();
        } else if (strcmp(t, "tts_end") == 0) {
            eva_playback_end();
        } else if (strcmp(t, "stop_audio") == 0) {
            ESP_LOGI(TAG, "Стоп воспроизведения");
            eva_playback_stop();
        } else if (strcmp(t, "volume") == 0) {
            const cJSON *v = cJSON_GetObjectItemCaseSensitive(root, "percent");
            if (cJSON_IsNumber(v)) {
                int p = v->valueint;
                if (p < 100) {
                    p = 100;
                }
                if (p > 400) {
                    p = 400;
                }
                eva_volume_set((p - 100) / 25);
            }
        } else if (strcmp(t, "text") == 0) {
            const cJSON *role = cJSON_GetObjectItemCaseSensitive(root, "role");
            const cJSON *text = cJSON_GetObjectItemCaseSensitive(root, "text");
            if (cJSON_IsString(role) && cJSON_IsString(text)) {
                ESP_LOGI(TAG, "%s: %s", (strcmp(role->valuestring, "user") == 0) ? "Вы" : "Ева", text->valuestring);
            }
        } else if (strcmp(t, "servo") == 0) {
            const cJSON *pan = cJSON_GetObjectItemCaseSensitive(root, "pan");
            const cJSON *tilt = cJSON_GetObjectItemCaseSensitive(root, "tilt");
            int p = s_servo_pan;
            int tl = s_servo_tilt;
            if (cJSON_IsNumber(pan)) {
                p = pan->valueint;
            }
            if (cJSON_IsNumber(tilt)) {
                tl = tilt->valueint;
            }
            if (p < 0) p = 0;
            if (p > 180) p = 180;
            if (tl < 0) tl = 0;
            if (tl > 180) tl = 180;
            s_servo_pan = p;
            s_servo_tilt = tl;
            eva_servo_set_target(p, tl);
        } else if (strcmp(t, "led") == 0) {
            const cJSON *r = cJSON_GetObjectItemCaseSensitive(root, "r");
            const cJSON *g = cJSON_GetObjectItemCaseSensitive(root, "g");
            const cJSON *b = cJSON_GetObjectItemCaseSensitive(root, "b");
            const cJSON *blink = cJSON_GetObjectItemCaseSensitive(root, "blink");
            s_led_br = (uint8_t)(cJSON_IsNumber(r) ? r->valueint : 0);
            s_led_bg = (uint8_t)(cJSON_IsNumber(g) ? g->valueint : 0);
            s_led_bb = (uint8_t)(cJSON_IsNumber(b) ? b->valueint : 0);
            int n = cJSON_IsNumber(blink) ? blink->valueint : 0;
            if (n > 0) {
                s_led_blink_left = n * 2 + 1;
            } else {
                s_led_blink_left = 0;
                eva_led_set(s_led_br, s_led_bg, s_led_bb);
            }
            ESP_LOGI(TAG, "Светодиод: r=%d g=%d b=%d blink=%d", s_led_br, s_led_bg, s_led_bb, n);
        } else {
            ESP_LOGI(TAG, "Сообщение сервера: %s", json);
        }
    }
    cJSON_Delete(root);
}

static void time_sync_start(void)
{
    setenv("TZ", "MSK-3", 1);
    tzset();
    esp_sntp_setoperatingmode(SNTP_OPMODE_POLL);
    esp_sntp_setservername(0, "pool.ntp.org");
    esp_sntp_init();
}

void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    ESP_LOGI(TAG, "«Ева» ESP32-S3, прошивка 1.3 (голос, светодиод, 2× MG90S, усиление PCM с лимитером, без дисплея)");

    s_rb = xRingbufferCreateWithCaps(EVA_RB_SIZE, RINGBUF_TYPE_NOSPLIT, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (s_rb) {
        ESP_LOGI(TAG, "Буфер воспроизведения: %d КБ (PSRAM)", EVA_RB_SIZE / 1024);
    } else {
        s_rb = xRingbufferCreate(EVA_RB_FALLBACK_SIZE, RINGBUF_TYPE_NOSPLIT);
        if (!s_rb) {
            ESP_LOGE(TAG, "Не удалось создать буфер воспроизведения");
            return;
        }
        ESP_LOGW(TAG, "Буфер воспроизведения: %d КБ (внутренняя память)", EVA_RB_FALLBACK_SIZE / 1024);
    }

    volume_load_nvs();
    ESP_ERROR_CHECK(eva_audio_init());
    ESP_LOGI(TAG, "Усиление PCM: громкость %d из %d", s_volume, EVA_VOLUME_MAX);
    eva_led_init();
    eva_servo_init();

    eva_wifi_start();
    eva_wifi_wait_connected();
    time_sync_start();

    xTaskCreate(playback_task, "eva_play", 4096, NULL, 6, NULL);
    xTaskCreate(mic_task, "eva_mic", 4096, NULL, 5, NULL);
    xTaskCreate(led_task, "eva_led", 3072, NULL, 4, NULL);

    eva_ws_start();
}
