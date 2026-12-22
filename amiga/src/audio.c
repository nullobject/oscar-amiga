/* 4-channel Amiga Paula arcade SFX + roms/ed12 BGM engine (~5.4 KB Chip RAM, interrupt-free).
 *
 * Channel layout:
 *   AUD0 (L): BGM Bass (32B gritty FM wave)       -- 4th SFX fallback (high prio only)
 *   AUD1 (R): BGM Arp/Harmony (16B 25% pulse)     -- 2nd SFX channel (dynamic steal + handback)
 *   AUD2 (R): BGM Lead Melody (16B brassy FM)     -- 3rd SFX channel (dynamic steal + handback)
 *   AUD3 (L): Dedicated Primary SFX Channel       -- never steals from BGM during normal play!
 *
 * Sound ID mapping and SFX acoustic parameters come from Psycho-Nics Oscar's 6502 sound ROM
 * (roms/ed12: YM2203 SFX + YM3526 BGM). Power-of-2 sample lengths eliminate all 32-bit divides.
 */
#include "audio.h"

#include <clib/exec_protos.h>
#include <exec/memory.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>

#include "bgm_data.h"
#include "common.h"

extern struct Custom custom;

extern volatile uint8_t oscar_snd_q[16];
extern volatile uint8_t oscar_snd_wr;
static uint8_t snd_rd;

uint32_t audio_triggers;

enum SfxId {
  SFX_SHOT_NORM = 0, /* 0x09/0x16: fast downward FM+SSG laser / enemy bullet */
  SFX_SHOT_WAVE,     /* 0x0A: deep sci-fi sweep + rising sub rumble */
  SFX_SHOT_HEAVY,    /* 0x0B: heavy super-rifle detuned dual cannon */
  SFX_GRENADE,       /* 0x0C: low dual punch + crisp noise burst */
  SFX_MISSILE,       /* 0x0D: high-fb FM whoosh + deep sub-bass drop */
  SFX_JUMP,          /* 0x05: 2-stage hydraulic mech jump (click + FM servo) */
  SFX_LAND,          /* 0x06/0x18/0x27: heavy metallic mech stomp / cannon thump */
  SFX_STEP,          /* 0x07/0x08: crisp dual-SSG mech servo step / wall bump */
  SFX_CLANG,         /* 0x10/0x17: sharp metallic armor deflection / laser zap */
  SFX_ENEMY_HIT,     /* 0x14: punchy 2-part FM slap + 3-slot crunch */
  SFX_EXPL_SM,       /* 0x15/0x1C/0x21: 2-stage FM crack + rumble (enemy death) */
  SFX_EXPL_LG,       /* 0x11/0x12/0x20/0x22: massive double-strike / boss roar */
  SFX_WARBLE,        /* 0x1B/0x25: harmonized minor-3rd downward SSG siren */
  SFX_BELL,          /* 0x04/0x0E/0x1D/0x24: bright additive FM bell chime */
  SFX_POWERUP,       /* 0x0F/0x13/0x26: iconic climbing shimmer arpeggio */
  SFX_MEGABOMB,      /* 0x28: rising sci-fi surge + explosive crack */
  SFX_COUNT
};

/* Power-of-2 lengths: total SFX = 5248 B (+ 68 B silence/waves = 5316 B Chip RAM!) */
static const uint8_t sfx_pow[SFX_COUNT] = {
  8,  /* 256:  SFX_SHOT_NORM */
  8,  /* 256:  SFX_SHOT_WAVE */
  9,  /* 512:  SFX_SHOT_HEAVY */
  8,  /* 256:  SFX_GRENADE */
  8,  /* 256:  SFX_MISSILE */
  8,  /* 256:  SFX_JUMP */
  8,  /* 256:  SFX_LAND */
  7,  /* 128:  SFX_STEP */
  8,  /* 256:  SFX_CLANG */
  8,  /* 256:  SFX_ENEMY_HIT */
  9,  /* 512:  SFX_EXPL_SM */
  10, /* 1024: SFX_EXPL_LG */
  8,  /* 256:  SFX_WARBLE */
  8,  /* 256:  SFX_BELL */
  9,  /* 512:  SFX_POWERUP */
  8   /* 256:  SFX_MEGABOMB */
};

