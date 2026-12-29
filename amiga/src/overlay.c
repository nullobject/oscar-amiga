/* Full-screen arcade screens & overlays using existing playfield buffers & hud_font
 * (0 bytes permanent extra Chip RAM). */
#include "overlay.h"

#include <clib/dos_protos.h>
#include <clib/exec_protos.h>
#include <exec/memory.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>
#include <libraries/dos.h>
#include <libraries/dosextens.h>

#include "blit.h"
#include "copper.h"
#include "hud.h"
#include "hudfont.h"
#include "scene.h"

extern volatile struct Custom custom;
extern const uint8_t hud_font[];
#if defined(LIVE_GAME)
extern void lzss_decompress(REG("a0", const uint8_t *src), REG("a1", uint8_t *dst), REG("d0", uint32_t dst_len));
#endif

#define BUF_STRIDE (BUF_WORDS * 2)
#define TITLE_MAGIC 0x4F544954UL /* 'OTIT' */
#define TITLE_VERSION 1
#define ENDING_MAGIC 0x4F454E44UL /* 'OEND' */
#define ENDING_VERSION 3

/* Crisp 32-colour arcade text palette (4 groups x 8 pens, pen 0 = black). */
static const uint16_t overlay_pal[32] = {
  0x000, 0xEEE, 0x8DF, 0x49F, 0x26C, 0xBDF, 0x99A, 0xFFF,
  0x000, 0xFC0, 0xF80, 0xE30, 0xB00, 0xFE6, 0xD60, 0xFF8,
  0x000, 0x6F6, 0x2D4, 0x0A2, 0x072, 0xBF8, 0x4C6, 0xEFE,
  0x000, 0xFF0, 0xF6C, 0xC2A, 0x818, 0xFFF, 0xFA0, 0xFFE
};

/* Default Data East 1987 arcade high score table (du10 $8002). */
static const uint32_t hi_scores[10] = {
  0x006809UL, 0x006800UL, 0x006502UL, 0x006309UL, 0x006010UL,
  0x005980UL, 0x005800UL, 0x005670UL, 0x005590UL, 0x005200UL
};
static const char hi_names[] = "SAKIMANOMTAKKAWTSUKADADAMATSIN";
static const uint8_t hi_areas[10] = { 4, 4, 4, 4, 3, 3, 3, 3, 3, 3 };

static uint8_t *ov_scr;

static void ov_begin(void) {
  copper_set_title_sky(false);
  ov_scr = scene_overlay_begin();
  copper_palette(overlay_pal);
}

/* Draw one 8x8 hud_font glyph at tile (col 0..31, row 0..29) in colour group (0..3). */
static void draw_glyph(uint8_t col, uint8_t row, uint8_t ch, uint8_t grp) {
  if (col >= 32 || row >= 30 || ch == ' ' || ch >= HUD_CHARS) return;
  const uint8_t *g = hud_font + ((uint32_t)ch << 5);
  const uint8_t *msk = g + 24;
  uint8_t *dst = ov_scr + (uint32_t)row * (8 * SCENE_LINE_BYTES) + col;
  uint8_t p3_on = (uint8_t)(grp & 1);
  uint8_t p4_on = (uint8_t)((grp >> 1) & 1);
  for (uint8_t y = 0; y < 8; y++) {
    uint8_t m = msk[y];
    dst[0 * BUF_STRIDE] = g[0];
    dst[1 * BUF_STRIDE] = g[1];
    dst[2 * BUF_STRIDE] = g[2];
#if NB_BPP >= 4
    dst[3 * BUF_STRIDE] = p3_on ? m : 0;
#endif
#if NB_BPP >= 5
    dst[4 * BUF_STRIDE] = p4_on ? m : 0;
#endif
    g += 3;
    dst += SCENE_LINE_BYTES;
  }
}

static void draw_str(uint8_t col, uint8_t row, const char *s, uint8_t grp) {
  while (*s && col < 32) draw_glyph(col++, row, (uint8_t)*s++, grp);
}

