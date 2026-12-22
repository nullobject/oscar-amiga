/* Oscar OCS prototype: double-buffered tile playfield and bobs.
 *
 * Two display buffers, shown in turn, and a third that never has bobs in it.
 * Each holds a window of the map, the tile columns and rows that a picture can
 * show, so the buffers are the same size whatever the size of the map, and the
 * map can scroll any distance both ways.
 *
 * Across, a buffer is a "creeping" interleaved bitmap: a plane row is only
 * BUF_WORDS (19) words, and world column c of every row lives at word c, so
 * the bitplane pointers simply advance two bytes per column as the camera
 * moves and nothing ever wraps. Column c therefore shares memory with column
 * c - 19 of the next plane row; only the 19 columns of the current window (two
 * left of the fetch, then the 17 fetched) are valid at any time, and a column
 * entering the window is blitted in over the one that left.
 *
 * Down, there are two cases. A buffer has 32 tile rows, and a map that is no
 * taller (the stages that scroll across are 32 rows) is simply all there: the
 * window is every row, and scrolling up and down is just the pointer. For a
 * taller map the buffer is a ring of 16 tile rows that is stored twice: map
 * row r is at buffer row r & 15, and again 16 rows (256 lines) below that. The
 * picture starts at buffer line (camera y & 255) and its 240 lines run on into
 * the second copy, so it is always one unbroken piece of memory: the display
 * needs no split and a bob no second blit, wherever the ring's seam is. A row
 * entering the window is blitted over the one that left, in both copies. (The
 * last row of the second copy would never be shown, and is not kept up.)
 *
 * New tiles are blitted into the bob-free buffer, and copied from there into
 * a display buffer in a few big blits. A new row of a tall map is 1520 words
 * that are moved six times in all (drawn, copied to the second copy, and both
 * to each display buffer): about 60 raster lines on the picture it arrives in
 * and 25 on the next. A map that fits pays none of that, which is why the
 * ring is only used where it is needed.
 *
 * Bobs are one cookie-cut blit each, clipped to the window, and are erased by
 * copying their rectangles back from the bob-free buffer; rectangles of
 * neighbouring bobs that overlap are joined into one box first. Three buffers
 * need 1MB of chip RAM, which is the port's target.
 *
 * Some map cells have tile pixels that belong in front of the sprites. After
 * the bobs, every such cell a bob's rectangle touched gets those pixels blitted
 * back on top, once per picture. They are the background's own pixels, so the
 * erase needs to know nothing about them. Where the whole tile is in front
 * ("solid": the ground), nothing of a bob shows: a bob is cut short at solid
 * tile rows at its top and bottom, and not drawn at all if none is left.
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
#include "scene.h"

extern struct Custom custom;

#define BUF_STRIDE (BUF_WORDS * 2)
#define DRAW_LEFT 2                    // window columns left of the fetch
#define COL_BIAS 4                     // words before column 0 (the window starts at column -3)
#define BUF_ROWS 32                    // tile rows in a buffer: a map up to this height is all there
#define BUF_LINES (BUF_ROWS * TILE_SIZE)
#define RING_ROWS 16                   // a taller map: tile rows in the window, and in the ring
#define RING_LINES (RING_ROWS * TILE_SIZE)
#define COPY_LINES (RING_LINES - TILE_SIZE) // lines of the ring that are stored twice
#define BUF_BYTES ((uint32_t)BUF_LINES * SCENE_LINE_BYTES + (MAX_LEVEL_W + COL_BIAS + BUF_WORDS) * 2)
#define TILE_ROWS (TILE_SIZE * NB_BPP) // blitter rows in one tile
#define TILE_BYTES (TILE_ROWS * 2)
#define TILE_STEP ((int32_t)TILE_SIZE * SCENE_LINE_BYTES) // one tile down in a buffer
#define NO_COLUMNS (-1000)
#define NO_ROWS (-1000)

// --- shared with bobs.s (layouts are repeated there) --------------------------
#define MAX_DRAWN 96
struct Rect {          // an area to erase: one bob's, or several bobs' bounding box
  int16_t y, h;        // buffer lines
  int16_t word, words; // window words
};
struct BobInfo {
  uint8_t *img, *msk;
  uint16_t w, h, row_bytes;
  uint16_t slack; // transparent pixel columns at the right of the last word: a shift up to this needs no extra word
};
struct FrontCell { // 10 bytes
  uint8_t *dst;
  uint16_t value; // the cell's front_map value: front id, FRONT_SOLID
  uint16_t *cell; // where it belongs in front_map
};
struct FrontPtrs {
  uint8_t *msk, *img;
};
#define MAX_FRONT 192
#define FRONT_SOLID 0x8000

void bobs_draw(__reg("a0") const uint16_t *records, __reg("d0") uint16_t count);
void bobs_erase(__reg("a0") struct Rect *first, __reg("a1") struct Rect *end, __reg("d0") int32_t clean_delta,
                __reg("a2") uint8_t *window);
void front_draw(__reg("a0") struct FrontCell *first, __reg("a1") struct FrontCell *end);
void tiles_run(__reg("a0") const uint16_t *cells, __reg("a1") uint8_t *dst, __reg("a2") const uint8_t *bank,
               __reg("d0") uint16_t count, __reg("d1") int32_t cell_step, __reg("d2") int32_t dst_step);
void buf_copy(__reg("a0") const uint8_t *src, __reg("a1") uint8_t *dst, __reg("d0") uint16_t words,
              __reg("d1") uint16_t plane_rows);
void blits_finish(void);
void bob_hflip_into(__reg("a0") const struct BobInfo *src, __reg("a1") struct BobInfo *dst,
                    __reg("a2") uint8_t *chip_dst);
uint16_t hw_spr_promote(__reg("a0") uint16_t *recs, __reg("d0") uint16_t count,
                        __reg("a1") uint16_t *hw_buf, __reg("d1") int16_t cam_x,
                        __reg("d2") int16_t cam_y);

// These are defined in bobs.s, next to each other, so that it can reach them
// all from one address register.
// The back buffer for the picture being drawn.
extern uint8_t *bd_base;                    // address of line 0, plane 0, window word 0
extern int16_t bd_org_x;                    // world x of window word 0
extern int16_t bd_lo;                       // world column of window word 0
extern int16_t bd_win_y;                    // world y of the window's first line
extern int16_t bd_win_lines;                // lines in the window
extern int16_t bd_top;                      // the buffer line its first is
extern int16_t bd_row0;                     // map row of buffer row 0 (a multiple of 16)
extern struct Rect *bd_rect, *bd_rect_end;  // next free rect, and the end of the list
extern struct Rect *bd_rect_first;          // the start of it
extern struct BobInfo *bob_info;            // per bob of the stage
extern uint32_t line_off[BUF_LINES];        // byte offset of each buffer line
extern struct FrontCell *front_next, *front_end;
extern int16_t front_last_col;              // the map's last column
extern int32_t front_row_bytes;             // bytes in a row of front_map
// And these here.
uint16_t scene_dropped;
uint32_t scene_hw_sprites;
// Front cells touched by this picture's bobs. front_map is the stage's front
// ids, with FRONT_SOLID set where the whole tile is in front of the sprites. A
// cell is marked there while it is on the list, so each is redrawn once.
uint16_t *front_map;
// The same as bits, a row of FRONT_ROWB bytes per map row, first column in bit
// 7: cells with a front, cells that are solid, and all ones (for rects too wide
// for one long of bits). Two spare bytes: a long is read at the last word. All
// of these have a row more than the map, with nothing in front: the window can
// reach one row past the last (it is never shown).
#define FRONT_ROWB (MAX_LEVEL_W / 8)
uint8_t front_any[(MAX_LEVEL_H + 1) * FRONT_ROWB + 2], front_solid[(MAX_LEVEL_H + 1) * FRONT_ROWB + 2];
uint8_t front_ones[BUF_ROWS * FRONT_ROWB + 2];
uint16_t *front_row[MAX_LEVEL_H + 1];
struct FrontPtrs *front_ptrs;        // per front id
// -----------------------------------------------------------------------------

struct Buf {
  uint8_t *base;         // address of line 0, plane 0, column -COL_BIAS
  int16_t lo;            // first of the BUF_WORDS valid columns
  int16_t row0;          // first of the valid rows
  struct Rect *rect_top; // one past the last bob rect
  uint8_t *rect_window;  // window word 0 of line 0 when they were made
  struct Rect rects[MAX_DRAWN];
};

static struct Buf bufs[2];
static struct Buf clean; // the same tiles, never any bobs
static uint8_t back;     // index of the buffer being drawn (the other is on screen)
static struct FrontCell front_list[MAX_FRONT];
static const struct Stage *stage;
static bool ring;        // the map is taller than a buffer
static int16_t win_rows; // tile rows in the window
static uint16_t column_rows;   // plane rows of a column that are kept up: all of them, or the ring's
static int32_t map_row_bytes;  // from a map cell to the one below
static void *stage_mem; // bob_info (+ flip cache slots), flip_slot[], front_ptrs, and a byte per front id
static uint32_t stage_mem_bytes;
#define FLIP_POOL_BYTES (12U * 1024U)
#define FLIP_SLOTS 36
struct FlipSlot {
  int16_t owner;  // src bob id, or -1
  uint16_t off;   // byte offset inside flip_pool
  uint16_t sz;    // byte size inside flip_pool
  uint16_t stamp; // flip_frame when last used
};
static uint8_t *flip_pool;       // 16 KB Chip RAM on-demand H-flip cache (allocated at init for live stages)
static int16_t *flip_slot;       // per src bob id -> cached bob_info index, or -1
static struct FlipSlot flip_meta[FLIP_SLOTS];
static uint16_t flip_next_slot;
static uint16_t flip_pool_ofs;
static uint16_t flip_frame;
static uint16_t flip_num_bobs;

/* Double-buffered OCS hardware sprite DMA lists (4 attached 15-colour pairs = 8 channels).
 * Any ww=1 5bpp bob whose non-zero pixels all lie in COLOR17..COLOR31 (plane4 == mask)
 * and does not overlap a foreground mask tile is promoted to an OCS hardware sprite
 * in bobs.s (hw_spr_filter / hw_spr_emit), eliminating its Blitter draw, erase, and scan_rect. */
