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

#include "nearbuf.h"

// The fill planner for the near strip buffer (see nearbuf.h). Pure logic: all
// blitting goes through the nb_hw_column hook, so the host tests drive it
// against a model buffer and check that every tile the display fetches is
// correct.
//
// Invariant: a column inside nb->res is correct in both buffer copies, all rows
// (bobs aside). A job only ever writes the column slot it reuses, which it first
// drops from nb->res; the stream (nb_prefetch) only starts a job when that slot
// is off screen in the frame being shown and the next one, so its writes are
// never seen, and nb_prepare only drops slots off screen in the frame it
// prepares. One job at a time.

void nb_reset(struct NearBuf *nb, int16_t lw, int16_t lh) {
  nb->res.c0 = 0;
  nb->res.c1 = -1;
  // Column bounds: -1 (the pre-fetch word left of column 0 at camera 0, see
  // COL_MIN) through lw (the fetch word past the last column at the far right) —
  // or, for a level narrower than the screen, the window's last column at camera
  // 0. Anything outside the level is drawn empty.
  nb->col_max = lw > NB_WINDOW_COLS - 2 ? lw : (int16_t)(NB_WINDOW_COLS - 2);
  nb->lh = lh;
  nb->job = false;
  nb->dir = 0;
  nb->last_x = 0;
}

static inline bool span_empty(const struct NearSpan *r) { return r->c1 < r->c0; }

static inline bool span_contains(const struct NearSpan *outer, const struct NearSpan *inner) {
  return inner->c0 >= outer->c0 && inner->c1 <= outer->c1;
}

// The leftmost column held: the pre-fetch word left of column 0 at camera 0
// (the right bound is nb->col_max, set by nb_reset).
#define COL_MIN (-1)

/* Starts streaming column @p x, first dropping the column on the opposite side
 * if the period is full (the caller has checked that one is off screen). */
static void job_start(struct NearBuf *nb, int16_t x) {
  struct NearSpan *r = &nb->res;
  if (r->c1 - r->c0 + 1 >= NB_COLS) {
    if (x > r->c1) r->c0++;
    else r->c1--;
  }
  nb->job = true;
  nb->job_col = x;
  nb->job_next = 0;
}

/* Streams the current column's remaining rows (nb_hw_column) and joins it to
 * the resident span when the last one is in. Returns false if the platform ran
 * out of time first. */
static bool job_run(struct NearBuf *nb) {
  int16_t x = nb->job_col;
  nb->job_next = nb_hw_column(x, nb->job_next, (int16_t)(nb->lh - 1), nb_res(x));
  if (nb->job_next < nb->lh) return false;
  if (x == nb->res.c1 + 1) nb->res.c1 = x;
  else nb->res.c0 = x;
  nb->job = false;
  return true;
}

/* Is the column that column @p x's slot last held (x - NB_COLS or x + NB_COLS)
 * in the window? Then writing x there would show — or the window has come back
 * for the old occupant, and a job adding x is stale. */
static bool slot_shown(int16_t x, const struct NearSpan *w) {
  return nb_span_has(w, (int16_t)(x - NB_COLS)) || nb_span_has(w, (int16_t)(x + NB_COLS));
}

/* Starts a job adding column @p x if it is @p wanted and @p in_level — unless
 * the period is @p full (so x reuses a resident slot) and that slot's occupant
 * shows in @p s (the frame on screen: writing it would show) or @p w (the next
 * frame: the render would only have to put it back). */
static bool try_add(struct NearBuf *nb, int16_t x, bool wanted, bool in_level, bool full,
                    const struct NearSpan *w, const struct NearSpan *s) {
  if (!wanted || !in_level) return false;
  if (full && (slot_shown(x, w) || (s && slot_shown(x, s)))) return false;
  job_start(nb, x);
  return true;
}

/* Picks the next column to add: one the window @p w needs if any, else one
 * ahead of the camera's direction. Its slot's current occupant — dropped if the
 * period is full — must not show in @p w or (if non-NULL) in @p s. Starts the
 * job and returns true, or returns false if nothing qualifies. */
