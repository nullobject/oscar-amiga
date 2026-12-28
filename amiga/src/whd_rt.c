/* Minimal AmigaOS compatibility shim for running oscar-whd natively under WHDLoad
 * (no Kickstart ROM, no libc, no amiga.lib). Provides Exec memory allocation over
 * WHDLoad's BaseMem (Chip) and optional ExpMem (Fast), AmigaDOS sequential file I/O
 * backed by resload_GetFileSize/resload_LoadFileOffset, and blitter/graphics stubs. */
#include "whd.h"

#include <exec/types.h>
#include <exec/memory.h>
#include <libraries/dos.h>
#include <stddef.h>
#include <stdint.h>

#include "blit.h"

struct Task;
struct View;

/* ---- Coalescing 8-byte-aligned free-list allocator (0-byte per-allocation overhead) ---- */

struct FreeNode {
  uint32_t size;
  struct FreeNode *next;
};

struct MemPool {
  uint32_t start;
  uint32_t end;
  struct FreeNode *head;
};

static struct MemPool chip_pool;
static struct MemPool fast_pool;

static void pool_init(struct MemPool *p, uint32_t start, uint32_t end) {
  start = (start + 7UL) & ~7UL;
  end &= ~7UL;
  p->start = start;
  p->end = end;
  if (end > start + sizeof(struct FreeNode)) {
    struct FreeNode *n = (struct FreeNode *)start;
    n->size = end - start;
    n->next = NULL;
    p->head = n;
  } else {
    p->head = NULL;
  }
}

static void *pool_alloc(struct MemPool *p, uint32_t bytes) {
  struct FreeNode **pp = &p->head;
  while (*pp) {
    struct FreeNode *n = *pp;
    if (n->size >= bytes) {
      if (n->size >= bytes + sizeof(struct FreeNode)) {
        struct FreeNode *rem = (struct FreeNode *)((uint8_t *)n + bytes);
        rem->size = n->size - bytes;
        rem->next = n->next;
        *pp = rem;
      } else {
        *pp = n->next;
      }
      return (void *)n;
    }
    pp = &n->next;
  }
  return NULL;
}

static void pool_free(struct MemPool *p, void *ptr, uint32_t bytes) {
  uint32_t addr = (uint32_t)ptr;
  struct FreeNode *node = (struct FreeNode *)addr;
  node->size = bytes;

  struct FreeNode **pp = &p->head;
  struct FreeNode *prev = NULL;
  while (*pp && (uint32_t)(*pp) < addr) {
    prev = *pp;
    pp = &(*pp)->next;
  }
  struct FreeNode *next = *pp;
  node->next = next;
  *pp = node;

  /* Coalesce with next block */
  if (next && addr + node->size == (uint32_t)next) {
    node->size += next->size;
    node->next = next->next;
  }
  /* Coalesce with previous block */
  if (prev && (uint32_t)prev + prev->size == addr) {
    prev->size += node->size;
    prev->next = node->next;
  }
}

static uint32_t pool_avail(const struct MemPool *p, uint32_t largest) {
  uint32_t acc = 0;
  for (const struct FreeNode *n = p->head; n; n = n->next) {
    if (largest) {
      if (n->size > acc) acc = n->size;
    } else {
      acc += n->size;
    }
  }
  return acc;
}

void whd_rt_init(void) {
  pool_init(&chip_pool, whd_env->chip_start, whd_env->chip_end);
  pool_init(&fast_pool, whd_env->fast_start, whd_env->fast_end);
}

APTR AllocMem(ULONG byteSize, ULONG attributes) {
  if (byteSize == 0) return NULL;
  uint32_t aligned = (byteSize + 7UL) & ~7UL;
  void *ptr = NULL;
  if (!(attributes & MEMF_CHIP) && fast_pool.head) {
    ptr = pool_alloc(&fast_pool, aligned);
  }
  if (!ptr && !(attributes & MEMF_FAST)) {
    ptr = pool_alloc(&chip_pool, aligned);
  }
  if (ptr && (attributes & MEMF_CLEAR)) {
    uint32_t *w = (uint32_t *)ptr;
    for (uint32_t n = aligned >> 2; n; n--) *w++ = 0;
  }
  return ptr;
}

void FreeMem(APTR memoryBlock, ULONG byteSize) {
  if (!memoryBlock || byteSize == 0) return;
  uint32_t aligned = (byteSize + 7UL) & ~7UL;
  uint32_t addr = (uint32_t)memoryBlock;
  if (fast_pool.end > fast_pool.start && addr >= fast_pool.start && addr < fast_pool.end) {
    pool_free(&fast_pool, memoryBlock, aligned);
  } else {
    pool_free(&chip_pool, memoryBlock, aligned);
  }
}

ULONG AvailMem(ULONG attributes) {
  uint32_t largest = (attributes & MEMF_LARGEST) ? 1UL : 0UL;
  if (attributes & MEMF_CHIP) return pool_avail(&chip_pool, largest);
  if (attributes & MEMF_FAST) return pool_avail(&fast_pool, largest);
  uint32_t c = pool_avail(&chip_pool, largest);
  uint32_t f = pool_avail(&fast_pool, largest);
  return largest ? (c > f ? c : f) : (c + f);
}

/* ---- Sequential AmigaDOS file I/O backed by WHDLoad resload ---- */

#define MAX_FILES 4
#define MAX_PATH 32

struct WhdFile {
  uint8_t used;
  char path[MAX_PATH];
  uint32_t size;
  uint32_t pos;
};

static struct WhdFile files[MAX_FILES];

BPTR Open(const char *name, LONG accessMode) {
  if (!name || accessMode != MODE_OLDFILE) return 0;
  /* Ignore Amiga volume/drive probes (df1:, Oscar1:, Oscar2:); WHDLoad resolves data/ */
  uint8_t len = 0;
  while (name[len]) {
    if (name[len] == ':' || len >= MAX_PATH - 1) return 0;
    len++;
  }
  uint32_t sz = whd_get_file_size(name);
  if (sz == 0) return 0;

  for (uint8_t i = 0; i < MAX_FILES; i++) {
    if (!files[i].used) {
      files[i].used = 1;
      for (uint8_t j = 0; j <= len; j++) files[i].path[j] = name[j];
      files[i].size = sz;
      files[i].pos = 0;
      return (BPTR)(i + 1);
    }
  }
  return 0;
}

LONG Read(BPTR file, APTR buffer, LONG length) {
  uint32_t idx = (uint32_t)file;
  if (idx < 1 || idx > MAX_FILES || !files[idx - 1].used || length < 0) return -1;
  struct WhdFile *f = &files[idx - 1];
  if (length == 0 || f->pos >= f->size) return 0;
  uint32_t rem = f->size - f->pos;
  uint32_t want = (uint32_t)length;
  if (want > rem) want = rem;
  if (!whd_load_file_offset(want, f->pos, f->path, buffer)) return -1;
  f->pos += want;
  return (LONG)want;
}

LONG Close(BPTR file) {
  uint32_t idx = (uint32_t)file;
  if (idx >= 1 && idx <= MAX_FILES) files[idx - 1].used = 0;
  return 1;
}

/* ---- Minimal Exec / Graphics / Blitter stubs (OS is already shut down by WHDLoad) ---- */

struct Task *FindTask(const char *name) {
  return NULL;
}

void OwnBlitter(void) {}
void DisownBlitter(void) {}
void WaitBlit(void) { blit_wait(); }
void LoadView(struct View *view) {}
void WaitTOF(void) {}
void RethinkDisplay(void) {}
