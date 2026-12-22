/* Full-screen arcade text overlays using existing playfield buffers & hud_font (0 B extra Chip RAM). */
#include "overlay.h"

#include "copper.h"
#include "hudfont.h"
#include "scene.h"

extern const uint8_t hud_font[];

#define BUF_STRIDE (BUF_WORDS * 2)

/* Crisp 32-colour arcade text palette (4 groups x 8 pens, pen 0 = black):
 *   Group 0 (0..7):   White / Cyan / Steel Blue (main text & instructions)
 *   Group 1 (8..15):  Gold / Orange / Red       (headers & titles)
 *   Group 2 (16..23): Bright Green / Lime       (stage badges & highlights)
 *   Group 3 (24..31): Yellow / Magenta / White  (prompts & score) */
static const uint16_t overlay_pal[32] = {
  /* Group 0: white/cyan */
  0x000, 0xEEE, 0x8DF, 0x49F, 0x26C, 0xBDF, 0x99A, 0xFFF,
  /* Group 1: gold/red */
  0x000, 0xFC0, 0xF80, 0xE30, 0xB00, 0xFE6, 0xD60, 0xFF8,
  /* Group 2: green/lime */
  0x000, 0x6F6, 0x2D4, 0x0A2, 0x072, 0xBF8, 0x4C6, 0xEFE,
  /* Group 3: yellow/magenta/white */
  0x000, 0xFF0, 0xF6C, 0xC2A, 0x818, 0xFFF, 0xFA0, 0xFFE
};

static const char *const stage_names[8] = {
  "OUTER ZONE",
  "CANYON BASE",
  "REACTOR CORE",
  "ARMORED BRIDGE",
  "CAVERN LIFTS",
  "TOWER ASCENT",
  "FORTRESS SHAFT",
  "FINAL CITADEL"
};

