"""compare_live.py <top|bottom|none> <screenshot.png>...

Matches screenshots of the running prototype against the reference render of
every picture it can show: the playfield and the HUD strip together (see
display.py). A screenshot that equals one reference exactly was a complete,
untorn picture with the HUD that belongs to it; otherwise the closest reference
and the difference are reported. Run it from amiga/."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from display import load_shot, window, reference
hud = sys.argv[1]
names = sorted(os.listdir(os.path.join('build', 'refs')))
refs = np.stack([reference('build', n, hud) for n in names])
bad = 0
for path in sys.argv[2:]:
    win, outside = window(load_shot(path), hud)
    diff = (np.abs(refs - win[None]).max(axis=3) > 8).reshape(len(names), -1).sum(axis=1)
    i = int(diff.argmin())
    if diff[i] or outside:
        bad += 1
        ys, xs = np.nonzero(np.abs(refs[i] - win).max(axis=2) > 8)
        where = ' (x %d..%d, y %d..%d)' % (xs.min(), xs.max(), ys.min(), ys.max()) if len(ys) else ''
        print('%s: NO exact match; closest %s, %d pixels differ%s, %d not black outside the display' %
              (os.path.basename(path), names[i], diff[i], where, outside))
    else:
        print('%s: exactly %s' % (os.path.basename(path), names[i]))
sys.exit(1 if bad else 0)
