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

#ifndef NEARBUF_H
#define NEARBUF_H

#include <stdbool.h>
#include <stdint.h>

#include "common.h"
#include "copper.h"
#include "scroll.h"

// THE NEAR PLAYFIELD IS A HORIZONTAL STRIP BUFFER, not a bitmap of the level.
//
// bg_buffer holds the level's full height but only the columns around the
// camera, so its chip-RAM cost doesn't grow with level width: levels can be as
// wide as the level format allows, and up to NB_MAX_ROWS tiles (two screens)
// tall. Vertical scrolling is then just the bitplane pointer. It stays
// INTERLEAVED, so a bob is still one masked blit to draw and one copy to erase
// (the plane-sequential ribbon tried in Aug 2026 tripled the blit count and
// halved the frame rate).
//
// Doubled column period. Tile column wc lives at buffer word
//   res(wc)   and again at   res(wc) + NB_COLS        (copies A and B)
// where res(wc) = (wc + 1) mod NB_COLS (the +1 is the old DDFSTRT pre-fetch pad
// word: world column wc sat at bitmap word wc + 1). The display fetches
// FETCH_WORDS (21) consecutive words starting at res(c - 1), c being the coarse
// camera word, so the fetch never runs off the buffer and never needs a
// mid-line wrap: when the pointer wraps from the end of copy A back to its
// start, copy B holding the same columns is what the display was reading. The
// period is two columns wider than the fetch; the undisplayed residues are the
// SPARE columns the next column is streamed into ahead of time.
//
// A plane row is exactly two periods (NB_WORDS = 2 * NB_COLS), so a word, its
// twin in the other copy, and the same word one plane row down are evenly
// NB_COLS words apart: A, B, A', B', ... That lets ONE blit write a tile into
// both copies (a doubled source, each row twice, with a destination modulo of
// NB_COLS words minus one — see nb_hw_column), and it means the buffer is its
// own clean master: bobs only ever draw into the NB_DRAW_WORDS words from
// NB_DRAW_LEFT left of the fetch (nb_draw_word), one period's worth, so no bob
// ever touches the twin of a word another bob drew, and a bob is erased by
// copying its rectangle back from its twin (nb_twin_delta). The draw window's
// left words can fall before word 0; they spill into the tail of the plane row
// above — copy B's last words, never fetched at those camera positions — so
// their twins are copy A's, back one period like any copy B word.
//
// The column mapping is fixed forever (it depends only on world coordinates), so
// the pointer is a pure function of the camera. Nothing here divides: the mod
// uses nb_mod's shift-subtract steps (AGENTS.md).
//
// The fill planner (nearbuf.c) tracks which span of world columns is RESIDENT
// (correct in both copies, all rows) and streams one column at a time in the
// frame's idle time. A column only starts once the slot it reuses is off
// screen both in the frame being displayed and the next one, so its writes can
// never be seen and need no staging copy; the render only fills synchronously
// when the camera outran the stream. The blits live behind the nb_hw_column hook
// below (scene.c on the Amiga, a model in the tests).

// NB_BPP, NB_MAX_ROWS, NB_MAX_COLS live in common.h (shared with hud.c/main.c).
#define NB_COLS 19                        // column period (tile columns, = words); 256px display fetches 17
#define NB_WORDS (2 * NB_COLS)            // 38 words per plane row: copies A and B
#define NB_STRIDE (NB_WORDS * 2)          // 76 bytes per plane row
#define NB_LINE_BYTES (NB_STRIDE * NB_BPP) // 380 bytes per interleaved line
// Window extent in columns: FETCH_WORDS (incl. the pre-fetch word).
#define NB_WINDOW_COLS FETCH_WORDS
// Where bobs may draw, relative to the fetch: from NB_DRAW_LEFT words left of
// its first word to its last word — one period in all. Words right of the fetch
// are never displayed, so clipping them there is free. On the left, a bob with
// any visible pixel starts at most NB_DRAW_LEFT words before the fetch (32px +
// shift = 3 words), so it is never left-clipped: bob_clip_blit's whole-word left
// clip would drop the barrel shifter's carry into the first kept word, and the
// fetch's first word is partly visible under a fine-scroll delay. Keep
// NB_DRAW_LEFT >= a bob's blit width in words (its width + the shift word) - 1.
#define NB_DRAW_LEFT 2
#define NB_DRAW_WORDS (NB_DRAW_LEFT + NB_WINDOW_COLS)
// Padding before the buffer: a whole plane row, for the draw window's left spill
// at line 0 and that spill's twin.
#define NB_FRONT_PAD NB_STRIDE

#if NB_WINDOW_COLS >= NB_COLS
#error the column period must leave a spare (undisplayed) residue
#endif
#if NB_DRAW_WORDS > NB_COLS
#error the bob draw window must fit one period, or erasing from the twin breaks
#endif

/** v mod m for 0 <= v < 128*m, by shift-subtract (no __divs). For NB_COLS that
 *  covers any column up to NB_MAX_COLS. */
static inline int16_t nb_mod(int16_t v, int16_t m) {
  for (short s = 6; s >= 0; s--) {
    int16_t t = (int16_t)(m << s);
    if (v >= t) v -= t;
  }
  return v;
}

/** Column residue of world tile column @p wc (>= -1). */
static inline int16_t nb_res(int16_t wc) { return nb_mod((int16_t)(wc + 1), NB_COLS); }

/** Where the display window sits in the buffer for a camera position. Buffer
 *  lines are world lines, so only the columns need mapping. */
struct NearView {
  int16_t word;     // buffer word of fetch word 0 (the pre-fetch word)
  int16_t origin_x; // world x of fetch word 0's left edge
};

/** The coarse camera word: the world column whose word the fetch starts one
 *  after (the pre-fetch word is column c - 1). */