static void draw_centered(uint8_t row, const char *s, uint8_t grp) {
  uint8_t len = 0;
  while (s[len]) len++;
  draw_str(len < 32 ? (uint8_t)((32 - len) >> 1) : 0, row, s, grp);
}

static void format_bcd6(char *buf, uint32_t bcd) {
  static const char hex[] = "0123456789ABCDEF";
  for (int8_t i = 5; i >= 0; i--) {
    buf[i] = hex[bcd & 15];
    bcd >>= 4;
  }
  buf[6] = '0'; /* Oscar displays scores x10 (7 digits with trailing 0) */
  buf[7] = '\0';
}

static void draw_border(uint8_t r0, uint8_t r1, uint8_t grp) {
  for (uint8_t c = 2; c < 30; c++) {
    draw_glyph(c, r0, '-', grp);
    draw_glyph(c, r1, '-', grp);
  }
}

static void draw_labeled_score(uint8_t row, const char *label, uint32_t bcd, uint8_t grp) {
  char line[20];
  uint8_t n = 0;
  while (label[n]) { line[n] = label[n]; n++; }
  format_bcd6(line + n, bcd);
  draw_centered(row, line, grp);
}

#if !defined(NOHUD)
static void hud_put_str(uint8_t col, uint8_t row, const char *s, uint8_t grp) {
  uint16_t attr = (uint16_t)((uint16_t)grp << 14);
  while (*s && col < HUD_COLS) {
    uint8_t ch = (uint8_t)*s++;
    hud_put((uint16_t)HUD_CELL(col++, row), ch == ' ' ? 0 : (uint16_t)(attr | ch));
  }
}
#endif

struct TitleHeader {
  uint32_t magic;
  uint16_t version, bpp, w, h;
  uint32_t comp_bytes;
};

#if defined(LIVE_GAME)
static BPTR open_pak_file(const char *const *paths) {
  struct Process *pr = (struct Process *)FindTask(NULL);
  APTR old_win = pr ? pr->pr_WindowPtr : NULL;
  if (pr) pr->pr_WindowPtr = (APTR)-1;
  BPTR file = 0;
  for (uint8_t i = 0; paths[i] && !file; i++) file = Open((STRPTR)paths[i], MODE_OLDFILE);
  if (pr) pr->pr_WindowPtr = old_win;
  return file;
}
#endif

bool overlay_load_title(void) {
#if !defined(LIVE_GAME)
  return false;
#else
  static const char *const paths[] = {
    "title.pak", "df0:title.pak", "df1:title.pak", "Oscar1:title.pak", "Oscar2:title.pak", NULL
  };
  BPTR file = open_pak_file(paths);
  if (!file) return false;

  struct TitleHeader head;
  uint16_t pal[32];
  uint32_t raw_bytes = (uint32_t)SCREEN_HEIGHT * NB_BPP * 32;
  bool ok = (Read(file, &head, sizeof head) == sizeof head) &&
            head.magic == TITLE_MAGIC && head.version == TITLE_VERSION &&
            head.bpp == NB_BPP && head.w == SCREEN_WIDTH && head.h == SCREEN_HEIGHT &&
            head.comp_bytes < raw_bytes &&
            (Read(file, pal, sizeof pal) == sizeof pal);

  uint8_t *buf = ok ? (uint8_t *)AllocMem(raw_bytes, MEMF_PUBLIC) : NULL;
  if (!buf) ok = false;
  if (ok) {
    uint32_t rd = head.comp_bytes ? head.comp_bytes : raw_bytes;
    uint8_t *dst = buf + (raw_bytes - rd);
    ok = (Read(file, dst, (LONG)rd) == (LONG)rd);
    if (ok && head.comp_bytes) lzss_decompress(dst, buf, raw_bytes);
  }
  Close(file);

  if (ok) {
    uint8_t *row_dst = scene_overlay_begin();
    /* In full-height title mode (copper_title_mode), display all 240 rows uncropped;
     * otherwise skip 16 top blank sky lines to center logo + copyright in 220 rows. */
    uint16_t vis_h = copper_title_mode ? SCREEN_HEIGHT : PLAYFIELD_VISIBLE;
    uint16_t skip_top = (vis_h < SCREEN_HEIGHT) ? 16 : 0;
    const uint16_t *src = (const uint16_t *)(buf + (uint32_t)skip_top * NB_BPP * 32);
    for (uint16_t y = 0; y < vis_h; y++, row_dst += SCENE_LINE_BYTES) {
      uint8_t *pl = row_dst;
      for (uint8_t p = 0; p < NB_BPP; p++, pl += BUF_STRIDE) {
        uint16_t *d = (uint16_t *)pl;
        for (uint8_t w = 0; w < 16; w++) *d++ = *src++;
      }
    }
    copper_palette(pal);
#if defined(NOHUD)
    copper_set_title_sky(true);
#else
    if (copper_title_mode) copper_set_title_sky(true);
#endif
    scene_flip();
  }
  if (buf) FreeMem(buf, raw_bytes);
  return ok;
#endif
}

