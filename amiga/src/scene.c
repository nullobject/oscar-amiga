/* Oscar OCS prototype: double-buffered tile playfield and bobs.
 *
 * Two display buffers, shown in turn. Each is a "creeping" interleaved bitmap:
 * a plane row is only BUF_WORDS (19) words, and world column c of every row
 * lives at word c, so the bitplane pointers simply advance two bytes per column
 * as the camera moves and nothing ever wraps. Column c therefore shares memory
 * with column c - 19 of the next plane row; only the 19 columns of the current
 * window (two left of the fetch, then the 17 fetched) are valid at any time,
 * and a column entering the window is blitted in, tile by tile, over the one
 * that left. The buffer holds the full level height, so vertical scrolling is
 * just the pointer.
 *
 * This replaces the eloquent-inmates strip buffer used before: that keeps every
 * column twice (76-byte plane rows), and two of them do not fit in 512K of chip
 * RAM beside the tiles and bobs.
 *
 * Bobs are one cookie-cut blit each, clipped to the window, and are erased by
 * copying from a third, bob-free buffer. That needs 1MB of chip RAM, which is
 * the port's target. With -DSAVE_RESTORE there is no third buffer and each bob
 * instead saves the background under it first: an extra blit per bob, but it
 * fits a 512K chip machine. */
#include <clib/exec_protos.h>
#include <exec/memory.h>
#include <hardware/blit.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>

#include "blit.h"
#include "common.h"
#include "copper.h"
#include "replay.h"
#include "scene.h"

#if !defined(SAVE_RESTORE)
#define CLEAN_BUFFER
#endif

extern struct Custom custom;
extern uint8_t stage_bank[];       // chip RAM: NUM_TILES tiles, planes interleaved
extern const uint16_t stage_map[]; // LEVEL_W x LEVEL_H tile ids, row-major
extern uint8_t bobs_bank[];        // chip RAM: per bob, image then mask (interleaved planes)
extern const struct BobDef {
  uint16_t w; // width in words
  uint16_t h; // height in pixels
  uint32_t ofs;
} bobs_tab[];

#define BUF_STRIDE (BUF_WORDS * 2)
#define DRAW_LEFT 2                    // window columns left of the fetch
#define COL_BIAS 4                     // words before column 0 (the window starts at column -3)
#define BUF_LINES (LEVEL_H * TILE_SIZE)
#define BUF_BYTES ((uint32_t)BUF_LINES * SCENE_LINE_BYTES + (LEVEL_W + COL_BIAS + BUF_WORDS) * 2)
#define SAVE_BYTES ((uint32_t)MAX_SAVE_BYTES) // per buffer; the converter sizes it for the busiest frame
#define TILE_ROWS (TILE_SIZE * NB_BPP) // blitter rows in one tile
#define TILE_STEP ((uint32_t)TILE_SIZE * SCENE_LINE_BYTES)
#define NO_COLUMNS (-1000)

/* Shift-and-add forms of the per-plane-count multiplies (vbcc calls a library
 * routine for a 32-bit multiply): a buffer line is NB_BPP * 38 bytes, a tile
 * NB_BPP * 32, and a bob NB_BPP blitter rows per pixel row. */
#if NB_BPP == 5 && BUF_WORDS == 19
#define LINE_OFF(l) (((l) << 7) + ((l) << 5) + ((l) << 4) + ((l) << 3) + ((l) << 2) + ((l) << 1))
#define TILE_OFF(t) (((uint32_t)(t) << 7) + ((uint32_t)(t) << 5))
#define PLANE_ROWS(h) (((h) << 2) + (h))
#elif NB_BPP == 4 && BUF_WORDS == 19
#define LINE_OFF(l) (((l) << 7) + ((l) << 4) + ((l) << 3))
#define TILE_OFF(t) ((uint32_t)(t) << 7)
#define PLANE_ROWS(h) ((h) << 2)
#else
#error add LINE_OFF/TILE_OFF/PLANE_ROWS for this plane count and row size
#endif

#define MAX_DRAWN 64
struct Rect {
  uint8_t *dst;  // top-left word in the buffer
  uint8_t *save; // its saved background
  uint16_t dmod, size;
};
struct Buf {
  uint8_t *base; // address of line 0, plane 0, column -COL_BIAS
  int16_t lo;    // first of the BUF_WORDS valid columns
  uint8_t *save; // saved-background area
  uint8_t *save_top;
  uint16_t count;
  struct Rect rects[MAX_DRAWN];
};

static struct Buf bufs[2];
static uint8_t back; // index of the buffer being drawn (the other is on screen)
#if defined(CLEAN_BUFFER)
static struct Buf clean; // the same tile columns, never any bobs
#endif
static uint8_t *bob_img[NUM_BOBS], *bob_msk[NUM_BOBS];
static int16_t view_col, view_y; // first fetched column and top line of the frame being drawn
static uint16_t view_fine;
uint16_t scene_dropped;