#define HW_SPR_CHANS 8
#define HW_SPR_CHAN_WORDS 64
#define HW_SPR_BUF_BYTES ((uint32_t)HW_SPR_CHANS * HW_SPR_CHAN_WORDS * 2U)

extern uint8_t *bob_hw_ok;
extern uint16_t hw_pf_top, hw_diw_left;

static uint16_t *hw_spr_buf[2];
static uint8_t hw_prepared;

static void hw_spr_clear_buf(uint8_t idx) {
  uint16_t *buf = hw_spr_buf[idx];
  if (!buf) return;
  for (short ch = 0; ch < HW_SPR_CHANS; ch++) {
    buf[ch * HW_SPR_CHAN_WORDS] = 0;
    buf[ch * HW_SPR_CHAN_WORDS + 1] = 0;
  }
}

static bool bob_all_high_colors(const struct BobInfo *bi) {
#if NB_BPP == 5
  if (bi->w != 1 || bi->h == 0) return false;
  const uint16_t *img = (const uint16_t *)bi->img;
  const uint16_t *msk = (const uint16_t *)bi->msk;
  for (uint16_t y = 0; y < bi->h; y++, img += 5, msk += 5) {
    if (img[4] != msk[0]) return false;
  }
  return true;
#else
  (void)bi;
  return false;
#endif
}
static int16_t view_col, view_line; // first fetched column and first buffer line of the picture being drawn
static uint16_t view_fine;
uint32_t scene_front_blits;
uint16_t scene_phase[SCENE_PHASES];
#define PHASE(n, t0) (scene_phase[n] = (uint16_t)(scene_phase[n] + (uint16_t)(clock_tick() - (t0))))

