/* 4-channel Amiga Paula arcade SFX + roms/ed12 BGM engine (zero-copy Chip RAM,
 * 50 Hz Level-3 VERTB ISR, zero busy-waits).
 *
 * Channel layout (balanced Amiga Paula L/R stereo):
 *   AUD0 (L): BGM Lead Melody (YM3526 OPL wave)   -- 3rd SFX channel (prio >= 6 only, dynamic handback)
 *   AUD1 (R): BGM Bass (YM3526 OPL 2-stage wave)  -- 4th SFX fallback (prio >= 8 only)
 *   AUD2 (R): BGM Arp/Harmony (YM3526 OPL wave)   -- 2nd SFX channel (prio >= 2, dynamic handback)
 *   AUD3 (L): Dedicated Primary SFX Channel       -- any SFX (never touches BGM)
 *
 * SFX PCM samples (YM2203) and BGM per-patch 2-stage Attack/Sustain wavetables (YM3526 OPL)
 * are rendered at build time directly from Psycho-Nics Oscar's 6502 sound ROM (roms/ed12)
 * into a linked `section sfx,data_c` Chip RAM hunk (sfx_data.s + bgm_waves.s).
 */
#include "audio.h"

#include <clib/exec_protos.h>
#include <exec/execbase.h>
#include <exec/types.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>
#include <hardware/intbits.h>

#include "bgm_data.h"
#include "common.h"
#include "sfx_data.h"

extern volatile struct Custom custom;
extern struct ExecBase *SysBase;

extern void audio_vbl_isr(void);
extern uint32_t audio_get_vbr(void);

extern volatile uint8_t oscar_snd_q[16];
extern volatile uint8_t oscar_snd_wr;
static uint8_t snd_rd;

uint32_t audio_triggers;

static uint8_t vbl_installed;
static uint16_t saved_intena;
static uint32_t saved_lvl3;
static volatile uint32_t *lvl3_vec;

static inline void audio_lock(void) {
  if (vbl_installed) {
    custom.intena = INTF_VERTB;
    (void)*(volatile const uint16_t *)&custom.intenar;
  }
  COMPILER_BARRIER();
}

static inline void audio_unlock(void) {
  COMPILER_BARRIER();
  if (vbl_installed) custom.intena = INTF_SETCLR | INTF_VERTB;
}

void audio_vbl_install(void) {
  if (vbl_installed) return;
#if defined(WHDLOAD)
  lvl3_vec = (volatile uint32_t *)0x6CUL;
#else
  uint32_t vbr = 0;
  if (SysBase && (SysBase->AttnFlags & AFF_68010)) {
    vbr = Supervisor((void *)audio_get_vbr);
  }
  lvl3_vec = (volatile uint32_t *)(vbr + 0x6CUL);
#endif
  saved_intena = custom.intenar;
  custom.intena = 0x7FFF;
  saved_lvl3 = *lvl3_vec;
  *lvl3_vec = (uint32_t)audio_vbl_isr;
  custom.intreq = INTF_VERTB;
  vbl_installed = 1;
  COMPILER_BARRIER();
  custom.intena = INTF_SETCLR | INTF_INTEN | INTF_VERTB;
}

void audio_vbl_remove(void) {
  if (!vbl_installed) return;
  custom.intena = 0x7FFF;
  COMPILER_BARRIER();
  *lvl3_vec = saved_lvl3;
  custom.intreq = INTF_VERTB;
  vbl_installed = 0;
  custom.intena = (uint16_t)(INTF_SETCLR | INTF_INTEN | (saved_intena & 0x3FFF));
}

static uint8_t ch_ticks[4];
static uint8_t ch_prio[4];
static uint8_t ch_arm_silence[4];
static uint8_t ch_pending_sfx[4]; /* 1-based index into sfx_table awaiting next-VBL DMA settle */
static uint8_t ch_dma_off_mask;   /* channels whose DMA was disabled on THIS VBL tick */
static uint8_t audio_muted;
static uint8_t audio_paused;

