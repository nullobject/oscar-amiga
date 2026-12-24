/* Oscar OCS prototype: the HUD strip.
 *
 * A 256x32 strip of 32x4 character cells with 32 colours of its own, shown
 * above or below the playfield (see copper.h). It is the arcade's text layer
 * moved out of the picture: a cell holds an arcade text word (colour group in
 * bits 14-15, character in the low bits; 0 is empty) and colour group * 8 + pen
 * is the arcade's text colour of that number, so the game's own text and
 * palette writes can be passed on unchanged.
 *
 * Like the playfield it has two buffers. hud_put() and hud_colour() only note
 * what the strip should show; hud_draw() brings the back buffer up to date and
 * hud_flip() shows it, together with the playfield's flip, so the HUD never
 * tears and always belongs to the picture it is shown with. A changed cell is
 * drawn twice, once into each buffer, on successive pictures. */
#ifndef HUD_H
#define HUD_H

#include <stdbool.h>
#include <stdint.h>

#include "compiler.h"

#include "copper.h"

#define HUD_COLS 32
#define HUD_ROWS 4
#define HUD_CELLS (HUD_COLS * HUD_ROWS)
#define HUD_BPP 5
#define HUD_ROW_BYTES FETCH_BYTES                  // one plane row: a hidden word, then the 32 cells
#define HUD_LINE_BYTES (HUD_ROW_BYTES * HUD_BPP)   // one interleaved line
#define HUD_CELL(col, row) ((row) * HUD_COLS + (col))

extern uint32_t hud_drawn; // cells drawn so far, both buffers

bool hud_init(void);
void hud_cleanup(void);
uint32_t hud_chip_bytes(void);
/** Sets what cell @p cell shows. */
void hud_put(REG("d0", uint16_t cell), REG("d1", uint16_t word));
/** Empties every cell. */
void hud_clear(void);
/** Sets colour @p index (1-31; 0 is the strip's background) to a 12-bit colour. */
static inline void hud_colour(uint16_t index, uint16_t rgb) {
  extern uint16_t hud_colours[32];
  extern uint8_t hud_colours_changed;
  if (hud_colours[index] == rgb) return;
  hud_colours[index] = rgb;
  hud_colours_changed = 1;
}
/** A batch of changes: a cell count and a colour count, then that many (cell,
 *  word) pairs and that many (colour index, colour) pairs. Returns the address
 *  after the list. */
const uint16_t *hud_update(REG("a0", const uint16_t *list));
/** Draws the changed cells into the back buffer. */
void hud_draw(void);
/** Draws at most @p max_cells changed cells into the back buffer (0 = unlimited),
 *  leaving any remainder queued for the next picture so HUD flashes never spike frames. */
void hud_draw_limit(REG("d0", uint16_t max_cells));
/** Shows the back buffer and the colours from the next frame top, and makes
 *  the other buffer the back one. Call it on FLIP_LINE, with the playfield's flip. */
void hud_flip(void);

#endif
