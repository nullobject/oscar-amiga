/* Psycho-Nics Oscar -- Live Playable Amiga OCS Port (All 8 Stages).
 *
 * Runs the statically transcoded dual-6809 game logic (main + sub) natively on
 * 68000, translating live MXC06 sprite_ram -> Amiga bobs and text_ram -> copper
 * HUD strip on the 25 fps double-buffered OCS playfield (two game ticks per
 * picture). Supports all 8 stages (horizontal Stages 1-5 and vertical Stages
 * 6-8), authentic arcade title artwork, high score table, and live arcade
 * attract mode demos on 1 MB Chip-only A500.
 *
 * Controls:
 *   Joystick Port 2: Directions (Up = Jump/Climb), Button 1 = Fire, Button 2 = Power-Up
 *   Keyboard: Arrows / WASD = Move, Ctrl / Z = Fire, Space / X = Jump,
 *             Return / C / Right Alt = Power-Up, R / 1 = Restart,
 *             F1-F8 = Jump to Stage 1-8, F9 = Ending & Credits, P = Pause, M = Mute,
 *             I = Toggle Invincibility, Esc / LMB = Quit
 *
 * Build flags:
 *   -DAUTOPLAY         drive stage with autopilot for automated testing
 *   -DBENCH            run 550 pictures (1100 game ticks) with autopilot, write play_result.txt and exit
 *   -DTEST_ALL_STAGES  load and run every stage 1..8 (60 pictures each), log RAM & sprites to play_result.txt
 *   -DTEST_ATTRACT     run 120 pictures of each arcade attract stage (1, 3, 5, 7), log to play_result.txt
 *   -DSTART_STAGE=n    start directly on stage n (1..8)
 *   -DINVINCIBLE       start with arcade invincibility DIP switch enabled (toggleable live with I)
 *   -DFREEZE=n         stop after n game ticks (for screenshot capture)
 *   -DNO_CATCHUP       never run extra game ticks after a late picture (the game slows down instead)
 *   -DCATCHUP          run them in the test builds too (BENCH, FREEZE and the TEST_ builds leave them out)
 *   -DPROFILE          with BENCH: log a histogram of picture times and the busiest pictures
 *   -DPROFILE_FROM=n   with PROFILE: log every picture from picture n instead
 *   -DFIXED_RNG        do not mix the beam position into the arcade RNG (repeatable runs)
 *   -DPCPROF           with BENCH: sample the program counter at 1600 Hz into pcprof.bin (needs spare RAM)
 *   -DSHOW_TITLE       hold on authentic Title Screen (for screenshot capture)
 *   -DSHOW_HISCORES    hold on arcade High Score + Controls screen (for screenshot capture)
 *   -DSHOW_INTRO       hold on Stage 1 Intro screen (for screenshot capture)
 *   -DSHOW_ENDING      play authentic Stage 8 Ending cutscene + 15-page STAFF roll from boot
 *   -DSHOW_ENDING_FRAME=n  hold on ending cutscene keyframe n (for screenshot capture)
 *   -DSHOW_CREDITS=p   hold on fully-revealed STAFF credits page p (0..14, for screenshot capture)
 */
#include <clib/exec_protos.h>
#if !defined(NO_CATCHUP) && !defined(BENCH) && !defined(FREEZE) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT)
#define CATCHUP
#endif
#define CATCHUP_MAX 2 /* most extra ticks in one picture */
#define CATCHUP_MARGIN 20 /* raster lines a picture must have to spare to count as on time */
#include <clib/graphics_protos.h>
#include <clib/intuition_protos.h>
#include <exec/memory.h>
#include <graphics/gfxbase.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>
#include <hardware/intbits.h>
#include <stdio.h>

#include "audio.h"
#include "blit.h"
#include "common.h"
#include "copper.h"
#include "hud.h"
#include "overlay.h"
#include "scene.h"
#include "sprites.h"
#include "stage.h"

extern volatile struct Custom custom;
extern struct GfxBase *GfxBase;

/* Transcoded 6809->68000 game logic interface (game_rt.s) */
extern uint8_t oscar_ram[16384];
extern uint8_t oscar_sprbuf[2048];
extern uint8_t oscar_in0, oscar_in1, oscar_in2, oscar_vblank;
extern uint8_t oscar_dsw0, oscar_dsw1, oscar_bank, oscar_skip_sprdma, oscar_live_nocopy;
extern uint16_t oscar_scroll_x, oscar_scroll_y;
extern int16_t oscar_idle_override, oscar_idle_sub_override;
extern const uint8_t *oscar_stage_bank;

extern void oscar_init_1p(void);
extern void oscar_init_attract_stage(REG("d0", uint8_t stage_idx));
extern void oscar_stage_vars_init_c(void);
extern void oscar_stage_advance_c(void);
extern void oscar_run_frame(void);

#define SYNC_LINE FLIP_LINE
#define FRAME_LINES 313
#define PICTURE_FRAMES 2
#define BUDGET (PICTURE_FRAMES * FRAME_LINES)

/* Arcade attract mode: 4 scripted demos (Stages 1, 3, 5, 7 -> du10 $8117). */
static const uint8_t attract_stages[4] = { 1, 3, 5, 7 };
#define ATTRACT_TITLE_VBLS   400   /* ~8 s on authentic arcade title artwork */
#define ATTRACT_HISCORE_VBLS 300   /* ~6 s on high score & controls table */
#define ATTRACT_MAX_TICKS    1500  /* ~30 s safety cap per attract demo */
#define CREDITS_PAGE_VBLS    375   /* 7.5 s/page @ 50 Hz (15 pages + 13 s ending ~= 0x2F BGM) */

static uint32_t clock_lines;
static uint16_t clock_last;
uint32_t clock_tick(void) {
  uint16_t line;
  READ_BEAM_LINE_SAFE(line);
  int16_t d = (int16_t)(line - clock_last);
  if (d < 0) d = (int16_t)(d + FRAME_LINES);
  clock_last = line;
  clock_lines += (uint16_t)d;
  return clock_lines;
}

/* ---- Direct Amiga keyboard (CIAA) + Joystick Port 2 polling (interrupts off) ---- */
static uint8_t key_state[128];
static uint8_t want_quit, want_restart, want_stage, want_mute, want_invincible, want_pause, want_ending;
#if defined(BENCH) || defined(AUTOPLAY) || defined(TEST_ALL_STAGES) || defined(INVINCIBLE)
static uint8_t invincible_on = 1;
#else
static uint8_t invincible_on = 0;
#endif

static uint8_t cur_stage = 1;
static uint8_t attract_mode = 0;
static uint8_t attract_step = 0;
static uint32_t session_hi_bcd = 0x006809UL;
static uint8_t session_hi_stage = 0;

static void poll_keyboard(void) {
  volatile uint8_t *ciaa_sdr = (volatile uint8_t *)0xbfec01;
  volatile uint8_t *ciaa_icr = (volatile uint8_t *)0xbfed01;
  volatile uint8_t *ciaa_cra = (volatile uint8_t *)0xbfee01;
  if (*ciaa_icr & 0x08) {
    uint8_t raw = *ciaa_sdr;
    /* Handshake keyboard controller (~85 us = 2 raster lines) */
    *ciaa_cra |= 0x40;
    uint16_t l0 = BEAM_LINE();
    for (uint8_t n = 0; n < 2; n++) {
      while (BEAM_LINE() == l0) continue;
      l0 = BEAM_LINE();
    }
    *ciaa_cra &= (uint8_t)~0x40;

    uint8_t k = (uint8_t)~raw;
    k = (uint8_t)((k >> 1) | (k << 7));
    uint8_t up = k & 0x80;
    uint8_t code = k & 0x7F;
    key_state[code] = up ? 0 : 1;
    if (!up) {
      if (code == 0x45) want_quit = 1;                                           /* Esc */
      if (code == 0x13 || code == 0x01) want_restart = 1;                        /* R / 1 */
      if (code == 0x37) want_mute = 1;                                           /* M */
      if (code == 0x17) want_invincible = 1;                                     /* I */
      if (code == 0x19) want_pause = 1;                                          /* P */
      if (code >= 0x50 && code <= 0x57) want_stage = (uint8_t)(code - 0x50 + 1); /* F1-F8 */
      if (code == 0x58) want_ending = 1;                                         /* F9 */
    }
  }
}

