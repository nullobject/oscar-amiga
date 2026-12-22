/* 4-channel Amiga Paula SFX + roms/ed12 BGM engine driven by Oscar's $3D80 SOUND_LATCH. */
#ifndef AUDIO_H
#define AUDIO_H

#include <stdbool.h>
#include <stdint.h>

/** Allocates ~6.8 KB of Chip RAM and synthesizes BGM wavetables + arcade YM2203 SFX PCM.
 *  Returns false if Chip RAM is unavailable (game continues silently). */
bool audio_init(void);

/** Silences all 4 Paula channels and frees the sample buffer. */
void audio_cleanup(void);

/** Immediately silences all 4 Paula channels and stops active BGM (call before disk I/O or exit). */
void audio_stop(void);

/** Pauses or resumes audio DMA cleanly without losing BGM song position. */
void audio_pause(bool paused);

/** Toggles audio mute on/off (returns new muted state). */
bool audio_toggle_mute(void);

/** Triggers an Oscar $3D80 sound command (0x01-0x03 control, 0x04-0x28 SFX, 0x29-0x32 BGM). */
void audio_play(uint8_t sound_id);

/** Drains all queued sound IDs from transcoded 6809 writes to $3D80 and advances
 *  3-voice BGM sequencer + SFX channel handoff (call once per 25 fps picture). */
void audio_update(void);

/** Total SFX/BGM triggers played (for diagnostics/bench). */
extern uint32_t audio_triggers;

#endif
