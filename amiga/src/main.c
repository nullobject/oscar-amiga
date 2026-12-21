/* Psycho-Nics Oscar -- Amiga OCS display prototype.
 *
 * Replays recordings of the arcade game (camera position and sprite list for
 * every frame, captured from the original code running in the emulator) on a
 * double-buffered 256x240 playfield (16 or 32 colours) that scrolls both ways,
 * drawn at 25 fps: each picture is shown for two video frames and stands for
 * two recorded frames, the way a port would run the game logic twice per
 * picture. There is no game logic here; -DLOGIC=n burns n raster lines twice
 * per picture in its place. The arcade's HUD (its text layer and text colours,
 * recorded with the gameplay) is replayed into the HUD strip.
 *
 * The recordings are played one after the other, each from its stage's pack
 * file (PACKS, below): stage 1 played by the autopilot, which scrolls across,
 * then the attract mode's demo of stage 7, which scrolls up as well. Recorded
 * frames are numbered through the whole replay.
 *
 * Left mouse button quits. On exit it writes result.txt (frame timing).
 *   -DBENCH     play the replay once, then exit
 *   -DFREEZE=n  stop on recorded frame n, odd (compare with build/refs/)
 *   -DLOOP_FIRST=n -DLOOP_END=m  play only recorded frames n (odd) up to m
 *   -DHUD_BOTTOM  the HUD strip below the playfield, not above it
 *   -DNOHUD     no HUD strip: the 240-line playfield alone
 *   -DOSINT     leave the system's interrupts running */
#include <clib/exec_protos.h>
#include <clib/graphics_protos.h>
#include <clib/intuition_protos.h>
#include <exec/memory.h>
#include <graphics/gfxbase.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>
#include <hardware/intbits.h>
#include <stdio.h>

#include "blit.h"
#include "common.h"
#include "copper.h"
#include "hud.h"
#include "scene.h"
#include "stage.h"

extern struct Custom custom;
extern struct GfxBase *GfxBase;

// The replay: one recording per pack file, in this order.
#define PACKS "stage1.pak", "stage7.pak"

#define SYNC_LINE FLIP_LINE
#define FRAME_LINES 313
// -DBLITHOG: give the blitter priority over the CPU ("blitter nasty").
#if defined(BLITHOG)
#define BLITHOG_BIT DMAF_BLITHOG
#else
#define BLITHOG_BIT 0
#endif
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

// The replay's parts. A recorded frame's number counts through all of them.
static const char *const pack_names[] = {PACKS};
#define SEGMENTS ((short)(sizeof pack_names / sizeof pack_names[0]))
static struct Segment {
  uint16_t first, frames; // its recorded frames: the first one's number, and how many
  // Timing, as for the whole replay below.
  uint32_t pictures, work_sum;
  uint16_t work_max, work_max_frame, work_over, late;
} segments[SEGMENTS];
static uint16_t replay_frames; // in all
static struct Stage stage;     // the one that is loaded
static short loaded = -1;      // its segment, or -1
static struct Segment *seg;    // the same
static uint16_t seg_end;       // the first recorded frame after it

// -DLOOP_FIRST=n -DLOOP_END=m: play only recorded frames n (odd) up to m.
#if !defined(LOOP_FIRST)
#define LOOP_FIRST 1
#endif
#if !defined(LOOP_END)
#define LOOP_END replay_frames
#endif

static short segment_of(uint16_t frame) {
  short i = 0;
  while (i < SEGMENTS - 1 && frame >= segments[i].first + segments[i].frames) i++;
  return i;
}

/* The record of frame @p n of the loaded stage's recording. */
static const uint16_t *replay_at(uint16_t n) {
  const uint16_t *p = stage.replay;
  for (; n > 0; n--) p += 3 + p[2] * 3;
  return p;
}