static inline uint8_t *buf_addr(const struct Buf *b, int16_t line, int16_t col) {
  int32_t l = line;
  return b->base + LINE_OFF(l) + (int32_t)((col + COL_BIAS) << 1);
}

/* Blits world column @p col into @p b, all rows. */
static void draw_column(struct Buf *b, int16_t col) {
  if ((uint16_t)col >= LEVEL_W) return; // outside the map: never visible
  const uint16_t *lv = stage_map + col;
  uint8_t *dst = buf_addr(b, 0, col);
  BLIT_WAIT_INLINE();
  custom.bltcon0 = SRCA | DEST | A_TO_D;
  custom.bltcon1 = 0;
  custom.bltamod = 0;
  custom.bltdmod = BUF_STRIDE - 2;
  custom.bltafwm = 0xffff;
  custom.bltalwm = 0xffff;
  for (int16_t n = LEVEL_H; n > 0; n--) {
    uint32_t ofs = TILE_OFF(*lv);
    BLIT_WAIT_INLINE();
    custom.bltapt = (APTR)(stage_bank + ofs);
    custom.bltdpt = (APTR)dst;
    custom.bltsize = (TILE_ROWS << HSIZEBITS) | 1;
    lv += LEVEL_W;
    dst += TILE_STEP;
  }
  clock_tick();
}

/* Makes columns @p lo .. lo + BUF_WORDS - 1 the valid ones in @p b. */
static void set_window(struct Buf *b, int16_t lo) {
  int16_t d = (int16_t)(lo - b->lo);
  if (d >= BUF_WORDS || d <= -BUF_WORDS) {
    for (int16_t c = 0; c < BUF_WORDS; c++) draw_column(b, (int16_t)(lo + c));
  } else {
    for (; d > 0; d--) draw_column(b, (int16_t)(lo + BUF_WORDS - d));
    for (; d < 0; d++) draw_column(b, (int16_t)(lo - d - 1));
  }
  b->lo = lo;
}

static bool buf_alloc(struct Buf *b) {
  b->base = AllocMem(BUF_BYTES, MEMF_CHIP | MEMF_CLEAR);
  b->lo = NO_COLUMNS;
  b->count = 0;
#if defined(CLEAN_BUFFER)
  b->save = NULL;
  return b->base != NULL;
#else
  b->save = AllocMem(SAVE_BYTES, MEMF_CHIP);
  b->save_top = b->save;
  return b->base && b->save;
#endif
}

static void buf_free(struct Buf *b) {
  if (b->base) FreeMem(b->base, BUF_BYTES);
  if (b->save) FreeMem(b->save, SAVE_BYTES);
  b->base = b->save = NULL;
}

bool scene_init(void) {
  for (short i = 0; i < NUM_BOBS; i++) {
    bob_img[i] = bobs_bank + bobs_tab[i].ofs;
    bob_msk[i] = bob_img[i] + (uint32_t)bobs_tab[i].h * bobs_tab[i].w * (NB_BPP * 2);
  }
  bool ok = buf_alloc(&bufs[0]);
#if defined(CLEAN_BUFFER)
  ok = buf_alloc(&clean) && ok;
#endif
  return buf_alloc(&bufs[1]) && ok;
}

void scene_cleanup(void) {
  buf_free(&bufs[0]);
  buf_free(&bufs[1]);
#if defined(CLEAN_BUFFER)
  buf_free(&clean);
#endif
}

uint32_t scene_chip_bytes(void) {
#if defined(CLEAN_BUFFER)
  return BUF_BYTES * 3;
#else
  return (BUF_BYTES + SAVE_BYTES) * 2;
#endif
}

/* Removes the bobs drawn into @p b the last time it was the back buffer. */
static void erase_bobs(struct Buf *b) {
  struct Rect *r = b->rects + b->count;
  BLIT_WAIT_INLINE();
  custom.bltcon0 = SRCA | DEST | A_TO_D;
  custom.bltcon1 = 0;
  custom.bltafwm = 0xffff;
  custom.bltalwm = 0xffff;
#if !defined(CLEAN_BUFFER)
  custom.bltamod = 0;
#endif
  // Newest first: where bobs overlap, a later one's saved background holds the
  // earlier bob's pixels.
  for (uint16_t n = b->count; n > 0; n--) {
    r--;
    BLIT_WAIT_INLINE();
#if defined(CLEAN_BUFFER)
    custom.bltamod = r->dmod;
    custom.bltapt = (APTR)(clean.base + (r->dst - b->base));
#else
    custom.bltapt = (APTR)r->save;
#endif
    custom.bltdmod = r->dmod;
    custom.bltdpt = (APTR)r->dst;
    custom.bltsize = r->size;
  }
  b->count = 0;
  b->save_top = b->save;
}

