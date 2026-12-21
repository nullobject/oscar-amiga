/* Psycho-Nics Oscar -- Amiga OCS display prototype.
 *
 * Replays a recording of real arcade gameplay (camera position and sprite list
 * for every frame of stage 1, captured from the original code running in the
 * emulator) on a double-buffered, scrolling 256x240 playfield (16 or 32
 * colours), drawn at 25 fps: each picture is shown for two video frames and
 * stands for two recorded frames, the way a port would run the game logic twice
 * per picture. There is no game logic here; -DLOGIC=n burns n raster lines twice
 * per picture in its place.
 *
 * Left mouse button quits. On exit it writes result.txt (frame timing).
 *   -DBENCH     play the recording once, then exit
 *   -DFREEZE=n  stop on recorded frame n, odd (compare with build/refs/) */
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

static uint32_t clock_lines;
static uint16_t clock_last;
uint32_t clock_tick(void) {
  uint16_t line = BEAM_LINE();
  int16_t d = (int16_t)(line - clock_last);
  if (d < 0) d = (int16_t)(d + FRAME_LINES);
  clock_last = line;
  clock_lines += (uint16_t)d;
  return clock_lines;
}

#if !defined(LOGIC)
#define LOGIC 0
#endif
/* Stands in for one tick of game logic. */
static void logic_tick(void) {
#if LOGIC > 0
  uint32_t until = clock_tick() + LOGIC;
  while (clock_tick() < until) continue;
#endif
}

static void copper_init(void) {
  uint16_t *c = coplist + COP_COLOR - 1;
  for (short i = 0; i < 32; i++) {
    *c++ = (uint16_t)(0x180 + i * 2);
    *c++ = stage_pal[i];
  }
  *c++ = 0xffff;
  *c++ = 0xfffe;
  coplist[COP_BPL1MOD] = SCENE_LINE_BYTES - FETCH_BYTES; // interleaved line minus the fetch
  coplist[COP_BPL2MOD] = SCENE_LINE_BYTES - FETCH_BYTES;
}

// Timing results. Work per picture (erase, tile columns, bobs) in 32-line buckets.
#define BUCKETS 24
#define PICTURE_FRAMES 2 // video frames each picture is meant to stay up
static uint32_t pictures, work_sum, bobs_sum, video_frames;
static uint16_t work_max, work_max_frame, work_hist[BUCKETS];
static uint32_t took[4]; // pictures that stayed up 2, 3, 4, 5+ video frames

int main(void) {
  struct View *old_view = GfxBase->ActiView;
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;

  uint32_t chip_before = AvailMem(MEMF_CHIP);
  if (!scene_init()) {
    scene_cleanup();
    puts("Not enough chip RAM.");
    return 1;
  }
  uint32_t chip_left = AvailMem(MEMF_CHIP);
  LoadView(NULL);
  WaitTOF();
  WaitTOF();
  OwnBlitter();
  WaitBlit();
  uint16_t old_dma = custom.dmaconr;

  copper_init();
  custom.dmacon = DMAF_SETCLR | DMAF_MASTER | DMAF_BLITTER;
  const uint16_t *rp = replay_data;
  clock_last = BEAM_LINE();
  // Fill both buffers for the opening camera, then show the first.
  for (short i = 0; i < 2; i++) {
    scene_begin((int16_t)rp[0], (int16_t)rp[1]);
    blit_wait();
    scene_flip();
  }
  custom.dmacon = DMAF_SPRITE;
  custom.cop1lc = (uint32_t)coplist;
  custom.dmacon = DMAF_SETCLR | DMAF_MASTER | DMAF_RASTER | DMAF_COPPER | DMAF_BLITTER | BLITHOG_BIT;

  // frame: the recorded frame the picture being drawn shows. Two recorded
  // frames go by per picture, so it is the second of each pair.
  uint16_t frame = 1;
  rp += 3 + rp[2] * 3;
  wait_line(SYNC_LINE);
  clock_last = SYNC_LINE;
  uint32_t flipped = clock_tick();

  while (*ciaa_pra & 0x40) {
    const uint16_t *f = rp;
    uint16_t count = f[2];

    logic_tick();
    uint32_t t0 = clock_tick();
    scene_begin((int16_t)f[0], (int16_t)f[1]);
    f += 3;
    for (uint16_t i = count; i > 0; i--, f += 3) { // the arcade's draw order
      bob_draw(f[2], (int16_t)f[0], (int16_t)f[1]);
      clock_tick();
    }
    blit_wait();
    uint16_t work = (uint16_t)(clock_tick() - t0);
    logic_tick();

    // Flip below the display, once the picture on screen has had its two frames.
    uint32_t now;
    do {
      wait_line(SYNC_LINE);
      now = clock_tick();
    } while (now - flipped < PICTURE_FRAMES * FRAME_LINES - FRAME_LINES / 2);
    scene_flip();

    uint16_t n = 0;
    for (uint32_t d = now - flipped; d > PICTURE_FRAMES * FRAME_LINES + FRAME_LINES / 2 && n < 3; d -= FRAME_LINES) n++;
    flipped = now;
    took[n]++;
    video_frames += PICTURE_FRAMES + n;
    pictures++;
    work_sum += work;
    bobs_sum += count;
    if (work > work_max) work_max = work, work_max_frame = frame;
    work_hist[(work >> 5) < BUCKETS ? (work >> 5) : BUCKETS - 1]++;

#if defined(FREEZE)
    if (frame == FREEZE) { // hold the finished picture for a screenshot
      while (*ciaa_pra & 0x40) continue;
      break;
    }
#endif
    // Skip a recorded frame: the next picture shows the one after it.
    frame += 2;
    if (frame >= REPLAY_FRAMES) {
#if defined(BENCH)
      break;
#else
      frame = 1;
      rp = replay_data;
      rp += 3 + rp[2] * 3;
      continue;
#endif
    }
    rp = f;
    rp += 3 + rp[2] * 3;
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
    fprintf(out, "pictures %lu video_frames %lu logic %d\n", pictures, video_frames, LOGIC);
    fprintf(out, "took2 %lu took3 %lu took4 %lu took5 %lu\n", took[0], took[1], took[2], took[3]);
    fprintf(out, "bobs_sum %lu work_sum %lu work_max %u at_frame %u dropped %u\n", bobs_sum, work_sum,
            (unsigned)work_max, (unsigned)work_max_frame, (unsigned)scene_dropped);
    fprintf(out, "chip_free_before %lu chip_free_running %lu display_chip %lu\n", chip_before, chip_left,
            scene_chip_bytes());
    fprintf(out, "hist32");
    for (short i = 0; i < BUCKETS; i++) fprintf(out, " %u", (unsigned)work_hist[i]);
    fprintf(out, "\n");
    fclose(out);
  }
  return 0;
}
