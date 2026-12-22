/* Oscar OCS prototype: shared geometry. For the arcade's 256x240 display and a single 4- or 5-plane playfield. */
#ifndef COMMON_H
#define COMMON_H

#include <stdbool.h>
#include <stdint.h>

#define SCREEN_WIDTH 256
#define SCREEN_HEIGHT 240
#define PLAYFIELD_HEIGHT SCREEN_HEIGHT
#define TILE_SIZE 16

// NB_BPP, the playfield's bitplane count (4 = 16 colours, 5 = 32), comes from the
// converted stages: the tile and bob data are stored in that many planes.
#include "config.h"

void wait_line(uint16_t pos);
/** A clock in raster lines, advanced by sampling the beam: call it at least once
 *  per video frame or it loses one. */
uint32_t clock_tick(void);

#define BEAM_LINE() ((uint16_t)(((*(volatile const uint32_t *)0xdff004) >> 8) & 0x1ff))

/** Inline-safe atomic beam-line read: guards against the 68000's two 16-bit bus
 *  cycles reading VPOSR (bit 8) and VHPOSR (bits 7..0) across line 255->256.
 *  Implemented as a macro because vbcc does not inline `static inline` functions,
 *  and a subroutine call plus two 32-bit shifts exceeds 1 scanline (63.5 us)
 *  under 5-bitplane DMA. */
#define READ_BEAM_LINE_SAFE(out_var) \
  do { \
    uint16_t _bl = BEAM_LINE(); \
    for (;;) { \
      uint16_t _bl2 = BEAM_LINE(); \
      if (_bl2 == _bl) { (out_var) = _bl; break; } \
      _bl = _bl2; \
    } \
  } while (0)

#endif
