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

#ifndef BLIT_H
#define BLIT_H

#include <stdint.h>

/**
 * Takes ownership of the blitter.
 */
void blit_own();

/**
 * Relinquishes ownership of the blitter.
 */
void blit_disown();

/**
 * Waits for the blitter to finish.
 */
void blit_wait();

/**
 * Inline blitter-busy poll for hot paths (scene.c, bob.c) to avoid jsr/rts
 * overhead on every tile/bob blit without emitting dead static-inline copies
 * in -O0 translation units. Two loops cover the original Agnus BBUSY settle
 * quirk (see blit.c). Requires <hardware/custom.h> and <hardware/dmabits.h>.
 */
#define BLIT_WAIT_INLINE()                                                    \
  do {                                                                        \
    volatile const uint16_t *bw_dmaconr_ =                                    \
        (volatile const uint16_t *)&custom.dmaconr;                           \
    while (*bw_dmaconr_ & DMAF_BLTDONE) {                                     \
    }                                                                         \
    while (*bw_dmaconr_ & DMAF_BLTDONE) {                                     \
    }                                                                         \
  } while (0)

/**
 * Clears a rectangular region by blitting zeros into it (D = A, A = 0).
 *
 * @param dst Destination address of the top-left word.
 * @param dmod Destination modulo in bytes (row stride minus words * 2).
 * @param words Width of the region in 16-bit words.
 * @param rows Number of blitter rows (interleaved: pixel rows * bitplanes).
 */
void blit_fill(uint8_t *dst, uint16_t dmod, uint16_t words, uint16_t rows);

/**
 * Copies a rectangular region (D = A, straight copy, no mask/shift).
 *
 * @param src Source address of the top-left word.
 * @param dst Destination address of the top-left word.
 * @param smod Source modulo in bytes (row stride minus words * 2).
 * @param dmod Destination modulo in bytes.
 * @param words Width of the region in 16-bit words.
 * @param rows Number of blitter rows (interleaved: pixel rows * bitplanes).
 */
void blit_copy(uint8_t *src, uint8_t *dst, uint16_t smod, uint16_t dmod, uint16_t words, uint16_t rows);

#endif
