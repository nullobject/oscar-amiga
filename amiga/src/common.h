/* Oscar OCS prototype: shared geometry. For the arcade's 256x240 display and a single 4- or 5-plane playfield. */
#ifndef COMMON_H
#define COMMON_H

#include <stdbool.h>
#include <stdint.h>

#define SCREEN_WIDTH 256
#define SCREEN_HEIGHT 240
#define PLAYFIELD_HEIGHT SCREEN_HEIGHT
#define TILE_SIZE 16

// NB_BPP, the playfield's bitplane count (4 = 16 colours, 5 = 32), comes from the
// converted stages: the tile and bob data are stored in that many planes.
#include "config.h"

void wait_line(uint16_t pos);
/** A clock in raster lines, advanced by sampling the beam: call it at least once
 *  per video frame or it loses one. */
uint32_t clock_tick(void);

#define BEAM_LINE() ((uint16_t)(((*(volatile const uint32_t *)0xdff004) >> 8) & 0x1ff))

#endif