static inline uint8_t *buf_addr(const struct Buf *b, int16_t line, int16_t col) {
  return b->base + line_off[line] + (int32_t)((col + COL_BIAS) << 1);
}

static inline const uint16_t *map_cell(int16_t row, int16_t col) { return stage->map + (int32_t)row * stage->w + col; }

/* Blits world column @p col into the bob-free buffer: the rows of the window
 * that starts at row @p r0, each at its place in the ring (not in the second copy). */
static void draw_column(int16_t col, int16_t r0) {
  if ((uint16_t)col >= stage->w) return; // outside the map: never visible
  int16_t n = win_rows;
  if (r0 + n > (int16_t)stage->h) n = (int16_t)(stage->h - r0);
  if (n <= 0) return;
  int16_t slot = ring ? (int16_t)(r0 & (RING_ROWS - 1)) : r0;
  int16_t first = ring ? (int16_t)(RING_ROWS - slot) : n; // rows before the ring's seam
  if (first > n) first = n;
  tiles_run(map_cell(r0, col), buf_addr(&clean, (int16_t)(slot * TILE_SIZE), col), stage->tile_bank, (uint16_t)first,
            map_row_bytes, TILE_STEP);
  if (n > first)
    tiles_run(map_cell((int16_t)(r0 + first), col), buf_addr(&clean, 0, col), stage->tile_bank, (uint16_t)(n - first),
              map_row_bytes, TILE_STEP);
  clock_tick();
}

/* Blits map row @p row into the bob-free buffer (both copies if ring): the
 * columns of the window that starts at column @p lo. */
