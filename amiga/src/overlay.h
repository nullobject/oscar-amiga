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

/** Draws the authentic arcade "STAGE X / Get Ready! / PLAYER 1 / N OSCAR LEFT"
 *  banner transparently over the already-rendered stage playfield and flips it. */
void overlay_draw_stage_intro(uint8_t stage_num, uint8_t lives, const uint16_t *stage_pal, int16_t cam_x);

/** Draws the full-screen Stage Clear intermission banner and flips it. */
void overlay_draw_stage_clear(uint8_t stage_num, uint32_t score_bcd);

/** Draws the full-screen Game Over banner and flips it. */
void overlay_draw_game_over(uint32_t score_bcd, uint32_t hi_bcd);

/** Draws a full-screen "INSERT DISK X" prompt (for single-drive floppy play). */
void overlay_draw_insert_disk(uint8_t disk_num);

/* ---- Authentic Stage 8 Ending Cutscene (ending.pak) & 15-page STAFF Credits ---- */
#define OVERLAY_CREDITS_PAGES 15

struct EndingData {
  uint8_t *buf;        /* temporary Chip RAM buffer (BG + tiles + keyframes + credits + 0x2F BGM) */
  uint32_t alloc_size; /* bytes allocated in MEMF_CHIP */
  uint16_t ntiles;
  uint16_t nframes;
  uint32_t anim_ofs;
  uint32_t credits_ofs;
  uint32_t bgm_ofs;
  uint16_t bgm_step_q8;
  uint16_t bgm_vofs[3];
  uint16_t pal[32];
};

/** Loads and LZSS-decompresses ending.pak into temporary Chip RAM (~87 KB).
 *  Call between disk_begin() and disk_end() while no stage is loaded. */
bool overlay_ending_load(struct EndingData *ed);

/** Frees temporary Chip RAM allocated by overlay_ending_load(). Call audio_stop() first. */
void overlay_ending_free(struct EndingData *ed);

/** Renders one ending cutscene keyframe (256x240 BG + 16x16 masked bobs via Blitter)
 *  into the playfield back buffer and returns a pointer to the next keyframe record.
 *  If first_two is true, clears buffer margins first; always wait_line + scene_flip after. */
const uint8_t *overlay_ending_draw_frame(const struct EndingData *ed, const uint8_t *kf,
                                         bool first_two, uint8_t *hold_out, uint8_t *sfx_out);

/** Draws one page (0..OVERLAY_CREDITS_PAGES-1) of the authentic 1987 Data East STAFF roll
 *  plus the closing Amiga port credit page from @p ed into the playfield back buffer and flips it. */
void overlay_draw_credits_page(const struct EndingData *ed, uint8_t page);

/** Updates the copper palette for the STAFF roll: shimmering metallic "STAFF" header
 *  plus exact arcade pen-by-pen vertical-wipe fade-in for role titles (steps 0..127)
 *  and staff names (steps 64..191). Pass step >= 192 for fully revealed text. */
void overlay_credits_palette(uint16_t step, uint8_t shimmer_phase);

#endif
