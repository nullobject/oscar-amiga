/* 4-channel Amiga Paula SFX + roms/ed12 BGM engine driven by Oscar's $3D80 SOUND_LATCH
 * and ticked from a dedicated 50 Hz Level-3 VERTB interrupt (jitter-free tempo). */
#ifndef AUDIO_H
#define AUDIO_H

#include <stdbool.h>
#include <stdint.h>

/** Initializes Paula audio state for the linked zero-copy Chip RAM SFX hunk
 *  (section sfx,data_c: silence, BGM wavetables, and YM2203-rendered arcade PCM). */
bool audio_init(void);

/** Installs the lightweight 50 Hz Level-3 VERTB interrupt handler (disabling OS interrupts).
 *  Safe to call repeatedly; pair with audio_vbl_remove() before disk I/O or exit. */
void audio_vbl_install(void);

/** Removes the Level-3 VERTB handler and restores Kickstart OS interrupts. */
void audio_vbl_remove(void);

/** Silences all 4 Paula channels and removes VBL handler if installed. */
void audio_cleanup(void);

/** Immediately silences all 4 Paula channels and stops active BGM (call before disk I/O or exit). */
void audio_stop(void);

/** Pauses or resumes audio DMA cleanly without losing BGM song position. */
void audio_pause(bool paused);

/** Toggles audio mute on/off (returns new muted state). */
bool audio_toggle_mute(void);

/** Triggers an Oscar $3D80 sound command (0x01-0x03 control, 0x04-0x28 SFX, 0x29-0x32 BGM). */
void audio_play(uint8_t sound_id);

/** Plays an externally loaded 3-voice BGM bytecode blob (e.g. 0x2F from ending.pak)
 *  using the resident OPL wavetable patches. Caller must call audio_stop() before
 *  freeing @p blob. */
void audio_play_ext_bgm(const uint8_t *blob, uint16_t step_q8, const uint16_t voice_ofs[3]);

/** 50 Hz VBlank tick called from the Level-3 VERTB ISR (game_rt.s). */
void audio_update_vbl(void);

/** Total SFX/BGM triggers played (for diagnostics/bench). */
extern uint32_t audio_triggers;

/** Monotonic 50 Hz VBlank counter incremented by the Level-3 VERTB ISR. */
extern volatile uint32_t audio_vbl_count;

#endif