void overlay_hud_title(uint32_t hi_bcd, uint8_t blink) {
#if !defined(NOHUD)
  for (uint16_t i = 1; i < 32; i++) hud_colour(i, overlay_pal[i]);
  hud_clear();
  char sc[8];
  format_bcd6(sc, hi_bcd);
  hud_put_str(2, 0, "1UP 0000000", 0);
  hud_put_str(18, 0, "TOP", 1);
  hud_put_str(22, 0, sc, 3);
  if (!copper_title_mode) {
    if (blink) hud_put_str(2, 2, "PRESS FIRE OR SPACE TO START", 3);
#if defined(DEBUG_KEYS)
    hud_put_str(3, 3, "F1-F8:STG  R:RETRY  I:GOD", 2);
#endif
  }
#endif
}

void overlay_hud_attract_banner(uint8_t phase) {
#if !defined(NOHUD)
  hud_put_str(0, 1, (phase & 1) ? "PRESS FIRE" : "          ", 0);
#endif
}

struct OvLine {
  uint8_t col, row, grp;
  const char *s;
};

static const struct OvLine ctrl_lines[6] = {
  { 9, 18, 1, "AMIGA CONTROLS" },
  { 2, 20, 0, "JOY / ARROWS       : MOVE" },
  { 2, 21, 0, "FIRE / RED / CTRL  : SHOOT" },
  { 2, 22, 0, "UP / BLUE          : JUMP" },
  { 2, 23, 0, "BTN2/GRN-YEL/SPACE : WEAPON" },
  { 1, 26, 2, "P/PLAY:PAUSE  M:MUTE  ESC:QUIT" }
};

void overlay_draw_hiscores(uint32_t session_hi_bcd, uint8_t session_hi_stage) {
  ov_begin();
  draw_centered(1, "PSYCHO-NICS OSCAR", 1);
  draw_str(3, 3, "RANK   NAME    SCORE   AREA", 2);
  draw_border(4, 16, 0);

  uint8_t inserted = 0, src_i = 0;
  for (uint8_t rank = 0; rank < 10; rank++) {
    uint32_t sc_bcd;
    const char *name;
    uint8_t area, grp = (rank == 0) ? 3 : 0;

    if (!inserted && session_hi_stage > 0 && session_hi_bcd > hi_scores[src_i]) {
      sc_bcd = session_hi_bcd;
      name = "YOU";
      area = session_hi_stage;
      grp = 1;
      inserted = 1;
    } else {
      sc_bcd = hi_scores[src_i];
      name = hi_names + src_i * 3;
      area = hi_areas[src_i++];
    }

    char sc[8];
    format_bcd6(sc, sc_bcd);
    for (uint8_t i = 0; i < 6 && sc[i] == '0'; i++) sc[i] = ' ';
    uint8_t row = (uint8_t)(5 + rank);
    if (rank == 9) {
      draw_glyph(4, row, '1', grp);
      draw_glyph(5, row, '0', grp);
    } else {
      draw_glyph(5, row, (uint8_t)('1' + rank), grp);
    }
    for (uint8_t k = 0; k < 3; k++) draw_glyph((uint8_t)(11 + k), row, (uint8_t)name[k], grp);
    draw_str(17, row, sc, grp);
    draw_glyph(28, row, (uint8_t)('0' + (area > 8 ? 8 : area)), grp);
  }

  for (uint8_t i = 0; i < 6; i++) {
    draw_str(ctrl_lines[i].col, ctrl_lines[i].row, ctrl_lines[i].s, ctrl_lines[i].grp);
  }
  scene_flip();
}

