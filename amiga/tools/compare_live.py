"""compare_live.py <refs_dir> <screenshot.png>...

Matches screenshots of the running prototype against the reference render of
every picture it can show. A screenshot that equals one reference exactly was a
complete, untorn picture; otherwise the closest reference and the difference
are reported."""
import sys, os
from PIL import Image
import numpy as np
refdir = sys.argv[1]
names = sorted(os.listdir(refdir))
refs = np.stack([np.array(Image.open(os.path.join(refdir, n)).convert('RGB')) for n in names]).astype(np.int16)
bad = 0
for path in sys.argv[2:]:
    shot = np.array(Image.open(path).convert('RGB'))[::2, ::2].astype(np.int16)
    win = shot[15:255, 45:301]
    diff = (np.abs(refs - win[None]).max(axis=3) > 8).reshape(len(names), -1).sum(axis=1)
    i = int(diff.argmin())
    if diff[i]:
        bad += 1
        ys, xs = np.nonzero(np.abs(refs[i] - win).max(axis=2) > 8)
        print('%s: NO exact match; closest %s, %d pixels differ (x %d..%d, y %d..%d)' %
              (os.path.basename(path), names[i], diff[i], xs.min(), xs.max(), ys.min(), ys.max()))
    else:
        print('%s: exactly %s' % (os.path.basename(path), names[i]))
sys.exit(1 if bad else 0)
