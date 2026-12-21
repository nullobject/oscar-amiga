#ifndef SCENE_H
#define SCENE_H

#include <stdbool.h>
#include <stdint.h>

#include "common.h"

#define BUF_WORDS 19                              // words in a buffer plane row: the window
#define SCENE_LINE_BYTES (BUF_WORDS * 2 * NB_BPP) // one interleaved buffer line

extern uint32_t scene_front_blits; // front cells redrawn so far
extern uint16_t scene_dropped; // bobs skipped for want of rect slots

bool scene_init(void);
void scene_cleanup(void);
/** Chip RAM taken by the display buffers (and saved backgrounds). */
uint32_t scene_chip_bytes(void);
/** Starts a frame in the back buffer for the camera: removes that buffer's old
 *  bobs and brings in the tile columns it needs. */
void scene_begin(int16_t cam_x, int16_t cam_y);
/** Draws @p count bobs into the back buffer, in order. A record is three words:
 *  world x, world y, bob id. */
void scene_bobs(const uint16_t *records, uint16_t count);
/** Finishes the picture: puts back the tile pixels that cover the bobs. */
void scene_end(void);
/** Points the copper list at the back buffer (it shows from the next frame top)
 *  and makes the other buffer the back one. Wait for the blitter first. */
void scene_flip(void);

#endif