void overlay_draw_title(uint32_t hi_bcd, uint8_t blink) {
  ov_begin();
  draw_labeled_score(3, "TOP ", hi_bcd, 1);
  draw_border(7, 14, 0);
  draw_centered(9, "PSYCHO-NICS OSCAR", 1);
  draw_centered(11, "\x11 1987 DATA EAST CORPORATION", 2);
  draw_centered(12, "\x11 2026 NULLOBJECT (AMIGA OCS)", 0);
  if (blink) draw_centered(17, "PRESS FIRE OR SPACE TO START", 3);
  draw_centered(21, "P/PLAY:PAUSE  M:MUTE  ESC:QUIT", 2);
  scene_flip();
}

static uint8_t find_stage_red_pen(const uint16_t *pal) {
  uint8_t best = 1;
  int16_t best_score = -32768;
  for (uint8_t i = 1; i < 32; i++) {
    uint16_t c = pal[i];
    int16_t r = (int16_t)((c >> 8) & 15);
    int16_t g = (int16_t)((c >> 4) & 15);
    int16_t b = (int16_t)(c & 15);
    int16_t sc = (int16_t)(r * 3 - g * 2 - b * 2);
    if (sc > best_score) {
      best_score = sc;
      best = i;
    }
  }
  return best;
}

/* Stamp an 8-pixel row mask at pixel offset (px, py) inside the visible playfield buffer. */
static void stamp_pf_bits(uint8_t *base, int16_t px, int16_t py, uint8_t mask, uint8_t pen) {
  if (!mask || py < 0 || py >= PLAYFIELD_VISIBLE) return;
  uint8_t sh = (uint8_t)(px & 7);
  uint16_t bits = (uint16_t)mask << (8 - sh);
  uint8_t b0 = (uint8_t)(bits >> 8);
  uint8_t b1 = (uint8_t)(bits & 0xFF);
  uint8_t *dst = base + (uint32_t)py * SCENE_LINE_BYTES + (px >> 3);
  for (uint8_t p = 0; p < NB_BPP; p++) {
    uint8_t *pd = dst + (uint32_t)p * BUF_STRIDE;
    if ((pen >> p) & 1) {
      if (b0) pd[0] |= b0;
      if (b1) pd[1] |= b1;
    } else {
      if (b0) pd[0] &= (uint8_t)~b0;
      if (b1) pd[1] &= (uint8_t)~b1;
    }
  }
}

static void stamp_pf_str(uint8_t *base, uint8_t shift, uint8_t col, uint8_t row,
                         const char *s, uint8_t pen) {
  int16_t py0 = (int16_t)row * 8 - PLAYFIELD_CROP_TOP;
  while (*s && col < 32) {
    uint8_t ch = (uint8_t)*s++;
    if (ch != ' ' && ch < HUD_CHARS) {
      const uint8_t *msk = hud_font + ((uint32_t)ch << 5) + 24;
      int16_t px = (int16_t)col * 8 + shift;
      for (uint8_t y = 0; y < 8; y++) {
        if (msk[y]) stamp_pf_bits(base, (int16_t)(px + 1), (int16_t)(py0 + y + 1), msk[y], 0);
      }
      for (uint8_t y = 0; y < 8; y++) {
        if (msk[y]) stamp_pf_bits(base, px, (int16_t)(py0 + y), msk[y], pen);
      }
    }
    col++;
  }
}