static uint32_t read_score_bcd(uint16_t ofs) {
  return ((uint32_t)oscar_ram[ofs] << 16) | ((uint32_t)oscar_ram[ofs + 1] << 8) | oscar_ram[ofs + 2];
}

static void write_hiscore_bcd(uint32_t bcd) {
  oscar_ram[6] = (uint8_t)((bcd >> 16) & 0xFF);
  oscar_ram[7] = (uint8_t)((bcd >> 8) & 0xFF);
  oscar_ram[8] = (uint8_t)(bcd & 0xFF);
}

static void update_session_hi(void) {
  uint32_t s = read_score_bcd(0);
  if (s > session_hi_bcd) {
    session_hi_bcd = s;
    session_hi_stage = cur_stage;
  }
  uint32_t h = read_score_bcd(6);
  if (h > session_hi_bcd) {
    session_hi_bcd = h;
  }
}

static bool any_start_pressed(void) {
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;
  poll_keyboard();
  if (!(*ciaa_pra & 0x80)) return true; /* Joy Fire */
  if (key_state[0x63] || key_state[0x31] || key_state[0x40] || key_state[0x32] ||
      key_state[0x44] || key_state[0x33] || key_state[0x64] || key_state[0x67]) return true;
  return false;
}

enum WaitMode {
  WAIT_PLAIN = 0,
  WAIT_TITLE_ART = 1,
  WAIT_TITLE_TEXT = 2,
  WAIT_HISCORES = 3
};

/* Waits up to max_frames VBLs (0 = forever) on an overlay screen.
 * Returns true if skipped by user pressing Start or F1-F8, false on timeout or quit. */
static bool show_overlay_wait(uint16_t max_frames, bool allow_skip, uint8_t mode) {
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;
  uint32_t hi = session_hi_bcd;
  uint16_t f = 0;
  bool hud_active = (mode == WAIT_HISCORES);

  /* Wait for any already-held start key to release briefly */
  while (allow_skip && f < 15 && !want_quit && (*ciaa_pra & 0x40)) {
    wait_line(SYNC_LINE);
#if !defined(NOHUD)
    if (hud_active) {
      hud_draw();
      hud_flip();
    }
#endif
    wait_line_leave(SYNC_LINE);
    if (!any_start_pressed()) break;
    f++;
  }

  f = 0;
  while (!want_quit && (*ciaa_pra & 0x40)) {
    wait_line(SYNC_LINE);
    if (f > 0 && (f % 20) == 0) {
      uint8_t blink = (uint8_t)(((f / 20) & 1) == 0);
      if (mode == WAIT_TITLE_TEXT) {
        overlay_draw_title(hi, blink);
      } else if (hud_active && !copper_title_mode) {
        overlay_hud_title(hi, blink);
      }
    }
#if !defined(NOHUD)
    if (hud_active) {
      hud_draw();
      hud_flip();
    }
#endif
    wait_line_leave(SYNC_LINE);
    if (want_mute) {
      want_mute = 0;
      audio_toggle_mute();
    }
    if (want_invincible) {
      want_invincible = 0;
      invincible_on ^= 1;
      oscar_dsw1 = invincible_on ? 0xBF : 0xFF;
      audio_play(0x0E); /* crisp bell blip */
    }
    if (allow_skip && (any_start_pressed() || want_stage)) return true;
    f++;
    if (max_frames && f >= max_frames) return false;
  }
  return false;
}

static uint8_t read_live_in0(uint32_t tick) {
#if defined(AUTOPLAY) || defined(BENCH) || defined(TEST_ALL_STAGES)
  uint8_t bits;
  if (cur_stage >= 6) {
    bits = (uint8_t)((((tick / 80) & 1) ? 0x04 : 0x08) | 0x01 |
                     ((tick % 6 < 3) ? 0x10 : 0) | ((tick % 40 < 12) ? 0x20 : 0));
  } else {
    bits = (uint8_t)(0x08 | ((tick % 6 < 3) ? 0x10 : 0) | ((tick % 70 < 12) ? 0x20 : 0));
  }
  return (uint8_t)(0xFF ^ bits);
#else
  poll_keyboard();
  if (attract_mode) return 0xFF;
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;
  uint16_t joy = custom.joy1dat;
  uint8_t bits = 0;
  /* Joystick Port 2 directions */
  if (joy & 0x0002) bits |= 0x08;                          /* Right */
  if (joy & 0x0200) bits |= 0x04;                          /* Left */
  if (((joy >> 1) ^ joy) & 0x0001) bits |= 0x02;           /* Down */
  if (((joy >> 9) ^ (joy >> 8)) & 0x0001) bits |= 0x01;    /* Up */
  if (!(*ciaa_pra & 0x80)) bits |= 0x10;                   /* Joy Button 1 = Fire */
  if (!(custom.potinp & 0x4000)) bits |= 0x40;             /* Joy Button 2 = Power-Up */

  /* Keyboard (Arrows/WASD, Ctrl/Z/RAmiga = Fire, Space/X/LAlt = Jump, Return/C/RAlt = Weapon Select) */
  if (key_state[0x4C] || key_state[0x11]) bits |= 0x01;    /* Up / W */
  if (key_state[0x4D] || key_state[0x21]) bits |= 0x02;    /* Down / S */
  if (key_state[0x4F] || key_state[0x20]) bits |= 0x04;    /* Left / A */
  if (key_state[0x4E] || key_state[0x22]) bits |= 0x08;    /* Right / D */
  if (key_state[0x63] || key_state[0x31] || key_state[0x67]) bits |= 0x10; /* Ctrl / Z / RAmiga = Fire */
  if (key_state[0x40] || key_state[0x32] || key_state[0x64]) bits |= 0x20; /* Space / X / LAlt = Jump */
  if (key_state[0x44] || key_state[0x33] || key_state[0x65]) bits |= 0x40; /* Return / C / RAlt = Select */

  /* 1-button joystick convenience: pushing Up on joystick also jumps unless crouching */
  if (((joy >> 9) ^ (joy >> 8)) & 0x0001) bits |= 0x20;

  return (uint8_t)(0xFF ^ bits);
#endif
}

#if defined(PCPROF)
/* -DPCPROF: samples the program counter about 1600 times a second from a CIA-B timer
 * interrupt while the game loop runs, and writes the samples to pcprof.bin after the
 * program's hunk addresses (tools/pcprof.py names the routines). Needs RAM for the
 * samples: run it with slow memory added. */
#include <libraries/dosextens.h>
#define PCPROF_N 60000UL
extern void pcprof_isr(void);
extern uint32_t *pcprof_ptr, *pcprof_end;
static uint32_t *pcprof_buf, pcprof_old;
static void pcprof_start(void) {
  volatile uint8_t *ciab = (volatile uint8_t *)0xbfd000;
  pcprof_buf = AllocMem(PCPROF_N * 4, 0);
  if (!pcprof_buf) return;
  pcprof_ptr = pcprof_buf;
  pcprof_end = pcprof_buf + PCPROF_N;
  ciab[0xd00] = 0x7f;
  ciab[0xe00] = 0;
  pcprof_old = *(volatile uint32_t *)0x78;
  *(volatile uint32_t *)0x78 = (uint32_t)pcprof_isr;
  ciab[0x400] = 443 & 0xff;
  ciab[0x500] = 443 >> 8;
  ciab[0xd00] = 0x81;
  ciab[0xe00] = 0x11;
  custom.intena = INTF_SETCLR | INTF_INTEN | INTF_EXTER;
}
static void pcprof_stop(void) {
  volatile uint8_t *ciab = (volatile uint8_t *)0xbfd000;
  if (!pcprof_buf) return;
  custom.intena = INTF_EXTER;
  ciab[0xe00] = 0;
  ciab[0xd00] = 0x7f;
  *(volatile uint32_t *)0x78 = pcprof_old;
}
static void pcprof_write(void) {
  if (!pcprof_buf) return;
  FILE *f = fopen("pcprof.bin", "wb");
  if (!f) return;
  struct Process *pr = (struct Process *)FindTask(NULL);
  struct CommandLineInterface *cli = (struct CommandLineInterface *)BADDR(pr->pr_CLI);
  uint32_t n = 0, v[2];
  for (BPTR seg = cli->cli_Module; seg; seg = *(BPTR *)BADDR(seg)) n++;
  fwrite(&n, 4, 1, f);
  for (BPTR seg = cli->cli_Module; seg; seg = *(BPTR *)BADDR(seg)) {
    uint32_t *s = (uint32_t *)BADDR(seg);
    v[0] = (uint32_t)(s + 1);
    v[1] = s[-1] - 8;
    fwrite(v, 4, 2, f);
  }
  fwrite(pcprof_buf, 4, (size_t)(pcprof_ptr - pcprof_buf), f);
  fclose(f);
}
#endif

