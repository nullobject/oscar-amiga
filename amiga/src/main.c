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
 *   -DFREEZE=n  stop on recorded frame n, odd (compare with build/refs/)
 *   -DLOOP_FIRST=n -DLOOP_END=m  play only recorded frames n (odd) up to m
 *   -DOSINT     leave the system's interrupts running */
#include <clib/exec_protos.h>
#include <clib/graphics_protos.h>
#include <clib/intuition_protos.h>
#include <graphics/gfxbase.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>
#include <hardware/intbits.h>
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
  // The line is in two registers, read one after the other, and a read as the
  // frame wraps can pair the old ninth bit with the new low byte (line 256 for
  // line 0): take a line that two reads in a row agree on.
  uint16_t line = BEAM_LINE();
  for (;;) {
    uint16_t again = BEAM_LINE();
    if (again == line) break;
    line = again;
  }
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

// -DLOOP_FIRST=n -DLOOP_END=m: play only recorded frames n (odd) up to m.
#if !defined(LOOP_FIRST)
#define LOOP_FIRST 1
#endif
#if !defined(LOOP_END)
#define LOOP_END REPLAY_FRAMES
#endif
static const uint16_t *replay_at(uint16_t n) {
  const uint16_t *p = replay_data;
  for (; n > 0; n--) p += 3 + p[2] * 3;
  return p;
}

// Timing results. Work per picture (erase, tile columns, bobs) in 32-line buckets.
#define BUCKETS 24
#define PICTURE_FRAMES 2 // video frames each picture is meant to stay up
static uint32_t pictures, work_sum, bobs_sum, video_frames;
#define BUDGET (PICTURE_FRAMES * FRAME_LINES) // raster lines a picture has, logic included
static uint16_t work_max, work_max_frame, work_over, work_hist[BUCKETS];
static uint32_t took[4]; // pictures that stayed up 2, 3, 4, 5+ video frames
#if defined(BENCH)
static uint16_t work_log[REPLAY_FRAMES / 2 + 1][SCENE_PHASES + 3]; // every picture's timing, for work.txt
#endif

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
  const uint16_t *rp = replay_at(LOOP_FIRST - 1);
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
  uint16_t frame = LOOP_FIRST;
  rp += 3 + rp[2] * 3;
#if !defined(OSINT)
  // The system's interrupt handlers (its vertical blank chain above all) take
  // about nine raster lines of every frame from the drawing, and nothing here
  // needs them: the button is polled and the display is our own copper list.
  custom.intena = INTF_INTEN;
#endif
  wait_line(SYNC_LINE);
  clock_last = SYNC_LINE;
  uint32_t flipped = clock_tick();

  while (*ciaa_pra & 0x40) {
    const uint16_t *f = rp;
    uint16_t count = f[2];

    logic_tick();
    uint32_t t0 = clock_tick();
#if defined(BENCH)
    uint32_t front_before = scene_front_blits;
#endif
    scene_begin((int16_t)f[0], (int16_t)f[1]);
    f += 3;
    scene_bobs(f, count); // the arcade's draw order
    f += count * 3;
    scene_end();
    blit_wait();
    uint16_t work = (uint16_t)(clock_tick() - t0);
    logic_tick();

    // Flip below the display, once the picture on screen has had its two frames.
    uint32_t now;
    for (;;) {
      wait_line(SYNC_LINE);
      now = clock_tick();
      if (now - flipped >= PICTURE_FRAMES * FRAME_LINES - FRAME_LINES / 2) break;
      wait_line(SYNC_LINE + 1); // a frame too early: leave this line, and come back to it
      clock_tick();
    }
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
    if (work > BUDGET) work_over++;
    work_hist[(work >> 5) < BUCKETS ? (work >> 5) : BUCKETS - 1]++;
#if defined(BENCH)
    {
      uint16_t *w = work_log[frame >> 1];
      w[0] = work;
      for (short i = 0; i < SCENE_PHASES; i++) w[1 + i] = scene_phase[i];
      w[SCENE_PHASES + 1] = count;
      w[SCENE_PHASES + 2] = (uint16_t)(scene_front_blits - front_before);
    }
#endif

#if defined(FREEZE)
    if (frame == FREEZE) { // hold the finished picture for a screenshot
      while (*ciaa_pra & 0x40) continue;
      break;
    }
#endif
    // Skip a recorded frame: the next picture shows the one after it.
    frame += 2;
    if (frame >= LOOP_END) {
#if defined(BENCH)
      break;
#else
      frame = LOOP_FIRST;
      rp = replay_at(LOOP_FIRST);
      continue;
#endif
    }
    rp = f;
    rp += 3 + rp[2] * 3;
  }

  custom.dmacon = DMAF_RASTER | DMAF_COPPER | DMAF_BLITTER | DMAF_BLITHOG;
#if !defined(OSINT)
  custom.intena = INTF_SETCLR | INTF_INTEN;
#endif
  custom.dmacon = DMAF_SETCLR | old_dma;
  WaitBlit();
  DisownBlitter();
  LoadView(old_view);
  WaitTOF();
  WaitTOF();
  custom.cop1lc = (uint32_t)GfxBase->copinit;
  RethinkDisplay();
  scene_cleanup();

#if defined(BENCH)
  FILE *out = fopen("work.txt", "w"); // before result.txt, which bench.sh waits for
  if (out) {
    fprintf(out, "# frame lines: columns erase bobs front; bobs front_cells\n");
    for (uint16_t i = 0; i < pictures; i++) {
      const uint16_t *w = work_log[i];
      fprintf(out, "%u %u: %u %u %u %u; %u %u\n", (unsigned)(i * 2 + 1), (unsigned)w[0], (unsigned)w[1], (unsigned)w[2],
              (unsigned)w[3], (unsigned)w[4], (unsigned)w[5], (unsigned)w[6]);
    }
    fclose(out);
  }
#else
  FILE *out;
#endif
  out = fopen("result.txt", "w");
  if (out) {
    fprintf(out, "pictures %lu video_frames %lu logic %d\n", pictures, video_frames, LOGIC);
    fprintf(out, "took2 %lu took3 %lu took4 %lu took5 %lu\n", took[0], took[1], took[2], took[3]);
    fprintf(out, "bobs_sum %lu work_sum %lu work_max %u at_frame %u over_%u %u dropped %u\n", bobs_sum, work_sum,
            (unsigned)work_max, (unsigned)work_max_frame, BUDGET, (unsigned)work_over, (unsigned)scene_dropped);
    fprintf(out, "chip_free_before %lu chip_free_running %lu display_chip %lu\n", chip_before, chip_left,
            scene_chip_bytes());
    fprintf(out, "front_blits %lu\n", scene_front_blits);
    fprintf(out, "hist32");
    for (short i = 0; i < BUCKETS; i++) fprintf(out, " %u", (unsigned)work_hist[i]);
    fprintf(out, "\n");
    fclose(out);
  }
  return 0;
}
