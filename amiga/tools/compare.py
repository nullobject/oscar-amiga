"""compare.py <screenshot.png> <ref_map.png> <cam_x> <cam_y>: find the playfield in an fs-uae
framebuffer dump and count pixels that differ from the reference render at that camera."""
import sys
from PIL import Image
import numpy as np
shot = np.array(Image.open(sys.argv[1]).convert('RGB'))[::2, ::2].astype(np.int16)
cx, cy = int(sys.argv[3]), int(sys.argv[4])
ref = np.array(Image.open(sys.argv[2]).convert('RGB'))[cy:cy + 240, cx:cx + 256].astype(np.int16)
best = None
for oy in range(0, shot.shape[0] - 240 + 1):
    for ox in range(0, shot.shape[1] - 256 + 1):
        d = np.abs(shot[oy:oy + 240:8, ox:ox + 256:8] - ref[::8, ::8]).sum()
        if best is None or d < best[0]: best = (d, ox, oy)
_, ox, oy = best
win = shot[oy:oy + 240, ox:ox + 256]
bad = (np.abs(win - ref).max(axis=2) > 8)
print('playfield at (%d,%d) in the half-size dump; %d of %d pixels differ' % (ox, oy, int(bad.sum()), bad.size))
outside = shot.copy(); outside[oy:oy + 240, ox:ox + 256] = 0
print('non-black pixels outside the 256x240 window:', int((outside.max(axis=2) > 8).sum()))
