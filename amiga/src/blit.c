/*
 *   __   __     __  __     __         __
 *  /\ "-.\ \   /\ \/\ \   /\ \       /\ \
 *  \ \ \-.  \  \ \ \_\ \  \ \ \____  \ \ \____
 *   \ \_\\"\_\  \ \_____\  \ \_____\  \ \_____\
 *    \/_/ \/_/   \/_____/   \/_____/   \/_____/
 *   ______     ______       __     ______     ______     ______
 *  /\  __ \   /\  == \     /\ \   /\  ___\   /\  ___\   /\__  _\
 *  \ \ \/\ \  \ \  __<    _\_\ \  \ \  __\   \ \ \____  \/_/\ \/
 *   \ \_____\  \ \_____\ /\_____\  \ \_____\  \ \_____\    \ \_\
 *    \/_____/   \/_____/ \/_____/   \/_____/   \/_____/     \/_/
 *
 * https://joshbassett.info
 *
 * Copyright (c) 2025 Joshua Bassett
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in
 * all copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

#include <clib/exec_protos.h>
#include <clib/graphics_protos.h>
#include <hardware/blit.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>

#include "blit.h"

extern volatile struct Custom custom;

/*
 * Polls DMACONR's BBUSY flag directly rather than calling graphics.library's
 * WaitBlit(). The game owns the blitter for its whole run (blit_own), so the
 * library's bookkeeping buys nothing, and at ~500 cycles a call it costs more
 * than the small blits themselves once a frame issues dozens of them (the tile
 * fills of the scrolling near buffer). Two loops, not one: on the original
 * Agnus the first read of BBUSY straight after a blit starts can report "done"
 * before the flag settles, so the first loop's opening test acts as the dummy
 * read and the second catches a spurious early exit.
 */
void blit_wait() {
  BLIT_WAIT_INLINE();
}

void blit_own() { OwnBlitter(); }

void blit_disown() { DisownBlitter(); }

void blit_fill(uint8_t *dst, uint16_t dmod, uint16_t words, uint16_t rows) {
  blit_wait();

  custom.bltcon0 = DEST | A_TO_D;
  custom.bltcon1 = 0;
  custom.bltadat = 0;
  custom.bltdpt = (APTR)dst;
  custom.bltdmod = dmod;
  custom.bltafwm = 0xFFFF;
  custom.bltalwm = 0xFFFF;
  custom.bltsize = (rows << HSIZEBITS) | (words & 0x3F);
}

void blit_copy(uint8_t *src, uint8_t *dst, uint16_t smod, uint16_t dmod, uint16_t words, uint16_t rows) {
  blit_wait();

  custom.bltcon0 = SRCA | DEST | A_TO_D; // read source via A, copy to D
  custom.bltcon1 = 0;
  custom.bltapt = (APTR)src;
  custom.bltdpt = (APTR)dst;
  custom.bltamod = smod;
  custom.bltdmod = dmod;
  custom.bltafwm = 0xFFFF;
  custom.bltalwm = 0xFFFF;
  custom.bltsize = (rows << HSIZEBITS) | (words & 0x3F);
}
