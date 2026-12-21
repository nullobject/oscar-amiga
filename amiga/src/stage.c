/* Oscar OCS prototype: loads a stage's pack file (see stage.h, tools/pack_stage.py). */
#include <clib/dos_protos.h>
#include <clib/exec_protos.h>
#include <clib/graphics_protos.h>
#include <exec/memory.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>
#include <hardware/intbits.h>
#include <libraries/dos.h>

#include "blit.h"
#include "common.h"
#include "copper.h"
#include "scene.h"
#include "stage.h"

extern struct Custom custom;

#define PACK_MAGIC 0x4f534352 // 'OSCR'
#define PACK_VERSION 2
#define PACK_VERSION_LIVE 3
#define PACK_SECTIONS_MAX 10
struct PackHeaderCommon {
  uint32_t magic;
  uint16_t version, bpp;
  uint16_t w, h;
  uint16_t num_tiles, num_front;
  uint16_t num_bobs, number;
};

void disk_begin(void) {
  custom.dmacon = DMAF_RASTER;
  blit_wait();
#if !defined(OSINT)
  custom.intena = INTF_SETCLR | INTF_INTEN;
#endif
  DisownBlitter(); // the floppy's driver decodes its tracks with the blitter, and would wait for it for ever
}

void disk_end(void) {
  OwnBlitter();
  WaitBlit();
#if !defined(OSINT)
  // The system's interrupt handlers (its vertical blank chain above all) take
  // about nine raster lines of every frame from the drawing, and nothing here
  // needs them while it draws: the button is polled and the display is our
  // own copper list.
  custom.intena = INTF_INTEN;
#endif
  custom.dmacon = DMAF_SPRITE;             // (the system may have turned the sprites back on,
  custom.cop1lc = (uint32_t)copper_list(); // and its vertical blank put its own list back)
}

void stage_unload(struct Stage *stage) {
  scene_stage(NULL);
  if (stage->any_mem) FreeMem(stage->any_mem, stage->any_bytes);
  if (stage->chip_mem) FreeMem(stage->chip_mem, stage->chip_bytes);
  stage->any_mem = stage->chip_mem = NULL;
  stage->spr_lut = NULL;
  stage->rom_bank = NULL;
  stage->number = 0;
}

/* Reads pack stage<number>.pak (or live<number>.pak when LIVE_GAME is defined) into @p stage. */
static bool stage_read(struct Stage *stage, uint16_t number) {
#if defined(LIVE_GAME)
  static char name[] = "live0.pak";
  const short digit = 4;
#else
  static char name[] = "stage0.pak";
  const short digit = 5;
#endif
  struct PackHeaderCommon head;
  uint32_t sizes[PACK_SECTIONS_MAX];
  if (number < 1 || number > 9) return false;
  name[digit] = (char)('0' + number);
  BPTR file = Open((STRPTR)name, MODE_OLDFILE);
  if (!file) return false;
  bool ok = Read(file, &head, sizeof head) == sizeof head && head.magic == PACK_MAGIC &&
            (head.version == PACK_VERSION || head.version == PACK_VERSION_LIVE) &&
            head.bpp == NB_BPP && head.number == number;
  short n_any = (head.version == PACK_VERSION_LIVE) ? 7 : 5;
  short n_sec = (head.version == PACK_VERSION_LIVE) ? 10 : 8;
  if (ok) ok = Read(file, sizes, (LONG)(n_sec * 4)) == (LONG)(n_sec * 4);
  uint32_t front_pad = (uint32_t)head.w * 2;
  if (ok) {
    stage->any_bytes = front_pad;
    stage->chip_bytes = 0;
    for (short i = 0; i < n_sec; i++) *(i < n_any ? &stage->any_bytes : &stage->chip_bytes) += sizes[i];
    // The graphics first: they are the big piece, and the lists then fit in
    // whatever holes there are. Reserve one zeroed row right after stage.front
    // so scene_stage() can reuse it in-place as front_map (~8 KB RAM saved).
    stage->chip_mem = AllocMem(stage->chip_bytes, MEMF_CHIP);
    stage->any_mem = AllocMem(stage->any_bytes, MEMF_PUBLIC);
    uint32_t pre = sizes[0] + sizes[1];
    uint32_t post = stage->any_bytes - pre - front_pad;
    ok = stage->any_mem && stage->chip_mem &&
         Read(file, stage->any_mem, (LONG)pre) == (LONG)pre &&
         Read(file, (uint8_t *)stage->any_mem + pre + front_pad, (LONG)post) == (LONG)post &&
         Read(file, stage->chip_mem, (LONG)stage->chip_bytes) == (LONG)stage->chip_bytes;
    if (ok) {
      uint8_t *z = (uint8_t *)stage->any_mem + pre;
      for (uint32_t k = 0; k < front_pad; k++) z[k] = 0;
    }
  }
  Close(file);
  if (!ok) return false;
  uint8_t *part[PACK_SECTIONS_MAX];
  uint8_t *p = stage->any_mem;
  for (short i = 0; i < n_sec; i++) {
    if (i == n_any) p = stage->chip_mem;
    part[i] = p;
    p += sizes[i];
    if (i == 1) p += front_pad;
  }
  stage->number = number;
  stage->w = head.w;
  stage->h = head.h;
  stage->num_tiles = head.num_tiles;
  stage->num_front = head.num_front;
  stage->num_bobs = head.num_bobs;
  stage->map = (const uint16_t *)part[0];
  stage->front = (uint16_t *)part[1];
  stage->front_tab = (const uint16_t *)part[2];
  stage->bobs_tab = (const struct BobDef *)part[3];
  stage->pal = (const uint16_t *)part[4];
  if (head.version == PACK_VERSION_LIVE) {
    stage->spr_lut = (const uint16_t *)part[5];
    stage->rom_bank = part[6];
    stage->tile_bank = part[7];
    stage->front_bank = part[8];
    stage->bobs_bank = part[9];
  } else {
    stage->spr_lut = NULL;
    stage->rom_bank = NULL;
    stage->tile_bank = part[5];
    stage->front_bank = part[6];
    stage->bobs_bank = part[7];
  }
  return true;
}

bool stage_change(struct Stage *stage, uint16_t number, struct StageChip *chip) {
  stage_unload(stage);
  if (chip) {
    chip->free_empty = AvailMem(MEMF_CHIP);
    chip->largest_empty = AvailMem(MEMF_CHIP | MEMF_LARGEST);
  }
  if (!stage_read(stage, number) || !scene_stage(stage)) {
    stage_unload(stage);
    return false;
  }
  copper_palette(stage->pal);
  if (chip) {
    chip->free_loaded = AvailMem(MEMF_CHIP);
    chip->largest_loaded = AvailMem(MEMF_CHIP | MEMF_LARGEST);
  }
  return true;
}
