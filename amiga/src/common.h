/* Oscar OCS prototype: shared geometry. Mirrors eloquent-inmates' common.h, but
 * for the arcade's 256x240 display and a single 5-plane (32 colour) playfield. */
#ifndef COMMON_H
#define COMMON_H

#include <stdbool.h>
#include <stdint.h>

#define SCREEN_WIDTH 256
#define SCREEN_HEIGHT 240
#define PLAYFIELD_HEIGHT SCREEN_HEIGHT
#define TILE_SIZE 16

#define NB_BPP 5         // playfield bitplanes (32 colours)
#define NB_MAX_ROWS 32   // tallest level the strip holds: two screens (512px)
#define NB_MAX_COLS 2047 // widest level

void wait_line(uint16_t pos);

#define BEAM_LINE() ((uint16_t)(((*(volatile const uint32_t *)0xdff004) >> 8) & 0x1ff))

#endif
