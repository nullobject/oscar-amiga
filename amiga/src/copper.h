/* Oscar OCS prototype: display window and the copper list.
 *
 * The display is the scrolling playfield and, unless built with -DNOHUD, the
 * HUD: by default split into a 16-line top strip (rows 0-1: score, lives, time,
 * energy) above the playfield and a 16-line bottom strip (rows 2-3: K stock,
 * weapon bar and icons) below it, matching the arcade's top/bottom layout.
 * Build with -DHUD_TOP_ONLY or -DHUD_BOTTOM for a single 32-line strip. Each
 * region sets its own bitplane pointers, modulos, scroll, plane count and all
 * 32 colours, so the HUD costs the playfield no colours. */
#ifndef COPPER_H
#define COPPER_H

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

// Raster lines. In split mode the display fits the exact standard 256-line PAL
// window (lines 44-299: 16 top + 2 gap + 220 playfield + 2 gap + 16 bottom) so
// both HUD bars are 100% visible without overscan on real hardware and default
// FS-UAE viewports. The 20 cropped playfield lines (10 top, 10 bottom) fall
// inside the area covered by the arcade's own overlaid HUD. Single-strip modes
// use 274 lines in overscan (lines 36-309).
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
#elif defined(HUD_BOTTOM)
#define DISPLAY_TOP 36
#define PLAYFIELD_VISIBLE SCREEN_HEIGHT
#define PLAYFIELD_CROP_TOP 0
#define DISPLAY_LINES (HUD_LINES + HUD_GAP + PLAYFIELD_VISIBLE)
#define PLAYFIELD_TOP DISPLAY_TOP
#define HUD_TOP (PLAYFIELD_TOP + PLAYFIELD_VISIBLE + HUD_GAP)
#elif defined(HUD_TOP_ONLY)
#define DISPLAY_TOP 36
#define PLAYFIELD_VISIBLE SCREEN_HEIGHT
#define PLAYFIELD_CROP_TOP 0
#define DISPLAY_LINES (HUD_LINES + HUD_GAP + PLAYFIELD_VISIBLE)
#define HUD_TOP DISPLAY_TOP
#define PLAYFIELD_TOP (HUD_TOP + HUD_LINES + HUD_GAP)
#else
#define HUD_SPLIT 1
#define DISPLAY_TOP 44
#define PLAYFIELD_VISIBLE 220
#define PLAYFIELD_CROP_TOP 10
#define DISPLAY_LINES (HUD_TOP_LINES + HUD_GAP + PLAYFIELD_VISIBLE + HUD_GAP + HUD_BOT_LINES)
#define HUD_TOP DISPLAY_TOP
#define PLAYFIELD_TOP (HUD_TOP + HUD_TOP_LINES + HUD_GAP)
#define HUD_BOT_TOP (PLAYFIELD_TOP + PLAYFIELD_VISIBLE + HUD_GAP)
#endif
#define DISPLAY_BOTTOM (DISPLAY_TOP + DISPLAY_LINES) // first line below the display

// The line the buffers are flipped on. The pokes only have to land after the
// copper has set up the last region of this frame and before the next frame
// starts. In split mode the bottom HUD region is loaded on lines 282-283 and
// enabled on line 284, so line 285 is safely after every copper read.
#if defined(NOHUD)
#define FLIP_LINE DISPLAY_BOTTOM
#elif defined(HUD_SPLIT)
#define FLIP_LINE (HUD_BOT_TOP + 1)
#else
#define FLIP_LINE (DISPLAY_BOTTOM - 16)
#endif

// A region's words in the copper list, from its pointer: the values it pokes.
#define REGION_BPLCON1 1
#define REGION_BPLPT 7   // PTH value of plane 0; PTL at +2; next plane +4
#define REGION_COLOR 27  // COLOR00 value; next colour +2
#define REGION_PLANES 5

extern uint16_t *cop_playfield; // the playfield's region
extern uint16_t *cop_hud;       // the HUD's (top strip in split mode, NULL with -DNOHUD)
extern uint16_t *cop_hud_bot;   // the bottom HUD strip (non-NULL only in split mode)
extern bool copper_title_mode;  // true while split copper list is in full 240-line title layout

/** Builds the list. Every colour starts black. */
void copper_init(void);
#if defined(HUD_SPLIT)
/** Switches between gameplay layout (16 top + 220 playfield + 16 bottom)
 *  and full-height title layout (14 top + 240 playfield, no bottom strip) within 44..299. */
void copper_set_title_mode(bool on);
#else
#define copper_set_title_mode(on) do {} while (0)
#endif
/** Sets the playfield's 32 colours. */
void copper_palette(const uint16_t *palette);
/** The list, for COP1LC. */
uint16_t *copper_list(void);

#endif
