#pragma once

void eva_servo_init(void);
void eva_servo_set_target(int pan, int tilt);
void eva_servo_get(int *pan, int *tilt);
