/* Oscar OCS prototype: the tile playfield.
 *
 * This is eloquent-inmates' scene.c cut down to the tile stream (no bobs yet)
 * and widened: 4 or 5 bitplanes instead of 3, 16-bit tile ids instead of 8-bit, and
 * a tile bank that the converter already stores doubled. The strip buffer
 * itself (nearbuf.c/.h) is the engine's, unchanged apart from its column period. */
#include <clib/exec_protos.h>
#include <exec/memory.h>
#include <hardware/blit.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>
#include <string.h>

#include "blit.h"
#include "common.h"
#include "copper.h"
#include "nearbuf.h"
#include "scene.h"
#include "replay.h"
#include "stage.h"

extern struct Custom custom;
extern uint8_t stage_bank[];        // chip RAM: NUM_TILES doubled tiles
extern const uint16_t stage_map[];  // LEVEL_W x LEVEL_H tile ids, row-major
extern uint8_t bobs_bank[];         // chip RAM: per bob, image then mask (interleaved planes)
extern const struct BobDef {
  uint16_t w; // width in words
  uint16_t h; // height in pixels
  uint32_t ofs;
} bobs_tab[];

int16_t camera_x, camera_y;

#define BLANK_LINE_BYTES FETCH_BYTES
#define PREFETCH_MARGIN 32
#define TILE_ROWS (TILE_SIZE * NB_BPP)      // blitter rows in one tile
#define DBL_TILE_BYTES (TILE_ROWS * 2 * 2)  // each plane row twice, one word each
#define TWIN_DMOD (NB_COLS * 2 - 2)
#define TWIN_ROWS (TILE_ROWS * 2)
#define TILE_STEP ((uint32_t)TILE_SIZE * NB_LINE_BYTES)

static uint8_t *bg_alloc, *bg_data;
static uint32_t bg_alloc_bytes;
static struct NearBuf nearbuf;

#define SLOT_UNKNOWN 0xffff
static uint16_t slot_tile[NB_MAX_ROWS][32];
static uint32_t row_off[NB_MAX_ROWS];
static uint16_t blit_count;

/* Shift-and-add forms of the per-plane-count multiplies (vbcc calls a library
 * routine for a 32-bit multiply): a buffer line is NB_BPP * 76 bytes, a doubled
 * tile NB_BPP * 64, and a bob NB_BPP blitter rows per pixel row. */
#if NB_BPP == 5 && NB_LINE_BYTES == 380
#define LINE_OFF(l) (((l) << 8) + ((l) << 6) + ((l) << 5) + ((l) << 4) + ((l) << 3) + ((l) << 2))
#define TILE_OFF(t) (((uint32_t)(t) << 8) + ((uint32_t)(t) << 6))
#define PLANE_ROWS(h) (((h) << 2) + (h))
#elif NB_BPP == 4 && NB_LINE_BYTES == 304
#define LINE_OFF(l) (((l) << 8) + ((l) << 5) + ((l) << 4))
#define TILE_OFF(t) ((uint32_t)(t) << 8)
#define PLANE_ROWS(h) ((h) << 2)
#else
#error add LINE_OFF/TILE_OFF/PLANE_ROWS for this plane count and line size
#endif

/* Byte offset of buffer (line, word); word may be negative. */
static inline int32_t buf_off(int16_t line, int16_t word) {
  int32_t l = line;
  return LINE_OFF(l) + (int32_t)(word << 1);
}

bool scene_init(void) {
  for (int16_t r = 0; r < LEVEL_H; r++) row_off[r] = (uint32_t)buf_off((int16_t)(r << 4), 0);
  uint32_t lines = (uint32_t)LEVEL_H * TILE_SIZE;
  bg_alloc_bytes = (uint32_t)BLANK_LINE_BYTES + NB_FRONT_PAD + lines * NB_LINE_BYTES;
  bg_alloc = AllocMem(bg_alloc_bytes, MEMF_CHIP | MEMF_CLEAR);
  if (!bg_alloc) return false;
  bg_data = bg_alloc + BLANK_LINE_BYTES + NB_FRONT_PAD;
  nb_reset(&nearbuf, LEVEL_W, LEVEL_H);
  memset(slot_tile, 0xff, sizeof(slot_tile));
  return true;
}

void scene_cleanup(void) {
  if (bg_alloc) FreeMem(bg_alloc, bg_alloc_bytes);
  bg_alloc = NULL;
}

static uint16_t run_deadline, run_sync;

static inline bool out_of_time(void) {
  if (!run_deadline) return false;
  uint16_t line = BEAM_LINE();
  return line >= run_deadline && line <= run_sync;
}

/* The strip buffer's platform hook (see nearbuf.h): one blit writes a tile into
 * both column copies. Tiles whose slot already holds them are skipped. */
int16_t nb_hw_column(int16_t col, int16_t from, int16_t to, int16_t res) {
  static const uint16_t blank = 0;
  bool setup = false;
  const uint16_t *lv = &blank;
  uint16_t lstep = 0;
  if ((uint16_t)col < LEVEL_W) {
    lv = stage_map + (uint32_t)from * LEVEL_W + col; // once per column, not per tile
    lstep = LEVEL_W;
  }
  uint16_t *st = &slot_tile[from][res];
  uint8_t *dst = bg_data + row_off[from] + (res << 1);
  int16_t n = (int16_t)(to - from + 1);
  for (; n > 0; n--) {
    uint16_t t = *lv;
    if (*st != t) {
      if (out_of_time()) break;
      if (!setup) {
        BLIT_WAIT_INLINE();
        custom.bltcon0 = SRCA | DEST | A_TO_D;
        custom.bltcon1 = 0;
        custom.bltamod = 0;
        custom.bltdmod = TWIN_DMOD;
        custom.bltafwm = 0xffff;
        custom.bltalwm = 0xffff;
        setup = true;
      }
      *st = t;
      uint32_t ofs = TILE_OFF(t);
      BLIT_WAIT_INLINE();
      custom.bltapt = (APTR)(stage_bank + ofs);
      custom.bltdpt = (APTR)dst;
      custom.bltsize = (TWIN_ROWS << HSIZEBITS) | 1;
      blit_count++;
    }
    lv += lstep;
    st += 32;
    dst += TILE_STEP;
  }
  return (int16_t)(to + 1 - n);
}