void overlay_draw_stage_intro(uint8_t stage_num, uint8_t lives, const uint16_t *stage_pal, int16_t cam_x) {
  uint8_t shift = 0;
  uint8_t *base = scene_stage_overlay_begin(cam_x, &shift);
  uint8_t pen = find_stage_red_pen(stage_pal);
  char s_stage[8] = "STAGE 1";
  char s_left[14] = "2 OSCAR LEFT";
  s_stage[6] = (char)('0' + (stage_num <= 9 ? stage_num : 9));
  s_left[0] = (char)('0' + (lives <= 9 ? lives : 9));
  stamp_pf_str(base, shift, 12, 10, s_stage, pen);
  stamp_pf_str(base, shift, 11, 13, "Get Ready!", pen);
  stamp_pf_str(base, shift, 12, 15, "PLAYER 1", pen);
  stamp_pf_str(base, shift, 10, 17, s_left, pen);
  scene_flip();
}

void overlay_draw_stage_clear(uint8_t stage_num, uint32_t score_bcd) {
  ov_begin();
  draw_border(8, 18, 2);
  draw_str(7, 10, "STAGE   COMPLETE!", 1);
  draw_glyph(13, 10, (uint8_t)('0' + stage_num), 1);
  draw_centered(13, stage_num < 8 ? "ADVANCING TO NEXT AREA" : "ALL 8 STAGES CLEARED!", 3);
  draw_labeled_score(16, "SCORE ", score_bcd, 0);
  scene_flip();
}

void overlay_draw_game_over(uint32_t score_bcd, uint32_t hi_bcd) {
  ov_begin();
  draw_border(8, 19, 1);
  draw_centered(10, "GAME OVER", 1);
  draw_labeled_score(13, "SCORE ", score_bcd, 0);
  draw_labeled_score(15, "TOP ", hi_bcd, 3);
  draw_centered(17, "PRESS FIRE TO CONTINUE", 2);
  scene_flip();
}

void overlay_draw_insert_disk(uint8_t disk_num) {
  ov_begin();
  draw_border(9, 17, 2);
  draw_str(9, 11, "INSERT DISK ", 1);
  draw_glyph(21, 11, (uint8_t)('0' + disk_num), 1);
  draw_str(12, 13, "(OSCAR )", 3);
  draw_glyph(18, 13, (uint8_t)('0' + disk_num), 3);
  draw_centered(15, "PRESS FIRE WHEN READY", 0);
  scene_flip();
}

/* ---- Authentic Stage 8 Ending Cutscene + 15-page STAFF Credits (ending.pak) ---- */

struct EndingHeader {
  uint32_t magic;
  uint16_t version, bpp, ntiles, nframes;
  uint32_t raw_bytes, comp_bytes, anim_ofs, credits_ofs, bgm_ofs;
  uint16_t bgm_step_q8, bgm_vofs[3];
};