static struct Stage stage;
static uint8_t pending_stage_change;
static uint8_t pending_keep_player;
static uint8_t pending_game_over;
static uint8_t pending_stage_clear;
static uint8_t pending_ending;
static uint8_t pending_attract_next;

static void shutdown_display(struct View *old_view, uint16_t old_dma) {
  audio_cleanup();
  custom.dmacon = DMAF_RASTER | DMAF_COPPER | DMAF_BLITTER;
  custom.dmacon = DMAF_SETCLR | old_dma;
  WaitBlit();
  DisownBlitter();
  LoadView(old_view);
  WaitTOF();
  WaitTOF();
  custom.cop1lc = (uint32_t)GfxBase->copinit;
  RethinkDisplay();
}

static void step_game_tick(uint32_t tick, uint8_t skip_dma) {
  oscar_in0 = read_live_in0(tick);
  oscar_skip_sprdma = skip_dma;
  oscar_run_frame();

  uint8_t flags = oscar_ram[0x7B];
  if (attract_mode) {
    if (flags & 0x80) {
      if (++oscar_ram[0x28] >= 0xC0) pending_attract_next = 1;
    } else if (flags & 0x40) {
      if (++oscar_ram[0x29] >= 0x40) pending_attract_next = 1;
    } else if (oscar_ram[0x67] == 0xFF || tick >= ATTRACT_MAX_TICKS) {
      pending_attract_next = 1;
    }
    return;
  }

  /* Handle death respawn / stage clear advancement cleanly */
  if (flags & 0x80) {
    if (++oscar_ram[0x28] >= 0xC0) {
      update_session_hi();
      if (oscar_ram[0x7D] == 0) {
        pending_game_over = 1;
        pending_stage_change = 1;
        pending_keep_player = 0;
      } else {
        oscar_ram[0x7D]--;
        oscar_stage_vars_init_c();
        hud_sync_reset();
      }
    }
  } else if (flags & 0x40) {
    if (++oscar_ram[0x29] >= 0x80) {
      update_session_hi();
      if (cur_stage < 8) {
        pending_stage_clear = 1;
        pending_stage_change = (uint8_t)(cur_stage + 1);
        pending_keep_player = 1;
      } else {
        pending_ending = 1;
        pending_stage_change = 1;
        pending_keep_player = 0;
      }
    }
  }
}

static bool load_live_stage(uint8_t stage_num, uint8_t keep_player, bool is_attract,
                            struct StageChip *schip, uint32_t *flipped_out) {
  audio_stop();
  /* Fast-start: if starting 1P on a stage already resident in Chip RAM (e.g. pressing
   * Fire while watching Stage 1 attract mode), skip reloading the pack from disk! */
  bool reuse_loaded = (!is_attract && !keep_player &&
                       stage.number == stage_num && stage.spr_lut && stage.rom_bank);
  bool ok = reuse_loaded;
  if (!reuse_loaded) {
    for (;;) {
      disk_begin();
      copper_set_title_mode(false);
      ok = stage_change(&stage, stage_num, schip);
      disk_end();
      custom.potgo = 0xFF00; /* restore Button 2 pull-up after Kickstart disk I/O */
      if (ok) break;
#if !defined(BENCH) && !defined(AUTOPLAY) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT) && !defined(FREEZE)
      /* Never pop up a disk-swap prompt during attract mode; just skip unavailable disk stages! */
      if (!is_attract && stage_not_found && !want_quit) {
        overlay_draw_insert_disk((uint8_t)(stage_num <= 4 ? 1 : 2));
        wait_line(DISPLAY_TOP - 16);
        custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
        audio_play(0x0E);
        show_overlay_wait(0, true, WAIT_PLAIN);
        if (want_quit || !(*(volatile uint8_t *)0xbfe001 & 0x40)) return false;
        continue;
      }
#endif
      break;
    }
  } else {
    copper_palette(stage.pal);
  }
  if (!ok || !stage.spr_lut || !stage.rom_bank) return false;

  cur_stage = stage_num;
  attract_mode = is_attract ? 1 : 0;
  pending_attract_next = 0;
  oscar_stage_bank = stage.rom_bank;
  oscar_live_nocopy = 1;
  oscar_dsw0 = 0x7F;
  oscar_dsw1 = is_attract ? 0xFF : (invincible_on ? 0xBF : 0xFF);
  oscar_in0 = oscar_in1 = 0xFF;
  oscar_in2 = 0x7F;
  oscar_idle_override = -1;
  oscar_idle_sub_override = -1;

  if (is_attract) {
    oscar_init_attract_stage((uint8_t)(stage_num - 1));
    write_hiscore_bcd(session_hi_bcd);
  } else if (keep_player) {
    oscar_ram[0x7F] = (uint8_t)(stage_num - 1);
    oscar_ram[0x80] = (uint8_t)((stage_num - 1) * 2);
    oscar_ram[0x7B] &= (uint8_t)~0xC0;
    oscar_ram[0x29] = 0;
    oscar_stage_advance_c();
  } else {
    oscar_init_1p();
    write_hiscore_bcd(session_hi_bcd);
    if (stage_num > 1) {
      oscar_ram[0x7F] = (uint8_t)(stage_num - 1);
      oscar_ram[0x80] = (uint8_t)((stage_num - 1) * 2);
      oscar_stage_vars_init_c();
    }
  }

  /* Run 2 initial ticks so sprites, HUD & camera are populated cleanly */
  step_game_tick(0, 1);
  step_game_tick(1, 0);

#if !defined(NOHUD)
  hud_clear();
  for (uint16_t i = 1; i < 32; i++) hud_colour(i, 0);
  hud_sync_reset();
  hud_sync_ram(oscar_ram);
  if (is_attract) overlay_hud_attract_banner(1);
  for (short i = 0; i < 2; i++) {
    hud_draw();
    hud_flip();
  }
#endif

  int16_t cam_x = (int16_t)oscar_scroll_x;
  int16_t cam_y = (int16_t)(oscar_scroll_y + 8);
  copper_palette(stage.pal);

#if (!defined(BENCH) && !defined(AUTOPLAY) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT) && !defined(FREEZE)) || defined(SHOW_INTRO)
  if (!is_attract) {
    /* Show authentic "STAGE X / Get Ready! / PLAYER 1 / N OSCAR LEFT" directly over
     * the rendered playfield (matching the arcade's text-layer overlay); the stage's
     * real arcade BGM (0x29/0x2A/0x2B) queued by stage init plays immediately! */
    scene_begin(cam_x, cam_y);
    blit_wait();
    overlay_draw_stage_intro(stage_num, oscar_ram[0x7D], stage.pal, cam_x);
    wait_line(DISPLAY_TOP - 16);
    custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
#if defined(SHOW_INTRO)
    show_overlay_wait(0, false, WAIT_PLAIN);
#else
    show_overlay_wait(75, true, WAIT_PLAIN);
#endif
  }
#endif

  for (short i = 0; i < 2; i++) {
    scene_begin(cam_x, cam_y);
    blit_wait();
    scene_flip();
  }
  wait_line(DISPLAY_TOP - 16);
  custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
  wait_line(SYNC_LINE);
  clock_tick();
  *flipped_out = clock_tick();
  return true;
}