void scene_render(void) { nb_prepare(&nearbuf, camera_x); }

// --- bobs ---------------------------------------------------------------------
// The scheme is eloquent-inmates': a bob is one cookie-cut blit into the
// interleaved buffer, only ever inside the one-period draw window, and is erased
// by copying its rectangle back from its twin in the other column copy.

#define BUF_LINES (LEVEL_H * TILE_SIZE)
#define MAX_DRAWN 64
struct DrawnRect {
  int16_t line, word, words, rows;
};
static struct DrawnRect drawn[MAX_DRAWN];
static uint8_t drawn_count;
static uint8_t *bob_img[NUM_BOBS], *bob_msk[NUM_BOBS];
static struct NearView bob_view;

void bobs_init(void) {
  for (short i = 0; i < NUM_BOBS; i++) {
    bob_img[i] = bobs_bank + bobs_tab[i].ofs;
    bob_msk[i] = bob_img[i] + (uint32_t)bobs_tab[i].h * bobs_tab[i].w * (NB_BPP * 2);
  }
}

/* Erases every bob drawn last frame (restore from the twin copy; a rectangle is
 * split where it crosses a copy boundary). */
void bobs_erase(void) {
  struct DrawnRect *d = drawn;
  for (uint8_t i = 0; i < drawn_count; i++, d++) {
    int16_t word = d->word, n = d->words;
    while (n > 0) {
      int16_t edge = nb_copy_end(word);
      int16_t k = edge - word < n ? (int16_t)(edge - word) : n;
      uint8_t *dst = bg_data + buf_off(d->line, word);
      uint16_t mod = (uint16_t)(NB_STRIDE - (k << 1));
      BLIT_WAIT_INLINE();
      custom.bltcon0 = SRCA | DEST | A_TO_D;
      custom.bltcon1 = 0;
      custom.bltafwm = 0xffff;
      custom.bltalwm = 0xffff;
      custom.bltamod = mod;
      custom.bltdmod = mod;
      custom.bltapt = (APTR)(dst + nb_twin_delta(word));
      custom.bltdpt = (APTR)dst;
      custom.bltsize = (uint16_t)((d->rows << HSIZEBITS) | k);
      word = (int16_t)(word + k);
      n = (int16_t)(n - k);
    }
  }
  drawn_count = 0;
}

/* Call once per frame, after the camera is set and before bob_draw. */
void bobs_begin(void) { nb_view(&bob_view, camera_x); }

/* Draws bob @p id with its top-left at world (@p wx, @p wy). */
void bob_draw(uint16_t id, int16_t wx, int16_t wy) {
  const struct BobDef *b = &bobs_tab[id];
  int16_t dx = nb_draw_x(&bob_view, wx);
  if (dx < 0 || drawn_count >= MAX_DRAWN) return;
  int16_t word = dx >> 4;
  uint16_t shift = dx & 15;
  if (word >= NB_DRAW_WORDS) return;
  int16_t w = (int16_t)b->w;
  int16_t words = shift ? (int16_t)(w + 1) : w; // the shifted-out pixels need a trailing word
  if (word + words > NB_DRAW_WORDS) words = (int16_t)(NB_DRAW_WORDS - word);
  // A trailing word beyond the bob's own takes no new mask bits; a clipped last
  // word must drop the bits that would carry into the next plane row (AGENTS.md).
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

  int16_t bword = (int16_t)(nb_draw_word(&bob_view) + word);
  uint8_t *dst = bg_data + buf_off(y, bword);
  uint16_t smod = (uint16_t)((w - words) << 1);
  uint16_t dmod = (uint16_t)(NB_STRIDE - (words << 1));
  int16_t rows = (int16_t)PLANE_ROWS(h);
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
  custom.bltsize = (uint16_t)((rows << HSIZEBITS) | words);

  struct DrawnRect *d = &drawn[drawn_count++];
  d->line = y;
  d->word = bword;
  d->words = words;
  d->rows = rows;
}

void scene_prefetch(int16_t shown_x, uint16_t sync_line) {
  run_deadline = sync_line - PREFETCH_MARGIN;
  run_sync = sync_line;
  nb_track(&nearbuf, camera_x);
  if (!out_of_time()) nb_prefetch(&nearbuf, camera_x, shown_x);
  run_deadline = 0;
  blit_wait();
}

uint16_t scene_take_blits(void) {
  uint16_t n = blit_count;
  blit_count = 0;
  return n;
}

void scene_update_scroll(void) {
  struct NearView v;
  nb_view(&v, camera_x);
  uint16_t fine = scroll_fine(camera_x);
  uint32_t p = (uint32_t)bg_data + buf_off(camera_y, v.word);
  uint16_t *c = coplist + COP_BPLPT;
  for (short i = 0; i < NB_BPP; i++, c += 4, p += NB_STRIDE) {
    c[0] = (uint16_t)(p >> 16);
    c[2] = (uint16_t)p;
  }
  coplist[COP_BPLCON1] = (uint16_t)(fine | (fine << 4));
}