bool overlay_ending_load(struct EndingData *ed) {
  ed->buf = NULL;
  ed->alloc_size = 0;
  ed->ntiles = 0;
  ed->nframes = 0;
  ed->anim_ofs = 0;
  ed->credits_ofs = 0;
  ed->bgm_ofs = 0;
#if !defined(LIVE_GAME)
  return false;
#else
  static const char *const paths[] = {
    "ending.pak", "df0:ending.pak", "df1:ending.pak", "Oscar2:ending.pak", "Oscar1:ending.pak", NULL
  };
  BPTR file = open_pak_file(paths);
  if (!file) return false;

  struct EndingHeader head;
  uint32_t min_bg = (uint32_t)SCREEN_HEIGHT * NB_BPP * 32;
  bool ok = (Read(file, &head, sizeof head) == sizeof head) &&
            head.magic == ENDING_MAGIC && head.version == ENDING_VERSION &&
            head.bpp == NB_BPP && head.nframes > 0 &&
            head.raw_bytes > min_bg && head.anim_ofs >= min_bg &&
            head.credits_ofs > head.anim_ofs && head.bgm_ofs > head.credits_ofs &&
            head.bgm_ofs < head.raw_bytes &&
            head.comp_bytes < head.raw_bytes &&
            (Read(file, ed->pal, sizeof ed->pal) == sizeof ed->pal);

  /* +4 bytes safety tail for 2-word Blitter reads on the last tile row */
  uint32_t alloc_sz = ok ? (head.raw_bytes + 4UL) : 0UL;
  uint8_t *buf = ok ? (uint8_t *)AllocMem(alloc_sz, MEMF_CHIP) : NULL;
  if (!buf) ok = false;
  if (ok) {
    uint32_t rd = head.comp_bytes ? head.comp_bytes : head.raw_bytes;
    uint8_t *dst = buf + (head.raw_bytes - rd);
    ok = (Read(file, dst, (LONG)rd) == (LONG)rd);
    if (ok && head.comp_bytes) lzss_decompress(dst, buf, head.raw_bytes);
  }
  Close(file);

  if (ok) {
    ed->buf = buf;
    ed->alloc_size = alloc_sz;
    ed->ntiles = head.ntiles;
    ed->nframes = head.nframes;
    ed->anim_ofs = head.anim_ofs;
    ed->credits_ofs = head.credits_ofs;
    ed->bgm_ofs = head.bgm_ofs;
    ed->bgm_step_q8 = head.bgm_step_q8;
    ed->bgm_vofs[0] = head.bgm_vofs[0];
    ed->bgm_vofs[1] = head.bgm_vofs[1];
    ed->bgm_vofs[2] = head.bgm_vofs[2];
    return true;
  }
  if (buf) FreeMem(buf, alloc_sz);
  return false;
#endif
}

void overlay_ending_free(struct EndingData *ed) {
  if (ed->buf && ed->alloc_size) {
    FreeMem(ed->buf, ed->alloc_size);
  }
  ed->buf = NULL;
  ed->alloc_size = 0;
  ed->ntiles = 0;
  ed->nframes = 0;
  ed->anim_ofs = 0;
  ed->credits_ofs = 0;
  ed->bgm_ofs = 0;
}

const uint8_t *overlay_ending_draw_frame(const struct EndingData *ed, const uint8_t *kf,
                                         bool first_two, uint8_t *hold_out, uint8_t *sfx_out) {
  uint8_t *dst = first_two ? scene_overlay_begin() : scene_overlay_noclear();

  /* Blit clean 256x240 valley BG in two OCS-safe halves (120 * 5 = 600 <= 1024 rows) */
  const uint32_t half_src = (uint32_t)(SCREEN_HEIGHT / 2) * NB_BPP * 32;
  const uint32_t half_dst = (uint32_t)(SCREEN_HEIGHT / 2) * SCENE_LINE_BYTES;
  blit_copy(ed->buf, dst, 0, BUF_STRIDE - 32, 16, (SCREEN_HEIGHT / 2) * NB_BPP);
  blit_copy(ed->buf + half_src, dst + half_dst, 0, BUF_STRIDE - 32, 16, (SCREEN_HEIGHT / 2) * NB_BPP);

  uint8_t hold = kf[0];
  uint8_t sfx = kf[1];
  uint8_t ncells = kf[2];
  kf += 4;
  if (hold_out) *hold_out = hold;
  if (sfx_out) *sfx_out = sfx;

  uint8_t *tiles_base = ed->buf + (uint32_t)SCREEN_HEIGHT * NB_BPP * 32;
  const uint16_t tile_stride = (uint16_t)((NB_BPP + 1) * 32);

  /* Cookie-cut each 16x16 masked tile via Blitter (minterm 0xCA: A=mask, B=tile, C=bg, D=dst) */
  for (uint8_t i = 0; i < ncells; i++) {
    uint8_t x = kf[0];
    uint8_t y = kf[1];
    uint16_t tid = (uint16_t)(((uint16_t)kf[2] << 8) | kf[3]);
    kf += 4;
    if (tid >= ed->ntiles || y > (SCREEN_HEIGHT - 16)) continue;

    uint8_t *tile = tiles_base + (uint32_t)tid * tile_stride;
    uint8_t *msk = tile;
    uint8_t *img = tile + 32;
    uint8_t *db = dst + (uint32_t)y * SCENE_LINE_BYTES + ((uint16_t)(x >> 4) << 1);
    uint16_t shift = (uint16_t)(x & 15);
    uint16_t con0 = (uint16_t)(0x0FCAU | (shift << 12));
    uint16_t con1 = (uint16_t)(shift << 12);

    for (uint8_t p = 0; p < NB_BPP; p++) {
      BLIT_WAIT_INLINE();
      custom.bltcon0 = con0;
      custom.bltcon1 = con1;
      custom.bltafwm = 0xFFFF;
      custom.bltalwm = 0x0000;
      custom.bltapt = (APTR)msk;
      custom.bltbpt = (APTR)(img + ((uint16_t)p << 5));
      custom.bltcpt = (APTR)(db + (uint16_t)p * BUF_STRIDE);
      custom.bltdpt = (APTR)(db + (uint16_t)p * BUF_STRIDE);
      custom.bltamod = (uint16_t)(int16_t)-2;
      custom.bltbmod = (uint16_t)(int16_t)-2;
      custom.bltcmod = SCENE_LINE_BYTES - 4;
      custom.bltdmod = SCENE_LINE_BYTES - 4;
      custom.bltsize = (16 << 6) | 2;
    }
  }

  blit_wait();
  custom.bltafwm = 0xFFFF;
  custom.bltalwm = 0xFFFF;
  return kf;
}

