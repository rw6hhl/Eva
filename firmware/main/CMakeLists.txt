idf_component_register(
    SRCS "main.c" "wifi.c" "audio.c" "ws_client.c" "led.c" "servo.c"
    INCLUDE_DIRS "."
    REQUIRES esp_wifi nvs_flash esp_event esp_netif driver esp_websocket_client led_strip json
)
