/* Oscar OCS prototype: display window and the copper list.
 *
 * The display is the scrolling playfield and, unless built with -DNOHUD, a HUD
 * strip above it (below it with -DHUD_BOTTOM). The two are separate "regions"
 * of the copper list: each sets its own bitplane pointers, modulos, scroll,
 * plane count and all 32 colours, so the HUD costs the playfield no colours.
 * The second region is set up on the blank lines between the two. */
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

// Raster lines. With the HUD the display is 274 lines, more than the standard
// 256 (lines 44-299): it is centred on the standard picture, so it starts eight
// lines above it and ends ten below it, in the overscan.
#define HUD_LINES 32
#define HUD_GAP 2 // blank lines between the regions, where the copper sets up the second
#if defined(NOHUD)
#define DISPLAY_TOP 0x34
#define PLAYFIELD_TOP DISPLAY_TOP
#define DISPLAY_LINES SCREEN_HEIGHT
#else
#define DISPLAY_TOP 36
#define DISPLAY_LINES (HUD_LINES + HUD_GAP + SCREEN_HEIGHT)
#if defined(HUD_BOTTOM)
#define PLAYFIELD_TOP DISPLAY_TOP
#define HUD_TOP (PLAYFIELD_TOP + SCREEN_HEIGHT + HUD_GAP)
#else
#define HUD_TOP DISPLAY_TOP
#define PLAYFIELD_TOP (HUD_TOP + HUD_LINES + HUD_GAP)
#endif
#endif
#define DISPLAY_BOTTOM (DISPLAY_TOP + DISPLAY_LINES) // first line below the display

// The line the buffers are flipped on. The pokes only have to land after the
// copper has set up the last region of this frame and before the next frame
// starts. With the HUD the display ends three lines before the frame does,
// which is not enough time for them, so the flip is sixteen lines earlier.
#if defined(NOHUD)
#define FLIP_LINE DISPLAY_BOTTOM
#else
#define FLIP_LINE (DISPLAY_BOTTOM - 16)
#endif

// A region's words in the copper list, from its pointer: the values it pokes.
#define REGION_BPLCON1 1
#define REGION_BPLPT 7   // PTH value of plane 0; PTL at +2; next plane +4
#define REGION_COLOR 27  // COLOR00 value; next colour +2
#define REGION_PLANES 5

extern uint16_t *cop_playfield; // the playfield's region
extern uint16_t *cop_hud;       // the HUD's (NULL with -DNOHUD)
extern uint16_t *cop_sprpt;     // SPR0PTH value word (SPRkPTH at k*4, SPRkPTL at k*4+2)

/** Builds the list. Every colour starts black. */
void copper_init(void);
/** Sets the playfield's 32 colours. */
void copper_palette(const uint16_t *palette);
/** Points all 8 OCS hardware sprite channels at a null terminator. */
void copper_sprites_clear(void);
/** The list, for COP1LC. */
uint16_t *copper_list(void);

#endif