#define SILENCE_OFS    0
#define SILENCE_BYTES  4
#define WAVE_BASS_OFS  4
#define WAVE_BASS_LEN  32
#define WAVE_ARP_OFS   36
#define WAVE_ARP_LEN   16
#define WAVE_LEAD_OFS  52
#define WAVE_LEAD_LEN  16
#define SFX_BASE_OFS   68
#define AUDIO_CHIP_BYTES (SFX_BASE_OFS + 5504)

static int8_t *sample_buf;
static uint16_t sfx_ofs[SFX_COUNT];
static uint16_t sfx_len[SFX_COUNT];

static uint8_t ch_ticks[4];
static uint8_t ch_prio[4];
static uint8_t ch_arm_silence[4];
static uint8_t audio_muted;
static uint8_t audio_paused;

/* 3-voice BGM sequencer state (AUD0=Bass, AUD1=Arp, AUD2=Lead) */
struct BgmVoice {
  uint16_t base;
  uint16_t pos;
  uint16_t lp_pos[4];
  uint8_t lp_cnt[4];
  uint8_t lp_sp;
  int16_t rem;
  uint8_t note;
  uint8_t age;
  uint8_t done;
  uint8_t dirty;
};

static int8_t bgm_cur = -1;
static uint16_t bgm_acc;
static struct BgmVoice bgm_v[3];

static const uint16_t bgm_wave_ofs[3] = { WAVE_BASS_OFS, WAVE_ARP_OFS, WAVE_LEAD_OFS };
static const uint16_t bgm_wave_words[3] = { WAVE_BASS_LEN >> 1, WAVE_ARP_LEN >> 1, WAVE_LEAD_LEN >> 1 };
static const uint8_t bgm_vol_hi[3] = { 18, 11, 18 };
static const uint8_t bgm_vol_lo[3] = { 12,  6, 12 };

static const int8_t sin32[32] = {
    0,  25,  49,  71,  90, 106, 117, 125,
  127, 125, 117, 106,  90,  71,  49,  25,
    0, -25, -49, -71, -90,-106,-117,-125,
 -127,-125,-117,-106, -90, -71, -49, -25
};

static int16_t fast_sin(uint16_t ph) {
  return sin32[(ph >> 11) & 31];
}

static int8_t clamp8(int16_t v) {
  if (v > 127) return 127;
  if (v < -127) return -127;
  return (int8_t)v;
}

static uint16_t lfsr_step(uint16_t *st) {
  uint16_t b = (uint16_t)(*st & 1U);
  *st >>= 1;
  if (b) *st ^= 0xB400U;
  return *st;
}

/* Compact table-driven synthesizer for dual-oscillator / FM / noise arcade SFX (zero 32-bit divides!) */
struct SynthSpec {
  uint16_t f1_start;
  int16_t  f1_delta; /* total freq change over sample */
  uint16_t f2_start;
  int16_t  f2_delta;
  uint8_t  mode;     /* 0=dual-sq, 1=FM, 2=sq+noise, 3=lp-noise+sub, 4=bell, 5=jump, 6=expl_lg, 7=arp */
  uint8_t  env_drop; /* 0..120 decay over sample */
};

static const struct SynthSpec sfx_spec[SFX_COUNT] = {
  { 1700, -1500,  880, -700, 0, 116 }, /* SFX_SHOT_NORM: fast downward laser */
  {  920,  -800,  140,  200, 1, 104 }, /* SFX_SHOT_WAVE: deep FM sweep + rising sub */
  { 1400, -1180, 1020, -820, 0, 110 }, /* SFX_SHOT_HEAVY: heavy detuned dual cannon */
  {  340,  -190,  250, -130, 2, 120 }, /* SFX_GRENADE: low punch + crisp noise */
  {  220,  -140,  110,  -60, 3, 116 }, /* SFX_MISSILE: filtered whoosh + sub drop */
  {  260,   160, 1180,    0, 5, 108 }, /* SFX_JUMP: hydraulic click + resonant FM servo */
  {  240,  -150, 1950,    0, 1, 120 }, /* SFX_LAND: heavy metallic mech stomp */
  {  980,  -800,  460, -340, 0, 116 }, /* SFX_STEP: crisp dual-SSG servo click */
  { 2920,     0, 4640,    0, 1, 120 }, /* SFX_CLANG: high metallic armor deflection */
  { 1400,  -800,  620,    0, 2, 120 }, /* SFX_ENEMY_HIT: punchy FM slap + crunch */
  {  780,  -520,  260,    0, 3, 118 }, /* SFX_EXPL_SM: 2-stage crack + rumble */
  {  160,   -40,    0,    0, 6, 124 }, /* SFX_EXPL_LG: double-strike boss catastrophe */
  {  720,  -220,  880, -240, 0,  96 }, /* SFX_WARBLE: minor-3rd downward SSG siren */
  { 1050,   350, 3150, 1050, 4, 108 }, /* SFX_BELL: bright double-strike FM chime */
  {  520,     0,    0,    0, 7,  64 }, /* SFX_POWERUP: climbing shimmer arpeggio */
  {  140,  1100,  420,  600, 2,  96 }  /* SFX_MEGABOMB: rising sci-fi surge + blast */
};