static void draw_row(int16_t row, int16_t lo) {
  if ((uint16_t)row >= stage->h) return;
  int16_t c0 = lo, c1 = (int16_t)(lo + BUF_WORDS);
  if (c0 < 0) c0 = 0;
  if (c1 > (int16_t)stage->w) c1 = (int16_t)stage->w;
  if (c0 >= c1) return;
  int16_t line = ring ? (int16_t)((row & (RING_ROWS - 1)) * TILE_SIZE) : (int16_t)(row * TILE_SIZE);
  tiles_run(map_cell(row, c0), buf_addr(&clean, line, c0), stage->tile_bank, (uint16_t)(c1 - c0), 2, 2);
  if (ring && line < COPY_LINES)
    buf_copy(buf_addr(&clean, line, lo), buf_addr(&clean, (int16_t)(line + RING_LINES), lo), BUF_WORDS, TILE_ROWS);
  clock_tick();
}

/* Copies map row @p row (both copies if ring) from the bob-free buffer to @p b. */
static void copy_row(struct Buf *b, int16_t row, int16_t lo) {
  int16_t line = ring ? (int16_t)((row & (RING_ROWS - 1)) * TILE_SIZE) : (int16_t)(row * TILE_SIZE);
  buf_copy(buf_addr(&clean, line, lo), buf_addr(b, line, lo), BUF_WORDS, TILE_ROWS);
  if (ring) {
    line = (int16_t)(line + RING_LINES);
    if (line < RING_LINES + COPY_LINES) buf_copy(buf_addr(&clean, line, lo), buf_addr(b, line, lo), BUF_WORDS, TILE_ROWS);
  }
  clock_tick();
}

/* Makes columns @p lo .. lo + BUF_WORDS - 1 and rows @p r0 .. r0 + win_rows - 1
 * the valid ones in @p b: in the bob-free buffer by drawing the tiles that are
 * new, in a display buffer by copying them from the bob-free one, which must
 * have that window already. */
static void set_window(struct Buf *b, int16_t lo, int16_t r0) {
  bool is_clean = b == &clean;
  int16_t d = (int16_t)(lo - b->lo), dr = (int16_t)(r0 - b->row0);
  int16_t first = lo, n = BUF_WORDS; // the columns to bring in
  bool rows_kept = dr > -win_rows && dr < win_rows; // some of the window's rows are there already
  if (rows_kept) {
    if (d > 0 && d < BUF_WORDS) first = (int16_t)(lo + BUF_WORDS - d), n = d;
    else if (d <= 0 && d > -BUF_WORDS) n = (int16_t)-d;
  }
  b->lo = lo;
  b->row0 = r0;
  if (n > 0) {
    if (is_clean) {
      for (short i = 0; i < n; i++) draw_column((int16_t)(first + i), r0);
      if (ring) buf_copy(buf_addr(b, 0, first), buf_addr(b, RING_LINES, first), (uint16_t)n, COPY_LINES * NB_BPP); // the second copy
    } else {
      int16_t copy_line = ring ? 0 : (int16_t)(r0 * TILE_SIZE);
      buf_copy(buf_addr(&clean, copy_line, first), buf_addr(b, copy_line, first), (uint16_t)n, column_rows);
    }
    clock_tick();
  }
  if (n == BUF_WORDS) return; // every column was new: so were the rows
  int16_t row = r0, rows = (int16_t)-dr; // the rows to bring in, across the whole window
  if (dr > 0) row = (int16_t)(r0 + win_rows - dr), rows = dr;
  for (; rows > 0; rows--, row++) {
    if (is_clean) draw_row(row, lo);
    else copy_row(b, row, lo);
  }
}

/* The usual step: one new column, @p col, and the same rows. This is set_window()
 * for that case with nothing worked out that is not needed: the CPU is slow
 * while the display is being fetched, and a few hundred cycles more before the
 * blits start were five raster lines. */
static void column_in(struct Buf *b, int16_t col) {
  if (b != &clean) {
    int16_t line = ring ? 0 : (int16_t)(b->row0 * TILE_SIZE);
    buf_copy(buf_addr(&clean, line, col), buf_addr(b, line, col), 1, column_rows);
  } else if (ring) {
    uint8_t *dst = b->base + (int32_t)((col + COL_BIAS) << 1);
    draw_column(col, b->row0);
    buf_copy(dst, dst + (uint32_t)RING_LINES * SCENE_LINE_BYTES, 1, COPY_LINES * NB_BPP);
  } else if ((uint16_t)col < stage->w) {
    tiles_run(map_cell(b->row0, col), buf_addr(&clean, (int16_t)(b->row0 * TILE_SIZE), col), stage->tile_bank,
              (uint16_t)win_rows, map_row_bytes, TILE_STEP);
  }
  clock_tick();
}

