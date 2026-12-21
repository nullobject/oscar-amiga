/* 4-channel Amiga Paula procedural SFX engine (interrupt-free, ~5 KB Chip RAM).
 *
 * Uses the classic Paula hardware one-shot silence-loop technique: when a sound
 * starts on a channel, DMA is enabled for the sample; on the next raster/picture
 * tick the channel's next pointer/length is pointed at a 4-byte zero silence
 * buffer so Paula plays the sample exactly once and transitions cleanly to
 * silence with zero clicks and zero CPU interrupts.
 */
#include "audio.h"

#include <clib/exec_protos.h>
#include <exec/memory.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>

#include "common.h"

extern struct Custom custom;

/* Sound queue populated by _oscar_push_sound in game_rt.s on writes to $3D80 */
extern volatile uint8_t oscar_snd_q[16];
extern volatile uint8_t oscar_snd_wr;
static uint8_t snd_rd;

uint32_t audio_triggers;

enum SfxId {
  SFX_SHOT = 0,
  SFX_MISSILE,
  SFX_JUMP,
  SFX_HIT,
  SFX_EXPL_SM,
  SFX_EXPL_LG,
  SFX_PICKUP,
  SFX_MENU,
  SFX_FANFARE,
  SFX_COUNT
};

struct SfxDef {
  uint16_t offset; /* byte offset in sample_buf */
  uint16_t bytes;  /* length in bytes (even) */
};

/* Total Chip RAM: 4 (silence) + 256 + 512 + 384 + 256 + 768 + 1280 + 512 + 128 + 1024 = 5124 B */
static const uint16_t sfx_lens[SFX_COUNT] = {
  256,  /* SFX_SHOT */
  512,  /* SFX_MISSILE */
  384,  /* SFX_JUMP */
  256,  /* SFX_HIT */
  768,  /* SFX_EXPL_SM */
  1280, /* SFX_EXPL_LG */
  512,  /* SFX_PICKUP */
  128,  /* SFX_MENU */
  1024  /* SFX_FANFARE */
};

#define SILENCE_BYTES 4
#define AUDIO_CHIP_BYTES (SILENCE_BYTES + 256 + 512 + 384 + 256 + 768 + 1280 + 512 + 128 + 1024)

static int8_t *sample_buf;
static struct SfxDef sfx[SFX_COUNT];
static uint8_t ch_ticks[4];
static uint8_t ch_prio[4];
static uint8_t ch_arm_silence[4];
static uint8_t audio_muted;

/* Simple 16-bit Galois LFSR for crisp arcade noise */
static uint16_t lfsr_step(uint16_t *st) {
  uint16_t b = (uint16_t)(*st & 1U);
  *st >>= 1;
  if (b) *st ^= 0xB400U;
  return *st;
}

