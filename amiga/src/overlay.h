/* Full-screen arcade screens & overlays (Title artwork, High Scores, Stage Intro,
 * Stage Clear, Game Over, Insert Disk).
 *
 * Reuses the existing playfield display buffers and hud_font (zero permanent extra Chip RAM).
 */
#ifndef OVERLAY_H
#define OVERLAY_H

#include <stdbool.h>
#include <stdint.h>

/** Loads and draws the authentic 256x240 arcade title screen artwork from title.pak
 *  into the playfield back buffer and flips it. Call between disk_begin() and disk_end()
 *  while no stage is loaded. Frees its temporary decompression buffer before returning.
 *  Returns false if title.pak is missing or incompatible (caller should fall back to
 *  overlay_draw_title()). */
bool overlay_load_title(void);

/** Draws the fallback text Title screen into the playfield back buffer and flips it. */
void overlay_draw_title(uint32_t hi_bcd, uint8_t blink);

/** Updates the top HUD strip for the Title / High Score screens (TOP score + blinking start prompt). */
void overlay_hud_title(uint32_t hi_bcd, uint8_t blink);

/** Draws the authentic arcade High Score table + Amiga controls reminder and flips it. */
void overlay_draw_hiscores(uint32_t session_hi_bcd, uint8_t session_hi_stage);

/** Stamps the blinking DEMO / PUSH FIRE prompt into the HUD strip during attract mode. */
void overlay_hud_attract_banner(uint8_t phase);

/** Draws the full-screen Stage Intro ("STAGE X / Get Ready!") banner and flips it. */
void overlay_draw_stage_intro(uint8_t stage_num, uint8_t lives, uint32_t score_bcd);

/** Draws the full-screen Stage Clear intermission banner and flips it. */
void overlay_draw_stage_clear(uint8_t stage_num, uint32_t score_bcd);

/** Draws the full-screen Game Over banner and flips it. */
void overlay_draw_game_over(uint32_t score_bcd, uint32_t hi_bcd);

/** Draws a full-screen "INSERT DISK X" prompt (for single-drive floppy play). */
void overlay_draw_insert_disk(uint8_t disk_num);

#endif
