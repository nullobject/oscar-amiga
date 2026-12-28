/* Oscar OCS prototype: loads a stage's pack file (see stage.h, tools/pack_stage.py). */
#include <clib/dos_protos.h>
#include <clib/exec_protos.h>
#include <clib/graphics_protos.h>
#include <exec/memory.h>
#include <hardware/custom.h>
#include <hardware/dmabits.h>
#include <hardware/intbits.h>
#include <libraries/dos.h>
#include <libraries/dosextens.h>

#include "blit.h"
#include "common.h"
#include "copper.h"
#include "scene.h"
#include "stage.h"
#if defined(LIVE_GAME)
#include "audio.h"
#endif

extern volatile struct Custom custom;
bool stage_not_found;
uint16_t stage_bad_version, stage_want_version;

#define PACK_MAGIC 0x4f534352 // 'OSCR'
#define PACK_VERSION 2
#define PACK_VERSION_LIVE_LZ 5 // live pack with byte-offset spr.lut v4 + baked front trailing row
#define PACK_SECTIONS_MAX 10

#if defined(LIVE_GAME)
extern void lzss_decompress(REG("a0", const uint8_t *src), REG("a1", uint8_t *dst), REG("d0", uint32_t dst_len));
#endif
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
#if defined(LIVE_GAME)
  audio_vbl_remove();
#elif !defined(OSINT)
  custom.intena = INTF_SETCLR | INTF_INTEN;
#endif
  DisownBlitter(); // the floppy's driver decodes its tracks with the blitter, and would wait for it for ever
}