static void synth_samples(void) {
  for (uint16_t i = 0; i < SILENCE_BYTES; i++) sample_buf[i] = 0;

  uint16_t ofs = SILENCE_BYTES;
  for (uint8_t s = 0; s < SFX_COUNT; s++) {
    sfx[s].offset = ofs;
    sfx[s].bytes = sfx_lens[s];
    ofs = (uint16_t)(ofs + sfx_lens[s]);
  }

  /* 0: SFX_SHOT -- fast downward laser/pulse chirp */
  {
    int8_t *p = sample_buf + sfx[SFX_SHOT].offset;
    uint16_t n = sfx[SFX_SHOT].bytes;
    uint16_t ph = 0;
    for (uint16_t i = 0; i < n; i++) {
      uint16_t freq = (uint16_t)((520 - ((uint32_t)i * 360) / n) * 2);
      ph = (uint16_t)(ph + freq);
      int16_t env = (int16_t)(112 - ((uint32_t)i * 112) / n);
      int16_t v = (ph & 0x8000U) ? env : -env;
      p[i] = (int8_t)v;
    }
  }

  /* 1: SFX_MISSILE -- punchy low whoosh + noise burst */
  {
    int8_t *p = sample_buf + sfx[SFX_MISSILE].offset;
    uint16_t n = sfx[SFX_MISSILE].bytes;
    uint16_t rng = 0xACE1U, ph = 0;
    int16_t lp = 0;
    for (uint16_t i = 0; i < n; i++) {
      uint16_t freq = (uint16_t)((180 - ((uint32_t)i * 110) / n) * 2);
      ph = (uint16_t)(ph + freq);
      int16_t env = (int16_t)(115 - ((uint32_t)i * 115) / n);
      int16_t nz = (int16_t)((int8_t)(lfsr_step(&rng) & 0xFF));
      lp = (int16_t)((lp * 3 + nz) >> 2);
      int16_t sq = (ph & 0x8000U) ? 64 : -64;
      int16_t v = (int16_t)(((lp + sq) * env) >> 7);
      if (v > 127) v = 127;
      if (v < -127) v = -127;
      p[i] = (int8_t)v;
    }
  }

  /* 2: SFX_JUMP -- rising arcade pitch sweep */
  {
    int8_t *p = sample_buf + sfx[SFX_JUMP].offset;
    uint16_t n = sfx[SFX_JUMP].bytes;
    uint16_t ph = 0;
    for (uint16_t i = 0; i < n; i++) {
      uint16_t freq = (uint16_t)((140 + ((uint32_t)i * 340) / n) * 2);
      ph = (uint16_t)(ph + freq);
      int16_t env = (int16_t)(96 - ((uint32_t)i * 80) / n);
      /* 25% duty pulse sounds classic 80s arcade */
      int16_t v = ((ph & 0xC000U) == 0) ? env : (int16_t)(-env / 2);
      p[i] = (int8_t)v;
    }
  }

  /* 3: SFX_HIT -- metallic clank / enemy impact */
  {
    int8_t *p = sample_buf + sfx[SFX_HIT].offset;
    uint16_t n = sfx[SFX_HIT].bytes;
    uint16_t p1 = 0, p2 = 0;
    for (uint16_t i = 0; i < n; i++) {
      p1 = (uint16_t)(p1 + 1560);
      p2 = (uint16_t)(p2 + 2474);
      int16_t env = (int16_t)(120 - ((uint32_t)i * 120) / n);
      int16_t w = ((p1 ^ p2) & 0x8000U) ? env : -env;
      p[i] = (int8_t)w;
    }
  }

  /* 4: SFX_EXPL_SM -- crisp white/pink noise burst */
  {
    int8_t *p = sample_buf + sfx[SFX_EXPL_SM].offset;
    uint16_t n = sfx[SFX_EXPL_SM].bytes;
    uint16_t rng = 0x5A3CU;
    int16_t lp = 0;
    for (uint16_t i = 0; i < n; i++) {
      int16_t env = (int16_t)(124 - ((uint32_t)i * 124) / n);
      int16_t nz = (int16_t)((int8_t)(lfsr_step(&rng) & 0xFF));
      lp = (int16_t)((lp + nz) >> 1);
      int16_t v = (int16_t)((lp * env) >> 7);
      p[i] = (int8_t)v;
    }
  }

  /* 5: SFX_EXPL_LG -- deep rumbling boss/player explosion */
  {
    int8_t *p = sample_buf + sfx[SFX_EXPL_LG].offset;
    uint16_t n = sfx[SFX_EXPL_LG].bytes;
    uint16_t rng = 0x91D3U, ph = 0;
    int16_t lp = 0;
    for (uint16_t i = 0; i < n; i++) {
      uint16_t rem = (uint16_t)(n - i);
      int16_t env = (int16_t)(((uint32_t)rem * rem * 126) / ((uint32_t)n * n));
      if (i < 64) env = 126;
      ph = (uint16_t)(ph + 128);
      int16_t nz = (int16_t)((int8_t)(lfsr_step(&rng) & 0xFF));
      lp = (int16_t)((lp * 3 + nz) >> 2);
      int16_t sub = (ph & 0x8000U) ? 48 : -48;
      int16_t v = (int16_t)(((lp + sub) * env) >> 7);
      if (v > 127) v = 127;
      if (v < -127) v = -127;
      p[i] = (int8_t)v;
    }
  }

  /* 6: SFX_PICKUP -- bright 3-note ascending arpeggio */
  {
    static const uint16_t notes[3] = {420, 530, 668};
    int8_t *p = sample_buf + sfx[SFX_PICKUP].offset;
    uint16_t n = sfx[SFX_PICKUP].bytes;
    uint16_t ph = 0;
    for (uint16_t i = 0; i < n; i++) {
      uint8_t step = (uint8_t)((i * 3) / n);
      if (step > 2) step = 2;
      ph = (uint16_t)(ph + notes[step] * 2);
      int16_t env = (int16_t)(108 - ((uint32_t)i * 70) / n);
      int16_t v = (ph & 0x8000U) ? env : -env;
      p[i] = (int8_t)v;
    }
  }

  /* 7: SFX_MENU -- short crisp UI blip */
  {
    int8_t *p = sample_buf + sfx[SFX_MENU].offset;
    uint16_t n = sfx[SFX_MENU].bytes;
    uint16_t ph = 0;
    for (uint16_t i = 0; i < n; i++) {
      ph = (uint16_t)(ph + 1760);
      int16_t env = (int16_t)(96 - ((uint32_t)i * 96) / n);
      p[i] = (int8_t)((ph & 0x8000U) ? env : -env);
    }
  }

  /* 8: SFX_FANFARE -- 4-note arcade fanfare (1-UP / stage clear / boss alert) */
  {
    static const uint16_t notes[4] = {330, 415, 494, 660};
    int8_t *p = sample_buf + sfx[SFX_FANFARE].offset;
    uint16_t n = sfx[SFX_FANFARE].bytes;
    uint16_t ph = 0;
    for (uint16_t i = 0; i < n; i++) {
      uint8_t step = (uint8_t)((i * 4) / n);
      if (step > 3) step = 3;
      ph = (uint16_t)(ph + notes[step] * 2);
      int16_t env = (int16_t)(112 - ((uint32_t)i * 64) / n);
      p[i] = (int8_t)(((ph & 0xC000U) == 0) ? env : -env / 2);
    }
  }
}

