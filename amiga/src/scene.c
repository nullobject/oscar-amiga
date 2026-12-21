/* Oscar OCS prototype: double-buffered tile playfield and bobs.
 *
 * Two display buffers, shown in turn, and a third that never has bobs in it.
 * Each is a "creeping" interleaved bitmap: a plane row is only BUF_WORDS (19)
 * words, and world column c of every row lives at word c, so the bitplane
 * pointers simply advance two bytes per column as the camera moves and nothing
 * ever wraps. Column c therefore shares memory with column c - 19 of the next
 * plane row; only the 19 columns of the current window (two left of the fetch,
 * then the 17 fetched) are valid at any time, and a column entering the window
 * is blitted in, tile by tile, over the one that left. The buffer holds the
 * full level height, so vertical scrolling is just the pointer.
 *
 * Bobs are one cookie-cut blit each, clipped to the window, and are erased by
 * copying their rectangles back from the bob-free buffer. Three buffers need
 * 1MB of chip RAM, which is the port's target.
 *
 * Some map cells have tile pixels that belong in front of the sprites. After
 * the bobs, every such cell a bob's rectangle touched gets those pixels blitted
 * back on top, once per picture. They are the background's own pixels, so the
 * erase needs to know nothing about them.
 *
 * The per-bob work is in bobs.s; this file sets it up. */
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

extern struct Custom custom;
extern uint8_t stage_bank[];         // chip RAM: NUM_TILES tiles, planes interleaved
extern const uint16_t stage_map[];   // LEVEL_W x LEVEL_H tile ids, row-major
extern const uint16_t stage_front[]; // LEVEL_W x LEVEL_H front ids (0 = none)
extern const uint16_t front_tab[];   // per front id: its tile
extern uint8_t front_bank[];         // chip RAM: per front id, its mask laid out as a tile
extern uint8_t bobs_bank[];          // chip RAM: per bob, image then mask (interleaved planes)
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
#define TILE_ROWS (TILE_SIZE * NB_BPP) // blitter rows in one tile
#define TILE_BYTES (TILE_ROWS * 2)
#define TILE_STEP ((uint32_t)TILE_SIZE * SCENE_LINE_BYTES)
#define NO_COLUMNS (-1000)

// --- shared with bobs.s (layouts are repeated there) --------------------------
#define MAX_DRAWN 64
struct Rect {
  uint8_t *dst;        // top-left word in the buffer
  uint16_t dmod, size; // destination modulo and BLTSIZE
  int16_t y, h;        // buffer lines
  int16_t word, words; // window words
};
struct BobInfo {
  uint8_t *img, *msk;
  uint16_t w, h, row_bytes, pad;
};
struct FrontCell { // 6 bytes
  uint8_t *dst;
  uint16_t fid;
};
struct FrontPtrs {
  uint8_t *msk, *img;
};
#define MAX_FRONT 192
#define STAMP_COLS 32

void bobs_draw(__reg("a0") const uint16_t *records, __reg("d0") uint16_t count);
void bobs_erase(__reg("a0") struct Rect *first, __reg("a1") struct Rect *end, __reg("d0") int32_t clean_delta);
void front_mark(__reg("a0") struct Rect *first, __reg("a1") struct Rect *end);
void front_draw(__reg("a0") struct FrontCell *first, __reg("a1") struct FrontCell *end);

// The back buffer for the picture being drawn.
uint8_t *bd_base;                    // address of line 0, plane 0, window word 0
int16_t bd_org_x;                    // world x of window word 0
int16_t bd_lo;                       // world column of window word 0
struct Rect *bd_rect, *bd_rect_end;  // next free rect, and the end of the list
struct BobInfo bob_info[NUM_BOBS];
uint32_t line_off[BUF_LINES];        // byte offset of each buffer line
uint16_t scene_dropped;
// Front cells touched by this picture's bobs; front_stamp marks the cells
// already listed (by tile row and window word), so each is redrawn once.
struct FrontCell *front_next, *front_end;
uint8_t front_stamp[LEVEL_H][STAMP_COLS], front_stamp_val;
const uint16_t *front_row[LEVEL_H];
struct FrontPtrs front_ptrs[NUM_FRONT];
// -----------------------------------------------------------------------------

struct Buf {
  uint8_t *base;         // address of line 0, plane 0, column -COL_BIAS
  int16_t lo;            // first of the BUF_WORDS valid columns
  struct Rect *rect_top; // one past the last bob rect
  struct Rect rects[MAX_DRAWN];
};

