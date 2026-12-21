"""compare_live.py <top|bottom|none> <screenshot.png>...

Matches screenshots of the running prototype against the reference render of
every picture it can show: the playfield and the HUD strip together (see
display.py). A screenshot that equals one reference exactly was a complete,
untorn picture with the HUD that belongs to it; otherwise the closest reference
and the difference are reported. An all-black screenshot is reported as dark and
is not an error: the display is off while a stage is loaded. Run it from amiga/."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from display import load_shot, window, reference
hud = sys.argv[1]
names = sorted(os.listdir(os.path.join('build', 'refs')))
shots = [(path,) + window(load_shot(path), hud) for path in sys.argv[2:]]
best = [(None, None)] * len(shots)          # per screenshot: (pixels that differ, reference)
for n in names:                             # one reference at a time: there are thousands
    ref = reference('build', n, hud)
    for i, (_, win, _) in enumerate(shots):
        d = int((np.abs(ref - win).max(axis=2) > 8).sum())
        if best[i][0] is None or d < best[i][0]: best[i] = (d, n)
bad = 0
for (path, win, outside), (d, n) in zip(shots, best):
    if win.max() <= 8 and not outside:      # the display is off while a stage is loaded
        print('%s: dark' % os.path.basename(path))
    elif d or outside:
        bad += 1
        ys, xs = np.nonzero(np.abs(reference('build', n, hud) - win).max(axis=2) > 8)
        where = ' (x %d..%d, y %d..%d)' % (xs.min(), xs.max(), ys.min(), ys.max()) if len(ys) else ''
        print('%s: NO exact match; closest %s, %d pixels differ%s, %d not black outside the display' %
              (os.path.basename(path), n, d, where, outside))
    else:
        print('%s: exactly %s' % (os.path.basename(path), n))
sys.exit(1 if bad else 0)