/* set_window(), by the shortest way. */
static inline void window_to(struct Buf *b, int16_t lo, int16_t r0) {
  if (r0 == b->row0) {
    int16_t d = (int16_t)(lo - b->lo);
    if (d == 0) return;
    if (d == 1 || d == -1) {
      b->lo = lo;
      column_in(b, d > 0 ? (int16_t)(lo + BUF_WORDS - 1) : lo);
      return;
    }
  }
  set_window(b, lo, r0);
}

static bool buf_alloc(struct Buf *b) {
  b->base = AllocMem(BUF_BYTES, MEMF_CHIP | MEMF_CLEAR);
  b->lo = NO_COLUMNS;
  b->row0 = NO_ROWS;
  b->rect_top = b->rects;
  return b->base != NULL;
}

static void buf_free(struct Buf *b) {
  if (b->base) FreeMem(b->base, BUF_BYTES);
  b->base = NULL;
}

bool scene_init(void) {
  for (short i = 0; i < BUF_LINES; i++) line_off[i] = (uint32_t)i * SCENE_LINE_BYTES;
  for (short i = 0; i < (short)sizeof front_ones; i++) front_ones[i] = 0xff;
  hw_pf_top = PLAYFIELD_TOP;
  hw_diw_left = DIW_LEFT - 1;
  bool ok = buf_alloc(&bufs[0]);
  ok = buf_alloc(&clean) && ok;
  ok = buf_alloc(&bufs[1]) && ok;
  /* Optional 2 KB Chip RAM for double-buffered OCS hardware sprites */
  hw_spr_buf[0] = AllocMem(HW_SPR_BUF_BYTES, MEMF_CHIP | MEMF_CLEAR);
  hw_spr_buf[1] = hw_spr_buf[0] ? AllocMem(HW_SPR_BUF_BYTES, MEMF_CHIP | MEMF_CLEAR) : NULL;
  if (!hw_spr_buf[1] && hw_spr_buf[0]) {
    FreeMem(hw_spr_buf[0], HW_SPR_BUF_BYTES);
    hw_spr_buf[0] = NULL;
  }
  return ok;
}

bool scene_init_flip_cache(void) {
  if (!flip_pool) flip_pool = AllocMem(FLIP_POOL_BYTES, MEMF_CHIP);
  return flip_pool != NULL;
}

static void stage_mem_free(void) {
  if (stage_mem) FreeMem(stage_mem, stage_mem_bytes);
  stage_mem = NULL;
  bob_hw_ok = NULL;
  flip_slot = NULL;
  flip_next_slot = 0;
  flip_pool_ofs = 0;
  flip_frame = 0;
  flip_num_bobs = 0;
}

static void flip_cache_reset(void) {
  flip_next_slot = 0;
  flip_pool_ofs = 0;
  flip_frame = 1;
  for (uint16_t s = 0; s < FLIP_SLOTS; s++) {
    flip_meta[s].owner = -1;
    flip_meta[s].off = 0;
    flip_meta[s].sz = 0;
    flip_meta[s].stamp = 0;
  }
  if (flip_slot) {
    for (uint16_t i = 0; i < flip_num_bobs; i++) flip_slot[i] = -1;
  }
}

void scene_cleanup(void) {
  copper_sprites_clear();
  for (short i = 0; i < 2; i++) {
    if (hw_spr_buf[i]) {
      FreeMem(hw_spr_buf[i], HW_SPR_BUF_BYTES);
      hw_spr_buf[i] = NULL;
    }
  }
  buf_free(&bufs[0]);
  buf_free(&bufs[1]);
  buf_free(&clean);
  if (flip_pool) {
    FreeMem(flip_pool, FLIP_POOL_BYTES);
    flip_pool = NULL;
  }
  stage_mem_free();
}

uint32_t scene_chip_bytes(void) { return BUF_BYTES * 3; }

