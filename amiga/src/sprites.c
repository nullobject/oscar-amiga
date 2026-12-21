/* Live MXC06 sprite_ram -> Amiga bob translator + live HUD sync. */
#include "sprites.h"

#include "hud.h"
#include "scene.h"

#define MAX_LIVE_BOBS 128

static uint16_t live_recs[MAX_LIVE_BOBS * 3];
uint32_t sprites_missing;

/* spr.lut layout:
 *   0..4095: uint16_t code_ofs[2048] (entry index into entries[], or 0xFFFF)
 *   4096.. : entries[], 4 bytes each:
 *              [0] key = bit7(last) | (col<<2) | (fy<<1) | fx
 *              [1] tx_ty = (tx<<4) | ty
 *              [2..3] uint16_t bob_id
 */
uint16_t sprites_draw_live(const struct Stage *stage, const uint8_t *sprbuf, uint16_t max_entries,
                           int16_t cam_x, int16_t cam_y) {
  const uint16_t *code_ofs = stage->spr_lut;
  if (!code_ofs) return 0;
  const uint8_t *entries = (const uint8_t *)(code_ofs + 2048);
  const uint16_t *spr = (const uint16_t *)sprbuf;
  uint16_t *dst = live_recs;
  uint16_t count = 0;
  int16_t base_y = (int16_t)(cam_y - 8);
  uint16_t limit = (uint16_t)(max_entries << 2);
  if (limit == 0 || limit > 0x400) limit = 0x400;

  uint16_t offs = 0;
  while (offs < limit) {
    uint16_t d0 = spr[offs];
    if (!(d0 & 0x8000)) {
      offs += 4;
      continue;
    }
    uint16_t d2 = spr[offs + 2];
    uint8_t col = (uint8_t)(d2 >> 12);
    uint8_t fx = (uint8_t)((d0 >> 13) & 1);
    uint8_t fy = (uint8_t)((d0 >> 14) & 1);
    uint8_t h = (uint8_t)(1U << ((d0 & 0x1800) >> 11));
    uint8_t w = (uint8_t)(1U << ((d0 & 0x0600) >> 9));
    int16_t x0 = (int16_t)(d2 & 0x1FF);
    int16_t y0 = (int16_t)(d0 & 0x1FF);
    if (x0 >= 256) x0 -= 512;
    if (y0 >= 256) y0 -= 512;
    x0 = (int16_t)(240 - x0);
    y0 = (int16_t)(240 - y0);
    uint8_t want_key = (uint8_t)((col << 2) | (fy << 1) | fx);

    for (uint8_t x = 0; x < w; x++) {
      if (offs < 0x400) {
        uint16_t code = spr[offs + 1] & 0x1FFF;
        code &= (uint16_t)~(h - 1);
        int16_t incy;
        if (fy) {
          incy = -1;
        } else {
          code += (uint16_t)(h - 1);
          incy = 1;
        }
        int16_t px_col = (int16_t)(x0 - (x << 4));
        if (px_col < 256 && px_col + 16 > 0) {
          for (uint8_t y = 0; y < h; y++) {
            int16_t py = (int16_t)(y0 - (y << 4));
            if (py >= 248 || py + 16 <= 8) continue;
            uint16_t cd = (uint16_t)((code - y * incy) & 0x7FF);
            uint16_t eidx = code_ofs[cd];
            if (eidx == 0xFFFF) {
              sprites_missing++;
              continue;
            }
            const uint8_t *e = entries + ((uint32_t)eidx << 2);
            const uint8_t *best = e;
            for (;;) {
              uint8_t k = e[0];
              if ((k & 0x7F) == want_key) {
                best = e;
                break;
              }
              if ((k & 3) == (want_key & 3)) best = e;
              if (k & 0x80) break;
              e += 4;
            }
            if (count < MAX_LIVE_BOBS) {
              uint8_t tx_ty = best[1];
              int16_t tx = (int16_t)(tx_ty >> 4);
              int16_t ty = (int16_t)(tx_ty & 15);
              uint16_t bid = ((uint16_t)best[2] << 8) | best[3];
              dst[0] = (uint16_t)(cam_x + px_col + tx);
              dst[1] = (uint16_t)(base_y + py + ty);
              dst[2] = bid;
              dst += 3;
              count++;
            }
          }
        }
      }
      offs += 4;
    }
  }
  scene_bobs(live_recs, count);
  return count;
}

/* ---- Live HUD sync from virtual 6809 text_ram ($2000-$27FF) and text palette ($3A00-$3A3F) ---- */

static uint16_t hud_prev_cells[HUD_CELLS];
static uint16_t hud_prev_pal[32];

/* Arcade 4-bit RM-C3 channel (weights 0x0E, 0x1F, 0x43, 0x8F) -> Amiga 4-bit channel (0..15). */
static const uint8_t dac_to_4[16] = {
  0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15
};

/* Arcade text_ram row/col -> HUD strip cell (0..127), matching tools/hudconv.py. */
static const uint16_t hud_src_ofs[HUD_CELLS] = {
  /* strip row 0 <- arcade row 2 (offset 64..95) */
   64, 65, 66, 67, 68, 69, 70, 71, 72, 73, 74, 75, 76, 77, 78, 79,
   80, 81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93, 94, 95,
  /* strip row 1 <- arcade row 3 (offset 96..127) */
   96, 97, 98, 99,100,101,102,103,104,105,106,107,108,109,110,111,
  112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,
  /* strip row 2 <- arcade row 27 (offset 864..895), except cols 1,2 <- row 28 cols 1,2 (897,898) */
  864,897,898,867,868,869,870,871,872,873,874,875,876,877,878,879,
  880,881,882,883,884,885,886,887,888,889,890,891,892,893,894,895,
  /* strip row 3 <- arcade row 28 (offset 896..927), except cols 1,2 <- row 29 cols 1,2 (929,930) */
  896,929,930,899,900,901,902,903,904,905,906,907,908,909,910,911,
  912,913,914,915,916,917,918,919,920,921,922,923,924,925,926,927
};

void hud_sync_reset(void) {
  for (uint16_t i = 0; i < HUD_CELLS; i++) hud_prev_cells[i] = 0xFFFF;
  for (uint16_t i = 0; i < 32; i++) hud_prev_pal[i] = 0xFFFF;
}

void hud_sync_ram(const uint8_t *ram) {
  const uint16_t *tv = (const uint16_t *)(ram + 0x2000);
  for (uint16_t i = 0; i < HUD_CELLS; i++) {
    uint16_t w = tv[hud_src_ofs[i]];
    if ((w & 0x0FFF) == 0) w = 0;
    if (w != hud_prev_cells[i]) {
      hud_prev_cells[i] = w;
      hud_put(i, w);
    }
  }
  const uint16_t *pal = (const uint16_t *)(ram + 0x3A00);
  for (uint16_t i = 1; i < 32; i++) {
    if ((i & 7) == 0) continue;
    uint16_t raw = pal[i] & 0x0FFF;
    if (raw != hud_prev_pal[i]) {
      hud_prev_pal[i] = raw;
      uint16_t r = dac_to_4[raw & 15];
      uint16_t g = dac_to_4[(raw >> 4) & 15];
      uint16_t b = dac_to_4[(raw >> 8) & 15];
      hud_colour(i, (uint16_t)((r << 8) | (g << 4) | b));
    }
  }
}