/* 3-voice BGM sequencer state indexed by Paula channel (AUD0=Lead, AUD1=Bass, AUD2=Arp) */
struct BgmVoice {
  uint16_t base;
  uint16_t pos;
  uint16_t lp_pos[4];
  uint8_t lp_cnt[4];
  uint8_t lp_sp;
  int16_t rem;
  uint8_t note;
  uint8_t age;
  uint8_t patch;
  uint8_t stage;
  uint8_t done;
  uint8_t dirty;
  uint8_t atk_ticks;
};

static int8_t bgm_cur = -1;
static uint16_t bgm_acc;
static uint16_t bgm_step_q8;
static const uint8_t *bgm_active_blob = bgm_blob;
static struct BgmVoice bgm_v[3];

/* Maps Paula channel v (0=AUD0 Lead, 1=AUD1 Bass, 2=AUD2 Arp) -> BgmSong.voice_ofs[] index (0=Bass, 1=Arp, 2=Lead) */
static const uint8_t bgm_song_voice[3] = { 2, 0, 1 };
static const uint8_t bgm_vol_hi[3] = { 34, 32, 22 };
static const uint8_t bgm_vol_lo[3] = { 26, 24, 15 };

static void bgm_silence_hw(void) {
  for (uint8_t v = 0; v < 3; v++) {
    if (ch_ticks[v] == 0) {
      custom.dmacon = (uint16_t)(1U << v);
      custom.aud[v].ac_vol = 0;
      ch_dma_off_mask |= (uint8_t)(1U << v);
    }
  }
}

static void bgm_stop(void) {
  bgm_cur = -1;
  bgm_active_blob = bgm_blob;
  for (uint8_t v = 0; v < 3; v++) {
    bgm_v[v].done = 1;
    bgm_v[v].note = 0;
    bgm_v[v].dirty = 0;
  }
  bgm_silence_hw();
}

static void bgm_start_voices(const uint8_t *blob, uint16_t step_q8, const uint16_t vofs[3], int8_t idx) {
  custom.adkcon = 0x00FF; /* ensure all Paula audio AM/FM modulation bits are cleared */
  bgm_active_blob = blob;
  bgm_step_q8 = step_q8;
  bgm_cur = idx;
  bgm_acc = 256;
  for (uint8_t v = 0; v < 3; v++) {
    bgm_v[v].base = vofs[bgm_song_voice[v]];
    bgm_v[v].pos = 0;
    bgm_v[v].lp_sp = 0;
    bgm_v[v].rem = 0;
    bgm_v[v].note = 0;
    bgm_v[v].age = 0;
    bgm_v[v].patch = 0;
    bgm_v[v].stage = 0;
    bgm_v[v].done = 0;
    bgm_v[v].dirty = 1;
    bgm_v[v].atk_ticks = bgm_patches[0].atk_pics;
  }
  audio_triggers++;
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
  bgm_start_voices(bgm_blob, bgm_songs[idx].step_q8, bgm_songs[idx].voice_ofs, idx);
}

void audio_play_ext_bgm(const uint8_t *blob, uint16_t step_q8, const uint16_t voice_ofs[3]) {
  if (!blob) return;
  audio_lock();
  bgm_start_voices(blob, step_q8, voice_ofs, 0);
  audio_unlock();
}

