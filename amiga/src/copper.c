/* Oscar OCS prototype: builds the copper list (see copper.h). */
#include "copper.h"

#include <stddef.h>

#include "hud.h"
#include "scene.h"

#define COP_WORDS 352
#define SKY_COP_WORDS 36 /* up to 7 WAIT+MOVE pairs + line-255 wrap + COPJMP2/END */
static __chip uint16_t list[COP_WORDS];
uint16_t *cop_playfield, *cop_hud, *cop_hud_bot;
static uint16_t *cop_sky_start;
bool copper_title_mode;

struct SkyStop {
  uint8_t y;
  uint16_t color;
};

/* CIE-Lab optimized 7-step gradients across the top half of the viewport, holding
 * the exact original arcade sky colour solid across the lower half so thruster
 * exhausts, distant mountains, and lower scenery blend natively. */
static const struct SkyStop sky_title_stops[8] = {
  {   0, 0xe89 }, {  17, 0xe8a }, {  34, 0xd8b }, {  51, 0xc7b },
  {  69, 0xb7c }, {  86, 0xa7d }, { 103, 0x97e }, { 120, 0x87f }
};

static const struct SkyStop sky_sunset_stops[8] = {
  {   0, 0xe89 }, {  16, 0xe8a }, {  31, 0xd8b }, {  47, 0xc7b },
  {  63, 0xb7c }, {  79, 0xa7d }, {  94, 0x97e }, { 110, 0x87f }
};

static const struct SkyStop sky_blue_stops[8] = {
  {   0, 0x4bd }, {  16, 0x5bd }, {  31, 0x6bd }, {  47, 0x7bd },
  {  63, 0x6be }, {  79, 0x7be }, {  94, 0x8be }, { 110, 0x9be }
};

static enum CopperSkyKind sky_kind;
static uint8_t sky_pen;
static int16_t sky_base_cam_y;
static int16_t sky_last_delta;

static uint16_t *c;
static bool past_255; // the copper has already waited beyond line 255

static void move(uint16_t reg, uint16_t value) {
  *c++ = reg;
  *c++ = value;
}

/* Waits for the start of raster line @p line. */
static void wait(uint16_t line) {
  if (line > 255 && !past_255) { // a wait compares eight bits of the line: get past 255 first
    *c++ = 0xffdf;
    *c++ = 0xfffe;
    past_255 = true;
  }
  *c++ = (uint16_t)(((line & 0xff) << 8) | 0x01);
  *c++ = 0xfffe;
}

/* A region's pointers, modulos, scroll and colours (not its BPLCON0). */
static uint16_t *region(uint16_t modulo) {
  uint16_t *r = c;
  move(0x102, 0);
  move(0x108, modulo);
  move(0x10a, modulo);
  for (short i = 0; i < REGION_PLANES * 2; i++) move((uint16_t)(0x0e0 + i * 2), 0);
  for (short i = 0; i < 32; i++) move((uint16_t)(0x180 + i * 2), 0);
  return r;
}

void copper_palette(const uint16_t *palette) {
  uint16_t *p = cop_playfield + REGION_COLOR;
  for (short i = 0; i < 32; i++, p += 2) *p = palette[i];
}

static void sky_emit_tail(void) {
#if defined(NOHUD)
  *c++ = 0xffff;
  *c++ = 0xfffe;
#else
  if (copper_title_mode) {
    *c++ = 0xffff;
    *c++ = 0xfffe;
  } else {
    if (!past_255) {
      *c++ = 0xffdf;
      *c++ = 0xfffe;
    }
    move(0x08a, 0); /* COPJMP2 -> cop_bot_hud_wait (past line 255) */
  }
#endif
}

void copper_sky_off(void) {
  sky_kind = COPPER_SKY_NONE;
  sky_pen = 0;
  sky_last_delta = 0x7fff;
  c = cop_sky_start;
  past_255 = false;
  sky_emit_tail();
}

void copper_sky_set(enum CopperSkyKind kind, uint8_t pen, int16_t base_cam_y) {
  if (kind == COPPER_SKY_NONE || pen == 0 || pen >= 32) {
    copper_sky_off();
    return;
  }
  sky_kind = kind;
  sky_pen = pen;
  sky_base_cam_y = base_cam_y;
  sky_last_delta = 0x7fff;
}

static void sky_event(int16_t ey, uint16_t col, int16_t vis_limit, uint16_t pf_top,
                      uint16_t sky_reg, uint16_t *top_col) {
  if (ey <= 0) {
    *top_col = col;
  } else if (ey < vis_limit) {
    wait((uint16_t)(pf_top + ey));
    move(sky_reg, col);
  }
}