#if !defined(NOHUD)
// The HUD's recording: what the arcade's text layer and text colours did in
// each recorded frame, as changes from the frame before.
static const uint16_t *hud_at;
static uint16_t hud_frames; // frames of the stage's recording applied so far
/* Applies the recording up to and including frame @p frame of the stage's recording. */
static void hud_replay_to(uint16_t frame) {
  for (; hud_frames <= frame; hud_frames++) hud_at = hud_update(hud_at);
}
/* Starts the recording again from an empty, black strip. */
static void hud_replay_rewind(void) {
  hud_clear();
  for (uint16_t i = 1; i < 32; i++) hud_colour(i, 0);
  hud_at = stage.hud_replay;
  hud_frames = 0;
}
#endif

// Timing results. Work per picture (erase, tiles, bobs) in 32-line buckets.
#define BUCKETS 24
#define PICTURE_FRAMES 2 // video frames each picture is meant to stay up
static uint32_t pictures, work_sum, bobs_sum, video_frames;
#define BUDGET (PICTURE_FRAMES * FRAME_LINES) // raster lines a picture has, logic included
static uint16_t work_max, work_max_frame, work_over, work_hist[BUCKETS];
static uint32_t took[4]; // pictures that stayed up 2, 3, 4, 5+ video frames
static uint32_t hud_sum;  // raster lines spent on the HUD (part of the work)
static uint16_t hud_max;
static uint32_t chip_low = 0xffffffff; // the least chip RAM that was free with a stage loaded
#if defined(BENCH)
#define LOG_WORDS (SCENE_PHASES + 5)
static uint16_t (*work_log)[LOG_WORDS]; // every picture's frame and timing, for work.txt
static uint16_t *work_log_at;           // the next picture's entry
static uint32_t work_log_bytes;
#endif

static const uint16_t *rp; // the record of the frame to draw next
static uint32_t flipped;   // when the picture on screen went up

/* Gets ready to draw recorded frame @p frame next. If it belongs to another
 * stage than the one in memory, that stage is loaded first: the display goes
 * dark and the system gets its interrupts back while the file is read. Then
 * both buffers are filled for the frame before the playfield is shown again.
 * False if the stage could not be loaded. */
static bool replay_seek(uint16_t frame) {
  short n = segment_of(frame);
  uint16_t local = (uint16_t)(frame - segments[n].first);
  if (n != loaded) {
    if (loaded >= 0) { // the last picture of the stage before has just been flipped to: give it its two frames
      for (short i = 0; i < PICTURE_FRAMES; i++) {
        wait_line(DISPLAY_BOTTOM + 1);
        wait_line(DISPLAY_BOTTOM);
      }
    }
    custom.dmacon = DMAF_RASTER;
    blit_wait();
#if !defined(OSINT)
    custom.intena = INTF_SETCLR | INTF_INTEN;
#endif
    if (loaded >= 0) stage_free(&stage);
    loaded = -1;
    bool ok = stage_load(pack_names[n], &stage);
    if (ok) {
      ok = scene_stage(&stage);
      if (!ok) stage_free(&stage);
    }
    uint32_t chip = AvailMem(MEMF_CHIP);
    if (ok && chip < chip_low) chip_low = chip;
#if !defined(OSINT)
    // The system's interrupt handlers (its vertical blank chain above all) take
    // about nine raster lines of every frame from the drawing, and nothing here
    // needs them while it draws: the button is polled and the display is our
    // own copper list.
    custom.intena = INTF_INTEN;
#endif
    custom.dmacon = DMAF_SPRITE;             // (the system may have turned the sprites back on,
    custom.cop1lc = (uint32_t)copper_list(); // and its vertical blank put its own list back)
    if (!ok) return false;
    loaded = n;
    seg = &segments[n];
    seg_end = (uint16_t)(seg->first + seg->frames);
    copper_palette(stage.pal);
    rp = replay_at(local);
    clock_tick();
    for (short i = 0; i < 2; i++) {
      scene_begin((int16_t)rp[0], (int16_t)rp[1]);
      blit_wait();
      scene_flip();
    }
#if !defined(NOHUD)
    hud_replay_rewind();
    hud_replay_to(local);
    for (short i = 0; i < 2; i++) {
      hud_draw();
      hud_flip();
    }
#endif
    wait_line(DISPLAY_TOP - 16); // the copper has read the new pointers: show the display from this frame's top
    custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
    wait_line(SYNC_LINE);
    clock_tick();
    flipped = clock_tick();
  } else {
    rp = replay_at(local);
#if !defined(NOHUD)
    hud_replay_rewind();
#endif
  }
  return true;
}