bool audio_init(void) {
  sample_buf = AllocMem(AUDIO_CHIP_BYTES, MEMF_CHIP | MEMF_CLEAR);
  if (!sample_buf) return false;
  synth_samples();
  snd_rd = oscar_snd_wr;
  audio_muted = 0;
  audio_triggers = 0;
  for (uint8_t c = 0; c < 4; c++) {
    ch_ticks[c] = 0;
    ch_prio[c] = 0;
    ch_arm_silence[c] = 0;
  }
  audio_stop();
  return true;
}

void audio_stop(void) {
  custom.dmacon = DMAF_AUD0 | DMAF_AUD1 | DMAF_AUD2 | DMAF_AUD3;
  for (uint8_t c = 0; c < 4; c++) {
    custom.aud[c].ac_vol = 0;
    ch_ticks[c] = 0;
    ch_prio[c] = 0;
    ch_arm_silence[c] = 0;
  }
}

void audio_cleanup(void) {
  audio_stop();
  if (sample_buf) {
    FreeMem(sample_buf, AUDIO_CHIP_BYTES);
    sample_buf = NULL;
  }
}

bool audio_toggle_mute(void) {
  audio_muted ^= 1;
  if (audio_muted) audio_stop();
  return audio_muted != 0;
}

static void start_sfx(enum SfxId id, uint16_t period, uint16_t vol, uint8_t dur_pics, uint8_t prio) {
  if (!sample_buf || audio_muted) return;

  /* Choose a free channel, or steal the lowest-priority (or shortest-remaining) channel */
  uint8_t best = 0;
  bool stealing = true;
  for (uint8_t c = 0; c < 4; c++) {
    if (ch_ticks[c] == 0) {
      best = c;
      stealing = false;
      break;
    }
    if (ch_prio[c] < ch_prio[best] || (ch_prio[c] == ch_prio[best] && ch_ticks[c] < ch_ticks[best])) {
      best = c;
    }
  }
  /* Never steal an active channel for low-priority sounds (e.g. footsteps prio 0) or higher-prio active SFX */
  if (stealing && (prio == 0 || ch_prio[best] > prio)) return;

  uint16_t bit = (uint16_t)(1U << best);
  if (stealing) {
    /* Only busy-wait 1 raster line when actually stealing an active DMA channel */
    custom.dmacon = bit;
    custom.aud[best].ac_vol = 0;
    uint16_t l0 = BEAM_LINE();
    while (BEAM_LINE() == l0) continue;
  }

  custom.aud[best].ac_ptr = (UWORD *)(sample_buf + sfx[id].offset);
  custom.aud[best].ac_len = (UWORD)(sfx[id].bytes >> 1);
  custom.aud[best].ac_per = (UWORD)(period << 1);
  custom.aud[best].ac_vol = (UWORD)vol;
  custom.dmacon = (UWORD)(DMAF_SETCLR | bit);

  ch_ticks[best] = dur_pics;
  ch_prio[best] = prio;
  ch_arm_silence[best] = 1;
  audio_triggers++;
}

