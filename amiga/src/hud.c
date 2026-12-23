/* Oscar OCS prototype: the HUD strip (see hud.h). The cell drawing is in hudcell.s. */
#include <clib/exec_protos.h>
#include <exec/memory.h>

#include "hud.h"

#define BUF_BYTES ((uint32_t)HUD_LINES * HUD_LINE_BYTES)

// --- shared with hudcell.s ----------------------------------------------------
uint16_t hud_want[HUD_CELLS];         // what each cell should show
uint16_t hud_have[2][HUD_CELLS];      // what each buffer shows
uint8_t hud_listed[2][HUD_CELLS];     // the cell is on the buffer's list
uint16_t hud_list[2][HUD_CELLS];      // per buffer, the cells that may differ
uint16_t *hud_list_top[2];            // one past the last entry
uint16_t hud_cell_off[HUD_CELLS];     // byte offset of each cell in a buffer (line 0, plane 0)
uint8_t *hud_buf[2];
uint16_t hud_back;                    // index of the buffer being drawn
uint32_t hud_drawn;
// -----------------------------------------------------------------------------

uint16_t hud_colours[32];
uint8_t hud_colours_changed; // since the last flip

bool hud_init(void) {
  for (short i = 0; i < HUD_CELLS; i++)
    hud_cell_off[i] = (uint16_t)((i / HUD_COLS) * 8 * HUD_LINE_BYTES + 2 + i % HUD_COLS);
  for (short b = 0; b < 2; b++) {
    hud_list_top[b] = hud_list[b];
    hud_buf[b] = AllocMem(BUF_BYTES, MEMF_CHIP | MEMF_CLEAR);
  }
  return hud_buf[0] && hud_buf[1];
}

void hud_cleanup(void) {
  for (short b = 0; b < 2; b++) {
    if (hud_buf[b]) FreeMem(hud_buf[b], BUF_BYTES);
    hud_buf[b] = NULL;
  }
}

uint32_t hud_chip_bytes(void) { return BUF_BYTES * 2; }

void hud_clear(void) {
  for (short i = 0; i < HUD_CELLS; i++) hud_put((uint16_t)i, 0);
}

void hud_flip(void) {
  uint32_t p = (uint32_t)hud_buf[hud_back];
  uint16_t *c = cop_hud + REGION_BPLPT;
  for (short i = 0; i < HUD_BPP; i++, c += 4, p += HUD_ROW_BYTES) {
    c[0] = (uint16_t)(p >> 16);
    c[2] = (uint16_t)p;
  }
#if defined(HUD_SPLIT)
  p = (uint32_t)(hud_buf[hud_back] + HUD_TOP_LINES * HUD_LINE_BYTES);
  c = cop_hud_bot + REGION_BPLPT;
  for (short i = 0; i < HUD_BPP; i++, c += 4, p += HUD_ROW_BYTES) {
    c[0] = (uint16_t)(p >> 16);
    c[2] = (uint16_t)p;
  }
#endif
  if (hud_colours_changed) {
    c = cop_hud + REGION_COLOR + 2;
    for (short i = 1; i < 32; i++, c += 2) *c = hud_colours[i];
#if defined(HUD_SPLIT)
    c = cop_hud_bot + REGION_COLOR + 2;
    for (short i = 1; i < 32; i++, c += 2) *c = hud_colours[i];
#endif
    hud_colours_changed = 0;
  }
  hud_back ^= 1;
}