enum TitleResult {
  TITLE_QUIT = 0,
  TITLE_START_GAME = 1,
  TITLE_ENTER_ATTRACT = 2
};

#if (!defined(BENCH) && !defined(AUTOPLAY) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT) && !defined(FREEZE)) || defined(SHOW_ENDING) || defined(SHOW_ENDING_FRAME) || defined(SHOW_CREDITS)
/* Blanks the top 32px HUD strip cleanly for cinematic fullscreen ending & STAFF credits. */
static void blank_hud_strip(void) {
#if !defined(NOHUD)
  hud_clear();
  for (uint16_t i = 1; i < 32; i++) hud_colour(i, 0);
  for (short i = 0; i < 2; i++) {
    hud_draw();
    hud_flip();
  }
#endif
}

/* Waits a single 50 Hz VBL while servicing mute & keyboard polling. */
static void ending_vbl_step(void) {
  wait_line(SYNC_LINE);
  wait_line_leave(SYNC_LINE);
  poll_keyboard();
  if (want_mute) {
    want_mute = 0;
    audio_toggle_mute();
  }
}

/* Plays the authentic Stage 8 ending cutscene (ending.pak + 0x2F BGM + 0x22 explosion SFX
 * + "THE END") followed by the 14-page Data East STAFF roll (du11 $ECDB).
 * Returns false if the user quit (Esc/LMB), true when the ending completes/skips cleanly. */
static bool run_ending_sequence(void) {
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;
  audio_stop();
  stage_unload(&stage);
  want_restart = 0;
  want_pause = 0;
  want_ending = 0;
  want_stage = 0;

  blank_hud_strip();
  copper_set_title_mode(true);

  struct EndingData ed;
  disk_begin();
  bool has_end = overlay_ending_load(&ed);
  disk_end();
  custom.potgo = 0xFF00;

#if defined(SHOW_CREDITS)
  if (has_end) {
    audio_play_ext_bgm(ed.buf + ed.bgm_ofs, ed.bgm_step_q8, ed.bgm_vofs);
    overlay_credits_palette(200, 0);
    overlay_draw_credits_page(&ed, (uint8_t)(SHOW_CREDITS));
    wait_line(DISPLAY_TOP - 16);
    custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
    uint16_t sh = 0;
    while (!want_quit && (*ciaa_pra & 0x40)) {
      wait_line(SYNC_LINE);
      overlay_credits_palette(200, (uint8_t)(sh >> 2));
      wait_line_leave(SYNC_LINE);
      poll_keyboard();
      sh++;
    }
    audio_stop();
    overlay_ending_free(&ed);
  }
  copper_set_title_mode(false);
  return false;
#else
  if (has_end) {
    const uint8_t *kf = ed.buf + ed.anim_ofs;
#if defined(SHOW_ENDING_FRAME)
    uint16_t target = (uint16_t)(SHOW_ENDING_FRAME);
    if (target >= ed.nframes) target = (uint16_t)(ed.nframes - 1);
    for (uint16_t fi = 0; fi < target; fi++) {
      uint8_t nc = kf[2];
      kf += 4 + (uint16_t)nc * 4;
    }
    overlay_ending_draw_frame(&ed, kf, true, NULL, NULL);
    copper_palette(ed.pal);
    scene_flip();
    wait_line(DISPLAY_TOP - 16);
    custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
    while (!want_quit && (*ciaa_pra & 0x40)) ending_vbl_step();
    overlay_ending_free(&ed);
    copper_set_title_mode(false);
    return false;
#else
    bool released = false;
    bool skip_cutscene = false;

    for (uint16_t fi = 0; fi < ed.nframes && !want_quit && (*ciaa_pra & 0x40) && !skip_cutscene; fi++) {
      uint8_t hold = 1, sfx = 0;
      kf = overlay_ending_draw_frame(&ed, kf, fi < 2, &hold, &sfx);

      if (fi == 0) {
        copper_palette(ed.pal);
        scene_flip();
        wait_line(DISPLAY_TOP - 16);
        custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
        /* Authentic arcade Ending & Staff Roll BGM (0x2F, loaded from ending.pak) */
        audio_play_ext_bgm(ed.buf + ed.bgm_ofs, ed.bgm_step_q8, ed.bgm_vofs);
      } else {
        wait_line(SYNC_LINE);
        scene_flip();
        wait_line_leave(SYNC_LINE);
      }

      if (sfx) audio_play(sfx); /* 0x22 Citadel tower explosion SFX */

      uint16_t vbls = (uint16_t)hold * PICTURE_FRAMES;
      if (fi > 0 && vbls > 1) vbls--; /* 1 VBL already consumed on flip */
      for (uint16_t v = 0; v < vbls && !want_quit && (*ciaa_pra & 0x40); v++) {
        ending_vbl_step();
        if (!released) {
          if (!any_start_pressed()) released = true;
        } else if (any_start_pressed() || want_stage) {
          skip_cutscene = true;
          break;
        }
      }
    }

    if (!want_quit && (*ciaa_pra & 0x40)) {
      /* 15-page STAFF roll (14 authentic 1987 Data East pages + Amiga port card; 0x2F BGM continues!) */
      uint16_t shimmer = 0;
      for (uint8_t page = 0; page < OVERLAY_CREDITS_PAGES && !want_quit && (*ciaa_pra & 0x40); page++) {
        /* Black out text groups before drawing the next page (keeps "STAFF" shimmering) */
        wait_line(SYNC_LINE);
        overlay_credits_palette(0, (uint8_t)(shimmer >> 2));
        wait_line_leave(SYNC_LINE);
        overlay_draw_credits_page(&ed, page);

        bool pg_rel = false;
        for (uint16_t step = 0; step < CREDITS_PAGE_VBLS && !want_quit && (*ciaa_pra & 0x40); step++) {
          wait_line(SYNC_LINE);
          overlay_credits_palette(step, (uint8_t)(shimmer >> 2));
          wait_line_leave(SYNC_LINE);
          shimmer++;
          poll_keyboard();
          if (want_mute) {
            want_mute = 0;
            audio_toggle_mute();
          }
          if (!pg_rel) {
            if (!any_start_pressed()) pg_rel = true;
          } else if (any_start_pressed() || want_stage) {
            if (want_stage) {
              page = OVERLAY_CREDITS_PAGES; /* break outer loop */
              break;
            }
            break; /* tap Fire/Space to advance to the next credits page */
          }
        }
      }
    }
    audio_stop();
    overlay_ending_free(&ed);
#endif
  } else {
    overlay_draw_stage_clear(8, read_score_bcd(0));
    wait_line(DISPLAY_TOP - 16);
    custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
    audio_play(0x2E);
    show_overlay_wait(150, true, WAIT_PLAIN);
  }

  copper_set_title_mode(false);
  return (!want_quit && (*ciaa_pra & 0x40));
#endif
}
#endif

#if (!defined(BENCH) && !defined(AUTOPLAY) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT) && !defined(START_STAGE) && !defined(FREEZE) && !defined(SHOW_INTRO) && !defined(SHOW_ENDING) && !defined(SHOW_ENDING_FRAME) && !defined(SHOW_CREDITS)) || defined(SHOW_TITLE) || defined(SHOW_HISCORES)
/* Displays the authentic arcade Title Screen artwork followed by the arcade High Score
 * & Controls screen. Returns TITLE_START_GAME if the player pressed Start / F1-F8,
 * TITLE_ENTER_ATTRACT when idle timeout expires, or TITLE_QUIT on Esc / LMB. */
