/* Oscar OCS prototype: builds the copper list (see copper.h). */
#include "copper.h"

#include <stddef.h>

#include "hud.h"
#include "scene.h"

#define COP_WORDS 544
#define SKY_COP_WORDS 228 /* up to 54 feathered WAIT+MOVE pairs + line-255 wrap + COPJMP2/END */
static __chip uint16_t list[COP_WORDS];
uint16_t *cop_playfield, *cop_hud, *cop_hud_bot;
static uint16_t *cop_sky_start;
bool copper_title_mode;

struct SkyStop {
  uint8_t y;
  uint16_t color;
};

/* Every sky gradient starts at the authentic arcade sky colour at the top and fades
 * smoothly via single-channel +/-1 OCS steps (with 1-line A/B feathering at each edge). */
static const struct SkyStop sky_title_stops[19] = {
  {   0, 0x87f }, {  40, 0x87e }, {  54, 0x97e }, {  68, 0x96e },
  {  82, 0xa6e }, {  96, 0xa6d }, { 110, 0xb6d }, { 124, 0xb6c },
  { 138, 0xc6c }, { 150, 0xc7c }, { 162, 0xc7b }, { 174, 0xd7b },
  { 185, 0xd8b }, { 195, 0xd8a }, { 205, 0xe8a }, { 214, 0xe9a },
  { 222, 0xf9a }, { 229, 0xf99 }, { 235, 0xfa9 }
};

static const struct SkyStop sky_sunset_stops[19] = {
  {   0, 0x87f }, {  24, 0x87e }, {  38, 0x97e }, {  52, 0x96e },
  {  66, 0xa6e }, {  80, 0xa6d }, {  94, 0xb6d }, { 108, 0xb6c },
  { 122, 0xc6c }, { 134, 0xc7c }, { 146, 0xc7b }, { 158, 0xd7b },
  { 169, 0xd8b }, { 179, 0xd8a }, { 189, 0xe8a }, { 198, 0xe9a },
  { 205, 0xf9a }, { 211, 0xf99 }, { 216, 0xfa9 }
};

static const struct SkyStop sky_mist_stops[11] = {
  {   0, 0x9be }, {  26, 0x9ce }, {  42, 0xace }, {  58, 0xade },
  {  74, 0xbde }, {  90, 0xbdf }, { 104, 0xcdf }, { 118, 0xcef },
  { 132, 0xdef }, { 146, 0xdff }, { 160, 0xeff }
};

static const struct SkyStop sky_desert_stops[14] = {
  {   0, 0x9be }, {  28, 0xabe }, {  44, 0xace }, {  60, 0xbce },
  {  76, 0xbcd }, {  90, 0xccd }, { 104, 0xcdd }, { 118, 0xddd },
  { 130, 0xddc }, { 142, 0xedc }, { 154, 0xeec }, { 166, 0xfec },
  { 176, 0xfeb }, { 186, 0xfdb }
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
  int16_t delta = (sky_kind == COPPER_SKY_TITLE) ? 0 : (int16_t)((sky_base_cam_y - cam_y) >> 2);
  if (delta == sky_last_delta) return;
  sky_last_delta = delta;

  const struct SkyStop *stops = NULL;
  short nstops = 0;
  switch (sky_kind) {
    case COPPER_SKY_TITLE:  stops = sky_title_stops;  nstops = 19; break;
    case COPPER_SKY_MIST:   stops = sky_mist_stops;   nstops = 11; break;
    case COPPER_SKY_DESERT: stops = sky_desert_stops; nstops = 14; break;
    case COPPER_SKY_SUNSET: stops = sky_sunset_stops; nstops = 19; break;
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
    uint16_t c_prev = stops[i - 1].color;
    uint16_t c_next = stops[i].color;
    /* 1-line A/B feathering across each band boundary: (sy-1: B, sy: A, sy+1: B) */
    sky_event((int16_t)(sy - 1), c_next, vis_limit, pf_top, sky_reg, &top_col);
    sky_event(sy,                c_prev, vis_limit, pf_top, sky_reg, &top_col);
    sky_event((int16_t)(sy + 1), c_next, vis_limit, pf_top, sky_reg, &top_col);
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
