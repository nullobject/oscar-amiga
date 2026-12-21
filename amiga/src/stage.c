/* Oscar OCS prototype: loads a stage's pack file (see stage.h, tools/pack_stage.py). */
#include <clib/dos_protos.h>
#include <clib/exec_protos.h>
#include <exec/memory.h>
#include <libraries/dos.h>

#include "common.h"
#include "stage.h"

#define PACK_MAGIC 0x4f534352 // 'OSCR'
#define PACK_ANY 7            // sections that can go in any memory
#define PACK_SECTIONS 10
struct PackHeader {
  uint32_t magic;
  uint16_t version, bpp;
  uint16_t w, h;
  uint16_t num_tiles, num_front;
  uint16_t num_bobs, frames;
  uint32_t size[PACK_SECTIONS];
};

static BPTR pack_open(const char *name, struct PackHeader *head) {
  BPTR file = Open((STRPTR)name, MODE_OLDFILE);
  if (!file) return 0;
  if (Read(file, head, sizeof *head) == sizeof *head && head->magic == PACK_MAGIC && head->version == 1 && head->bpp == NB_BPP)
    return file;
  Close(file);
  return 0;
}

bool stage_frames(const char *name, uint16_t *frames) {
  struct PackHeader head;
  BPTR file = pack_open(name, &head);
  if (!file) return false;
  Close(file);
  *frames = head.frames;
  return true;
}

void stage_free(struct Stage *stage) {
  if (stage->any_mem) FreeMem(stage->any_mem, stage->any_bytes);
  if (stage->chip_mem) FreeMem(stage->chip_mem, stage->chip_bytes);
  stage->any_mem = stage->chip_mem = NULL;
}

bool stage_load(const char *name, struct Stage *stage) {
  struct PackHeader head;
  BPTR file = pack_open(name, &head);
  if (!file) return false;
  stage->any_bytes = stage->chip_bytes = 0;
  for (short i = 0; i < PACK_SECTIONS; i++) *(i < PACK_ANY ? &stage->any_bytes : &stage->chip_bytes) += head.size[i];
  stage->any_mem = AllocMem(stage->any_bytes, MEMF_PUBLIC);
  stage->chip_mem = AllocMem(stage->chip_bytes, MEMF_CHIP);
  bool ok = stage->any_mem && stage->chip_mem && Read(file, stage->any_mem, (LONG)stage->any_bytes) == (LONG)stage->any_bytes &&
            Read(file, stage->chip_mem, (LONG)stage->chip_bytes) == (LONG)stage->chip_bytes;
  Close(file);
  if (!ok) {
    stage_free(stage);
    return false;
  }
  uint8_t *part[PACK_SECTIONS];
  uint8_t *p = stage->any_mem;
  for (short i = 0; i < PACK_SECTIONS; i++) {
    if (i == PACK_ANY) p = stage->chip_mem;
    part[i] = p;
    p += head.size[i];
  }
  stage->w = head.w;
  stage->h = head.h;
  stage->num_tiles = head.num_tiles;
  stage->num_front = head.num_front;
  stage->num_bobs = head.num_bobs;
  stage->frames = head.frames;
  stage->map = (const uint16_t *)part[0];
  stage->front = (const uint16_t *)part[1];
  stage->front_tab = (const uint16_t *)part[2];
  stage->bobs_tab = (const struct BobDef *)part[3];
  stage->pal = (const uint16_t *)part[4];
  stage->replay = (const uint16_t *)part[5];
  stage->hud_replay = (const uint16_t *)part[6];
  stage->tile_bank = part[7];
  stage->front_bank = part[8];
  stage->bobs_bank = part[9];
  return true;
}
