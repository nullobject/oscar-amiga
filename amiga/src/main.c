/* Psycho-Nics Oscar -- Amiga OCS display prototype.
 *
 * Replays a recording of real arcade gameplay (camera position and sprite list
 * for every frame of stage 1, captured from the original code running in the
 * emulator) over the scrolling 256x240 playfield (16 or 32 colours), and times it.
 * There is no game logic here: this measures what the display costs.
 *
 * Left mouse button quits. On exit it writes result.txt (frame timing).
 *   -DBENCH     play the recording once, then exit
 *   -DFREEZE=n  stop on recorded frame n (compare with build/ref_frame_n.png) */
#include <clib/exec_protos.h>
#include <clib/graphics_protos.h>
#include <clib/intuition_protos.h>
#include <graphics/gfxbase.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>
#include <stdio.h>

#include "blit.h"
#include "common.h"
#include "copper.h"
#include "replay.h"
#include "scene.h"
#include "stage.h"

extern struct Custom custom;
extern struct GfxBase *GfxBase;
extern const uint16_t stage_pal[32];
extern const uint16_t replay_data[];

#define SYNC_LINE (DIW_TOP + SCREEN_HEIGHT) // first line below the display
#define FRAME_LINES 313
// -DBLITHOG: give the blitter priority over the CPU ("blitter nasty").
#if defined(BLITHOG)
#define BLITHOG_BIT DMAF_BLITHOG
#else
#define BLITHOG_BIT 0
#endif
#define MOVE(reg, val) (reg), (val)

static __chip uint16_t coplist_data[COP_WORDS] = {
    MOVE(0x08e, DIWSTRT_VALUE), MOVE(0x090, DIWSTOP_VALUE),
    MOVE(0x092, DDFSTRT_VALUE), MOVE(0x094, DDFSTOP_VALUE),
    MOVE(0x100, BPLCON0_VALUE), MOVE(0x102, 0), MOVE(0x104, 0),
    MOVE(0x108, 0), MOVE(0x10a, 0),
    MOVE(0x0e0, 0), MOVE(0x0e2, 0), MOVE(0x0e4, 0), MOVE(0x0e6, 0),
    MOVE(0x0e8, 0), MOVE(0x0ea, 0), MOVE(0x0ec, 0), MOVE(0x0ee, 0),
    MOVE(0x0f0, 0), MOVE(0x0f2, 0),
};
uint16_t *coplist = coplist_data;

void wait_line(uint16_t pos) {
  while (BEAM_LINE() != pos) continue;
}

/* A clock in raster lines, advanced by sampling the beam. Call it at least once
 * per frame-time or it loses a frame. */
static uint32_t clock_lines;
static uint16_t clock_last;
static uint32_t clock_tick(void) {
  uint16_t line = BEAM_LINE();
  int16_t d = (int16_t)(line - clock_last);
  if (d < 0) d = (int16_t)(d + FRAME_LINES);
  clock_last = line;
  clock_lines += (uint16_t)d;
  return clock_lines;
}

static void copper_init(void) {
  uint16_t *c = coplist + COP_COLOR - 1;
  for (short i = 0; i < 32; i++) {
    *c++ = (uint16_t)(0x180 + i * 2);
    *c++ = stage_pal[i];
  }
  *c++ = 0xffff;
  *c++ = 0xfffe;
  coplist[COP_BPL1MOD] = NB_BPP * 76 - FETCH_BYTES; // interleaved line minus the fetch
  coplist[COP_BPL2MOD] = NB_BPP * 76 - FETCH_BYTES;
}

// Timing results. Bob render time is bucketed in 16-line steps.
#define BUCKETS 24
static uint32_t frames_done, bob_lines_sum, bobs_sum, video_frames;
static uint16_t bob_lines_max, bob_lines_max_frame, bob_hist[BUCKETS];
static uint32_t took[4]; // iterations that took 1, 2, 3, 4+ video frames