void overlay_draw_credits_page(const struct EndingData *ed, uint8_t page) {
  if (!ed->buf || page >= OVERLAY_CREDITS_PAGES) return;
  ov_scr = scene_overlay_begin();
  if (page < 13) {
    draw_str(13, 3, "STAFF", 0);
  }
  const uint8_t *base = ed->buf + ed->credits_ofs;
  const uint16_t ofs = (uint16_t)(((uint16_t)base[page * 2] << 8) | base[page * 2 + 1]);
  const uint8_t *p = base + ofs;
  while (*p != 0xFF) {
    uint8_t col = *p++;
    uint8_t row = *p++;
    uint8_t grp = *p++;
#if NB_BPP < 5
    if (grp >= 2) grp = 1;
#endif
    draw_str(col, row, (const char *)p, grp);
    while (*p++) continue;
  }
  scene_flip();
}

static uint16_t staff_fade_col(uint16_t step, uint16_t lo, bool is_name) {
  if (step < lo) return 0x000;
  uint16_t k = (uint16_t)(step - lo);
  if (k >= 16) return is_name ? 0x99F : 0xFFF;
  if (is_name) {
    if (k < 4) return 0xFFF;
    return (k < 10) ? (uint16_t)(k * 0x111U) : (uint16_t)(0x990U | k);
  }
  return k ? (uint16_t)(k * 0x111U) : 0xFFF;
}

void overlay_credits_palette(uint16_t step, uint8_t shimmer_phase) {
  /* Exact arcade shimmer cycle for "STAFF" (du11 $1930..$1957) */
  static const uint16_t staff_hdr[7] = {
    0xAAA, 0xCCC, 0xEEE, 0xFFF, 0xEEE, 0xCCC, 0xAAA
  };
  uint16_t pal[32];
  for (uint8_t i = 0; i < 32; i++) pal[i] = 0x000;

  uint8_t ph = (uint8_t)(shimmer_phase % 7);
  uint16_t s2 = (step >= 64) ? (uint16_t)(step - 64) : 0;
  for (uint8_t i = 0; i < 7; i++) {
    uint8_t idx = (uint8_t)(i + ph);
    if (idx >= 7) idx = (uint8_t)(idx - 7);
    pal[1 + i] = staff_hdr[idx];
    uint16_t lo = (uint16_t)((i + 1) << 4);
    pal[9 + i] = staff_fade_col(step, lo, false);
    pal[17 + i] = staff_fade_col(s2, lo, true);
  }
  copper_palette(pal);
}
