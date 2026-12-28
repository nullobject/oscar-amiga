#ifndef SCENE_H
#define SCENE_H

#include <stdbool.h>
#include <stdint.h>

#include "common.h"
#include "stage.h"

#define BUF_WORDS 19                              // words in a buffer plane row: the window
#define SCENE_LINE_BYTES (BUF_WORDS * 2 * NB_BPP) // one interleaved buffer line
#define MAX_LEVEL_W 128                           // the largest map, in tiles, either way
#define MAX_LEVEL_H 128

extern uint32_t scene_front_blits; // front cells redrawn so far
// Raster lines the last picture spent on: tile columns and rows, erase, bobs
// (with the look at the front cells under them), front cells. A blit still
// running when a phase ends is charged to the next one; the last waits for its own.
#define SCENE_PHASES 4
extern uint16_t scene_phase[SCENE_PHASES];
extern uint16_t scene_dropped;    // bobs skipped for want of rect slots
extern uint16_t scene_flip_fails; // H-flip bobs forced to draw unflipped (should always be 0)

/** Allocates the display buffers. */
bool scene_init(void);
/** Pre-allocates the 12 KB Chip RAM runtime H-flip bob cache alongside the
 *  display buffers so stage transitions never fragment Chip RAM. */
bool scene_init_flip_cache(void);
void scene_cleanup(void);
/** Makes @p stage the one that is drawn: its map, tiles, front tiles and bobs.
 *  Nothing of the stage before is left in the buffers' bookkeeping, so the
 *  next scene_begin() draws its whole window. False if memory ran out. With
 *  NULL there is no stage: the tables of the one before are freed, and nothing
 *  may be drawn until there is one again. */
bool scene_stage(const struct Stage *stage);
/** Chip RAM taken by the display buffers. */
uint32_t scene_chip_bytes(void);
/** Starts a frame in the back buffer for the camera: removes that buffer's old
 *  bobs and brings in the tile columns and rows it needs. */
void scene_begin(int16_t cam_x, int16_t cam_y);
/** Draws @p count bobs into the back buffer, in order. A record is three words:
 *  world x, world y, bob id. */
void scene_bobs(const uint16_t *records, uint16_t count);
/** Finishes the picture: puts back the tile pixels that cover the bobs, and
 *  waits for the blitter. */
void scene_end(void);
/** Points the copper list at the back buffer (it shows from the next frame top)
 *  and makes the other buffer the back one. Wait for the blitter first. */
void scene_flip(void);
/** Clears the back buffer to colour 0, sets view to (0,0) with fine scroll 0,
 *  resets tile tracking, and returns the byte pointer to cell (0,0) for
 *  full-screen text overlays (zero extra Chip RAM). */
uint8_t *scene_overlay_begin(void);
/** Same as scene_overlay_begin() without clearing the back buffer (for full-screen
 *  blitted cutscenes that overwrite all 256x240 pixels). */
uint8_t *scene_overlay_noclear(void);
/** Returns the top-left byte of the currently-rendered back-buffer viewport for
 *  transparently stamping text over the live playfield (e.g. "STAGE X / Get Ready!"),
 *  writes (cam_x & 7) to *bit_shift_out, and invalidates the back buffer so gameplay
 *  cleanly repaints all tiles afterwards. Call right after scene_begin()+blit_wait(). */
uint8_t *scene_stage_overlay_begin(int16_t cam_x, uint8_t *bit_shift_out);

#endif