bool scene_stage(const struct Stage *s) {
  stage_mem_free();
  copper_sprites_clear();
  hw_spr_clear_buf(0);
  hw_spr_clear_buf(1);
  stage = NULL;
  if (!s) return true;
  if (s->w > MAX_LEVEL_W || s->h > MAX_LEVEL_H) return false;
  ring = s->h > BUF_ROWS;
  win_rows = (s->h > RING_ROWS) ? RING_ROWS : (int16_t)s->h;
  column_rows = (uint16_t)((ring ? RING_LINES + COPY_LINES : win_rows * TILE_SIZE) * NB_BPP);
  map_row_bytes = (int32_t)s->w * 2;
  uint16_t extra_slots = s->spr_lut ? FLIP_SLOTS : 0;
  uint32_t flip_map_bytes = s->spr_lut ? ((uint32_t)s->num_bobs * 2U) : 0;
  uint32_t hw_ok_bytes = s->spr_lut ? (((uint32_t)(s->num_bobs + extra_slots) + 3U) & ~3U) : 0;
  if (s->spr_lut && !flip_pool) {
    flip_pool = AllocMem(FLIP_POOL_BYTES, MEMF_CHIP);
    if (!flip_pool) return false;
  }
  stage_mem_bytes = (uint32_t)(s->num_bobs + extra_slots) * sizeof(struct BobInfo) +
                    flip_map_bytes + hw_ok_bytes + (uint32_t)s->num_front * sizeof(struct FrontPtrs) + s->num_front;
  stage_mem = AllocMem(stage_mem_bytes, MEMF_PUBLIC | MEMF_CLEAR);
  if (!stage_mem) return false;
  stage = s;
  bob_info = stage_mem;
  uint8_t *after_bi = (uint8_t *)(bob_info + s->num_bobs + extra_slots);
  if (s->spr_lut) {
    flip_slot = (int16_t *)after_bi;
    flip_num_bobs = s->num_bobs;
    after_bi += flip_map_bytes;
    bob_hw_ok = after_bi;
    after_bi += hw_ok_bytes;
    flip_cache_reset();
  }
  front_ptrs = (struct FrontPtrs *)after_bi;
  front_map = s->front; // reuse stage.front in-place (has a zeroed trailing row)
  uint8_t *solid = (uint8_t *)(front_ptrs + s->num_front); // front ids whose mask is the whole tile
  front_last_col = (int16_t)(s->w - 1);
  front_row_bytes = (int32_t)s->w * 2;
  hw_prepared = 0;

  for (short i = 0; i < (short)s->num_bobs; i++) {
    struct BobInfo *bi = &bob_info[i];
    bi->w = s->bobs_tab[i].w;
    bi->h = s->bobs_tab[i].h;
    bi->row_bytes = (uint16_t)(bi->w * NB_BPP * 2);
    bi->img = s->bobs_bank + s->bobs_tab[i].ofs;
    bi->msk = bi->img + (uint32_t)bi->h * bi->row_bytes;
    uint16_t last = 0; // the mask's last word, all rows together
    for (short y = 0; y < (short)bi->h; y++) last |= *(const uint16_t *)(bi->msk + (uint32_t)y * bi->row_bytes + (bi->w - 1) * 2);
    bi->slack = 0;
    while (bi->slack < 15 && !(last & (1 << bi->slack))) bi->slack++;
    if (bob_hw_ok) bob_hw_ok[i] = bob_all_high_colors(bi) ? 1 : 0;
  }
  for (short i = 0; i <= (short)s->h; i++) front_row[i] = front_map + (uint32_t)i * s->w;
  for (short i = 0; i < (short)s->num_front; i++) {
    front_ptrs[i].msk = s->front_bank + (uint32_t)i * TILE_BYTES;
    front_ptrs[i].img = s->tile_bank + (uint32_t)s->front_tab[i] * TILE_BYTES;
    const uint16_t *m = (const uint16_t *)front_ptrs[i].msk;
    solid[i] = i > 0;
    for (short j = 0; j < TILE_ROWS; j++)
      if (m[j] != 0xffff) solid[i] = 0;
  }
  for (short i = 0; i < (short)sizeof front_any; i++) front_any[i] = front_solid[i] = 0;
  for (short r = 0; r < (short)s->h; r++)
    for (short c = 0; c < (short)s->w; c++) {
      uint16_t id = (uint16_t)(s->front[(uint32_t)r * s->w + c] & 0x7FFF);
      if (!id) continue;
      uint8_t bit = (uint8_t)(0x80 >> (c & 7));
      front_row[r][c] = (uint16_t)(id | (solid[id] ? FRONT_SOLID : 0));
      front_any[r * FRONT_ROWB + (c >> 3)] |= bit;
      if (solid[id]) front_solid[r * FRONT_ROWB + (c >> 3)] |= bit;
    }
  // Whatever the buffers hold belongs to another stage.
  clean.lo = bufs[0].lo = bufs[1].lo = NO_COLUMNS;
  clean.row0 = bufs[0].row0 = bufs[1].row0 = NO_ROWS;
  bufs[0].rect_top = bufs[0].rects;
  bufs[1].rect_top = bufs[1].rects;
  return true;
}

