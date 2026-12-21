/* Oscar OCS prototype: shared geometry. Mirrors eloquent-inmates' common.h, but
 * for the arcade's 256x240 display and a single 4- or 5-plane playfield. */
#ifndef COMMON_H
#define COMMON_H

#include <stdbool.h>
#include <stdint.h>

#define SCREEN_WIDTH 256
#define SCREEN_HEIGHT 240
#define PLAYFIELD_HEIGHT SCREEN_HEIGHT
#define TILE_SIZE 16

// NB_BPP, the playfield's bitplane count (4 = 16 colours, 5 = 32), comes from the
// converted stage: the tile and bob data are stored in that many planes.
#include "stage.h"
#define NB_MAX_ROWS 32   // tallest level the strip holds: two screens (512px)
#define NB_MAX_COLS 2047 // widest level

void wait_line(uint16_t pos);

#define BEAM_LINE() ((uint16_t)(((*(volatile const uint32_t *)0xdff004) >> 8) & 0x1ff))

#endif