static bool plan(struct NearBuf *nb, const struct NearSpan *w, const struct NearSpan *s) {
  const struct NearSpan *r = &nb->res;
  bool need = w->c0 < r->c0 || w->c1 > r->c1;
  bool full = r->c1 - r->c0 + 1 >= NB_COLS;
  return try_add(nb, (int16_t)(r->c1 + 1), need ? w->c1 > r->c1 : nb->dir > 0,
                 r->c1 < nb->col_max, full, w, s) ||
         try_add(nb, (int16_t)(r->c0 - 1), need ? w->c0 < r->c0 : nb->dir < 0,
                 r->c0 > COL_MIN, full, w, s);
}

/* Refills the whole buffer around window @p w, biased toward the camera's last
 * direction so the spare columns sit where it's heading. */
static void full_rebuild(struct NearBuf *nb, const struct NearSpan *w) {
  nb->job = false;
  int16_t c0 = (int16_t)(w->c0 - (nb->dir < 0 ? NB_COLS - NB_WINDOW_COLS : 0));
  if (c0 < COL_MIN) c0 = COL_MIN;
  int16_t c1 = (int16_t)(c0 + NB_COLS - 1);
  if (c1 > nb->col_max) {
    c1 = nb->col_max;
    c0 = (int16_t)(c1 - NB_COLS + 1);
    if (c0 < COL_MIN) c0 = COL_MIN;
  }
  for (int16_t c = c0; c <= c1; c++) nb_hw_column(c, 0, (int16_t)(nb->lh - 1), nb_res(c));
  nb->res.c0 = c0;
  nb->res.c1 = c1;
}

/* Is window @p w beyond what one-column steps can bring in (a respawn, a new
 * game, or an empty buffer)? Then only a full rebuild will do. */
static bool out_of_reach(const struct NearSpan *r, const struct NearSpan *w) {
  return span_empty(r) || w->c0 < r->c0 - 1 || w->c1 > r->c1 + 1;
}

bool nb_needs_rebuild(const struct NearBuf *nb, int16_t cam_x) {
  struct NearSpan w;
  nb_window(&w, cam_x);
  return !span_contains(&nb->res, &w) && out_of_reach(&nb->res, &w);
}

void nb_prepare(struct NearBuf *nb, int16_t cam_x) {
  struct NearSpan w;
  nb_window(&w, cam_x);

  // Fill whatever the window lacks — finishing the stream job if it's the one
  // needed — one synchronous column at a time. (A stream job the camera turned
  // back from is caught here too: the column it evicted is in the window again
  // and not resident, so the job is replaced by one restoring it.) A step only
  // extends the span by one, so anything further (a respawn, the first frame of
  // a game) is a full rebuild; the step cap is a backstop.
  for (short steps = 0; !span_contains(&nb->res, &w); steps++) {
    struct NearSpan *r = &nb->res;
    if (steps >= 4 || out_of_reach(r, &w)) {
      full_rebuild(nb, &w);
      break;
    }
    // Otherwise replace the stream job: it would miss the needed column.
    if (!(nb->job && nb_span_has(&w, nb->job_col))) {
      nb->job = false;
      if (!plan(nb, &w, 0)) {
        full_rebuild(nb, &w);
        break;
      }
    }
    job_run(nb);
  }
}

void nb_prefetch(struct NearBuf *nb, int16_t cam_x, int16_t shown_x) {
  nb_track(nb, cam_x);
  if (span_empty(&nb->res)) return;

  struct NearSpan w, s;
  nb_window(&w, cam_x);
  nb_window(&s, shown_x);
  // A job started last frame had its slot off screen in the camera now shown
  // (s), so it can carry on writing; but if the camera has turned back toward
  // the slot's old occupant the job is stale — stop wasting time on it.
  if (nb->job && slot_shown(nb->job_col, &w)) nb->job = false;
  while ((nb->job || plan(nb, &w, &s)) && job_run(nb)) {
  }
}