void audio_play(uint8_t id) {
  if (!sample_buf || id == 0) return;
  if (id == 0x01) {
    audio_stop();
    return;
  }
  switch (id) {
    case 0x05: /* Jump */
      start_sfx(SFX_JUMP, 340, 44, 4, 2);
      break;
    case 0x06: /* Land thud */
      start_sfx(SFX_HIT, 620, 28, 2, 1);
      break;
    case 0x07:
    case 0x08: /* Footstep tick (subtle) */
      start_sfx(SFX_MENU, 520, 14, 1, 0);
      break;
    case 0x09: /* Player shot */
    case 0x0A:
    case 0x0B:
      start_sfx(SFX_SHOT, (uint16_t)(280 + (id - 0x09) * 35), 48, 3, 3);
      break;
    case 0x0C: /* Grenade / Missile */
    case 0x0D:
      start_sfx(SFX_MISSILE, (uint16_t)(360 + (id - 0x0C) * 50), 54, 5, 4);
      break;
    case 0x0F: /* Player damaged / shield hit */
      start_sfx(SFX_EXPL_SM, 320, 58, 6, 6);
      break;
    case 0x10: /* Enemy hit / clank */
    case 0x14:
      start_sfx(SFX_HIT, 260, 42, 2, 3);
      break;
    case 0x11: /* Player death / huge blast */
    case 0x12:
      start_sfx(SFX_EXPL_LG, 460, 64, 14, 8);
      break;
    case 0x13: /* 1-UP extra life */
      start_sfx(SFX_FANFARE, 280, 60, 10, 9);
      break;
    case 0x15: /* Small explosion */
      start_sfx(SFX_EXPL_SM, 380, 52, 6, 5);
      break;
    case 0x16: /* Enemy shot */
    case 0x17:
    case 0x18:
      start_sfx(SFX_SHOT, (uint16_t)(420 + (id - 0x16) * 40), 34, 3, 2);
      break;
    case 0x1B: /* Big explosion / boss hit */
    case 0x1C:
      start_sfx(SFX_EXPL_LG, 420, 62, 12, 7);
      break;
    case 0x1D: /* Pickup / power-up */
    case 0x28:
      start_sfx(SFX_PICKUP, 300, 56, 6, 6);
      break;
    case 0x20: /* Weapon menu cursor / select */
    case 0x21:
      start_sfx(SFX_MENU, (id == 0x21) ? 240 : 320, 46, 2, 5);
      break;
    case 0x25: /* Boss special / roar / shield */
    case 0x26:
    case 0x27:
      start_sfx(SFX_MISSILE, 480, 56, 7, 5);
      break;
    case 0x30: /* Stage clear / Game over jingle */
      start_sfx(SFX_FANFARE, 360, 60, 12, 9);
      break;
    case 0x31: /* Boss warning */
    case 0x32:
      start_sfx(SFX_FANFARE, 520, 60, 12, 9);
      break;
    default:
      if (id < 0x40) start_sfx(SFX_HIT, 340, 36, 3, 2);
      break;
  }
}

void audio_update(void) {
  if (!sample_buf) {
    snd_rd = oscar_snd_wr;
    return;
  }

  /* 1. Arm hardware silence loop on channels started last picture, and expire finished channels */
  for (uint8_t c = 0; c < 4; c++) {
    if (ch_arm_silence[c]) {
      custom.aud[c].ac_ptr = (UWORD *)sample_buf; /* 4-byte zero silence buffer */
      custom.aud[c].ac_len = (UWORD)(SILENCE_BYTES >> 1);
      ch_arm_silence[c] = 0;
    }
    if (ch_ticks[c] > 0) {
      ch_ticks[c]--;
      if (ch_ticks[c] == 0) {
        custom.dmacon = (uint16_t)(1U << c);
        custom.aud[c].ac_vol = 0;
        ch_prio[c] = 0;
      }
    }
  }

  /* 2. Drain any new Oscar sound IDs queued during the last 2 game ticks */
  uint8_t wr = oscar_snd_wr;
  uint8_t guard = 16;
  while (snd_rd != wr && guard--) {
    uint8_t id = oscar_snd_q[snd_rd & 15];
    snd_rd = (uint8_t)((snd_rd + 1) & 15);
    audio_play(id);
  }
}