void copper_sky_update(int16_t cam_y) {
  if (sky_kind == COPPER_SKY_NONE) return;
  /* Stage 3's floating fortresses have purple-blended thruster plumes at world_y 210..237,
   * so lock its sky gradient 1:1 to world Y (always staying above the boosters as the
   * camera descends into the canyon). Other stages use gentle quarter-speed parallax. */
  int16_t delta = 0;
  if (sky_kind == COPPER_SKY_SUNSET)
    delta = (int16_t)(sky_base_cam_y - cam_y);
  else if (sky_kind != COPPER_SKY_TITLE)
    delta = (int16_t)((sky_base_cam_y - cam_y) >> 2);
  if (delta == sky_last_delta) return;
  sky_last_delta = delta;

  const struct SkyStop *stops = NULL;
  short nstops = 0;
  switch (sky_kind) {
    case COPPER_SKY_TITLE:  stops = sky_title_stops;  nstops = 8; break;
    case COPPER_SKY_BLUE:   stops = sky_blue_stops;   nstops = 8; break;
    case COPPER_SKY_SUNSET: stops = sky_sunset_stops; nstops = 8; break;
    default: return;
  }

  uint16_t pf_top = copper_title_mode ? TITLE_PLAYFIELD_TOP : PLAYFIELD_TOP;
  int16_t vis_limit = copper_title_mode ? SCREEN_HEIGHT : (PLAYFIELD_VISIBLE - 1);
  uint16_t sky_reg = (uint16_t)(0x180 + sky_pen * 2);
  uint16_t top_col = stops[0].color;

  c = cop_sky_start;
  past_255 = false;
  for (short i = 1; i < nstops; i++) {
    int16_t sy = (int16_t)stops[i].y + delta;
    sky_event(sy, stops[i].color, vis_limit, pf_top, sky_reg, &top_col);
  }
  sky_emit_tail();
  cop_playfield[REGION_COLOR + sky_pen * 2] = top_col;
}

void copper_init(void) {
  c = list;
  past_255 = false;
  copper_title_mode = false;
#if !defined(NOHUD)
  uint16_t *cop2_patch = c;
  move(0x084, 0); /* COP2LCH (patched below -> cop_bot_hud_wait) */
  move(0x086, 0); /* COP2LCL */
#endif
  move(0x08e, (uint16_t)((DISPLAY_TOP << 8) | DIW_LEFT));
  move(0x090, (uint16_t)(((DISPLAY_BOTTOM & 0xff) << 8) | ((DIW_LEFT + SCREEN_WIDTH) & 0xff)));
  move(0x092, DDFSTRT_VALUE);
  move(0x094, DDFSTOP_VALUE);
  move(0x104, 0);
  const uint16_t playfield_modulo = SCENE_LINE_BYTES - FETCH_BYTES; // interleaved line minus the fetch
  const uint16_t playfield_con0 = (NB_BPP << 12) | 0x0200;
  cop_hud = NULL;
  cop_hud_bot = NULL;
#if defined(NOHUD)
  cop_playfield = region(playfield_modulo);
  move(0x100, playfield_con0);
  cop_sky_start = c;
  c += SKY_COP_WORDS;
#else
  const uint16_t hud_modulo = HUD_LINE_BYTES - FETCH_BYTES;
  const uint16_t hud_con0 = (HUD_BPP << 12) | 0x0200;
  move(0x100, 0x0200);
  wait(HUD_TOP - 8); // give hud_flip() 60+ lines after SYNC_LINE before cop_hud reads BPLPT
  cop_hud = region(hud_modulo);
  move(0x100, hud_con0);
  wait(HUD_TOP + HUD_TOP_LINES);
  move(0x100, 0x0200); // no planes: the fetch of this line has not started yet
  cop_playfield = region(playfield_modulo);
  wait(PLAYFIELD_TOP);
  move(0x100, playfield_con0);
  cop_sky_start = c;
  c += SKY_COP_WORDS;

  /* Bottom HUD entry point jumped to by COPJMP2 from cop_sky_start (already past line 255). */
  uint32_t bot_ptr = (uint32_t)c;
  cop2_patch[1] = (uint16_t)(bot_ptr >> 16);
  cop2_patch[3] = (uint16_t)bot_ptr;
  past_255 = true;
  wait(PLAYFIELD_TOP + PLAYFIELD_VISIBLE);
  move(0x100, 0x0200);
  cop_hud_bot = region(hud_modulo);
  wait(HUD_BOT_TOP);
  move(0x100, hud_con0);
#endif
  *c++ = 0xffff;
  *c++ = 0xfffe;
  copper_sky_off();
}

#if !defined(NOHUD)
void copper_set_title_mode(bool on) {
  copper_title_mode = on;
  uint16_t top_end = on ? (uint16_t)(DISPLAY_TOP + DISPLAY_LINES - SCREEN_HEIGHT - HUD_GAP)
                        : (uint16_t)(HUD_TOP + HUD_TOP_LINES);
  /* Relative to cop_playfield: -4 is wait(top_end), +90 is wait(pf_top). */
  cop_playfield[-4] = (uint16_t)(((top_end & 0xff) << 8) | 0x01);
  cop_playfield[90] = (uint16_t)((((top_end + HUD_GAP) & 0xff) << 8) | 0x01);
  copper_sky_off();
}
#endif

uint16_t *copper_list(void) { return list; }
