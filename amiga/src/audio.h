/* 4-channel Amiga Paula procedural SFX engine driven by Oscar's $3D80 SOUND_LATCH. */
#ifndef AUDIO_H
#define AUDIO_H

#include <stdbool.h>
#include <stdint.h>

/** Allocates ~10 KB of Chip RAM and synthesizes 9 arcade SFX PCM waveforms.
 *  Returns false if Chip RAM is unavailable (game continues silently). */
bool audio_init(void);

/** Silences all 4 Paula channels and frees the sample buffer. */
void audio_cleanup(void);

/** Immediately silences all 4 Paula channels (call before disk I/O or exit). */
void audio_stop(void);

/** Toggles audio mute on/off (returns new muted state). */
bool audio_toggle_mute(void);

/** Triggers a sound effect for an Oscar $3D80 sound ID (0x01 = silence). */
void audio_play(uint8_t sound_id);

/** Drains all queued sound IDs from transcoded 6809 writes to $3D80 and advances
 *  per-channel duration timers (call once per 25 fps picture). */
void audio_update(void);

/** Total SFX triggers played (for diagnostics/bench). */
extern uint32_t audio_triggers;

#endif
