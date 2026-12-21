#ifndef SCENE_H
#define SCENE_H

#include <stdbool.h>
#include <stdint.h>

extern int16_t camera_x, camera_y;

bool scene_init(void);
void scene_cleanup(void);
/** Brings in every tile column the display needs for the camera. */
void scene_render(void);
/** Pokes the bitplane pointers and fine scroll for the camera into the copper list. */
void scene_update_scroll(void);
/** Streams tile columns ahead of the camera until the beam nears @p sync_line. */
void scene_prefetch(int16_t shown_x, uint16_t sync_line);
/** Tile blits issued since the last call (for the load readout). */
uint16_t scene_take_blits(void);

void bobs_init(void);
void bobs_erase(void);
void bobs_begin(void);
void bob_draw(uint16_t id, int16_t wx, int16_t wy);

#endif