static const uint16_t arp_steps[8] = { 520, 650, 585, 780, 695, 930, 1040, 1310 };

static void synth_samples(void) {
  for (uint16_t i = 0; i < SILENCE_BYTES; i++) sample_buf[i] = 0;

  /* BGM wavetables (64 bytes total) */
  for (uint16_t i = 0; i < WAVE_BASS_LEN; i++) {
    uint16_t p = (uint16_t)(i << 11);
    int16_t v = (int16_t)((fast_sin(p) * 6 + fast_sin((uint16_t)(p * 2)) * 4 +
                           fast_sin((uint16_t)(p * 3)) * 2 + fast_sin((uint16_t)(p * 5))) >> 3);
    sample_buf[WAVE_BASS_OFS + i] = clamp8(v);
  }
  for (uint16_t i = 0; i < WAVE_ARP_LEN; i++) {
    sample_buf[WAVE_ARP_OFS + i] = (i < 4) ? 92 : -46;
  }
  for (uint16_t i = 0; i < WAVE_LEAD_LEN; i++) {
    uint16_t p = (uint16_t)(i << 12);
    int16_t v = (int16_t)((fast_sin(p) * 5 + fast_sin((uint16_t)(p * 2)) * 4 +
                           fast_sin((uint16_t)(p * 3)) * 3 + fast_sin((uint16_t)(p * 4)) * 2) >> 3);
    sample_buf[WAVE_LEAD_OFS + i] = clamp8(v);
  }

  uint16_t ofs = SFX_BASE_OFS;
  for (uint8_t s = 0; s < SFX_COUNT; s++) {
    uint8_t sh = sfx_pow[s];
    uint16_t n = (uint16_t)(1U << sh);
    sfx_ofs[s] = ofs;
    sfx_len[s] = n;
    int8_t *p = sample_buf + ofs;
    ofs = (uint16_t)(ofs + n);

    const struct SynthSpec *sp = &sfx_spec[s];
    uint16_t ph1 = 0, ph2 = 0, rng = (uint16_t)(0x5A3CU + s * 1317U);
    int16_t lp = 0;

    for (uint16_t i = 0; i < n; i++) {
      /* Normalized progress t in 0..255 via pure shift (zero divide!) */
      uint16_t t = (sh >= 8) ? (uint16_t)(i >> (sh - 8)) : (uint16_t)(i << (8 - sh));
      int16_t env = (int16_t)(122 - (((int32_t)t * sp->env_drop) >> 8));
      uint16_t f1 = (uint16_t)(sp->f1_start + (((int32_t)t * sp->f1_delta) >> 8));
      uint16_t f2 = (uint16_t)(sp->f2_start + (((int32_t)t * sp->f2_delta) >> 8));
      int16_t nz = (int16_t)((int8_t)(lfsr_step(&rng) & 0xFF));
      int16_t w = 0;

      switch (sp->mode) {
        case 0: /* dual square / pulse */
          ph1 = (uint16_t)(ph1 + f1);
          ph2 = (uint16_t)(ph2 + f2);
          w = (int16_t)(((ph1 & 0x8000U) ? 62 : -62) + ((ph2 & 0x8000U) ? 54 : -54));
          break;
        case 1: /* 2-op FM */
          ph1 = (uint16_t)(ph1 + f1);
          ph2 = (uint16_t)(ph2 + f2);
          w = fast_sin((uint16_t)(ph1 + (fast_sin(ph2) << 5)));
          break;
        case 2: /* square + crisp noise */
          ph1 = (uint16_t)(ph1 + f1);
          ph2 = (uint16_t)(ph2 + f2);
          w = (int16_t)(((ph1 & 0x8000U) ? 52 : -52) + ((ph2 & 0x8000U) ? 32 : -32) + (nz >> 1));
          break;
        case 3: /* low-pass noise + sub oscillator */
          ph1 = (uint16_t)(ph1 + f1);
          lp = (int16_t)((lp * 3 + nz) >> 2);
          w = (int16_t)(lp + ((ph1 & 0x8000U) ? 54 : -54));
          break;
        case 4: { /* double-strike additive FM bell */
          uint8_t sec = (t >= 80) ? 1 : 0;
          ph1 = (uint16_t)(ph1 + (sec ? 1400 : 1050));
          ph2 = (uint16_t)(ph2 + (sec ? 4200 : 3150));
          uint16_t st = sec ? (uint16_t)(t - 80) : (uint16_t)(t * 2);
          env = (int16_t)(122 - ((st * 110) >> 8));
          if (env < 0) env = 0;
          w = (int16_t)((fast_sin(ph1) * 3 + fast_sin(ph2)) >> 2);
          break;
        }
        case 5: /* 2-stage hydraulic mech jump */
          if (t < 48) {
            ph1 = (uint16_t)(ph1 + 920 + (t << 3));
            w = fast_sin(ph1);
          } else {
            ph1 = (uint16_t)(ph1 + f1);
            ph2 = (uint16_t)(ph2 + f2);
            w = fast_sin((uint16_t)(ph1 + (fast_sin(ph2) << 6)));
          }
          break;
        case 6: { /* double-strike quadratic boss catastrophe */
          uint16_t rem = (uint16_t)(256 - t);
          env = (int16_t)((((uint32_t)rem * rem) >> 9));
          if (t < 24) env = 126;
          else if (t >= 56 && t < 78) env = 112;
          ph1 = (uint16_t)(ph1 + f1);
          lp = (int16_t)((lp * 3 + nz) >> 2);
          w = (int16_t)(lp + ((ph1 & 0x8000U) ? 52 : -52));
          break;
        }
        case 7: { /* 8-step climbing shimmer arpeggio */
          uint16_t st = arp_steps[(t >> 5) & 7];
          ph1 = (uint16_t)(ph1 + st);
          ph2 = (uint16_t)(ph2 + st + (st >> 1));
          w = (int16_t)((((ph1 & 0xC000U) == 0) ? 68 : -34) + (fast_sin(ph2) >> 1));
          break;
        }
      }
      p[i] = clamp8((int16_t)((w * env) >> 7));
    }
  }
}

