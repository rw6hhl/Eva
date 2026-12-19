#pragma once

#include <stdbool.h>
#include <stddef.h>

void eva_ws_start(void);
int eva_ws_send_audio(const void *data, size_t len);
bool eva_ws_is_connected(void);
