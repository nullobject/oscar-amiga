/* Oscar OCS prototype: display window and the copper list.
 *
 * The display is the scrolling playfield and, unless built with -DNOHUD, the
 * HUD split into a 16-line top strip (rows 0-1: score, lives, time, energy)
 * above the playfield and a 16-line bottom strip (rows 2-3: K stock, weapon
 * bar and icons) below it, matching the arcade's top/bottom layout inside the
 * standard 256-line PAL window. Each region sets its own bitplane pointers,
 * modulos, scroll, plane count and all 32 colours, so the HUD costs the
 * playfield no colours. */
#ifndef COPPER_H
#define COPPER_H

#include <stdbool.h>
#include <stdint.h>

#include "common.h"

// 256 pixels centred in the PAL lowres frame. DDFSTRT is one word early ($40,
// not $48) so the display fetches an extra pre-fetch word for fine scrolling,
// the same scheme as eloquent-inmates ($30 for its 320px display).
#define DIW_LEFT 0xa1
#define DDFSTRT_VALUE 0x0040
#define DDFSTOP_VALUE 0x00c0
#define FETCH_WORDS 17
#define FETCH_BYTES (FETCH_WORDS * 2)

// Raster lines. With the split HUD the display fits the exact standard 256-line
// PAL window (lines 44-299: 16 top + 2 gap + 220 playfield + 2 gap + 16 bottom)
// so both HUD bars are 100% visible without overscan on real CRTs and default
// FS-UAE viewports. The 20 cropped playfield lines (10 top, 10 bottom) fall
// inside the area covered by the arcade's own overlaid HUD.
#define HUD_LINES 32
#define HUD_TOP_LINES 16
#define HUD_BOT_LINES (HUD_LINES - HUD_TOP_LINES)
#define HUD_GAP 2 // blank lines between the regions, where the copper sets up the next
#if defined(NOHUD)
#define DISPLAY_TOP 0x34
#define PLAYFIELD_TOP DISPLAY_TOP
#define PLAYFIELD_VISIBLE SCREEN_HEIGHT
#define PLAYFIELD_CROP_TOP 0
#define DISPLAY_LINES SCREEN_HEIGHT
#else
#define DISPLAY_TOP 44
#define PLAYFIELD_VISIBLE 220
#define PLAYFIELD_CROP_TOP 10
#define DISPLAY_LINES (HUD_TOP_LINES + HUD_GAP + PLAYFIELD_VISIBLE + HUD_GAP + HUD_BOT_LINES)
#define HUD_TOP DISPLAY_TOP
#define PLAYFIELD_TOP (HUD_TOP + HUD_TOP_LINES + HUD_GAP)
#define HUD_BOT_TOP (PLAYFIELD_TOP + PLAYFIELD_VISIBLE + HUD_GAP)
#endif
#define DISPLAY_BOTTOM (DISPLAY_TOP + DISPLAY_LINES) // first line below the display
#define TITLE_PLAYFIELD_TOP (DISPLAY_TOP + DISPLAY_LINES - SCREEN_HEIGHT) // raster line of title row 0

// The line the buffers are flipped on. The pokes only have to land after the
// copper has set up the last region of this frame and before the next frame
// starts. The bottom HUD region is loaded on lines 282-283 and enabled on
// line 284, so line 285 is safely after every copper read.
#if defined(NOHUD)
#define FLIP_LINE DISPLAY_BOTTOM
#else
#define FLIP_LINE (HUD_BOT_TOP + 1)
#endif

// A region's words in the copper list, from its pointer: the values it pokes.
#define REGION_BPLCON1 1
#define REGION_BPLPT 7   // PTH value of plane 0; PTL at +2; next plane +4
#define REGION_COLOR 27  // COLOR00 value; next colour +2
#define REGION_PLANES 5

extern uint16_t *cop_playfield; // the playfield's region
extern uint16_t *cop_hud;       // the top HUD strip (NULL with -DNOHUD)
extern uint16_t *cop_hud_bot;   // the bottom HUD strip (NULL with -DNOHUD)
extern bool copper_title_mode;  // true while copper list is in full 240-line title layout

enum CopperSkyKind {
  COPPER_SKY_NONE = 0,
  COPPER_SKY_TITLE,  /* 240-line title screen: 0x87F purple -> 0xFA9 warm sunset */
  COPPER_SKY_MIST,   /* Stages 1 & 5: 0x9BE sky blue -> 0xEFF sunlit mist */
  COPPER_SKY_DESERT, /* Stage 2: 0x9BE sky blue -> 0xFDB warm desert horizon */
  COPPER_SKY_SUNSET  /* Stage 3: 0x87F purple -> 0xFA9 warm sunset */
};

/** Builds the list. Every colour starts black. */
void copper_init(void);
#if defined(NOHUD)
#define copper_set_title_mode(on) do { copper_sky_off(); } while (0)
#else
/** Switches between gameplay layout (16 top + 220 playfield + 16 bottom)
 *  and full-height title layout (14 top + 240 playfield, no bottom strip) within 44..299.
 *  Always disables any active Copper sky gradient. */
void copper_set_title_mode(bool on);
#endif
/** Configures a 1-pen feathered Copper sky gradient on palette pen @p pen (1..31),
 *  anchored at camera Y @p base_cam_y (for subtle vertical parallax). Call
 *  copper_sky_update() after copper_palette() to populate the Copper instructions. */
void copper_sky_set(enum CopperSkyKind kind, uint8_t pen, int16_t base_cam_y);
/** Rebuilds the inline Copper sky gradient for @p cam_y (no-op if unchanged or disabled).
 *  Call at SYNC_LINE (after the playfield has finished drawing) or with raster DMA off. */
void copper_sky_update(int16_t cam_y);
/** Disables the Copper sky gradient (instant COPJMP2 skip to bottom HUD in gameplay,
 *  or clean list end in 240-line mode). */
void copper_sky_off(void);
/** Sets the playfield's 32 colours. */
void copper_palette(const uint16_t *palette);
/** The list, for COP1LC. */
uint16_t *copper_list(void);

#endif
