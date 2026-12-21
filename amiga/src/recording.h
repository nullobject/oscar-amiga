/* Oscar OCS prototype: a recording of the arcade playing a stage, for the demo.
 *
 * This is the demo's data, not the engine's: a game would have its logic where
 * the demo has these. tools/pack_stage.py writes one file per recording,
 * stage<n>.rec, next to the stage's pack. */
#ifndef RECORDING_H
#define RECORDING_H

#include <stdbool.h>
#include <stdint.h>

struct Recording {
  uint16_t stage;        // the stage it was made on (1-8), whose bobs it draws
  uint16_t frames;       // recorded frames
  uint16_t num_bobs;     // bobs of that stage's pack, to check they belong together
  const uint16_t *replay; // per frame: camera x, y, count, then count x (world x, world y, bob)
  const uint16_t *hud;   // per frame: the HUD's changes (see hud_update)
  void *mem;
  uint32_t bytes;
};

/** Reads the header of recording @p name: stage, frames, num_bobs. The system must be running. */
bool recording_info(const char *name, struct Recording *rec);
/** Loads recording @p name, into any memory. The system must be running. */
bool recording_load(const char *name, struct Recording *rec);
void recording_free(struct Recording *rec);

#endif