static inline int16_t nb_cam_word(int16_t cam_x) {
  return (int16_t)(scroll_coarse(cam_x) >> 1);
}

static inline void nb_view(struct NearView *v, int16_t cam_x) {
  int16_t c = nb_cam_word(cam_x);
  v->word = nb_mod(c, NB_COLS);
  v->origin_x = (int16_t)((c - 1) << 4);
}

/** Buffer pixel x of world x @p wx (valid near the window). */
static inline int16_t nb_buf_x(const struct NearView *v, int16_t wx) {
  return (int16_t)((v->word << 4) + (wx - v->origin_x));
}

/** Buffer word of the bob draw window's first word (may be negative: it spills
 *  into the tail of the plane row above, see the header comment). */
static inline int16_t nb_draw_word(const struct NearView *v) {
  return (int16_t)(v->word - NB_DRAW_LEFT);
}

/** Pixel x within the bob draw window of world x @p wx. */
static inline int16_t nb_draw_x(const struct NearView *v, int16_t wx) {
  return (int16_t)(wx - v->origin_x + (NB_DRAW_LEFT << 4));
}

/** Byte offset from buffer word @p word of a plane row to its twin in the other
 *  copy: forward for copy A (0 <= word < NB_COLS), back for copy B — including
 *  the draw window's negative spill words, which are physically copy B's end in
 *  the plane row above. */
static inline int16_t nb_twin_delta(int16_t word) {
  return word >= 0 && word < NB_COLS ? NB_COLS * 2 : -NB_COLS * 2;
}

/** One past the last buffer word on @p word's side of a copy boundary (word 0
 *  or word NB_COLS): every word before it shares @p word's nb_twin_delta. */
static inline int16_t nb_copy_end(int16_t word) {
  return word < 0 ? 0 : word < NB_COLS ? NB_COLS : NB_WORDS;
}

/** Inclusive span of world columns. Empty when c1 < c0. */
struct NearSpan {
  int16_t c0, c1;
};

/** True when span @p s includes column @p c. */
static inline bool nb_span_has(const struct NearSpan *s, int16_t c) {
  return c >= s->c0 && c <= s->c1;
}

/** The columns the display fetches for a camera position. */
static inline void nb_window(struct NearSpan *w, int16_t cam_x) {
  int16_t c = nb_cam_word(cam_x);
  w->c0 = (int16_t)(c - 1);
  w->c1 = (int16_t)(c - 2 + NB_WINDOW_COLS);
}

/** Fill-planner state. */
struct NearBuf {
  struct NearSpan res; // resident columns (all rows)
  int16_t col_max;     // rightmost column held (see nb_reset)
  int16_t lh;          // level height in tiles
  bool job;            // a column is being streamed
  int16_t job_col;     // world column being added
  int16_t job_next;    // next row to fill
  int8_t dir;          // last non-zero horizontal camera direction
  int16_t last_x;
};

/** Empties the buffer for a level of @p lw x @p lh tiles (lh <= NB_MAX_ROWS). */
void nb_reset(struct NearBuf *nb, int16_t lw, int16_t lh);

/**
 * Render-time step: makes every column the display fetches for this camera
 * resident. Finishes a stream job the window now needs, replaces one the camera
 * has turned back over, and fills anything still missing synchronously (a
 * column at a time, or a full rebuild after a jump). Call it before the bob
 * draw. It needn't follow the bob erase, nor run inside the atomic render: every
 * fill writes both column copies, so the erase still restores the right tiles
 * (see scene_render).
 */
void nb_prepare(struct NearBuf *nb, int16_t cam_x);

/**
 * True when this camera needs a full rebuild (the buffer is empty, or the
 * camera jumped — a respawn, a new game), so the caller can do it before the
 * atomic render, with the display blanked (see scene_render).
 */
bool nb_needs_rebuild(const struct NearBuf *nb, int16_t cam_x);

/** Records the camera's last non-zero horizontal direction (the look-ahead
 *  side for nb_prefetch and full rebuilds). nb_prefetch calls it; call it too
 *  on a frame that skips nb_prefetch, so a reversal isn't missed. */
static inline void nb_track(struct NearBuf *nb, int16_t cam_x) {
  if (cam_x != nb->last_x) nb->dir = cam_x > nb->last_x ? 1 : -1;
  nb->last_x = cam_x;
}

/**
 * Off-render step, run while the beam scans the frame on screen: streams the
 * columns the camera needs or is heading toward, one after another — each
 * started only once the slot it reuses is visible neither in the frame on
 * screen now (@p shown_x) nor the next one (@p cam_x) — until the platform runs
 * out of time (nb_hw_column) or there is nothing left to do. Tiles whose slot
 * already holds them cost no blit.
 */
void nb_prefetch(struct NearBuf *nb, int16_t cam_x, int16_t shown_x);

/** True when the buffer holds world tile (@p wc, @p wr): its column is
 *  resident, or it's in the column being streamed and already written. */
static inline bool nb_holds(const struct NearBuf *nb, int16_t wc, int16_t wr) {
  if (nb_span_has(&nb->res, wc)) return true;
  return nb->job && wc == nb->job_col && wr < nb->job_next;
}

// Platform hook. Implemented by scene.c on the Amiga.

/**
 * Draws rows @p from .. @p to of world column @p col (empty outside the level)
 * into both buffer copies at column residue @p res. A tile whose slot already
 * holds it is skipped (most of a level is sky). While streaming (nb_prefetch)
 * the platform may stop before a blit when it runs out of time; called from
 * nb_prepare it must finish.
 *
 * @return The first row not processed (@p to + 1 when the column is done).
 */
int16_t nb_hw_column(int16_t col, int16_t from, int16_t to, int16_t res);

#endif