int main(void) {
  struct View *old_view = GfxBase->ActiView;
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;

  for (short i = 0; i < SEGMENTS; i++) {
    if (!stage_frames(pack_names[i], &segments[i].frames)) {
      printf("Cannot read %s.\n", pack_names[i]);
      return 1;
    }
    segments[i].first = replay_frames;
    replay_frames = (uint16_t)(replay_frames + segments[i].frames);
  }
  uint32_t chip_before = AvailMem(MEMF_CHIP);
  bool ok = scene_init();
#if !defined(NOHUD)
  ok = hud_init() && ok;
#endif
#if defined(BENCH)
  work_log_bytes = (uint32_t)(replay_frames / 2 + 1) * sizeof *work_log;
  work_log = AllocMem(work_log_bytes, MEMF_PUBLIC | MEMF_CLEAR);
  work_log_at = (uint16_t *)work_log;
  ok = work_log && ok;
#endif
  if (!ok) {
#if defined(BENCH)
    if (work_log) FreeMem(work_log, work_log_bytes);
#endif
#if !defined(NOHUD)
    hud_cleanup();
#endif
    scene_cleanup();
    puts("Not enough chip RAM.");
    return 1;
  }
  LoadView(NULL);
  WaitTOF();
  WaitTOF();
  OwnBlitter();
  WaitBlit();
  uint16_t old_dma = custom.dmaconr;

  copper_init();
  custom.dmacon = DMAF_RASTER | DMAF_SPRITE;
  custom.cop1lc = (uint32_t)copper_list();
  custom.dmacon = DMAF_SETCLR | DMAF_MASTER | DMAF_COPPER | DMAF_BLITTER | BLITHOG_BIT;
  clock_last = BEAM_LINE();

  // frame: the recorded frame the picture being drawn shows. Two recorded
  // frames go by per picture, so it is the second of each pair.
  uint16_t frame = LOOP_FIRST;
  bool running = replay_seek(frame);

  while (running && (*ciaa_pra & 0x40)) {
    const uint16_t *f = rp;
    uint16_t count = f[2];

    logic_tick();
    // Start drawing when the display has ended, not in its last lines: the
    // blitter and the CPU are at their fastest in the blank lines, and where
    // the start falls among them moves the timings by ten lines a picture.
    while (BEAM_LINE() >= SYNC_LINE && BEAM_LINE() < DISPLAY_BOTTOM) continue;
    uint32_t t0 = clock_tick();
#if defined(BENCH)
    uint32_t front_before = scene_front_blits;
#endif
#if !defined(NOHUD)
    hud_replay_to((uint16_t)(frame - seg->first)); // the game logic's HUD writes, then the cells they changed
    hud_draw();
#endif
    uint16_t hud_lines = (uint16_t)(clock_tick() - t0);
    scene_begin((int16_t)f[0], (int16_t)f[1]);
    f += 3;
    scene_bobs(f, count); // the arcade's draw order
    f += count * 3;
    scene_end();
    blit_wait();
    uint16_t work = (uint16_t)(clock_tick() - t0);
    logic_tick();

    // Flip on the flip line, once the picture on screen has had its two frames.
    uint32_t now;
    for (;;) {
      wait_line(SYNC_LINE);
      now = clock_tick();
      if (now - flipped >= PICTURE_FRAMES * FRAME_LINES - FRAME_LINES / 2) break;
      wait_line(SYNC_LINE + 1); // a frame too early: leave this line, and come back to it
      clock_tick();
    }
    scene_flip();
#if !defined(NOHUD)
    hud_flip();
#endif

    uint16_t n = 0;
    for (uint32_t d = now - flipped; d > PICTURE_FRAMES * FRAME_LINES + FRAME_LINES / 2 && n < 3; d -= FRAME_LINES) n++;
    flipped = now;
    took[n]++;
    video_frames += PICTURE_FRAMES + n;
    pictures++;
    work_sum += work;
    hud_sum += hud_lines;
    if (hud_lines > hud_max) hud_max = hud_lines;
    bobs_sum += count;
    if (work > work_max) work_max = work, work_max_frame = frame;
    if (work > BUDGET) work_over++;
    work_hist[(work >> 5) < BUCKETS ? (work >> 5) : BUCKETS - 1]++;
    seg->pictures++;
    seg->work_sum += work;
    if (work > seg->work_max) seg->work_max = work, seg->work_max_frame = frame;
    if (work > BUDGET) seg->work_over++;
    if (n) seg->late++;
#if defined(BENCH)
    {
      uint16_t *w = work_log_at;
      work_log_at += LOG_WORDS;
      w[0] = frame;
      w[1] = work;
      for (short i = 0; i < SCENE_PHASES; i++) w[2 + i] = scene_phase[i];
      w[SCENE_PHASES + 2] = count;
      w[SCENE_PHASES + 3] = (uint16_t)(scene_front_blits - front_before);
      w[SCENE_PHASES + 4] = hud_lines;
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
      running = replay_seek(frame);
      continue;
#endif
    }
    if (frame >= seg_end) { // the next stage's recording
      running = replay_seek(frame);
      continue;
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
  if (loaded >= 0) stage_free(&stage);
#if !defined(NOHUD)
  hud_cleanup();
#endif
  scene_cleanup();
  if (loaded < 0) puts("Cannot load a stage.");

#if defined(BENCH)
  FILE *out = fopen("work.txt", "w"); // before result.txt, which bench.sh waits for
  if (out) {
    fprintf(out, "# frame lines: tiles erase bobs front; bobs front_cells; hud\n");
    for (uint32_t i = 0; i < pictures; i++) {
      const uint16_t *w = work_log[i];
      fprintf(out, "%u %u: %u %u %u %u; %u %u; %u\n", (unsigned)w[0], (unsigned)w[1], (unsigned)w[2], (unsigned)w[3],
              (unsigned)w[4], (unsigned)w[5], (unsigned)w[6], (unsigned)w[7], (unsigned)w[8]);
    }
    fclose(out);
  }
  FreeMem(work_log, work_log_bytes);
#else
  FILE *out;
#endif
  out = fopen("result.txt", "w");
  if (out) {
    fprintf(out, "pictures %lu video_frames %lu logic %d\n", pictures, video_frames, LOGIC);
    fprintf(out, "took2 %lu took3 %lu took4 %lu took5 %lu\n", took[0], took[1], took[2], took[3]);
    fprintf(out, "bobs_sum %lu work_sum %lu work_max %u at_frame %u over_%u %u dropped %u\n", bobs_sum, work_sum,
            (unsigned)work_max, (unsigned)work_max_frame, BUDGET, (unsigned)work_over, (unsigned)scene_dropped);
    for (short i = 0; i < SEGMENTS; i++) {
      seg = &segments[i];
      fprintf(out, "%s frames %u-%u pictures %lu work_sum %lu work_max %u at_frame %u over_%u %u late %u\n", pack_names[i],
              (unsigned)seg->first, (unsigned)(seg->first + seg->frames - 1), seg->pictures, seg->work_sum,
              (unsigned)seg->work_max, (unsigned)seg->work_max_frame, BUDGET, (unsigned)seg->work_over, (unsigned)seg->late);
    }
    fprintf(out, "chip_free_before %lu chip_free_least %lu display_chip %lu\n", chip_before, chip_low, scene_chip_bytes());
    fprintf(out, "front_blits %lu\n", scene_front_blits);
#if !defined(NOHUD)
    fprintf(out, "hud_sum %lu hud_max %u hud_cells %lu hud_chip %lu\n", hud_sum, (unsigned)hud_max, hud_drawn, hud_chip_bytes());
#endif
    fprintf(out, "hist32");
    for (short i = 0; i < BUCKETS; i++) fprintf(out, " %u", (unsigned)work_hist[i]);
    fprintf(out, "\n");
    fclose(out);
  }
  return 0;
}