void scene_begin(int16_t cam_x, int16_t cam_y) {
  struct Buf *b = &bufs[back];
  if (!hw_prepared) hw_spr_clear_buf(back);
  view_col = (int16_t)(((cam_x + 15) >> 4) - 1); // the fetch starts one word early
  view_line = ring ? (int16_t)(cam_y & (RING_LINES - 1)) : cam_y;
  view_fine = (uint16_t)((16 - (cam_x & 15)) & 15);
  int16_t lo = (int16_t)(view_col - DRAW_LEFT);
  int16_t r0 = (int16_t)(cam_y >> 4);
  if (!ring) {
    if (r0 < 0) r0 = 0;
    if (r0 + win_rows > (int16_t)stage->h) r0 = (int16_t)(stage->h - win_rows);
  }

  // The clean buffer first, so the erase copies today's tiles: wherever a
  // column or row has changed under an old bob, the back buffer is about to
  // get it too.
  uint32_t t = clock_tick();
  for (short i = 0; i < SCENE_PHASES; i++) scene_phase[i] = 0;
  window_to(&clean, lo, r0);
  PHASE(0, t);
  t = clock_tick();
  bobs_erase(b->rects, b->rect_top, (int32_t)(clean.base - b->base), b->rect_window);
  PHASE(1, t);
  t = clock_tick();
  window_to(b, lo, r0);
  PHASE(0, t);

  bd_base = buf_addr(b, 0, lo);
  bd_org_x = (int16_t)(lo << 4);
  bd_lo = lo;
  bd_win_y = (int16_t)(r0 << 4);
  bd_win_lines = (int16_t)(win_rows << 4);
  bd_top = ring ? (int16_t)((r0 & (RING_ROWS - 1)) << 4) : (int16_t)(r0 << 4);
  bd_row0 = ring ? (int16_t)(r0 & ~(RING_ROWS - 1)) : 0;
  bd_rect = bd_rect_first = b->rects;
  b->rect_window = bd_base;
  bd_rect_end = b->rects + MAX_DRAWN;
  front_next = front_list;
  front_end = front_list + MAX_FRONT;
}

static uint16_t flip_resolve_one(uint16_t src_id, uint16_t stamp, uint8_t *waited_blits) {
  if (src_id >= flip_num_bobs) return src_id;
  int16_t cid = flip_slot[src_id];
  if (cid >= 0) {
    flip_meta[(uint16_t)cid - flip_num_bobs].stamp = stamp;
    return (uint16_t)cid;
  }
  const struct BobInfo *sbi = &bob_info[src_id];
  uint32_t need32 = (uint32_t)sbi->h * sbi->row_bytes * 2U;
  if (need32 == 0 || need32 > FLIP_POOL_BYTES) return src_id;
  uint16_t need = (uint16_t)need32;

  uint16_t slot = FLIP_SLOTS;
  for (uint16_t k = 0; k < FLIP_SLOTS; k++) {
    uint16_t cand = (uint16_t)(flip_next_slot + k);
    if (cand >= FLIP_SLOTS) cand = (uint16_t)(cand - FLIP_SLOTS);
    if (flip_meta[cand].owner < 0 || flip_meta[cand].stamp != stamp) {
      slot = cand;
      break;
    }
  }
  if (slot >= FLIP_SLOTS) return src_id;

  uint16_t ofs = flip_pool_ofs;
  if ((uint32_t)ofs + need > FLIP_POOL_BYTES) ofs = 0;
  uint16_t end = (uint16_t)(ofs + need);

  /* Collect overlapping slots; abort if any was already used in this picture */
  uint8_t evict[FLIP_SLOTS];
  uint8_t any_evict = 0;
  for (uint16_t s = 0; s < FLIP_SLOTS; s++) {
    struct FlipSlot *m = &flip_meta[s];
    uint8_t hit = 0;
    if (m->owner >= 0) {
      if (s == slot || (m->off < end && (uint16_t)(m->off + m->sz) > ofs)) {
        if (m->stamp == stamp) return src_id;
        hit = 1;
        any_evict = 1;
      }
    }
    evict[s] = hit;
  }
  if (any_evict) {
    if (!*waited_blits) {
      blits_finish();
      *waited_blits = 1;
    }
    for (uint16_t s = 0; s < FLIP_SLOTS; s++) {
      if (!evict[s]) continue;
      flip_slot[flip_meta[s].owner] = -1;
      flip_meta[s].owner = -1;
      flip_meta[s].sz = 0;
    }
  }
  uint16_t new_cid = (uint16_t)(flip_num_bobs + slot);
  bob_hflip_into(sbi, &bob_info[new_cid], flip_pool + ofs);
  if (bob_hw_ok) bob_hw_ok[new_cid] = bob_hw_ok[src_id];
  flip_slot[src_id] = (int16_t)new_cid;
  flip_meta[slot].owner = (int16_t)src_id;
  flip_meta[slot].off = ofs;
  flip_meta[slot].sz = need;
  flip_meta[slot].stamp = stamp;
  flip_pool_ofs = end;
  flip_next_slot = (uint16_t)(slot + 1);
  if (flip_next_slot >= FLIP_SLOTS) flip_next_slot = 0;
  return new_cid;
}

