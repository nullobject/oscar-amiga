"""Where the prototype's display is in an fs-uae screenshot, and its reference pictures.

The screenshots are fs-uae's full-frame dumps (tools/screenshot.sh): twice the
size, with raster line 26 at the top and the display window's first pixel 69 in.
The raster lines mirror src/copper.h; `hud` is 'top' (the default build),
'bottom' (-DHUD_BOTTOM) or 'none' (-DNOHUD)."""
import os
from PIL import Image
import numpy as np

SHOT_LINE0, SHOT_LEFT = 26, 69
HUD_LINES, HUD_GAP, PLAYFIELD_LINES = 32, 2, 240

def layout(hud):
    """(first line, HUD's first line or None, playfield's first line, lines)"""
    if hud == 'none': return 0x34, None, 0x34, PLAYFIELD_LINES
    lines = HUD_LINES + HUD_GAP + PLAYFIELD_LINES
    if hud == 'bottom': return 36, 36 + PLAYFIELD_LINES + HUD_GAP, 36, lines
    return 36, 36, 36 + HUD_LINES + HUD_GAP, lines

def load_shot(path):
    """The screenshot at one pixel per lowres pixel, as int16 RGB."""
    return np.array(Image.open(path).convert('RGB'))[::2, ::2].astype(np.int16)

def window(shot, hud):
    """The display window cut out of a screenshot, and how many pixels around it are not black."""
    top, _, _, lines = layout(hud)
    y = top - SHOT_LINE0
    rest = shot.copy(); rest[y:y + lines, SHOT_LEFT:SHOT_LEFT + 256] = 0
    return shot[y:y + lines, SHOT_LEFT:SHOT_LEFT + 256], int((rest.max(axis=2) > 8).sum())

def reference(build, name, hud):
    """The whole display for reference picture `name` (fNNNN.png): playfield, HUD strip, black between."""
    top, hud_top, pf_top, lines = layout(hud)
    ref = np.zeros((lines, 256, 3), np.int16)
    ref[pf_top - top:pf_top - top + PLAYFIELD_LINES] = np.array(Image.open(os.path.join(build, 'refs', name)).convert('RGB'))
    if hud_top is not None:
        ref[hud_top - top:hud_top - top + HUD_LINES] = np.array(Image.open(os.path.join(build, 'hudrefs', name)).convert('RGB'))
    return ref
