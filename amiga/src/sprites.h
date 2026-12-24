/* Live MXC06 sprite_ram -> Amiga bob translator + live HUD sync (68000 asm in sprites_asm.s). */
#ifndef SPRITES_H
#define SPRITES_H

#include <stdint.h>

#include "compiler.h"

#include "scene.h"
#include "stage.h"

extern uint16_t live_recs[];
extern uint32_t sprites_missing;

/** Translates live MXC06 entries in @p sprbuf into live_recs[] (3 words per bob).
 *  Returns the number of bobs queued. */
uint16_t sprites_build_live(REG("a0", const uint16_t *spr_lut), REG("a1", const uint8_t *sprbuf),
                            REG("d0", uint16_t max_entries), REG("d1", int16_t cam_x), REG("d2", int16_t cam_y));

static inline uint16_t sprites_draw_live(const struct Stage *stage, const uint8_t *sprbuf, uint16_t max_entries,
                                         int16_t cam_x, int16_t cam_y) {
  uint16_t n = sprites_build_live(stage->spr_lut, sprbuf, max_entries, cam_x, cam_y);
  scene_bobs(live_recs, n);
  return n;
}

/** Resets the live HUD shadow state (call after hud_clear() on stage start). */
void hud_sync_reset(void);

/** Syncs the arcade's text_ram ($2000-$27FF) and text palette ($3A00-$3A3F)
 *  from virtual 6809 RAM into the Amiga HUD strip. */
void hud_sync_ram(REG("a0", const uint8_t *ram));

#endif