/* Draw one 8x8 hud_font glyph at tile (col 0..31, row 0..29) in colour group (0..3). */
static void draw_glyph(uint8_t *scr, uint8_t col, uint8_t row, uint8_t ch, uint8_t grp) {
  if (col >= 32 || row >= 30 || ch == ' ') return;
  uint16_t idx = (uint16_t)ch;
  if (idx >= HUD_CHARS) return;
  const uint8_t *g = hud_font + ((uint32_t)idx << 5);
  const uint8_t *msk = g + 24;
  uint8_t *dst = scr + (uint32_t)row * 8 * SCENE_LINE_BYTES + col;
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

static void draw_str(uint8_t *scr, uint8_t col, uint8_t row, const char *s, uint8_t grp) {
  while (*s && col < 32) {
    draw_glyph(scr, col++, row, (uint8_t)*s++, grp);
  }
}

static void draw_centered(uint8_t *scr, uint8_t row, const char *s, uint8_t grp) {
  uint8_t len = 0;
  while (s[len]) len++;
  uint8_t col = (len < 32) ? (uint8_t)((32 - len) >> 1) : 0;
  draw_str(scr, col, row, s, grp);
}

static void format_bcd6(char *buf, uint32_t bcd) {
  static const char hex[] = "0123456789ABCDEF";
  buf[0] = hex[(bcd >> 20) & 15];
  buf[1] = hex[(bcd >> 16) & 15];
  buf[2] = hex[(bcd >> 12) & 15];
  buf[3] = hex[(bcd >> 8) & 15];
  buf[4] = hex[(bcd >> 4) & 15];
  buf[5] = hex[bcd & 15];
  buf[6] = '0'; /* Oscar displays scores x10 (7 digits with trailing 0) */
  buf[7] = '\0';
}

static void draw_border(uint8_t *scr, uint8_t r0, uint8_t r1, uint8_t grp) {
  for (uint8_t c = 2; c < 30; c++) {
    draw_glyph(scr, c, r0, '-', grp);
    draw_glyph(scr, c, r1, '-', grp);
  }
}

void overlay_draw_title(uint32_t hi_bcd, uint8_t blink) {
  uint8_t *scr = scene_overlay_begin();
  copper_palette(overlay_pal);

  char line[32];
  char sc[8];
  format_bcd6(sc, hi_bcd);
  /* "TOP 0068090" */
  line[0] = 'T'; line[1] = 'O'; line[2] = 'P'; line[3] = ' ';
  for (uint8_t i = 0; i < 8; i++) line[4 + i] = sc[i];
  draw_centered(scr, 2, line, 1);

  draw_border(scr, 5, 10, 0);
  draw_centered(scr, 7, "PSYCHO-NICS OSCAR", 1);
  draw_centered(scr, 9, "AMIGA OCS 68000 PORT", 2);

  if (blink) {
    draw_centered(scr, 13, "PUSH 1 PLAYER BUTTON", 3);
  }
  draw_centered(scr, 15, "FIRE OR SPACE TO START", 0);

  draw_str(scr, 5, 18, "ARROWS/WASD : MOVE  ", 0);
  draw_str(scr, 5, 19, "CTRL / Z    : FIRE  ", 0);
  draw_str(scr, 5, 20, "SPACE / X   : JUMP  ", 0);
  draw_str(scr, 5, 21, "RETURN / C  : WEAPON", 0);
  draw_centered(scr, 23, "F1-F8:STG P:PAUSE M:MUTE I:GOD", 2);
  draw_centered(scr, 26, "1987 DATA EAST / OCS", 1);

  scene_flip();
}

void overlay_draw_stage_intro(uint8_t stage_num, uint8_t lives, uint32_t score_bcd) {
  uint8_t *scr = scene_overlay_begin();
  copper_palette(overlay_pal);

  char line[32];
  char sc[8];
  format_bcd6(sc, score_bcd);

  draw_border(scr, 7, 19, 0);

  line[0] = 'S'; line[1] = 'T'; line[2] = 'A'; line[3] = 'G'; line[4] = 'E'; line[5] = ' ';
  line[6] = (char)('0' + stage_num);
  line[7] = '\0';
  draw_centered(scr, 9, line, 1);

  if (stage_num >= 1 && stage_num <= 8) {
    draw_centered(scr, 11, stage_names[stage_num - 1], 2);
  }
  draw_centered(scr, 14, "PLAYER 1  Get Ready!", 3);

  line[0] = 'O'; line[1] = 'S'; line[2] = 'C'; line[3] = 'A'; line[4] = 'R';
  line[5] = ' '; line[6] = 'L'; line[7] = 'E'; line[8] = 'F'; line[9] = 'T';
  line[10] = ' '; line[11] = (char)('0' + (lives < 9 ? lives + 1 : 9)); line[12] = '\0';
  draw_centered(scr, 17, line, 0);

  line[0] = 'S'; line[1] = 'C'; line[2] = 'O'; line[3] = 'R'; line[4] = 'E'; line[5] = ' ';
  for (uint8_t i = 0; i < 8; i++) line[6 + i] = sc[i];
  draw_centered(scr, 22, line, 1);

  scene_flip();
}

void overlay_draw_stage_clear(uint8_t stage_num, uint32_t score_bcd) {
  uint8_t *scr = scene_overlay_begin();
  copper_palette(overlay_pal);

  char line[32];
  char sc[8];
  format_bcd6(sc, score_bcd);

  draw_border(scr, 8, 18, 2);

  line[0] = 'S'; line[1] = 'T'; line[2] = 'A'; line[3] = 'G'; line[4] = 'E'; line[5] = ' ';
  line[6] = (char)('0' + stage_num);
  line[7] = ' '; line[8] = 'C'; line[9] = 'O'; line[10] = 'M'; line[11] = 'P';
  line[12] = 'L'; line[13] = 'E'; line[14] = 'T'; line[15] = 'E'; line[16] = '!'; line[17] = '\0';
  draw_centered(scr, 10, line, 1);

  if (stage_num < 8) {
    draw_centered(scr, 13, "ADVANCING TO NEXT AREA", 3);
  } else {
    draw_centered(scr, 13, "ALL 8 STAGES CLEARED!", 3);
  }

  line[0] = 'S'; line[1] = 'C'; line[2] = 'O'; line[3] = 'R'; line[4] = 'E'; line[5] = ' ';
  for (uint8_t i = 0; i < 8; i++) line[6 + i] = sc[i];
  draw_centered(scr, 16, line, 0);

  scene_flip();
}

void overlay_draw_game_over(uint32_t score_bcd, uint32_t hi_bcd) {
  uint8_t *scr = scene_overlay_begin();
  copper_palette(overlay_pal);

  char line[32];
  char sc[8];

  draw_border(scr, 8, 19, 1);
  draw_centered(scr, 10, "GAME OVER", 1);

  format_bcd6(sc, score_bcd);
  line[0] = 'S'; line[1] = 'C'; line[2] = 'O'; line[3] = 'R'; line[4] = 'E'; line[5] = ' ';
  for (uint8_t i = 0; i < 8; i++) line[6 + i] = sc[i];
  draw_centered(scr, 13, line, 0);

  format_bcd6(sc, hi_bcd);
  line[0] = 'T'; line[1] = 'O'; line[2] = 'P'; line[3] = ' ';
  for (uint8_t i = 0; i < 8; i++) line[4 + i] = sc[i];
  draw_centered(scr, 15, line, 3);

  draw_centered(scr, 17, "PRESS FIRE TO CONTINUE", 2);

  scene_flip();
}

void overlay_draw_insert_disk(uint8_t disk_num) {
  uint8_t *scr = scene_overlay_begin();
  copper_palette(overlay_pal);

  char line[32];
  draw_border(scr, 9, 17, 2);
  line[0] = 'I'; line[1] = 'N'; line[2] = 'S'; line[3] = 'E'; line[4] = 'R'; line[5] = 'T';
  line[6] = ' '; line[7] = 'D'; line[8] = 'I'; line[9] = 'S'; line[10] = 'K'; line[11] = ' ';
  line[12] = (char)('0' + disk_num); line[13] = 0;
  draw_centered(scr, 11, line, 1);

  line[0] = '('; line[1] = 'O'; line[2] = 'S'; line[3] = 'C'; line[4] = 'A'; line[5] = 'R';
  line[6] = (char)('0' + disk_num); line[7] = ')'; line[8] = 0;
  draw_centered(scr, 13, line, 3);

  draw_centered(scr, 15, "PRESS FIRE WHEN READY", 0);

  scene_flip();
}
