/* Oscar OCS prototype: builds the copper list (see copper.h). */
#include "copper.h"

#include <stddef.h>

#include "hud.h"
#include "scene.h"

#define COP_WORDS 304
static __chip uint16_t list[COP_WORDS];
uint16_t *cop_playfield, *cop_hud, *cop_hud_bot;
bool copper_title_mode;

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

void copper_init(void) {
  c = list;
  past_255 = false;
  copper_title_mode = false;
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
#else
  const uint16_t hud_modulo = HUD_LINE_BYTES - FETCH_BYTES;
  const uint16_t hud_con0 = (HUD_BPP << 12) | 0x0200;
#if defined(HUD_SPLIT)
  cop_hud = region(hud_modulo);
  move(0x100, hud_con0);
  wait(HUD_TOP + HUD_TOP_LINES);
  move(0x100, 0x0200); // no planes: the fetch of this line has not started yet
  cop_playfield = region(playfield_modulo);
  wait(PLAYFIELD_TOP);
  move(0x100, playfield_con0);
  wait(PLAYFIELD_TOP + PLAYFIELD_VISIBLE);
  move(0x100, 0x0200);
  cop_hud_bot = region(hud_modulo);
  wait(HUD_BOT_TOP);
  move(0x100, hud_con0);
#elif defined(HUD_BOTTOM)
  cop_playfield = region(playfield_modulo);
  move(0x100, playfield_con0);
  wait(PLAYFIELD_TOP + PLAYFIELD_VISIBLE);
  move(0x100, 0x0200); // no planes: the fetch of this line has not started yet
  cop_hud = region(hud_modulo);
  wait(HUD_TOP);
  move(0x100, hud_con0);
#else
  cop_hud = region(hud_modulo);
  move(0x100, hud_con0);
  wait(HUD_TOP + HUD_LINES);
  move(0x100, 0x0200);
  cop_playfield = region(playfield_modulo);
  wait(PLAYFIELD_TOP);
  move(0x100, playfield_con0);
#endif
#endif
  *c++ = 0xffff;
  *c++ = 0xfffe;
}

#if defined(HUD_SPLIT)
void copper_set_title_mode(bool on) {
  copper_title_mode = on;
  uint16_t top_end = on ? (uint16_t)(DISPLAY_TOP + DISPLAY_LINES - SCREEN_HEIGHT - HUD_GAP)
                        : (uint16_t)(HUD_TOP + HUD_TOP_LINES);
  /* Relative to cop_playfield: -4 is wait(top_end), +90 is wait(pf_top), +94 is 0xffdf before bot wait. */
  cop_playfield[-4] = (uint16_t)(((top_end & 0xff) << 8) | 0x01);
  cop_playfield[90] = (uint16_t)((((top_end + HUD_GAP) & 0xff) << 8) | 0x01);
  cop_playfield[94] = on ? 0xffff : 0xffdf;
}
#endif

uint16_t *copper_list(void) { return list; }
