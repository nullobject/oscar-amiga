/* Oscar OCS prototype: a stage's data, loaded from its pack file.
 *
 * tools/pack_stage.py writes one file per stage: the map, the tiles, the bobs
 * and a recording of the arcade playing it. Two stages do not fit in 1MB
 * together with the display buffers, so only one is in memory at a time. */
#ifndef STAGE_H
#define STAGE_H

#include <stdbool.h>
#include <stdint.h>

struct BobDef {
  uint16_t w; // width in words
  uint16_t h; // height in pixels
  uint32_t ofs;
};

struct Stage {
  uint16_t w, h; // the map, in tiles
  uint16_t num_tiles, num_front, num_bobs;
  uint16_t frames;               // recorded frames
  const uint16_t *map;           // w x h tile ids, row-major
  const uint16_t *front;         // w x h front ids (0 = none)
  const uint16_t *front_tab;     // per front id: its tile
  const struct BobDef *bobs_tab;
  const uint16_t *pal;           // 32 colours
  const uint16_t *replay;        // per frame: camera x, y, count, then count x (world x, world y, bob)
  const uint16_t *hud_replay;    // per frame: the HUD's changes (see hud_update)
  uint8_t *tile_bank;            // chip RAM: the tiles, planes interleaved
  uint8_t *front_bank;           // chip RAM: per front id, its mask laid out as a tile
  uint8_t *bobs_bank;            // chip RAM: per bob, image then mask (interleaved planes)
  void *any_mem, *chip_mem;      // the two allocations behind the pointers
  uint32_t any_bytes, chip_bytes;
};

/** Reads how many frames the recording in pack @p name has. The system must be running. */
bool stage_frames(const char *name, uint16_t *frames);
/** Loads pack @p name. The system must be running (interrupts on). */
bool stage_load(const char *name, struct Stage *stage);
void stage_free(struct Stage *stage);

#endif