static uint8_t run_title_sequence(bool first_boot, uint8_t *start_stage_out) {
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;
  audio_stop();
  /* Unload any active stage so 518 KB Chip RAM is free for title decompression */
  stage_unload(&stage);
  want_restart = 0;
  want_pause = 0;

#if defined(SHOW_HISCORES)
  audio_vbl_install();
#if !defined(NOHUD)
  hud_clear();
  overlay_hud_title(session_hi_bcd, 1);
  for (short i = 0; i < 2; i++) {
    hud_draw();
    hud_flip();
  }
#endif
  overlay_draw_hiscores(session_hi_bcd, session_hi_stage);
  wait_line(DISPLAY_TOP - 16);
  custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
  show_overlay_wait(0, false, WAIT_HISCORES);
  return TITLE_QUIT;
#else
  disk_begin();
  copper_set_title_mode(true);
  bool has_art = overlay_load_title();
  if (!has_art) copper_set_title_mode(false);
  disk_end();
  custom.potgo = 0xFF00;

#if !defined(NOHUD)
  hud_clear();
  for (uint16_t i = 1; i < 32; i++) hud_colour(i, 0);
  for (short i = 0; i < 2; i++) {
    hud_draw();
    hud_flip();
  }
#endif
  if (!has_art) {
    overlay_draw_title(session_hi_bcd, 1);
  }

  wait_line(DISPLAY_TOP - 16);
  custom.dmacon = DMAF_SETCLR | DMAF_RASTER;
  if (first_boot) audio_play(0x30);

#if defined(SHOW_TITLE)
  show_overlay_wait(0, false, has_art ? WAIT_TITLE_ART : WAIT_TITLE_TEXT);
  return TITLE_QUIT;
#else
  bool started = show_overlay_wait(ATTRACT_TITLE_VBLS, true, has_art ? WAIT_TITLE_ART : WAIT_TITLE_TEXT);
  if (want_quit || !(*ciaa_pra & 0x40)) return TITLE_QUIT;
  if (started) {
    *start_stage_out = (want_stage >= 1 && want_stage <= 8) ? want_stage : 1;
    want_stage = 0;
    return TITLE_START_GAME;
  }

  /* Idle timeout on title artwork -> restore split HUD and show High Score & Controls screen */
  wait_line(SYNC_LINE);
  copper_set_title_mode(false);
#if !defined(NOHUD)
  overlay_hud_title(session_hi_bcd, 1);
#endif
  overlay_draw_hiscores(session_hi_bcd, session_hi_stage);
  started = show_overlay_wait(ATTRACT_HISCORE_VBLS, true, WAIT_HISCORES);
  if (want_quit || !(*ciaa_pra & 0x40)) return TITLE_QUIT;
  if (started) {
    *start_stage_out = (want_stage >= 1 && want_stage <= 8) ? want_stage : 1;
    want_stage = 0;
    return TITLE_START_GAME;
  }
  return TITLE_ENTER_ATTRACT;
#endif
#endif
}

/* Attempts to load the next available attract stage starting from attract_step.
 * Returns true if a demo stage was loaded, false if the cycle finished (return to title). */
static bool start_next_attract_demo(struct StageChip *schip, uint32_t *flipped_out) {
  while (attract_step < 4) {
    uint8_t stg = attract_stages[attract_step++];
    if (load_live_stage(stg, 0, true, schip, flipped_out)) {
      return true;
    }
  }
  return false;
}

/* Runs the Title -> High Score -> Attract Demo loop until the player starts a game,
 * an attract demo loads, or the user quits. Returns false on quit/failure. */
static bool enter_title_or_attract(bool first_boot, struct StageChip *schip, uint32_t *flipped_out) {
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;
  while (!want_quit && (*ciaa_pra & 0x40)) {
    uint8_t ns = 1;
    uint8_t tres = run_title_sequence(first_boot, &ns);
    first_boot = false;
    if (tres == TITLE_QUIT) {
      want_quit = 1;
      return false;
    }
    if (tres == TITLE_START_GAME) {
      return load_live_stage(ns, 0, false, schip, flipped_out);
    }
    attract_step = 0;
    if (start_next_attract_demo(schip, flipped_out)) {
      return true;
    }
  }
  return false;
}
#endif