static void bgm_voice_advance(uint8_t v, uint8_t subticks) {
  struct BgmVoice *bv = &bgm_v[v];
  if (bv->done) return;

  bv->rem = (int16_t)(bv->rem - subticks);

  uint8_t guard = 0;
  while (bv->rem <= 0 && guard < 16) {
    guard++;
    uint8_t op = bgm_active_blob[bv->base + bv->pos++];
    if (op == 0xFF) {
      bv->done = 1;
      bv->note = 0;
      bv->dirty = 1;
      return;
    }
    if (op == 0xFE) {
      uint8_t hi = bgm_active_blob[bv->base + bv->pos++];
      uint8_t lo = bgm_active_blob[bv->base + bv->pos++];
      bv->pos = (uint16_t)(((uint16_t)hi << 8) | lo);
      bv->lp_sp = 0;
      continue;
    }
    if (op == 0xFB) {
      uint8_t pid = bgm_active_blob[bv->base + bv->pos++];
      if (pid < BGM_PATCH_COUNT) {
        bv->patch = pid;
        bv->atk_ticks = bgm_patches[pid].atk_pics;
      }
      continue;
    }
    if (op == 0xFC) {
      uint8_t cnt = bgm_active_blob[bv->base + bv->pos++];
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
    uint8_t dur = bgm_active_blob[bv->base + bv->pos++];
    bv->note = op;
    bv->age = 0;
    bv->stage = 0;
    bv->rem = (int16_t)(bv->rem + dur);
    bv->dirty = 1;
  }
}

static void bgm_apply_hw(void) {
  if (bgm_cur < 0 || audio_muted || audio_paused) return;

  for (uint8_t v = 0; v < 3; v++) {
    if (ch_ticks[v] > 0) continue;
    struct BgmVoice *bv = &bgm_v[v];
    if (!bv->dirty) {
      /* Fast path: steady note — only act on the exact tick it crosses Attack -> Sustain! */
      if (bv->stage != 0 || bv->note == 0 || bv->note >= 96 || bv->age < bv->atk_ticks) continue;
      const struct BgmPatch *bp = &bgm_patches[bv->patch];
      if (bp->sus_ofs != bp->atk_ofs) {
        custom.aud[v].ac_ptr = (UWORD *)(bgm_wave_data + bp->sus_ofs);
        custom.aud[v].ac_len = (UWORD)bp->len_words;
      }
      uint8_t vol = (uint8_t)(((uint16_t)bgm_vol_lo[v] * bp->sus_vol) >> 6);
      if (vol > 40) vol = 40;
      custom.aud[v].ac_vol = (UWORD)vol;
      bv->stage = 1;
      continue;
    }
    if (bv->note == 0 || bv->note >= 96) {
      custom.aud[v].ac_vol = 0;
      if (bv->done) {
        custom.dmacon = (uint16_t)(1U << v);
        ch_dma_off_mask |= (uint8_t)(1U << v);
      }
      bv->dirty = 0;
      continue;
    }
    /* If DMA was turned off on this channel during this VBL tick, defer re-enabling
     * until the next VBL tick (20 ms >> 1 scanline settle, zero busy-wait!). */
    if (ch_dma_off_mask & (1U << v)) continue;
    const struct BgmPatch *bp = &bgm_patches[bv->patch];
    uint8_t want_stage = (bv->age < bp->atk_pics) ? 0 : 1;
    uint8_t vol = (want_stage == 0)
                      ? bgm_vol_hi[v]
                      : (uint8_t)(((uint16_t)bgm_vol_lo[v] * bp->sus_vol) >> 6);
    if (vol > 40) vol = 40;
    uint16_t per = bgm_per16[bv->note];
    if (bp->per_shift) per >>= 1;
    if (per < 124) per = 124;
    uint16_t wofs = (want_stage == 0) ? bp->atk_ofs : bp->sus_ofs;
    custom.aud[v].ac_ptr = (UWORD *)(bgm_wave_data + wofs);
    custom.aud[v].ac_len = (UWORD)bp->len_words;
    custom.aud[v].ac_per = (UWORD)per;
    custom.aud[v].ac_vol = (UWORD)vol;
    custom.dmacon = (UWORD)(DMAF_SETCLR | (1U << v));
    bv->stage = want_stage;
    bv->dirty = 0;
  }
}

bool audio_init(void) {
  custom.adkcon = 0x00FF; /* clear Paula audio modulation bits (USE0V1..USE3PN) */
  snd_rd = oscar_snd_wr;
  audio_muted = 0;
  audio_paused = 0;
  audio_triggers = 0;
  bgm_cur = -1;
  ch_dma_off_mask = 0;
  for (uint8_t c = 0; c < 4; c++) {
    ch_ticks[c] = 0;
    ch_prio[c] = 0;
    ch_arm_silence[c] = 0;
    ch_pending_sfx[c] = 0;
  }
  audio_stop();
  return true;
}

void audio_stop(void) {
  audio_lock();
  custom.dmacon = DMAF_AUD0 | DMAF_AUD1 | DMAF_AUD2 | DMAF_AUD3;
  for (uint8_t c = 0; c < 4; c++) {
    custom.aud[c].ac_vol = 0;
    ch_ticks[c] = 0;
    ch_prio[c] = 0;
    ch_arm_silence[c] = 0;
    ch_pending_sfx[c] = 0;
  }
  ch_dma_off_mask = 0x0F;
  snd_rd = oscar_snd_wr;
  bgm_stop();
  audio_unlock();
}

void audio_pause(bool paused) {
  audio_lock();
  audio_paused = paused ? 1 : 0;
  if (audio_paused) {
    custom.dmacon = DMAF_AUD0 | DMAF_AUD1 | DMAF_AUD2 | DMAF_AUD3;
    for (uint8_t c = 0; c < 4; c++) {
      custom.aud[c].ac_vol = 0;
      ch_ticks[c] = 0;
      ch_prio[c] = 0;
      ch_arm_silence[c] = 0;
      ch_pending_sfx[c] = 0;
    }
    ch_dma_off_mask = 0x0F;
  } else if (!audio_muted && bgm_cur >= 0) {
    for (uint8_t v = 0; v < 3; v++) bgm_v[v].dirty = 1;
    bgm_apply_hw();
  }
  audio_unlock();
}

void audio_cleanup(void) {
  audio_stop();
  audio_vbl_remove();
}

bool audio_toggle_mute(void) {
  audio_lock();
  audio_muted ^= 1;
  if (audio_muted) {
    custom.dmacon = DMAF_AUD0 | DMAF_AUD1 | DMAF_AUD2 | DMAF_AUD3;
    for (uint8_t c = 0; c < 4; c++) {
      custom.aud[c].ac_vol = 0;
      ch_ticks[c] = 0;
      ch_prio[c] = 0;
      ch_arm_silence[c] = 0;
      ch_pending_sfx[c] = 0;
    }
    ch_dma_off_mask = 0x0F;
  } else if (!audio_paused && bgm_cur >= 0) {
    for (uint8_t v = 0; v < 3; v++) bgm_v[v].dirty = 1;
    bgm_apply_hw();
  }
  bool m = audio_muted != 0;
  audio_unlock();
  return m;
}

static void start_sfx_hw(uint8_t ch, const struct SfxEntry *sc) {
  custom.aud[ch].ac_ptr = (UWORD *)(sfx_chip_data + sc->ofs);
  custom.aud[ch].ac_len = (UWORD)sc->len_words;
  custom.aud[ch].ac_per = (UWORD)sc->period;
  custom.aud[ch].ac_vol = (UWORD)sc->vol;
  custom.dmacon = (UWORD)(DMAF_SETCLR | (1U << ch));
  ch_arm_silence[ch] = 1;
}

static void start_sfx(uint8_t sfx_idx) {
  if (audio_muted || audio_paused) return;
  const struct SfxEntry *sc = &sfx_table[sfx_idx];

  static const uint8_t pref[4] = { 3, 2, 0, 1 };
  /* Per-channel minimum SFX priority required to borrow a playing BGM voice:
   *   AUD3 (dedicated L): 0 | AUD2 (Arp R): 2 | AUD0 (Lead L): 6 | AUD1 (Bass R): 8 */
  static const uint8_t bgm_steal_min[4] = { 6, 8, 2, 0 };
  uint8_t prio = sc->prio;
  uint8_t best = 0xFF;
  bool found_free = false;
  bool was_bgm = false;

  for (uint8_t k = 0; k < 4; k++) {
    uint8_t c = pref[k];
    if (ch_ticks[c] == 0) {
      if (bgm_cur >= 0 && prio < bgm_steal_min[c]) continue;
      best = c;
      found_free = true;
      was_bgm = (c < 3 && bgm_cur >= 0);
      break;
    }
  }

  if (!found_free) {
    if (prio == 0) return;
    /* Only preempt channels already playing an SFX -- never bypass BGM protection! */
    for (uint8_t k = 0; k < 4; k++) {
      uint8_t c = pref[k];
      if (ch_ticks[c] == 0) continue;
      if (best == 0xFF || ch_prio[c] < ch_prio[best] ||
          (ch_prio[c] == ch_prio[best] && ch_ticks[c] < ch_ticks[best])) {
        best = c;
      }
    }
    if (best == 0xFF || ch_prio[best] > prio) return;
  }

  uint16_t bit = (uint16_t)(1U << best);
  ch_ticks[best] = (uint8_t)(sc->dur_pics << 1);
  ch_prio[best] = prio;
  audio_triggers++;

  if (!found_free || was_bgm || (ch_dma_off_mask & bit)) {
    /* Turn DMA off now and fire cleanly at the start of the next VBL tick
     * (guarantees >> 1 scanline settle with zero busy-wait inside VBlank). */
    custom.dmacon = bit;
    custom.aud[best].ac_vol = 0;
    ch_dma_off_mask |= (uint8_t)bit;
    ch_arm_silence[best] = 0;
    ch_pending_sfx[best] = (uint8_t)(sfx_idx + 1);
  } else {
    ch_pending_sfx[best] = 0;
    start_sfx_hw(best, sc);
  }
}

static void audio_play_locked(uint8_t id) {
  if (id == 0) return;
  if (id == 0x01) {
    custom.dmacon = DMAF_AUD0 | DMAF_AUD1 | DMAF_AUD2 | DMAF_AUD3;
    for (uint8_t c = 0; c < 4; c++) {
      custom.aud[c].ac_vol = 0;
      ch_ticks[c] = 0;
      ch_prio[c] = 0;
      ch_arm_silence[c] = 0;
      ch_pending_sfx[c] = 0;
    }
    ch_dma_off_mask = 0x0F;
    bgm_stop();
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
        ch_pending_sfx[c] = 0;
        ch_dma_off_mask |= (uint8_t)(1U << c);
        if (c < 3 && bgm_cur >= 0) {
          bgm_v[c].dirty = 1;
        }
      }
    }
    return;
  }
  if (id == 0x03) {
    bgm_stop();
    return;
  }
  if (id >= SFX_CMD_FIRST && id <= SFX_CMD_LAST) {
    start_sfx((uint8_t)(id - SFX_CMD_FIRST));
    return;
  }
  if (id >= 0x29 && id <= 0x32) {
    bgm_start_cmd(id);
  }
}

