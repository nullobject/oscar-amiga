/* Live MXC06 sprite_ram -> Amiga bob translator + live HUD sync from virtual 6809 RAM. */
#ifndef SPRITES_H
#define SPRITES_H

#include <stdint.h>

#include "stage.h"

/** Translates the latched 6809 sprite buffer into Amiga world-space bob records
 *  and draws them via scene_bobs(). @p max_entries is sprites_prev (ram[0x40]).
 *  Returns the number of 16x16 bobs queued. */
uint16_t sprites_draw_live(const struct Stage *stage, const uint8_t *sprbuf, uint16_t max_entries,
                           int16_t cam_x, int16_t cam_y);

/** Resets the live HUD shadow state (call after hud_clear() on stage start). */
void hud_sync_reset(void);

/** Syncs the arcade's text_ram ($2000-$27FF) and text palette ($3A00-$3A3F)
 *  from virtual 6809 RAM into the Amiga HUD strip. */
void hud_sync_ram(const uint8_t *ram);

#endif