int main(void) {
  struct View *old_view = GfxBase->ActiView;
  volatile uint8_t *ciaa_pra = (volatile uint8_t *)0xbfe001;

  uint32_t chip_before = AvailMem(MEMF_CHIP);
  bool ok = scene_init() && scene_init_flip_cache();
#if !defined(NOHUD)
  ok = hud_init() && ok;
#endif
  audio_init(); /* ~10 KB Chip RAM; optional, game continues silently if OOM */
  uint32_t chip_display = AvailMem(MEMF_CHIP);
  if (!ok) {
    audio_cleanup();
#if !defined(NOHUD)
    hud_cleanup();
#endif
    scene_cleanup();
    puts("Not enough chip RAM for display buffers.");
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
  custom.dmacon = DMAF_SETCLR | DMAF_MASTER | DMAF_COPPER | DMAF_BLITTER;
  custom.bltafwm = 0xFFFF;
  custom.potgo = 0xFF00; /* enable Button 2 pull-up */
  READ_BEAM_LINE_SAFE(clock_last);

  /* Load initial live stage pack (default Stage 1, or -DSTART_STAGE=1..8) */
#if defined(START_STAGE)
  uint8_t start_stage = START_STAGE;
#else
  uint8_t start_stage = 1;
#endif
  struct StageChip schip;
  uint32_t flipped = 0;

#if defined(SHOW_ENDING) || defined(SHOW_ENDING_FRAME) || defined(SHOW_CREDITS)
  run_ending_sequence();
  shutdown_display(old_view, old_dma);
  stage_unload(&stage);
#if !defined(NOHUD)
  hud_cleanup();
#endif
  scene_cleanup();
  return 0;
#elif (!defined(BENCH) && !defined(AUTOPLAY) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT) && !defined(START_STAGE) && !defined(FREEZE) && !defined(SHOW_INTRO)) || defined(SHOW_TITLE) || defined(SHOW_HISCORES)
  ok = enter_title_or_attract(true, &schip, &flipped);
  if (!ok && (want_quit || !(*ciaa_pra & 0x40))) {
    shutdown_display(old_view, old_dma);
    stage_unload(&stage);
#if !defined(NOHUD)
    hud_cleanup();
#endif
    scene_cleanup();
    return 0;
  }
#elif defined(TEST_ATTRACT)
  attract_step = 0;
  ok = load_live_stage(attract_stages[0], 0, true, &schip, &flipped);
#else
  ok = load_live_stage(start_stage, 0, false, &schip, &flipped);
#endif
  if (!ok) {
    shutdown_display(old_view, old_dma);
    stage_unload(&stage);
#if !defined(NOHUD)
    hud_cleanup();
#endif
    scene_cleanup();
    if (stage_bad_version) {
      printf("Pack version mismatch for live%u.pak: found v%u, expected v%u (repack with 'make clean && make').\n",
             (unsigned)start_stage, (unsigned)stage_bad_version, (unsigned)stage_want_version);
    } else {
      printf("Cannot load live%u.pak (free_display=%lu, chip_need=%lu, any_need=%lu).\n",
             (unsigned)start_stage, (unsigned long)chip_display, (unsigned long)stage.chip_bytes, (unsigned long)stage.any_bytes);
    }
    FILE *err = fopen("play_result.txt", "w");
    if (err) {
      if (stage_bad_version) {
        fprintf(err, "PACK_VERSION_MISMATCH stage %u: found v%u expected v%u\n",
                (unsigned)start_stage, (unsigned)stage_bad_version, (unsigned)stage_want_version);
      } else {
        fprintf(err, "OOM stage %u: chip_before=%lu chip_display=%lu chip_need=%lu any_need=%lu\n",
                (unsigned)start_stage, (unsigned long)chip_before, (unsigned long)chip_display,
                (unsigned long)stage.chip_bytes, (unsigned long)stage.any_bytes);
      }
      fclose(err);
    }
    return 1;
  }

  int16_t cam_x = (int16_t)oscar_scroll_x;
  int16_t cam_y = (int16_t)(oscar_scroll_y + 8);
  uint32_t tick = 2;
  uint32_t pictures = 0, lg1_sum = 0, lg2_sum = 0, hud_sum = 0, sprc_sum = 0, draw_sum = 0, bobs_sum = 0;
  uint32_t ph_sum[SCENE_PHASES] = {0, 0, 0, 0};
  uint32_t ready_sum = 0;
  uint16_t logic_max = 0, draw_max = 0, total_max = 0;
  uint32_t took[4] = {0, 0, 0, 0};
#if defined(CATCHUP)
  uint16_t catchup = 0;
  uint32_t catchup_sum = 0;
#endif
  uint32_t vbl_prev = audio_vbl_count, vbl_sum = 0;
  /* -DPROFILE: a histogram of the pictures' times (flip to ready, in 16 lines), and what the
   * slow and the late ones spent them on. -DPROFILE_FROM=n: every picture from that one on. */
#if defined(PROFILE)
#if !defined(PROFILE_MIN)
#define PROFILE_MIN 540
#endif
#define PROF_MAX 160
  static uint16_t prof_hist[64];
  static struct ProfRec {
    uint16_t pic, bobs, lg1, lg2, hud, conv, ph[SCENE_PHASES], ready, late;
  } prof[PROF_MAX];
  uint16_t prof_n = 0;
#endif
#if defined(PCPROF)
  pcprof_start();
#endif
#if defined(TEST_ALL_STAGES)
  struct StageTestLog {
    uint8_t ok;
    uint32_t chip_free, stage_chip, stage_any, bobs, missing;
    uint16_t sx, sy, px, py;
  } slog[8];
  for (short i = 0; i < 8; i++) {
    slog[i].ok = 0;
    slog[i].chip_free = slog[i].stage_chip = slog[i].stage_any = 0;
    slog[i].bobs = slog[i].missing = 0;
    slog[i].sx = slog[i].sy = slog[i].px = slog[i].py = 0;
  }
  uint32_t stage_pics = 0, stage_bobs = 0, stage_miss0 = 0;
  uint8_t test_idx = 0;
#elif defined(TEST_ATTRACT)
  struct AttractTestLog {
    uint8_t ok, stage_num, demo_pos;
    uint32_t chip_free, bobs, missing;
    uint16_t sx, sy, px, py;
  } alog[4];
  for (short i = 0; i < 4; i++) {
    alog[i].ok = 0;
    alog[i].stage_num = attract_stages[i];
    alog[i].demo_pos = 0;
    alog[i].chip_free = alog[i].bobs = alog[i].missing = 0;
    alog[i].sx = alog[i].sy = alog[i].px = alog[i].py = 0;
  }
  uint32_t at_pics = 0, at_bobs = 0, at_miss0 = 0;
  uint8_t at_idx = 0;
#endif

  while (!want_quit && (*ciaa_pra & 0x40)) {
    if (want_mute) {
      want_mute = 0;
      audio_toggle_mute();
    }
    if (want_invincible) {
      want_invincible = 0;
      invincible_on ^= 1;
      if (!attract_mode) oscar_dsw1 = invincible_on ? 0xBF : 0xFF;
      audio_play(0x0E);
    }

#if !defined(BENCH) && !defined(AUTOPLAY) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT) && !defined(FREEZE) && !defined(SHOW_ENDING) && !defined(SHOW_ENDING_FRAME) && !defined(SHOW_CREDITS)
    if (attract_mode) {
      /* Pressing Start (Fire / Space / Enter / etc.) or F1-F8 during attract mode starts a real game! */
      if (any_start_pressed() || want_stage) {
        uint8_t ns = (want_stage >= 1 && want_stage <= 8) ? want_stage : 1;
        want_stage = 0;
        want_restart = 0;
        want_pause = 0;
        if (!load_live_stage(ns, 0, false, &schip, &flipped)) break;
        vbl_prev = audio_vbl_count;
        tick = 2;
        continue;
      }
      if (pending_attract_next) {
        pending_attract_next = 0;
        if (start_next_attract_demo(&schip, &flipped)) {
          vbl_prev = audio_vbl_count;
          tick = 2;
          continue;
        }
        /* Finished all available attract demos -> cycle back to Title Screen & High Scores */
        if (!enter_title_or_attract(false, &schip, &flipped)) break;
        vbl_prev = audio_vbl_count;
        tick = 2;
        continue;
      }
    }
#endif

    if (!attract_mode) {
      if (want_pause) {
        want_pause = 0;
        audio_pause(true);
        while (!want_pause && !want_quit && (*ciaa_pra & 0x40)) {
          wait_line(SYNC_LINE);
          wait_line_leave(SYNC_LINE);
          poll_keyboard();
          if (want_mute) {
            want_mute = 0;
            audio_toggle_mute();
          }
          if (want_invincible) {
            want_invincible = 0;
            invincible_on ^= 1;
            oscar_dsw1 = invincible_on ? 0xBF : 0xFF;
          }
          if (want_restart || want_stage) break;
        }
        want_pause = 0;
        audio_pause(false);
        audio_play(0x0E);
        clock_tick();
        flipped = clock_tick();
        vbl_prev = audio_vbl_count;
      }
      if (want_restart) {
        want_restart = 0;
        if (!load_live_stage(cur_stage, 0, false, &schip, &flipped)) break;
        vbl_prev = audio_vbl_count;
        tick = 2;
      }
      if (want_stage) {
        uint8_t ns = want_stage;
        want_stage = 0;
        if (ns >= 1 && ns <= 8) {
          if (!load_live_stage(ns, 0, false, &schip, &flipped)) break;
          vbl_prev = audio_vbl_count;
          tick = 2;
        }
      }
#if !defined(BENCH) && !defined(AUTOPLAY) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT) && !defined(FREEZE)
      if (want_ending) {
        want_ending = 0;
        pending_ending = 1;
        pending_stage_change = 1;
        pending_keep_player = 0;
      }
#endif
      if (pending_stage_change) {
        uint8_t ns = pending_stage_change;
        uint8_t kp = pending_keep_player;
#if !defined(BENCH) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT) && !defined(FREEZE)
        uint8_t was_go = pending_game_over;
        uint8_t was_cl = pending_stage_clear;
        uint8_t was_end = pending_ending;
#endif
        pending_stage_change = 0;
        pending_keep_player = 0;
        pending_game_over = 0;
        pending_stage_clear = 0;
        pending_ending = 0;
#if !defined(BENCH) && !defined(TEST_ALL_STAGES) && !defined(TEST_ATTRACT) && !defined(FREEZE)
        if (was_end) {
          update_session_hi();
#if !defined(AUTOPLAY)
          if (!run_ending_sequence()) break;
          if (want_stage >= 1 && want_stage <= 8) {
            ns = want_stage;
            want_stage = 0;
          } else {
            /* Show High Score table celebrating the winning run, then return to Title/Attract */
#if !defined(NOHUD)
            overlay_hud_title(session_hi_bcd, 1);
            for (short i = 0; i < 2; i++) {
              hud_draw();
              hud_flip();
            }
#endif
            overlay_draw_hiscores(session_hi_bcd, session_hi_stage);
            bool started = show_overlay_wait(ATTRACT_HISCORE_VBLS, true, WAIT_HISCORES);
            if (want_quit || !(*ciaa_pra & 0x40)) break;
            if (started) {
              ns = (want_stage >= 1 && want_stage <= 8) ? want_stage : 1;
              want_stage = 0;
            } else {
#if !defined(START_STAGE) && !defined(SHOW_INTRO) && !defined(SHOW_ENDING) && !defined(SHOW_ENDING_FRAME) && !defined(SHOW_CREDITS)
              if (!enter_title_or_attract(false, &schip, &flipped)) break;
              vbl_prev = audio_vbl_count;
              tick = 2;
              continue;
#else
              ns = 1;
#endif
            }
          }
#endif
        } else if (was_go) {
          update_session_hi();
          overlay_draw_game_over(read_score_bcd(0), session_hi_bcd);
          audio_play(0x30); /* real arcade Game Over jingle */
#if !defined(AUTOPLAY) && !defined(START_STAGE) && !defined(SHOW_INTRO) && !defined(SHOW_ENDING) && !defined(SHOW_ENDING_FRAME) && !defined(SHOW_CREDITS)
          bool cont = show_overlay_wait(180, true, WAIT_PLAIN);
          if (want_quit || !(*ciaa_pra & 0x40)) break;
          if (!cont) {
            /* Player didn't press continue -> return cleanly to Title Screen & Attract Mode */
            if (!enter_title_or_attract(false, &schip, &flipped)) break;
            vbl_prev = audio_vbl_count;
            tick = 2;
            continue;
          }
#else
          show_overlay_wait(180, true, WAIT_PLAIN);
          if (want_quit || !(*ciaa_pra & 0x40)) break;
#endif
          if (want_stage >= 1 && want_stage <= 8) {
            ns = want_stage;
            want_stage = 0;
          }
        } else if (was_cl) {
          overlay_draw_stage_clear(cur_stage, read_score_bcd(0));
          audio_play(0x2E); /* real arcade Stage Clear fanfare */
          show_overlay_wait(110, true, WAIT_PLAIN);
        }
#endif
        if (!load_live_stage(ns, kp, false, &schip, &flipped)) break;
        vbl_prev = audio_vbl_count;
        tick = 2;
      }
    }

#if !defined(FIXED_RNG)
    /* Mix raster beam into arcade RNG (kept deterministic in attract mode so arcade demo scripts stay in sync!) */
    if (!attract_mode) oscar_ram[0x1D] ^= (uint8_t)BEAM_LINE();
#endif

    /* Tick 1 (logic only: skips sprites_build & sprite DMA) */
    uint32_t tl0 = clock_tick();
#if defined(CATCHUP)
    /* The picture before stayed up longer than PICTURE_FRAMES: run the game
     * ticks those frames should have had, so a busy scene drops pictures
     * instead of slowing the game down. */
    uint16_t cu_ticks = catchup;
    for (; catchup; catchup--) step_game_tick(tick++, 1);
    uint16_t cu_lines = (uint16_t)(clock_tick() - tl0);
#endif
    step_game_tick(tick++, 1);
    uint16_t lg1 = (uint16_t)(clock_tick() - tl0);

    /* Tick 2 (runs right before drawing so inputs render on THIS picture with 0 extra latency).
     * Arcade post-hit invulnerability blink tests bit 0 of ram[0x43] (30 Hz at 60 fps), which
     * stays stuck even/odd when stepping 2 ticks per 25 fps picture; map bit 0 to (pictures & 1)
     * during Tick 2 so Oscar blinks cleanly at 12.5 Hz while preserving the exact countdown. */
    uint32_t tl1 = clock_tick();
    uint8_t inv_orig = 0;
    if ((oscar_ram[0x7B] & 0x08) && oscar_ram[0x43] >= 2 && oscar_ram[0x43] < 0x1C) {
      inv_orig = oscar_ram[0x43];
      oscar_ram[0x43] = (uint8_t)((inv_orig & ~1U) | (pictures & 1U));
    }
    step_game_tick(tick++, 0);
    if (inv_orig && (oscar_ram[0x7B] & 0x08) && oscar_ram[0x43] < 0x1C) {
      oscar_ram[0x43] = (uint8_t)(inv_orig - 1);
    }
    uint16_t lg2 = (uint16_t)(clock_tick() - tl1);
    uint16_t logic_lines = (uint16_t)(lg1 + lg2);

    uint32_t td0 = clock_tick();
#if !defined(NOHUD)
    hud_sync_ram(oscar_ram);
    if (attract_mode) {
      overlay_hud_attract_banner((uint8_t)((pictures >> 4) & 1));
    }
    hud_draw_limit(12);
#endif
    uint32_t th1 = clock_tick();
    cam_x = (int16_t)oscar_scroll_x;
    cam_y = (int16_t)(oscar_scroll_y + 8);
    uint32_t td2 = clock_tick();
    uint16_t nbobs = sprites_build_live(stage.spr_lut, oscar_ram + 0x3000, oscar_ram[0x40], cam_x, cam_y);
    uint32_t td_conv = clock_tick();
    scene_begin(cam_x, cam_y);
    scene_bobs(live_recs, nbobs);
    scene_end();
    blit_wait();
    uint16_t draw_lines = (uint16_t)(clock_tick() - td0);

    /* Flip on SYNC_LINE once the previous picture has stayed up PICTURE_FRAMES
     * hardware VBlanks (tracked by the 50 Hz audio_vbl_isr counter). */
    uint32_t now = clock_tick();
    uint16_t ready = (uint16_t)(now - flipped);
    uint16_t cur_line = clock_last;
    uint32_t vc = audio_vbl_count;
    if (!((uint32_t)(vc - vbl_prev) >= PICTURE_FRAMES &&
          cur_line >= SYNC_LINE && cur_line <= 300)) {
      while ((uint32_t)(vc - vbl_prev) < PICTURE_FRAMES) {
        uint32_t v2 = audio_vbl_count;
        if (v2 != vc) {
          vc = v2;
          clock_tick();
        }
      }
      now = clock_tick();
      if (!(clock_last >= SYNC_LINE && clock_last <= 300)) {
        wait_line(SYNC_LINE);
        now = clock_tick();
      }
    }
#if !defined(NOHUD)
    hud_flip();
#endif
    scene_flip();

    uint32_t vbl_now = audio_vbl_count;
    uint32_t vbl_dt = vbl_now - vbl_prev;
    vbl_prev = vbl_now;
    vbl_sum += vbl_dt;
    uint16_t n = 0;
    if (vbl_dt >= PICTURE_FRAMES) {
      n = (vbl_dt - PICTURE_FRAMES > 3) ? 3 : (uint16_t)(vbl_dt - PICTURE_FRAMES);
    } else {
      for (uint32_t d = now - flipped; d > PICTURE_FRAMES * FRAME_LINES + FRAME_LINES / 2 && n < 3; d -= FRAME_LINES) n++;
    }
    flipped = now;
#if defined(CATCHUP)
    catchup = n > CATCHUP_MAX ? CATCHUP_MAX : n;
    /* A picture that was late only because of its own extra ticks kept the
     * game on time: asking for more would hold a scene that fits two ticks
     * in two frames at three ticks in three. */
    if (cu_ticks && (uint16_t)(ready - cu_lines) < PICTURE_FRAMES * FRAME_LINES - CATCHUP_MARGIN) {
      catchup = catchup > cu_ticks ? (uint16_t)(catchup - cu_ticks) : 0;
    }
    catchup_sum += catchup;
#endif
    took[n]++;
    pictures++;
    lg1_sum += lg1;
    lg2_sum += lg2;
    hud_sum += (uint16_t)(th1 - td0);
    sprc_sum += (uint16_t)((td_conv - td2) + scene_phase[2]);
    draw_sum += draw_lines;
    for (short p = 0; p < SCENE_PHASES; p++) ph_sum[p] += scene_phase[p];
    bobs_sum += nbobs;
    if (logic_lines > logic_max) logic_max = logic_lines;
    if (draw_lines > draw_max) draw_max = draw_lines;
    if ((uint16_t)(logic_lines + draw_lines) > total_max) total_max = (uint16_t)(logic_lines + draw_lines);
    ready_sum += ready;
#if defined(PROFILE)
    prof_hist[ready >= 1024 ? 63 : ready >> 4]++;
#if defined(PROFILE_FROM)
    if (pictures >= PROFILE_FROM && prof_n < PROF_MAX) {
#else
    if ((ready >= PROFILE_MIN || n) && prof_n < PROF_MAX) {
#endif
      struct ProfRec *r = &prof[prof_n++];
      r->pic = (uint16_t)pictures;
      r->bobs = nbobs;
      r->lg1 = lg1;
      r->lg2 = lg2;
      r->hud = (uint16_t)(th1 - td0);
      r->conv = (uint16_t)(td_conv - td2);
      for (short p = 0; p < SCENE_PHASES; p++) r->ph[p] = scene_phase[p];
      r->ready = ready;
      r->late = n;
    }
#endif

#if defined(FREEZE)
    if (tick >= FREEZE) {
      while (!want_quit && (*ciaa_pra & 0x40)) poll_keyboard();
      break;
    }
#endif
#if defined(TEST_ALL_STAGES)
    stage_pics++;
    stage_bobs += nbobs;
    if (stage_pics >= 60) {
      slog[test_idx].ok = 1;
      slog[test_idx].chip_free = schip.free_loaded;
      slog[test_idx].stage_chip = stage.chip_bytes;
      slog[test_idx].stage_any = stage.any_bytes;
      slog[test_idx].bobs = stage_bobs;
      slog[test_idx].missing = sprites_missing - stage_miss0;
      slog[test_idx].sx = oscar_scroll_x;
      slog[test_idx].sy = oscar_scroll_y;
      slog[test_idx].px = (uint16_t)(((uint16_t)oscar_ram[0x21] << 8) | oscar_ram[0x22]);
      slog[test_idx].py = (uint16_t)(((uint16_t)oscar_ram[0x1E] << 8) | oscar_ram[0x1F]);
      test_idx++;
      if (test_idx >= 8) break;
      stage_pics = 0;
      stage_bobs = 0;
      stage_miss0 = sprites_missing;
      if (!load_live_stage((uint8_t)(test_idx + 1), 0, false, &schip, &flipped)) break;
      vbl_prev = audio_vbl_count;
      tick = 2;
    }
#elif defined(TEST_ATTRACT)
    at_pics++;
    at_bobs += nbobs;
    if (at_pics >= 120) {
      alog[at_idx].ok = 1;
      alog[at_idx].demo_pos = oscar_ram[0x65];
      alog[at_idx].chip_free = schip.free_loaded;
      alog[at_idx].bobs = at_bobs;
      alog[at_idx].missing = sprites_missing - at_miss0;
      alog[at_idx].sx = oscar_scroll_x;
      alog[at_idx].sy = oscar_scroll_y;
      alog[at_idx].px = (uint16_t)(((uint16_t)oscar_ram[0x21] << 8) | oscar_ram[0x22]);
      alog[at_idx].py = (uint16_t)(((uint16_t)oscar_ram[0x1E] << 8) | oscar_ram[0x1F]);
      at_idx++;
      if (at_idx >= 4) break;
      at_pics = 0;
      at_bobs = 0;
      at_miss0 = sprites_missing;
      if (!load_live_stage(attract_stages[at_idx], 0, true, &schip, &flipped)) break;
      vbl_prev = audio_vbl_count;
      tick = 2;
    }
#endif
#if defined(BENCH)
#if !defined(BENCH_PICS)
#define BENCH_PICS 550
#endif
    if (pictures >= BENCH_PICS) break;
#endif
  }

#if defined(PCPROF)
  pcprof_stop();
#endif
  shutdown_display(old_view, old_dma);

  uint32_t chip_playing = AvailMem(MEMF_CHIP);
  stage_unload(&stage);
#if !defined(NOHUD)
  hud_cleanup();
#endif
  scene_cleanup();

#if defined(PCPROF)
  pcprof_write();
#endif
  extern uint32_t sprites_missing;
  FILE *out = fopen("play_result.txt", "w");
  if (out) {
    fprintf(out, "pictures %lu ticks %lu bobs_sum %lu missing_sprites %lu dropped %u audio_triggers %lu\n",
            (unsigned long)pictures, (unsigned long)tick, (unsigned long)bobs_sum,
            (unsigned long)sprites_missing, (unsigned)scene_dropped, (unsigned long)audio_triggers);
    fprintf(out, "took2 %lu took3 %lu took4 %lu took5 %lu vbl_frames %lu\n",
            (unsigned long)took[0], (unsigned long)took[1], (unsigned long)took[2], (unsigned long)took[3],
            (unsigned long)vbl_sum);
#if defined(CATCHUP)
    fprintf(out, "catchup_ticks %lu\n", (unsigned long)catchup_sum);
#endif
    fprintf(out, "logic_avg %lu (t1=%lu t2=%lu) logic_max %u draw_avg %lu draw_max %u ready_avg %lu total_max %u (budget %u)\n",
            pictures ? (unsigned long)((lg1_sum + lg2_sum) / pictures) : 0UL,
            pictures ? (unsigned long)(lg1_sum / pictures) : 0UL,
            pictures ? (unsigned long)(lg2_sum / pictures) : 0UL,
            (unsigned)logic_max,
            pictures ? (unsigned long)(draw_sum / pictures) : 0UL, (unsigned)draw_max,
            pictures ? (unsigned long)(ready_sum / pictures) : 0UL, (unsigned)total_max, (unsigned)BUDGET);
    fprintf(out, "draw_phases avg: hud=%lu tiles=%lu erase=%lu bobs+conv=%lu (scene_bobs=%lu) front=%lu\n",
            pictures ? (unsigned long)(hud_sum / pictures) : 0UL,
            pictures ? (unsigned long)(ph_sum[0] / pictures) : 0UL,
            pictures ? (unsigned long)(ph_sum[1] / pictures) : 0UL,
            pictures ? (unsigned long)(sprc_sum / pictures) : 0UL,
            pictures ? (unsigned long)(ph_sum[2] / pictures) : 0UL,
            pictures ? (unsigned long)(ph_sum[3] / pictures) : 0UL);
    fprintf(out, "chip_before %lu chip_display %lu chip_loaded %lu stage_chip %lu stage_any %lu\n",
            (unsigned long)chip_before, (unsigned long)chip_display, (unsigned long)chip_playing,
            (unsigned long)stage.chip_bytes, (unsigned long)stage.any_bytes);
    fprintf(out, "final_score %02x%02x%02x scroll (%u,%u) player (%u,%u)\n",
            oscar_ram[0], oscar_ram[1], oscar_ram[2], oscar_scroll_x, oscar_scroll_y,
            ((unsigned)oscar_ram[0x21] << 8) | oscar_ram[0x22],
            ((unsigned)oscar_ram[0x1E] << 8) | oscar_ram[0x1F]);
#if defined(PROFILE)
    fprintf(out, "hist16:");
    for (short i = 0; i < 64; i++) fprintf(out, " %u", (unsigned)prof_hist[i]);
    fprintf(out, "\n");
    for (uint16_t i = 0; i < prof_n; i++) {
      const struct ProfRec *r = &prof[i];
      fprintf(out, "prof pic %u bobs %u lg1 %u lg2 %u hud %u conv %u tiles %u erase %u bobs %u front %u ready %u late %u\n",
              (unsigned)r->pic, (unsigned)r->bobs, (unsigned)r->lg1, (unsigned)r->lg2, (unsigned)r->hud,
              (unsigned)r->conv, (unsigned)r->ph[0], (unsigned)r->ph[1], (unsigned)r->ph[2], (unsigned)r->ph[3],
              (unsigned)r->ready, (unsigned)r->late);
    }
#endif
#if defined(TEST_ALL_STAGES)
    for (short i = 0; i < 8; i++) {
      fprintf(out, "stage %d: ok=%u chip_free=%lu stage_chip=%lu stage_any=%lu bobs=%lu missing=%lu scroll=(%u,%u) player=(%u,%u)\n",
              i + 1, (unsigned)slog[i].ok, (unsigned long)slog[i].chip_free,
              (unsigned long)slog[i].stage_chip, (unsigned long)slog[i].stage_any,
              (unsigned long)slog[i].bobs, (unsigned long)slog[i].missing,
              (unsigned)slog[i].sx, (unsigned)slog[i].sy, (unsigned)slog[i].px, (unsigned)slog[i].py);
    }
#elif defined(TEST_ATTRACT)
    for (short i = 0; i < 4; i++) {
      fprintf(out, "attract %d (stage %u): ok=%u demo_pos=$%02X chip_free=%lu bobs=%lu missing=%lu scroll=(%u,%u) player=(%u,%u)\n",
              i, (unsigned)alog[i].stage_num, (unsigned)alog[i].ok, (unsigned)alog[i].demo_pos,
              (unsigned long)alog[i].chip_free, (unsigned long)alog[i].bobs, (unsigned long)alog[i].missing,
              (unsigned)alog[i].sx, (unsigned)alog[i].sy, (unsigned)alog[i].px, (unsigned)alog[i].py);
    }
#endif
    fclose(out);
  }
  if (stage_bad_version) {
    printf("Pack version mismatch: found v%u, expected v%u (repack with 'make clean && make').\n",
           (unsigned)stage_bad_version, (unsigned)stage_want_version);
  }
  return 0;
}
