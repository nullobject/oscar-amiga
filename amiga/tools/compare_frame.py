"""compare_frame.py <screenshot.png> <frame> <side_by_side_out.png> [split|top|bottom|none]

Compares a screenshot of the prototype frozen on a recorded frame (-DFREEZE=n)
with that frame's reference: the playfield and the HUD strip(s), wherever the build
puts them (see display.py). Run it from amiga/."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PIL import Image
import numpy as np
from display import load_shot, window, reference
hud = sys.argv[4] if len(sys.argv) > 4 else 'split'
win, outside = window(load_shot(sys.argv[1]), hud)
ref = reference('build', 'f%04d.png' % int(sys.argv[2]), hud)
bad = (np.abs(win - ref).max(axis=2) > 8)
print('%d of %d pixels differ; %d pixels outside the display are not black' % (bad.sum(), bad.size, outside))
ys, xs = np.nonzero(bad)
if len(ys): print('diff bbox x %d..%d y %d..%d' % (xs.min(), xs.max(), ys.min(), ys.max()))
Image.fromarray(np.concatenate([ref, win], axis=1).astype(np.uint8)).save(sys.argv[3])
sys.exit(1 if bad.any() or outside else 0)