static void bgm_silence_hw(void) {
  for (uint8_t v = 0; v < 3; v++) {
    if (ch_ticks[v] == 0) {
      custom.dmacon = (uint16_t)(1U << v);
      custom.aud[v].ac_vol = 0;
    }
  }
}

static void bgm_stop(void) {
  bgm_cur = -1;
  for (uint8_t v = 0; v < 3; v++) {
    bgm_v[v].done = 1;
    bgm_v[v].note = 0;
    bgm_v[v].dirty = 0;
  }
  bgm_silence_hw();
}

static void bgm_start_cmd(uint8_t cmd) {
  int8_t idx = -1;
  for (uint8_t i = 0; i < BGM_SONG_COUNT; i++) {
    if (bgm_songs[i].cmd == cmd) {
      idx = (int8_t)i;
      break;
    }
  }
  if (idx < 0) return;

  bgm_cur = idx;
  bgm_acc = 0;
  for (uint8_t v = 0; v < 3; v++) {
    bgm_v[v].base = bgm_songs[idx].voice_ofs[v];
    bgm_v[v].pos = 0;
    bgm_v[v].lp_sp = 0;
    bgm_v[v].rem = 0;
    bgm_v[v].note = 0;
    bgm_v[v].age = 0;
    bgm_v[v].done = 0;
    bgm_v[v].dirty = 1;
  }
  audio_triggers++;
}

