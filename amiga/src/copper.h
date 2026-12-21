/* Oscar OCS prototype: display window and the (single, static) copper list. */
#ifndef COPPER_H
#define COPPER_H

#include <stdint.h>

#include "common.h"

// 256x240 centred in the PAL lowres frame. DDFSTRT is one word early ($40, not
// $48) so the display fetches an extra pre-fetch word for fine scrolling, the
// same scheme as eloquent-inmates ($30 for its 320px display).
#define DIW_TOP 0x34
#define DIWSTRT_VALUE 0x34a1
#define DIWSTOP_VALUE 0x24a1 // $124 = $34 + 240 lines, $1a1 = $a1 + 256 px
#define DDFSTRT_VALUE 0x0040
#define DDFSTOP_VALUE 0x00c0
#define FETCH_WORDS 17
#define FETCH_BYTES (FETCH_WORDS * 2)
#define BPLCON0_VALUE ((NB_BPP << 12) | 0x0200) // plane count, colour

// Word indices of the values the scroll update pokes.
#define COP_BPLCON1 11
#define COP_BPL1MOD 15
#define COP_BPL2MOD 17
#define COP_BPLPT 19  // PTH value of plane 0; PTL at +2; next plane +4
#define COP_COLOR 39  // COLOR00 value; next colour +2
#define COP_WORDS 104

extern uint16_t *coplist;

#endif