void scene_begin(int16_t cam_x, int16_t cam_y) {
  struct Buf *b = &bufs[back];
  view_col = (int16_t)(((cam_x + 15) >> 4) - 1); // the fetch starts one word early
  view_y = cam_y;
  view_fine = (uint16_t)((16 - (cam_x & 15)) & 15);
  int16_t lo = (int16_t)(view_col - DRAW_LEFT);
#if defined(CLEAN_BUFFER)
  // First, so the erase copies today's columns: wherever a column has changed
  // under an old bob, the back buffer is about to get the same one.
  set_window(&clean, lo);
#endif
  erase_bobs(b);
  set_window(b, lo);
}

/* Draws bob @p id with its top-left at world (@p wx, @p wy) into the back buffer. */
void bob_draw(uint16_t id, int16_t wx, int16_t wy) {
  struct Buf *bf = &bufs[back];
  const struct BobDef *b = &bobs_tab[id];
  int16_t dx = (int16_t)(wx - (view_col << 4) + (DRAW_LEFT << 4));
  if (dx < 0) return;
  int16_t word = dx >> 4;
  uint16_t shift = dx & 15;
  if (word >= BUF_WORDS) return;
  int16_t w = (int16_t)b->w;
  int16_t words = shift ? (int16_t)(w + 1) : w; // the shifted-out pixels need a trailing word
  if (word + words > BUF_WORDS) words = (int16_t)(BUF_WORDS - word);
  // A trailing word beyond the bob's own takes no new mask bits; a clipped last
  // word must drop the bits that would carry into the next plane row.
  uint16_t alwm = words > w ? 0x0000 : (uint16_t)(0xffffu << shift);

  int16_t y = wy, h = (int16_t)b->h;
  uint8_t *img = bob_img[id], *msk = bob_msk[id];
  if (y < 0) { // rare: skip the rows above the buffer
    uint32_t skip = (uint32_t)(-y) * (uint16_t)(w * NB_BPP * 2);
    img += skip;
    msk += skip;
    h = (int16_t)(h + y);
    y = 0;
  }
  if (y + h > BUF_LINES) h = (int16_t)(BUF_LINES - y);
  if (h <= 0) return;

  uint16_t rows = (uint16_t)PLANE_ROWS(h);
  uint16_t size = (uint16_t)((rows << HSIZEBITS) | words);
  uint16_t dmod = (uint16_t)(BUF_STRIDE - (words << 1));
  if (bf->count >= MAX_DRAWN) {
    scene_dropped++;
    return;
  }
  uint8_t *dst = buf_addr(bf, y, (int16_t)(bf->lo + word));
  struct Rect *r = &bf->rects[bf->count];
#if !defined(CLEAN_BUFFER)
  uint16_t bytes = (uint16_t)(rows * (uint16_t)(words << 1));
  if ((uint32_t)(bf->save_top - bf->save) + bytes > SAVE_BYTES) {
    scene_dropped++;
    return;
  }
  r->save = bf->save_top;
  bf->save_top += bytes;
#endif
  bf->count++;
  r->dst = dst;
  r->dmod = dmod;
  r->size = size;

#if !defined(CLEAN_BUFFER)
  // Save what is under the bob, then cut the bob in.
  BLIT_WAIT_INLINE();
  custom.bltcon0 = SRCA | DEST | A_TO_D;
  custom.bltcon1 = 0;
  custom.bltafwm = 0xffff;
  custom.bltalwm = 0xffff;
  custom.bltamod = dmod;
  custom.bltdmod = 0;
  custom.bltapt = (APTR)dst;
  custom.bltdpt = (APTR)r->save;
  custom.bltsize = size;
#endif

  uint16_t smod = (uint16_t)((w - words) << 1);
  BLIT_WAIT_INLINE();
  custom.bltcon0 = (uint16_t)((shift << 12) | SRCA | SRCB | SRCC | DEST | 0xca);
  custom.bltcon1 = (uint16_t)(shift << 12);
  custom.bltafwm = 0xffff;
  custom.bltalwm = alwm;
  custom.bltamod = smod;
  custom.bltbmod = smod;
  custom.bltcmod = dmod;
  custom.bltdmod = dmod;
  custom.bltapt = (APTR)msk;
  custom.bltbpt = (APTR)img;
  custom.bltcpt = (APTR)dst;
  custom.bltdpt = (APTR)dst;
  custom.bltsize = size;
}

void scene_flip(void) {
  uint32_t p = (uint32_t)buf_addr(&bufs[back], view_y, view_col);
  uint16_t *c = coplist + COP_BPLPT;
  for (short i = 0; i < NB_BPP; i++, c += 4, p += BUF_STRIDE) {
    c[0] = (uint16_t)(p >> 16);
    c[2] = (uint16_t)p;
  }
  coplist[COP_BPLCON1] = (uint16_t)(view_fine | (view_fine << 4));
  back ^= 1;
}
