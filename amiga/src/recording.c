/* Oscar OCS prototype: loads a recording for the demo (see recording.h). */
#include <clib/dos_protos.h>
#include <clib/exec_protos.h>
#include <exec/memory.h>
#include <libraries/dos.h>

#include "recording.h"

#define REC_MAGIC 0x4f524543 // 'OREC'
struct RecHeader {
  uint32_t magic;
  uint16_t version, stage;
  uint16_t frames, num_bobs;
  uint32_t replay_bytes, hud_bytes;
};

static BPTR rec_open(const char *name, struct RecHeader *head) {
  BPTR file = Open((STRPTR)name, MODE_OLDFILE);
  if (!file) return 0;
  if (Read(file, head, sizeof *head) == sizeof *head && head->magic == REC_MAGIC && head->version == 1) return file;
  Close(file);
  return 0;
}

static void rec_head(struct Recording *rec, const struct RecHeader *head) {
  rec->stage = head->stage;
  rec->frames = head->frames;
  rec->num_bobs = head->num_bobs;
}

bool recording_info(const char *name, struct Recording *rec) {
  struct RecHeader head;
  BPTR file = rec_open(name, &head);
  if (!file) return false;
  Close(file);
  rec_head(rec, &head);
  return true;
}

void recording_free(struct Recording *rec) {
  if (rec->mem) FreeMem(rec->mem, rec->bytes);
  rec->mem = NULL;
}

bool recording_load(const char *name, struct Recording *rec) {
  struct RecHeader head;
  BPTR file = rec_open(name, &head);
  if (!file) return false;
  rec_head(rec, &head);
  rec->bytes = head.replay_bytes + head.hud_bytes;
  rec->mem = AllocMem(rec->bytes, MEMF_PUBLIC);
  bool ok = rec->mem && Read(file, rec->mem, (LONG)rec->bytes) == (LONG)rec->bytes;
  Close(file);
  if (!ok) {
    recording_free(rec);
    return false;
  }
  rec->replay = rec->mem;
  rec->hud = (const uint16_t *)((const uint8_t *)rec->mem + head.replay_bytes);
  return true;
}