static void resolve_hflips(uint16_t *rw, uint16_t count) {
  if (!flip_pool || !flip_slot || count == 0) return;
  uint16_t stamp = ++flip_frame;
  if (stamp == 0) {
    for (uint16_t s = 0; s < FLIP_SLOTS; s++) flip_meta[s].stamp = 0;
    stamp = flip_frame = 1;
  }
  uint8_t waited_blits = 0;
  for (uint16_t i = 0; i < count; i++) {
    uint16_t raw = rw[i * 3 + 2];
    if (!(raw & 0x4000)) continue;
    uint16_t use_id = flip_resolve_one((uint16_t)(raw & 0x3FFF), stamp, &waited_blits);
    rw[i * 3 + 2] = (uint16_t)(use_id | (raw & 0x8000));
  }
}

uint16_t scene_prepare_bobs(uint16_t *records, uint16_t count, int16_t cam_x, int16_t cam_y) {
  hw_prepared = 1;
#if !defined(NO_HWSPR)
  if (hw_spr_buf[back] && bob_hw_ok) {
    return hw_spr_promote(records, count, hw_spr_buf[back], cam_x, cam_y);
  }
#endif
  hw_spr_clear_buf(back);
  return count;
}

void scene_bobs(const uint16_t *records, uint16_t count) {
  uint32_t t = clock_tick();
  resolve_hflips((uint16_t *)records, count);
  if (count > 0) {
    for (; count > 16; count -= 16, records += 16 * 3) {
      bobs_draw(records, 16);
      clock_tick();
    }
    bobs_draw(records, count);
  }
  PHASE(2, t);
}

void scene_end(void) {
  struct Buf *b = &bufs[back];
  b->rect_top = bd_rect;
  uint32_t t = clock_tick();
  front_draw(front_list, front_next);
  hw_prepared = 0;
  blits_finish();
  PHASE(3, t);
  scene_front_blits += (uint16_t)(front_next - front_list);
}

void scene_flip(void) {
  uint32_t p = (uint32_t)buf_addr(&bufs[back], view_line, view_col);
  uint16_t *c = cop_playfield + REGION_BPLPT;
  for (short i = 0; i < NB_BPP; i++, c += 4, p += BUF_STRIDE) {
    c[0] = (uint16_t)(p >> 16);
    c[2] = (uint16_t)p;
  }
  cop_playfield[REGION_BPLCON1] = (uint16_t)(view_fine | (view_fine << 4));
  if (hw_spr_buf[back] && cop_sprpt) {
    uint16_t *sp = cop_sprpt;
    uint32_t sb = (uint32_t)hw_spr_buf[back];
    for (short ch = 0; ch < HW_SPR_CHANS; ch++, sp += 4, sb += HW_SPR_CHAN_WORDS * 2U) {
      sp[0] = (uint16_t)(sb >> 16);
      sp[2] = (uint16_t)sb;
    }
  }
  back ^= 1;
}

uint8_t *scene_overlay_begin(void) {
  blit_wait();
  copper_sprites_clear();
  hw_spr_clear_buf(back);
  struct Buf *b = &bufs[back];
  uint32_t *p = (uint32_t *)buf_addr(b, 0, -1);
  uint32_t longs = ((uint32_t)SCREEN_HEIGHT * SCENE_LINE_BYTES) >> 2;
  for (uint32_t i = 0; i < longs; i++) p[i] = 0;
  view_col = -1;
  view_line = 0;
  view_fine = 0;
  /* Force full tile repaint when gameplay resumes */
  b->lo = NO_COLUMNS;
  b->row0 = NO_ROWS;
  b->rect_top = b->rects;
  return buf_addr(b, 0, 0);
}