static void bgm_voice_advance(uint8_t v, uint8_t subticks) {
  struct BgmVoice *bv = &bgm_v[v];
  if (bv->done) return;

  bv->rem = (int16_t)(bv->rem - subticks);
  if (bv->age < 255) bv->age++;

  uint8_t guard = 0;
  while (bv->rem <= 0 && guard < 16) {
    guard++;
    uint8_t op = bgm_blob[bv->base + bv->pos++];
    if (op == 0xFF) {
      bv->done = 1;
      bv->note = 0;
      bv->dirty = 1;
      return;
    }
    if (op == 0xFE) {
      uint8_t hi = bgm_blob[bv->base + bv->pos++];
      uint8_t lo = bgm_blob[bv->base + bv->pos++];
      bv->pos = (uint16_t)(((uint16_t)hi << 8) | lo);
      bv->lp_sp = 0;
      continue;
    }
    if (op == 0xFC) {
      uint8_t cnt = bgm_blob[bv->base + bv->pos++];
      if (bv->lp_sp < 4) {
        bv->lp_pos[bv->lp_sp] = bv->pos;
        bv->lp_cnt[bv->lp_sp] = cnt;
        bv->lp_sp++;
      }
      continue;
    }
    if (op == 0xFD) {
      if (bv->lp_sp > 0) {
        uint8_t top = (uint8_t)(bv->lp_sp - 1);
        if (--bv->lp_cnt[top] > 0) {
          bv->pos = bv->lp_pos[top];
        } else {
          bv->lp_sp--;
        }
      }
      continue;
    }
    uint8_t dur = bgm_blob[bv->base + bv->pos++];
    bv->note = op;
    bv->age = 0;
    bv->rem = (int16_t)(bv->rem + dur);
    bv->dirty = 1;
  }
}

static void bgm_apply_hw(void) {
  if (bgm_cur < 0 || audio_muted || audio_paused || !sample_buf) return;

  for (uint8_t v = 0; v < 3; v++) {
    if (ch_ticks[v] > 0) continue;
    struct BgmVoice *bv = &bgm_v[v];
    if (bv->note == 0 || bv->note >= 96) {
      if (bv->dirty) {
        custom.aud[v].ac_vol = 0;
        bv->dirty = 0;
      }
      continue;
    }
    uint8_t vol = (bv->age < 3) ? bgm_vol_hi[v] : bgm_vol_lo[v];
    if (bv->dirty) {
      uint16_t per = bgm_per16[bv->note];
      if (v == 0) per >>= 1;
      if (per < 124) per = 124;
      custom.aud[v].ac_ptr = (UWORD *)(sample_buf + bgm_wave_ofs[v]);
      custom.aud[v].ac_len = (UWORD)bgm_wave_words[v];
      custom.aud[v].ac_per = (UWORD)per;
      custom.aud[v].ac_vol = (UWORD)vol;
      custom.dmacon = (UWORD)(DMAF_SETCLR | (1U << v));
      bv->dirty = 0;
    } else {
      custom.aud[v].ac_vol = (UWORD)vol;
    }
  }
}

bool audio_init(void) {
  sample_buf = AllocMem(AUDIO_CHIP_BYTES, MEMF_CHIP | MEMF_CLEAR);
  if (!sample_buf) return false;
  synth_samples();
  snd_rd = oscar_snd_wr;
  audio_muted = 0;
  audio_paused = 0;
  audio_triggers = 0;
  bgm_cur = -1;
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
  bgm_stop();
}