static struct Buf bufs[2];
static struct Buf clean; // the same tile columns, never any bobs
static uint8_t back;     // index of the buffer being drawn (the other is on screen)
static struct FrontCell front_list[MAX_FRONT];
static int16_t view_col, view_y; // first fetched column and top line of the picture being drawn
static uint16_t view_fine;
uint32_t scene_front_blits;

// -DNOBLIT starts no blits, leaving only the CPU's share of the work (profiling).
#if defined(NOBLIT)
#define BLIT_GO(size) ((void)0)
#else
#define BLIT_GO(size) (custom.bltsize = (size))
#endif

static inline uint8_t *buf_addr(const struct Buf *b, int16_t line, int16_t col) {
  return b->base + line_off[line] + (int32_t)((col + COL_BIAS) << 1);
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
    uint8_t *src = stage_bank + (uint32_t)*lv * TILE_BYTES;
    BLIT_WAIT_INLINE();
    custom.bltapt = (APTR)src;
    custom.bltdpt = (APTR)dst;
    BLIT_GO((TILE_ROWS << HSIZEBITS) | 1);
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
  b->rect_top = b->rects;
  return b->base != NULL;
}

static void buf_free(struct Buf *b) {
  if (b->base) FreeMem(b->base, BUF_BYTES);
  b->base = NULL;
}

bool scene_init(void) {
  for (short i = 0; i < NUM_BOBS; i++) {
    struct BobInfo *bi = &bob_info[i];
    bi->w = bobs_tab[i].w;
    bi->h = bobs_tab[i].h;
    bi->row_bytes = (uint16_t)(bi->w * NB_BPP * 2);
    bi->img = bobs_bank + bobs_tab[i].ofs;
    bi->msk = bi->img + (uint32_t)bi->h * bi->row_bytes;
  }
  for (short i = 0; i < BUF_LINES; i++) line_off[i] = (uint32_t)i * SCENE_LINE_BYTES;
  for (short i = 0; i < LEVEL_H; i++) front_row[i] = stage_front + (uint32_t)i * LEVEL_W;
  for (short i = 0; i < NUM_FRONT; i++) {
    front_ptrs[i].msk = front_bank + (uint32_t)i * TILE_BYTES;
    front_ptrs[i].img = stage_bank + (uint32_t)front_tab[i] * TILE_BYTES;
  }
  bool ok = buf_alloc(&bufs[0]);
  ok = buf_alloc(&clean) && ok;
  return buf_alloc(&bufs[1]) && ok;
}

void scene_cleanup(void) {
  buf_free(&bufs[0]);
  buf_free(&bufs[1]);
  buf_free(&clean);
}

uint32_t scene_chip_bytes(void) { return BUF_BYTES * 3; }

void scene_begin(int16_t cam_x, int16_t cam_y) {
  struct Buf *b = &bufs[back];
  view_col = (int16_t)(((cam_x + 15) >> 4) - 1); // the fetch starts one word early
  view_y = cam_y;
  view_fine = (uint16_t)((16 - (cam_x & 15)) & 15);
  int16_t lo = (int16_t)(view_col - DRAW_LEFT);

  // The clean buffer first, so the erase copies today's columns: wherever a
  // column has changed under an old bob, the back buffer is about to get it too.
  set_window(&clean, lo);
  bobs_erase(b->rects, b->rect_top, (int32_t)(clean.base - b->base));
  set_window(b, lo);

  bd_base = buf_addr(b, 0, lo);
  bd_org_x = (int16_t)(lo << 4);
  bd_lo = lo;
  bd_rect = b->rects;
  bd_rect_end = b->rects + MAX_DRAWN;
  front_next = front_list;
  front_end = front_list + MAX_FRONT;
  if (++front_stamp_val == 0) { // wrapped: forget the old marks
    for (short i = 0; i < LEVEL_H; i++)
      for (short j = 0; j < STAMP_COLS; j++) front_stamp[i][j] = 0;
    front_stamp_val = 1;
  }
}

void scene_bobs(const uint16_t *records, uint16_t count) {
  for (; count > 8; count -= 8, records += 8 * 3) {
    bobs_draw(records, 8);
    clock_tick();
  }
  bobs_draw(records, count);
}

void scene_end(void) {
  struct Buf *b = &bufs[back];
  b->rect_top = bd_rect;
  front_mark(b->rects, b->rect_top);
  clock_tick();
  front_draw(front_list, front_next);
  scene_front_blits += (uint16_t)(front_next - front_list);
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
