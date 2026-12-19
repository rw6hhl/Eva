#include <stdlib.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_log.h"
#include "esp_websocket_client.h"
#include "ws_client.h"
#include "eva.h"

static const char *TAG = "eva_ws";
static esp_websocket_client_handle_t s_client;

static void ws_event_handler(void *handler_args, esp_event_base_t base, int32_t event_id, void *event_data)
{
    esp_websocket_event_data_t *data = (esp_websocket_event_data_t *)event_data;
    switch (event_id) {
    case WEBSOCKET_EVENT_CONNECTED: {
        ESP_LOGI(TAG, "Подключено к серверу «Ева»");
        g_eva.ws_connected = true;
        const char *hello = "{\"type\":\"hello\",\"device\":\"eva-s3\",\"fw\":\"1.3\"}";
        esp_websocket_client_send_text(s_client, hello, (int)strlen(hello), pdMS_TO_TICKS(2000));
        break;
    }
    case WEBSOCKET_EVENT_DISCONNECTED:
        ESP_LOGW(TAG, "Соединение потеряно, переподключение...");
        g_eva.ws_connected = false;
        g_eva.speaking = false;
        eva_on_disconnected();
        break;
    case WEBSOCKET_EVENT_DATA:
        if (data->op_code == 0x01) {
            char *txt = malloc((size_t)data->data_len + 1);
            if (txt) {
                memcpy(txt, data->data_ptr, (size_t)data->data_len);
                txt[data->data_len] = '\0';
                eva_handle_server_text(txt);
                free(txt);
            }
        } else if (data->op_code == 0x02) {
            if (eva_image_mode_active()) {
                /* дисплей отключён — картинку пропускаем */
            } else {
                eva_playback_feed((const uint8_t *)data->data_ptr, (size_t)data->data_len);
            }
        } else if (data->op_code == 0x08) {
            ESP_LOGW(TAG, "Сервер закрыл соединение");
        }
        break;
    case WEBSOCKET_EVENT_ERROR:
        ESP_LOGE(TAG, "Ошибка WebSocket");
        break;
    default:
        break;
    }
}

void eva_ws_start(void)
{
    esp_websocket_client_config_t cfg = {
        .uri = CONFIG_EVA_SERVER_URL,
        .reconnect_timeout_ms = 3000,
        .network_timeout_ms = 10000,
        .buffer_size = 4096,
        .task_stack = 6144,
        .disable_auto_reconnect = false,
    };
    s_client = esp_websocket_client_init(&cfg);
    esp_websocket_register_events(s_client, WEBSOCKET_EVENT_ANY, ws_event_handler, NULL);
    esp_websocket_client_start(s_client);
    ESP_LOGI(TAG, "Подключаюсь к %s", CONFIG_EVA_SERVER_URL);
}

int eva_ws_send_audio(const void *data, size_t len)
{
    if (!s_client) {
        return -1;
    }
    return esp_websocket_client_send_bin(s_client, (const char *)data, (int)len, pdMS_TO_TICKS(1000));
}

bool eva_ws_is_connected(void)
{
    return g_eva.ws_connected;
}
