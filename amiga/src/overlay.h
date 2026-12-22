/* Full-screen arcade text overlays (Title, Stage Intro, Stage Clear, Game Over).
 *
 * Reuses the existing playfield display buffers and hud_font (zero extra Chip RAM!).
 */
#ifndef OVERLAY_H
#define OVERLAY_H

#include <stdint.h>

/** Draws the full-screen Title screen into the playfield back buffer and flips it. */
void overlay_draw_title(uint32_t hi_bcd, uint8_t blink);

/** Draws the full-screen Stage Intro ("STAGE X / Get Ready!") banner and flips it. */
void overlay_draw_stage_intro(uint8_t stage_num, uint8_t lives, uint32_t score_bcd);

/** Draws the full-screen Stage Clear intermission banner and flips it. */
void overlay_draw_stage_clear(uint8_t stage_num, uint32_t score_bcd);

/** Draws the full-screen Game Over banner and flips it. */
void overlay_draw_game_over(uint32_t score_bcd, uint32_t hi_bcd);

/** Draws a full-screen "INSERT DISK X" prompt (for single-drive floppy play). */
void overlay_draw_insert_disk(uint8_t disk_num);

#endif