void audio_play(uint8_t id) {
  audio_lock();
  audio_play_locked(id);
  audio_unlock();
}

void audio_update_vbl(void) {
  /* A full 20 ms VBlank has elapsed since the previous tick, so any DMA-off from
   * earlier ticks has long settled. */
  ch_dma_off_mask = 0;

  for (uint8_t c = 0; c < 4; c++) {
    if (ch_pending_sfx[c]) {
      uint8_t idx = (uint8_t)(ch_pending_sfx[c] - 1);
      ch_pending_sfx[c] = 0;
      if (!audio_muted && !audio_paused && ch_ticks[c] > 0) {
        start_sfx_hw(c, &sfx_table[idx]);
      }
      continue;
    }
    if (ch_arm_silence[c]) {
      custom.aud[c].ac_ptr = (UWORD *)(sfx_chip_data + SFX_SILENCE_OFS);
      custom.aud[c].ac_len = (UWORD)(SFX_SILENCE_BYTES >> 1);
      ch_arm_silence[c] = 0;
    }
    if (ch_ticks[c] > 0) {
      ch_ticks[c]--;
      if (ch_ticks[c] == 0) {
        ch_prio[c] = 0;
        custom.dmacon = (uint16_t)(1U << c);
        custom.aud[c].ac_vol = 0;
        ch_dma_off_mask |= (uint8_t)(1U << c);
        if (c < 3 && bgm_cur >= 0) {
          bgm_v[c].dirty = 1;
        }
      }
    }
  }

  uint8_t wr = oscar_snd_wr;
  while (snd_rd != wr) {
    uint8_t id = oscar_snd_q[snd_rd];
    snd_rd = (uint8_t)((snd_rd + 1) & 15);
    audio_play_locked(id);
  }

  if (bgm_cur >= 0 && !audio_paused) {
    for (uint8_t v = 0; v < 3; v++) {
      if (!bgm_v[v].done && bgm_v[v].age < 255) bgm_v[v].age++;
    }
    bgm_acc = (uint16_t)(bgm_acc + bgm_step_q8);
    uint8_t sub = (uint8_t)(bgm_acc >> 8);
    bgm_acc &= 0xFF;
    if (sub > 0) {
      for (uint8_t v = 0; v < 3; v++) bgm_voice_advance(v, sub);
      if (bgm_v[0].done && bgm_v[1].done && bgm_v[2].done) {
        bgm_stop();
      }
    }
    bgm_apply_hw();
  }
}
