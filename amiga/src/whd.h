/* WHDLoad native runtime environment shared between whd_slave.s, whd_crt0.s,
 * whd_rt.c, and play_main.c (compiled only when -DWHDLOAD is defined). */
#ifndef WHD_H
#define WHD_H

#include <stdint.h>

#include "compiler.h"

struct WhdEnv {
  uint32_t resload;
  uint32_t chip_start;
  uint32_t chip_end;
  uint32_t fast_start;
  uint32_t fast_end;
  uint32_t custom1;   /* C1: Invincibility (0/1) */
  uint32_t custom2;   /* C2: Start stage (0=Title, 1..8=Stage 1..8) */
  uint8_t quit_key;   /* ws_keyexit rawkey (default $59 = F10) */
  uint8_t pad[3];
};

extern const struct WhdEnv *whd_env;

/* Implemented in whd_crt0.s */
uint32_t whd_get_file_size(REG("a0", const char *name));
uint32_t whd_load_file_offset(REG("d0", uint32_t size),
                              REG("d1", uint32_t offset),
                              REG("a0", const char *name),
                              REG("a1", void *dst));

/* Implemented in whd_rt.c */
void whd_rt_init(void);

#endif
