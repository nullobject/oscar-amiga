/* Oscar OCS prototype: a stage's data, loaded from its pack file when the stage starts.
 *
 * tools/pack_stage.py writes one file per stage, stage<n>.pak: the map, the
 * tiles, the front tiles, the bobs and the palette. Nothing of a stage is
 * linked into the program. Two stages do not fit in 1MB together with the
 * display buffers, so only one is in memory at a time: stage_change() frees
 * the one that is there before it reads the next, and what a stage does not
 * need of the chip RAM is free for as long as it is loaded. */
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
  uint16_t number;               // 1-8; 0: none is loaded
  uint16_t w, h;                 // the map, in tiles
  uint16_t num_tiles, num_front, num_bobs;
  const uint16_t *map;           // w x h tile ids, row-major
  uint16_t *front;               // w x (h+1) front ids (0 = none; trailing zero row for in-place front_map)
  const uint16_t *front_tab;     // per front id: its tile
  const struct BobDef *bobs_tab;
  const uint16_t *pal;           // 32 colours
  const uint16_t *spr_lut;       // optional (v3): live MXC06 code -> bob lookup table
  const uint8_t *rom_bank;       // optional (v3): 16KB active stage ed09 bank
  uint8_t *tile_bank;            // chip RAM: the tiles, planes interleaved
  uint8_t *front_bank;           // chip RAM: per front id, its mask laid out as a tile
  uint8_t *bobs_bank;            // chip RAM: per bob, image then mask (interleaved planes)
  void *any_mem, *chip_mem;      // the two allocations behind the pointers
  uint32_t any_bytes, chip_bytes;
};

// Chip RAM around a stage change. On the target machine all memory is chip
// RAM, so these count everything: graphics, tables and the program itself.
struct StageChip {
  uint32_t free_empty, largest_empty;   // no stage in memory: free in all, and the largest free block
  uint32_t free_loaded, largest_loaded; // the stage in memory and set up for drawing
};

/** Hands the machine to the system so that files can be read: the display goes
 *  dark, the blitter finishes and is the system's again (the floppy's driver
 *  needs it), and the system's interrupts are back on. The program must own
 *  the blitter when it calls this; disk_end() takes it back. */
void disk_begin(void);
/** Takes the machine back: interrupts off and our copper list. The display is
 *  still dark; turn the bitplanes on when there is a picture to show. */
void disk_end(void);

/** Makes stage @p number (1-8) the one in memory and the one the scene draws,
 *  with its palette. The stage that was there is freed first, all of it, so
 *  its chip RAM is free again before any is taken for the new one. Call it
 *  between disk_begin() and disk_end(). @p stage must start out zeroed. On
 *  failure no stage is loaded. @p chip, if not NULL, gets the chip RAM figures. */
/** Set true when the last stage_change() failed because the pack file could
 *  not be opened (wrong floppy inserted), false on memory/format errors. */
extern bool stage_not_found;
/** When non-zero, the last stage_change() rejected a pack whose version did
 *  not match the expected pack format (stage_bad_version vs stage_want_version). */
extern uint16_t stage_bad_version, stage_want_version;

bool stage_change(struct Stage *stage, uint16_t number, struct StageChip *chip);
/** Frees the stage, if one is loaded, and leaves the scene with nothing to draw. */
void stage_unload(struct Stage *stage);

#endif