void disk_end(void) {
  OwnBlitter();
  WaitBlit();
#if defined(LIVE_GAME)
  audio_vbl_install();
#elif !defined(OSINT)
  // The system's interrupt handlers (its vertical blank chain above all) take
  // about nine raster lines of every frame from the drawing, and nothing here
  // needs them while it draws: the button is polled and the display is our
  // own copper list.
  custom.intena = INTF_INTEN;
#endif
  custom.dmacon = DMAF_SPRITE;             // (the system may have turned the sprites back on,
  custom.cop1lc = (uint32_t)copper_list(); // and its vertical blank put its own list back)
  custom.bltafwm = 0xFFFF;                 // restore invariant after Kickstart trackdisk blits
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
  struct PackHeaderCommon head;
  uint32_t sizes[PACK_SECTIONS_MAX];
  uint32_t comp[2] = {0, 0};
  stage_not_found = false;
  stage_bad_version = 0;
  stage_want_version = 0;
  if (number < 1 || number > 9) return false;
#if defined(LIVE_GAME)
  static char name_cur[] = "live0.pak";
  static char name_df0[] = "df0:live0.pak";
  static char name_df1[] = "df1:live0.pak";
  static char name_vol[] = "Oscar1:live0.pak";
  char d = (char)('0' + number);
  name_cur[4] = d;
  name_df0[8] = d;
  name_df1[8] = d;
  name_vol[5] = (number <= 4) ? '1' : '2';
  name_vol[11] = d;
  /* Suppress Kickstart's invisible disk requester while probing drives/volumes */
  struct Process *pr = (struct Process *)FindTask(NULL);
  APTR old_win = pr ? pr->pr_WindowPtr : NULL;
  if (pr) pr->pr_WindowPtr = (APTR)-1;
  BPTR file = Open((STRPTR)name_cur, MODE_OLDFILE);
  if (!file) file = Open((STRPTR)name_df0, MODE_OLDFILE);
  if (!file) file = Open((STRPTR)name_df1, MODE_OLDFILE);
  if (!file) file = Open((STRPTR)name_vol, MODE_OLDFILE);
  if (pr) pr->pr_WindowPtr = old_win;
#else
  static char name[] = "stage0.pak";
  name[5] = (char)('0' + number);
  BPTR file = Open((STRPTR)name, MODE_OLDFILE);
#endif
  if (!file) {
    stage_not_found = true;
    return false;
  }
  bool head_ok = Read(file, &head, sizeof head) == sizeof head && head.magic == PACK_MAGIC;
#if defined(LIVE_GAME)
  bool is_live = true;
  uint16_t want_ver = PACK_VERSION_LIVE_LZ;
#else
  bool is_live = false;
  uint16_t want_ver = PACK_VERSION;
#endif
  bool ver_ok = head_ok && head.version == want_ver;
  if (head_ok && !ver_ok) {
    stage_bad_version = head.version;
    stage_want_version = want_ver;
  }
  bool ok = ver_ok && head.bpp == NB_BPP && head.number == number;
  short n_any = is_live ? 7 : 5;
  short n_sec = is_live ? 10 : 8;
  if (ok) ok = Read(file, sizes, (LONG)(n_sec * 4)) == (LONG)(n_sec * 4);
  if (ok && is_live) {
    ok = Read(file, comp, 8) == 8;
  }
  uint32_t front_pad = (sizes[1] >= (uint32_t)head.w * (head.h + 1) * 2) ? 0 : (uint32_t)head.w * 2;
  if (ok) {
    uint32_t raw_any = 0;
    stage->chip_bytes = 0;
    for (short i = 0; i < n_sec; i++) *(i < n_any ? &raw_any : &stage->chip_bytes) += sizes[i];
    stage->any_bytes = raw_any + front_pad;
    // The graphics first: they are the big piece, and the lists then fit in
    // whatever holes there are. Reserve one zeroed row right after stage.front
    // so scene_stage() can reuse it in-place as front_map (~8 KB RAM saved).
    stage->chip_mem = AllocMem(stage->chip_bytes, MEMF_CHIP);
    stage->any_mem = AllocMem(stage->any_bytes, MEMF_PUBLIC);
    ok = stage->any_mem && stage->chip_mem;
    uint32_t pre = sizes[0] + sizes[1];
    uint32_t post = raw_any - pre;
#if defined(LIVE_GAME)
    if (ok && comp[0]) {
      uint8_t *dst = (uint8_t *)stage->any_mem;
      uint8_t *csrc = dst + (raw_any - comp[0]);
      ok = Read(file, csrc, (LONG)comp[0]) == (LONG)comp[0];
      if (ok) {
        lzss_decompress(csrc, dst, raw_any);
        if (front_pad) {
          /* Legacy packs without baked trailing row: shift sections after stage.front */
          for (uint32_t k = post; k > 0; k--) dst[pre + front_pad + k - 1] = dst[pre + k - 1];
          for (uint32_t k = 0; k < front_pad; k++) dst[pre + k] = 0;
        }
      }
    } else
#endif
    if (ok) {
      if (front_pad) {
        ok = Read(file, stage->any_mem, (LONG)pre) == (LONG)pre &&
             Read(file, (uint8_t *)stage->any_mem + pre + front_pad, (LONG)post) == (LONG)post;
        if (ok) {
          uint8_t *z = (uint8_t *)stage->any_mem + pre;
          for (uint32_t k = 0; k < front_pad; k++) z[k] = 0;
        }
      } else {
        ok = Read(file, stage->any_mem, (LONG)raw_any) == (LONG)raw_any;
      }
    }
#if defined(LIVE_GAME)
    if (ok && comp[1]) {
      uint8_t *dst = (uint8_t *)stage->chip_mem;
      uint8_t *csrc = dst + (stage->chip_bytes - comp[1]);
      ok = Read(file, csrc, (LONG)comp[1]) == (LONG)comp[1];
      if (ok) lzss_decompress(csrc, dst, stage->chip_bytes);
    } else
#endif
    if (ok) {
      ok = Read(file, stage->chip_mem, (LONG)stage->chip_bytes) == (LONG)stage->chip_bytes;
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
  if (is_live) {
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