void audio_pause(bool paused) {
  audio_paused = paused ? 1 : 0;
  if (audio_paused) {
    custom.dmacon = DMAF_AUD0 | DMAF_AUD1 | DMAF_AUD2 | DMAF_AUD3;
    for (uint8_t c = 0; c < 4; c++) custom.aud[c].ac_vol = 0;
  } else if (!audio_muted && bgm_cur >= 0) {
    for (uint8_t v = 0; v < 3; v++) bgm_v[v].dirty = 1;
    bgm_apply_hw();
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
  if (audio_muted) {
    custom.dmacon = DMAF_AUD0 | DMAF_AUD1 | DMAF_AUD2 | DMAF_AUD3;
    for (uint8_t c = 0; c < 4; c++) {
      custom.aud[c].ac_vol = 0;
      ch_ticks[c] = 0;
      ch_prio[c] = 0;
      ch_arm_silence[c] = 0;
    }
  } else if (!audio_paused && bgm_cur >= 0) {
    for (uint8_t v = 0; v < 3; v++) bgm_v[v].dirty = 1;
    bgm_apply_hw();
  }
  return audio_muted != 0;
}

static void start_sfx(enum SfxId id, uint16_t period, uint16_t vol, uint8_t dur_pics, uint8_t prio) {
  if (!sample_buf || audio_muted || audio_paused) return;

  static const uint8_t pref[4] = { 3, 1, 2, 0 };
  uint8_t best = 3;
  bool found_free = false;
  bool was_bgm = false;

  for (uint8_t k = 0; k < 4; k++) {
    uint8_t c = pref[k];
    if (ch_ticks[c] == 0) {
      if (c < 3 && prio < 2 && bgm_cur >= 0) continue;
      best = c;
      found_free = true;
      was_bgm = (c < 3 && bgm_cur >= 0);
      break;
    }
  }

  if (!found_free) {
    if (prio == 0) return;
    best = 3;
    for (uint8_t k = 0; k < 4; k++) {
      uint8_t c = pref[k];
      if (ch_prio[c] < ch_prio[best] || (ch_prio[c] == ch_prio[best] && ch_ticks[c] < ch_ticks[best])) {
        best = c;
      }
    }
    if (ch_prio[best] > prio) return;
  }

  uint16_t bit = (uint16_t)(1U << best);
  if (!found_free || was_bgm) {
    custom.dmacon = bit;
    custom.aud[best].ac_vol = 0;
    uint16_t l0 = BEAM_LINE();
    while (BEAM_LINE() == l0) continue;
  }

  custom.aud[best].ac_ptr = (UWORD *)(sample_buf + sfx_ofs[id]);
  custom.aud[best].ac_len = (UWORD)(sfx_len[id] >> 1);
  custom.aud[best].ac_per = (UWORD)(period << 1);
  custom.aud[best].ac_vol = (UWORD)vol;
  custom.dmacon = (UWORD)(DMAF_SETCLR | bit);

  ch_ticks[best] = dur_pics;
  ch_prio[best] = prio;
  ch_arm_silence[best] = 1;
  audio_triggers++;
}

/* Compact lookup table for $3D80 SFX commands 0x04..0x28 (37 entries * 5 bytes = 185 bytes!) */
struct SfxCmd {
  uint8_t sfx_id;
  uint8_t per_div4;
  uint8_t vol;
  uint8_t dur;
  uint8_t prio;
};

static const struct SfxCmd sfx_cmd_tab[37] = {
  { SFX_BELL,      65, 60,  6, 7 }, /* 0x04 Coin Insert */
  { SFX_JUMP,      85, 56,  5, 3 }, /* 0x05 Player Hydraulic Jump */
  { SFX_LAND,     105, 52,  5, 2 }, /* 0x06 Player Heavy Land */
  { SFX_STEP,      90, 22,  2, 0 }, /* 0x07 Player Mech Step */
  { SFX_STEP,     115, 26,  2, 0 }, /* 0x08 Player Wall-Bump */
  { SFX_SHOT_NORM, 65, 58,  3, 4 }, /* 0x09 Player Normal Shot */
  { SFX_SHOT_WAVE, 80, 62,  5, 4 }, /* 0x0A Player Wave Shot */
  { SFX_SHOT_HEAVY,85, 64,  7, 5 }, /* 0x0B Player Super Rifle */
  { SFX_GRENADE,   85, 62,  5, 5 }, /* 0x0C Grenade Launch */
  { SFX_MISSILE,   95, 62,  5, 5 }, /* 0x0D Missile Launch */
  { SFX_BELL,      72, 62,  4, 6 }, /* 0x0E Pickup Collect */
  { SFX_POWERUP,   80, 64,  9, 8 }, /* 0x0F Weapon Power-Up */
  { SFX_CLANG,     62, 58,  3, 4 }, /* 0x10 Armor Deflect Clank */
  { SFX_EXPL_LG,   90, 62,  9, 7 }, /* 0x11 Helper Destroyed */
  { SFX_EXPL_LG,  120, 64, 16, 9 }, /* 0x12 Player Death Explosion */
  { SFX_POWERUP,   60, 64, 10, 9 }, /* 0x13 1-UP Extra Life */
  { SFX_ENEMY_HIT, 70, 58,  3, 4 }, /* 0x14 Enemy Hit / Damaged */
  { SFX_EXPL_SM,   95, 58,  6, 4 }, /* 0x15 Shot Wall Impact */
  { SFX_SHOT_NORM,105, 44,  3, 2 }, /* 0x16 Enemy Bullet */
  { SFX_CLANG,     85, 48,  4, 2 }, /* 0x17 Enemy Laser Zap */
  { SFX_LAND,      95, 54,  5, 3 }, /* 0x18 Enemy Heavy Cannon */
  { SFX_ENEMY_HIT, 80, 42,  3, 2 }, /* 0x19 (unused) */
  { SFX_WARBLE,   100, 42,  4, 2 }, /* 0x1A (unused) */
  { SFX_WARBLE,    90, 52,  6, 3 }, /* 0x1B Enemy Homing Plasma */
  { SFX_EXPL_SM,  110, 62,  6, 5 }, /* 0x1C Enemy Bomb Explosion */
  { SFX_BELL,      85, 64,  7, 7 }, /* 0x1D Special Capsule / Medal */
  { SFX_ENEMY_HIT, 85, 42,  4, 2 }, /* 0x1E (unused) */
  { SFX_EXPL_SM,   90, 46,  5, 2 }, /* 0x1F (unused) */
  { SFX_EXPL_LG,   85, 64, 10, 7 }, /* 0x20 Enemy Death (Medium) */
  { SFX_EXPL_SM,   85, 64,  8, 6 }, /* 0x21 Enemy Death (Small) */
  { SFX_EXPL_LG,  115, 64, 16, 9 }, /* 0x22 Large / Boss Explosion */
  { SFX_LAND,     110, 46,  4, 2 }, /* 0x23 (unused) */
  { SFX_BELL,      52, 52,  2, 4 }, /* 0x24 Bonus Tally Tick */
  { SFX_WARBLE,    65, 52,  5, 3 }, /* 0x25 Enemy Beam Drone */
  { SFX_POWERUP,  105, 62,  8, 6 }, /* 0x26 Helper PCU Dock */
  { SFX_LAND,     120, 60,  7, 4 }, /* 0x27 Bouncing Boulder Thud */
  { SFX_MEGABOMB,  85, 64,  8, 8 }  /* 0x28 Mega-Bomb Screen Clear */
};

void audio_play(uint8_t id) {
  if (!sample_buf || id == 0) return;
  if (id == 0x01) {
    audio_stop();
    return;
  }
  if (id == 0x02) {
    for (uint8_t c = 0; c < 4; c++) {
      if (ch_ticks[c] > 0) {
        custom.dmacon = (uint16_t)(1U << c);
        custom.aud[c].ac_vol = 0;
        ch_ticks[c] = 0;
        ch_prio[c] = 0;
        ch_arm_silence[c] = 0;
        if (c < 3 && bgm_cur >= 0) bgm_v[c].dirty = 1;
      }
    }
    return;
  }
  if (id == 0x03) {
    bgm_stop();
    return;
  }
  if (id >= 0x04 && id <= 0x28) {
    const struct SfxCmd *sc = &sfx_cmd_tab[id - 0x04];
    start_sfx((enum SfxId)sc->sfx_id, (uint16_t)sc->per_div4 << 2, sc->vol, sc->dur, sc->prio);
    return;
  }
  if (id >= 0x29 && id <= 0x32) {
    bgm_start_cmd(id);
  }
}

void audio_update(void) {
  if (!sample_buf) {
    snd_rd = oscar_snd_wr;
    return;
  }

  for (uint8_t c = 0; c < 4; c++) {
    if (ch_arm_silence[c]) {
      custom.aud[c].ac_ptr = (UWORD *)(sample_buf + SILENCE_OFS);
      custom.aud[c].ac_len = (UWORD)(SILENCE_BYTES >> 1);
      ch_arm_silence[c] = 0;
    }
    if (ch_ticks[c] > 0) {
      ch_ticks[c]--;
      if (ch_ticks[c] == 0) {
        ch_prio[c] = 0;
        custom.dmacon = (uint16_t)(1U << c);
        custom.aud[c].ac_vol = 0;
        if (c < 3 && bgm_cur >= 0) bgm_v[c].dirty = 1;
      }
    }
  }

  uint8_t wr = oscar_snd_wr;
  while (snd_rd != wr) {
    uint8_t id = oscar_snd_q[snd_rd];
    snd_rd = (uint8_t)((snd_rd + 1) & 15);
    audio_play(id);
  }

  if (bgm_cur >= 0 && !audio_paused) {
    bgm_acc = (uint16_t)(bgm_acc + bgm_songs[bgm_cur].step_q8);
    uint8_t sub = (uint8_t)(bgm_acc >> 8);
    bgm_acc &= 0xFF;
    if (sub > 0) {
      for (uint8_t v = 0; v < 3; v++) bgm_voice_advance(v, sub);
      if (bgm_v[0].done && bgm_v[1].done && bgm_v[2].done) bgm_cur = -1;
    }
    bgm_apply_hw();
  }
}
