#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef struct {
    volatile bool ws_connected;
    volatile bool speaking;
} eva_runtime_t;

extern eva_runtime_t g_eva;

void eva_handle_server_text(const char *json);
void eva_on_disconnected(void);
bool eva_image_mode_active(void);
void eva_playback_begin(void);
void eva_playback_feed(const uint8_t *data, size_t len);
void eva_playback_end(void);
void eva_playback_stop(void);
void eva_volume_set(int vol);