int main(void) {
  struct View *old_view = GfxBase->ActiView;
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;

  if (!scene_init()) {
    puts("Not enough chip RAM.");
    return 1;
  }
  bobs_init();
  LoadView(NULL);
  WaitTOF();
  WaitTOF();
  OwnBlitter();
  WaitBlit();
  uint16_t old_dma = custom.dmaconr;

  copper_init();
  const uint16_t *rp = replay_data;
  camera_x = (int16_t)rp[0];
  camera_y = (int16_t)rp[1];
  scene_render();
  scene_update_scroll();
  custom.dmacon = DMAF_SPRITE;
  custom.cop1lc = (uint32_t)coplist;
  custom.dmacon = DMAF_SETCLR | DMAF_MASTER | DMAF_RASTER | DMAF_COPPER | DMAF_BLITTER | BLITHOG_BIT;

  uint16_t frame = 0;
  wait_line(SYNC_LINE);
  clock_last = SYNC_LINE;
  uint32_t iter_start = clock_tick();

  while (*ciaa_pra & 0x40) {
    // One recorded frame: camera, then the sprite list in the arcade's draw order.
    const uint16_t *f = rp;
    camera_x = (int16_t)f[0];
    camera_y = (int16_t)f[1];
    uint16_t count = f[2];
    f += 3;

    scene_render();        // any tile column the stream didn't get to
    scene_update_scroll(); // lands when the copper restarts at the frame top

    uint32_t t0 = clock_tick();
    bobs_erase();
    bobs_begin();
    for (uint16_t i = count; i > 0; i--, f += 3) {
      bob_draw(f[2], (int16_t)f[0], (int16_t)f[1]);
      clock_tick();
    }
    blit_wait();
    uint16_t bl = (uint16_t)(clock_tick() - t0);

    scene_prefetch(camera_x, SYNC_LINE);
    clock_tick();
    wait_line(SYNC_LINE);
    uint32_t now = clock_tick();

    // Book-keeping (after the sync, so it is charged to the next frame's slack).
    uint16_t iter = (uint16_t)(now - iter_start);
    iter_start = now;
    uint16_t n = 0;
    while (iter > FRAME_LINES + FRAME_LINES / 2 && n < 3) iter -= FRAME_LINES, n++;
    took[n]++;
    video_frames += n + 1;
    frames_done++;
    bob_lines_sum += bl;
    bobs_sum += count;
    if (bl > bob_lines_max) bob_lines_max = bl, bob_lines_max_frame = frame;
    bob_hist[(bl >> 4) < BUCKETS ? (bl >> 4) : BUCKETS - 1]++;

#if defined(FREEZE)
    // Hold the finished frame untouched (no erase/redraw racing the beam), so a
    // screenshot shows exactly what was drawn.
    if (frame == FREEZE) {
      while (*ciaa_pra & 0x40) continue;
      break;
    }
#endif
    frame++;
    rp = f;
    if (frame == REPLAY_FRAMES) {
#if defined(BENCH)
      break;
#else
      frame = 0;
      rp = replay_data;
#endif
    }
  }

  custom.dmacon = DMAF_RASTER | DMAF_COPPER | DMAF_BLITTER | DMAF_BLITHOG;
  custom.dmacon = DMAF_SETCLR | old_dma;
  WaitBlit();
  DisownBlitter();
  LoadView(old_view);
  WaitTOF();
  WaitTOF();
  custom.cop1lc = (uint32_t)GfxBase->copinit;
  RethinkDisplay();
  scene_cleanup();

  FILE *out = fopen("result.txt", "w");
  if (out) {
    fprintf(out, "frames %lu video_frames %lu\n", frames_done, video_frames);
    fprintf(out, "took1 %lu took2 %lu took3 %lu took4 %lu\n", took[0], took[1], took[2], took[3]);
    fprintf(out, "bobs_sum %lu bob_lines_sum %lu bob_lines_max %u at_frame %u\n", bobs_sum, bob_lines_sum,
            (unsigned)bob_lines_max, (unsigned)bob_lines_max_frame);
    fprintf(out, "hist16");
    for (short i = 0; i < BUCKETS; i++) fprintf(out, " %u", (unsigned)bob_hist[i]);
    fprintf(out, "\n");
    fclose(out);
  }
  return 0;
}
