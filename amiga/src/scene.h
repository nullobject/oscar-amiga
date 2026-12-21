#ifndef SCENE_H
#define SCENE_H

#include <stdbool.h>
#include <stdint.h>

#include "common.h"

#define BUF_WORDS 19                              // words in a buffer plane row: the window
#define SCENE_LINE_BYTES (BUF_WORDS * 2 * NB_BPP) // one interleaved buffer line

extern uint16_t scene_dropped; // bobs skipped for want of rect slots or save space

bool scene_init(void);
void scene_cleanup(void);
/** Chip RAM taken by the display buffers (and saved backgrounds). */
uint32_t scene_chip_bytes(void);
/** Starts a frame in the back buffer for the camera: removes that buffer's old
 *  bobs and brings in the tile columns it needs. */
void scene_begin(int16_t cam_x, int16_t cam_y);
/** Draws a bob at a world position into the back buffer. */
void bob_draw(uint16_t id, int16_t wx, int16_t wy);
/** Points the copper list at the back buffer (it shows from the next frame top)
 *  and makes the other buffer the back one. Wait for the blitter first. */
void scene_flip(void);

#endif
